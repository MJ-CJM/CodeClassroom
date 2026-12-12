import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.auth import current_user, get_classroom, hash_password, require_teacher, serialize_user
from app.password_policy import MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH
from app.db import get_db
from app.models import Classroom, ClassMember, SessionToken, User, utcnow
from app.schemas import RequestBody

router = APIRouter(tags=["classes"])


class ClassBody(RequestBody):
    name: str = Field(min_length=1, max_length=100)


class ClassPatch(RequestBody):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    archived: bool | None = None


class StudentBody(RequestBody):
    mode: Literal["create", "existing"] | None = None
    username: str = Field(min_length=2, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    password: str | None = Field(default=None, min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


def serialize_class(item):
    return {k: getattr(item, k) for k in ("id", "name", "teacher_id", "archived_at")}


@router.get("/classes")
def classes(user: User = Depends(current_user), db: Session = Depends(get_db), limit: int = 100, offset: int = 0):
    query = select(Classroom)
    if user.role == "teacher":
        query = query.where(Classroom.teacher_id == user.id)
    else:
        query = query.join(ClassMember).where(ClassMember.student_id == user.id, ClassMember.active.is_(True))
    return [serialize_class(c) for c in db.scalars(query.order_by(Classroom.name).limit(max(1, min(limit, 200))).offset(max(offset, 0)))]


@router.post("/classes", status_code=201)
def create_class(body: ClassBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_teacher(user)
    if not body.name.strip():
        raise HTTPException(422, "班级名称不能为空")
    item = Classroom(name=body.name.strip(), teacher_id=user.id)
    db.add(item)
    db.commit()
    return serialize_class(item)


@router.patch("/classes/{class_id}")
def patch_class(class_id: str, body: ClassPatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = get_classroom(db, user, class_id, write=True, lock=True)
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(422, "班级名称不能为空")
        item.name = body.name.strip()
    if body.archived is not None:
        item.archived_at = utcnow() if body.archived else None
    db.commit()
    return serialize_class(item)


@router.get("/classes/{class_id}/students")
def students(class_id: str, user: User = Depends(current_user), db: Session = Depends(get_db), limit: int = 200, offset: int = 0):
    get_classroom(db, user, class_id, write=True)
    query = select(User).join(ClassMember).where(ClassMember.class_id == class_id, ClassMember.active.is_(True)).order_by(User.username)
    return [serialize_user(x) for x in db.scalars(query.limit(max(1, min(limit, 500))).offset(max(offset, 0)))]


@router.post("/classes/{class_id}/students", status_code=201)
def add_student(class_id: str, body: StudentBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    classroom = get_classroom(db, user, class_id, write=True, lock=True)
    if classroom.archived_at:
        raise HTTPException(403, "班级已归档")
    student = db.scalar(select(User).where(func.lower(User.username) == body.username.lower()))
    mode = body.mode or ("create" if body.name is not None or body.password is not None else "existing")
    if student:
        if mode == "create":
            raise HTTPException(409, "账号已存在，请使用加入已有账号；原密码和姓名未更改")
        if student.role != "student" or not student.active:
            raise HTTPException(422, "该账号不能加入班级")
        if body.name is not None or body.password is not None:
            raise HTTPException(422, "加入已有账号只需要准确账号，不能设置姓名或密码")
    else:
        if mode == "existing":
            raise HTTPException(404, "账号不存在，请先创建新账号")
        if not body.password or not body.name or not body.name.strip():
            raise HTTPException(422, "创建新学生需要姓名和一次性初始密码")
        student = User(username=body.username, name=body.name.strip(), role="student", password_hash=hash_password(body.password), must_change_password=True)
        db.add(student)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "账号已被创建，请按已有账号添加") from None
    member = db.get(ClassMember, (class_id, student.id))
    if member:
        member.active = True
    else:
        db.add(ClassMember(class_id=class_id, student_id=student.id, active=True))
    db.commit()
    return serialize_user(student)


@router.delete("/classes/{class_id}/students/{student_id}", status_code=204)
def remove_student(class_id: str, student_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    get_classroom(db, user, class_id, write=True, lock=True)
    member = db.get(ClassMember, (class_id, student_id))
    if not member:
        raise HTTPException(404, "资源不存在或不可访问")
    member.active = False
    db.commit()


@router.post("/classes/{class_id}/students/{student_id}/reset-password")
def reset_student_password(
    class_id: str, student_id: str, response: Response,
    user: User = Depends(current_user), db: Session = Depends(get_db),
):
    require_teacher(user)
    # Membership changes take the same classroom lock, so removal cannot race
    # this authorization check and credential update.
    classroom = get_classroom(db, user, class_id, write=True, lock=True)
    if classroom.archived_at:
        raise HTTPException(403, "班级已归档")
    member = db.get(ClassMember, (class_id, student_id))
    if not member or not member.active:
        raise HTTPException(404, "资源不存在或不可访问")
    # Login, self-service changes and operator resets lock this same user row.
    # Refresh the hash after waiting so an older transaction cannot reuse it.
    student = db.scalar(select(User).where(User.id == student_id).with_for_update().execution_options(populate_existing=True))
    if not student or student.role != "student" or not student.active:
        raise HTTPException(404, "资源不存在或不可访问")
    temporary_password = secrets.token_urlsafe(18)
    student.password_hash = hash_password(temporary_password)
    student.must_change_password = True
    db.execute(delete(SessionToken).where(SessionToken.user_id == student.id))
    username = student.username
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"username": username, "temporary_password": temporary_password, "must_change_password": True}
