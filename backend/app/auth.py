import hashlib
from datetime import timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.password_policy import MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH, PASSWORD_LENGTH_MESSAGE
from app.db import get_db
from app.models import Assignment, Classroom, ClassMember, Project, SessionToken, User, utcnow
from app.schemas import validate_text

password_hasher = PasswordHasher()
COOKIE_NAME = "classroom_session"


def hash_password(password: str) -> str:
    validate_text(password)
    if len(password) < MIN_PASSWORD_LENGTH or len(password) > MAX_PASSWORD_LENGTH:
        raise HTTPException(422, PASSWORD_LENGTH_MESSAGE)
    return password_hasher.hash(password)


def verify_password(encoded: str, password: str) -> bool:
    try:
        return password_hasher.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def serialize_user(user: User):
    return {k: getattr(user, k) for k in ("id", "username", "name", "role", "must_change_password")}


def authenticated_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME, "")
    session = db.get(SessionToken, token_digest(token)) if token else None
    expiry = session.expires_at.replace(tzinfo=timezone.utc) if session and session.expires_at.tzinfo is None else (session.expires_at if session else None)
    if not session or expiry <= utcnow():
        raise HTTPException(401, "登录已过期，请重新登录；未同步的本地草稿仍会保留")
    user = db.get(User, session.user_id)
    if not user or not user.active:
        raise HTTPException(401, "账号已停用")
    return user


def current_user(user: User = Depends(authenticated_user)) -> User:
    if user.must_change_password:
        raise HTTPException(403, "请先修改初始密码")
    return user


def require_teacher(user: User) -> User:
    if user.role != "teacher":
        raise HTTPException(403, "需要教师权限")
    return user


def get_classroom(db: Session, user: User, resource_id: str, *, write=False, lock=False) -> Classroom:
    query = select(Classroom).where(Classroom.id == resource_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    item = db.scalar(query)
    if not item:
        raise HTTPException(404, "资源不存在或不可访问")
    if user.role == "teacher" and item.teacher_id == user.id:
        return item
    if not write and user.role == "student":
        member = db.get(ClassMember, (item.id, user.id))
        if member and member.active:
            return item
    raise HTTPException(404, "资源不存在或不可访问")


def get_assignment(db: Session, user: User, resource_id: str, *, write=False, lock=False) -> Assignment:
    query = select(Assignment).where(Assignment.id == resource_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    item = db.scalar(query)
    if not item:
        raise HTTPException(404, "资源不存在或不可访问")
    get_classroom(db, user, item.class_id, write=write)
    if user.role == "student" and not item.published_at:
        raise HTTPException(404, "资源不存在或不可访问")
    return item


def teaches_student(db: Session, user: User, student_id: str) -> bool:
    """Personal work is readable only while a teaching membership is active."""
    if user.role != "teacher":
        return False
    return bool(db.scalar(select(ClassMember.class_id).join(
        Classroom, ClassMember.class_id == Classroom.id,
    ).where(
        Classroom.teacher_id == user.id, ClassMember.student_id == student_id,
        ClassMember.active.is_(True),
    ).limit(1)))


def get_project(db: Session, user: User, resource_id: str, *, write=False, lock=False) -> Project:
    query = select(Project).where(Project.id == resource_id, Project.deleted_at.is_(None))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    item = db.scalar(query)
    if not item:
        raise HTTPException(404, "资源不存在或不可访问")
    if item.is_preview and (write or item.owner_id != user.id or user.role != "teacher"):
        raise HTTPException(404, "资源不存在或不可访问")
    if item.assignment_id:
        assignment = get_assignment(db, user, item.assignment_id, lock=write)
        classroom = db.get(Classroom, assignment.class_id)
        if user.role == "teacher":
            if item.owner_id == user.id:
                if write and (classroom.archived_at or assignment.archived_at):
                    raise HTTPException(403, "班级或作业已归档，历史仅可查看")
                return item
            if write:
                raise HTTPException(403, "教师只能查看学生草稿")
            return item
        if item.owner_id != user.id:
            raise HTTPException(404, "资源不存在或不可访问")
        if write and (classroom.archived_at or assignment.archived_at):
            raise HTTPException(403, "班级或作业已归档，历史仅可查看")
        return item
    if item.owner_id == user.id:
        return item
    if teaches_student(db, user, item.owner_id):
        if write:
            raise HTTPException(403, "教师只能查看学生草稿")
        return item
    if user.role != "student" or item.owner_id != user.id:
        raise HTTPException(404, "资源不存在或不可访问")
    return item
