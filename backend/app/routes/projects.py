"""Student-owned projects, shared read-only teaching views and atomic saves."""

from __future__ import annotations

from datetime import timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import current_user, get_assignment, get_classroom, get_project, require_teacher, serialize_user
from app.db import get_db
from app.models import Assignment, ClassMember, Classroom, Project, User, utcnow
from app.schemas import RequestBody
from app.services.workspace import (
    DEFAULT_TEMPLATE, apply_operations, initialize_nodes, workspace_nodes,
)

router = APIRouter()


class ProjectName(RequestBody):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("请填写有效的项目名称")
        return value


class WorkspacePatch(RequestBody):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    operations: list[dict[str, Any]] = Field(max_length=1000)
    mutation_id: str | None = Field(default=None, min_length=1, max_length=100)


class HelpAction(RequestBody):
    model_config = ConfigDict(extra="forbid")
    action: Literal["request", "cancel", "resolve"]


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def serialize_project(project: Project, *, read_only: bool = False) -> dict:
    return {
        "id": project.id,
        "owner_id": project.owner_id,
        "assignment_id": project.assignment_id,
        "template_version": project.template_version,
        "name": project.name,
        "source_root": project.source_root,
        "main_class": project.main_class,
        "revision": project.revision,
        "started_at": _iso(project.started_at),
        "updated_at": _iso(project.updated_at),
        "help_requested_at": _iso(project.help_requested_at),
        "help_resolved_at": _iso(project.help_resolved_at),
        "read_only": read_only,
    }


def _read_only(db: Session, user: User, project: Project) -> bool:
    if project.owner_id != user.id:
        return True
    if project.assignment_id:
        assignment = db.get(Assignment, project.assignment_id)
        classroom = db.get(Classroom, assignment.class_id)
        return bool(assignment.archived_at or classroom.archived_at)
    return False


def _workspace(db: Session, user: User, project: Project) -> dict:
    read_only = _read_only(db, user, project)
    return {
        "project": serialize_project(project, read_only=read_only),
        "nodes": workspace_nodes(db, project),
        "read_only": read_only,
    }


@router.get("/projects")
def list_projects(
    db: Session = Depends(get_db), user: User = Depends(current_user),
    limit: int = Query(default=100, ge=1, le=200), offset: int = Query(default=0, ge=0),
):
    statement = select(Project).where(Project.deleted_at.is_(None), Project.is_preview.is_(False))
    if user.role == "student":
        active_member = exists(select(ClassMember.class_id).where(
            ClassMember.class_id == Assignment.class_id,
            ClassMember.student_id == user.id, ClassMember.active.is_(True),
        ))
        statement = statement.outerjoin(Assignment, Project.assignment_id == Assignment.id).where(
            Project.owner_id == user.id,
            or_(Project.assignment_id.is_(None), Assignment.published_at.is_not(None) & active_member),
        )
    else:
        teaching_member = exists(select(ClassMember.class_id).join(
            Classroom, ClassMember.class_id == Classroom.id,
        ).where(
            ClassMember.student_id == Project.owner_id, ClassMember.active.is_(True),
            Classroom.teacher_id == user.id,
        ).correlate(Project))
        statement = statement.outerjoin(Assignment, Project.assignment_id == Assignment.id).outerjoin(
            Classroom, Assignment.class_id == Classroom.id,
        ).where(or_(Project.owner_id == user.id, Classroom.teacher_id == user.id, Project.assignment_id.is_(None) & teaching_member))
    projects = db.scalars(statement.order_by(Project.updated_at.desc(), Project.id).limit(limit).offset(offset)).all()
    result = []
    for project in projects:
        # Keep list access aligned with the central object-level authorization.
        try:
            project = get_project(db, user, project.id)
        except HTTPException as error:
            if error.status_code in {403, 404}:
                continue
            raise
        result.append(serialize_project(project, read_only=_read_only(db, user, project)))
    return result


@router.get("/classes/{class_id}/projects")
def class_projects(
    class_id: str, db: Session = Depends(get_db), user: User = Depends(current_user),
    student_id: str | None = None, kind: Literal["all", "personal", "assignment"] = "all",
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=100, ge=1, le=200), offset: int = Query(default=0, ge=0),
):
    require_teacher(user)
    get_classroom(db, user, class_id, write=True)
    if student_id:
        member = db.get(ClassMember, (class_id, student_id))
        if not member or not member.active:
            raise HTTPException(404, "资源不存在或不可访问")
    statement = select(Project, User, Assignment.title).join(
        User, User.id == Project.owner_id,
    ).join(ClassMember, ClassMember.student_id == User.id).outerjoin(
        Assignment, Assignment.id == Project.assignment_id,
    ).where(
        ClassMember.class_id == class_id, ClassMember.active.is_(True),
        Project.deleted_at.is_(None),
        or_(Project.assignment_id.is_(None), Assignment.class_id == class_id),
    )
    if student_id:
        statement = statement.where(Project.owner_id == student_id)
    if kind != "all":
        statement = statement.where(Project.assignment_id.is_(None) if kind == "personal" else Project.assignment_id.is_not(None))
    if q.strip():
        needle = q.strip().lower()
        statement = statement.where(or_(*[
            func.lower(column).contains(needle, autoescape=True)
            for column in (Project.name, User.name, User.username)
        ]))
    rows = db.execute(statement.order_by(Project.updated_at.desc(), Project.id).limit(limit).offset(offset)).all()
    return [{**serialize_project(project, read_only=True), "student": serialize_user(student), "assignment_title": title}
            for project, student, title in rows]


@router.post("/projects", status_code=201)
def create_project(
    body: ProjectName, db: Session = Depends(get_db), user: User = Depends(current_user),
):
    project = Project(owner_id=user.id, name=body.name, source_root="src", main_class="Main", revision=0)
    db.add(project)
    initialize_nodes(db, project, DEFAULT_TEMPLATE)
    db.commit()
    db.refresh(project)
    return serialize_project(project)


@router.get("/projects/{project_id}")
def read_project(project_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    project = get_project(db, user, project_id)
    return serialize_project(project, read_only=_read_only(db, user, project))


@router.patch("/projects/{project_id}")
def rename_project(
    project_id: str, body: ProjectName,
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    project = get_project(db, user, project_id, write=True, lock=True)
    if project.assignment_id is not None:
        raise HTTPException(status_code=422, detail="作业项目名称由作业确定")
    project.name = body.name
    db.commit()
    db.refresh(project)
    return serialize_project(project)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    project = get_project(db, user, project_id, write=True, lock=True)
    if project.assignment_id is not None:
        raise HTTPException(status_code=422, detail="作业项目及其历史记录不能通过此接口删除")
    project.deleted_at = utcnow()
    db.commit()
    return Response(status_code=204)


@router.post("/assignments/{assignment_id}/project")
def claim_assignment(
    assignment_id: str, db: Session = Depends(get_db), user: User = Depends(current_user),
):
    assignment = get_assignment(db, user, assignment_id, lock=True)
    classroom = db.get(Classroom, assignment.class_id)
    project = db.scalar(select(Project).where(
        Project.owner_id == user.id, Project.assignment_id == assignment.id,
    ))
    if project is not None:
        project = get_project(db, user, project.id)
        return serialize_project(project, read_only=_read_only(db, user, project))
    if user.role == "student" and (assignment.published_at is None or assignment.archived_at or classroom.archived_at):
        raise HTTPException(status_code=409, detail="作业尚未发布或已经归档，无法开始新的作答")
    if user.role == "teacher" and (assignment.archived_at or classroom.archived_at):
        raise HTTPException(status_code=409, detail="作业或班级已归档，无法开始新的教师作答")
    project = Project(
        owner_id=user.id, assignment_id=assignment.id, name=assignment.title,
        template_version=assignment.template_version,
        source_root="src", main_class="Main", revision=0,
    )
    db.add(project)
    initialize_nodes(db, project, assignment.template_json)
    db.commit()
    db.refresh(project)
    return serialize_project(project)


@router.get("/projects/{project_id}/workspace")
def read_workspace(project_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    # A short row lock prevents returning nodes from a later revision than the
    # accompanying project metadata under PostgreSQL READ COMMITTED.
    project = get_project(db, user, project_id, lock=True)
    return _workspace(db, user, project)


@router.patch("/projects/{project_id}/workspace")
def save_workspace(
    project_id: str, body: WorkspacePatch,
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    project = get_project(db, user, project_id, lock=True)
    # A retry of the last acknowledged mutation is a read: allow recovery after
    # archival, while still enforcing membership/ownership and payload matching.
    if not (body.mutation_id and body.mutation_id == project.last_mutation_id):
        project = get_project(db, user, project_id, write=True)
    try:
        project = apply_operations(db, project, body.expected_revision, body.operations, body.mutation_id)
        # Serialize under the same project lock; another save cannot race the
        # revision and returned node tree between commit and the response.
        result = _workspace(db, user, project)
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="保存与其他修改冲突，请保留本地草稿并重新加载")


@router.put("/projects/{project_id}/help")
def update_help(
    project_id: str, body: HelpAction,
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    if body.action == "resolve":
        if user.role != "teacher":
            raise HTTPException(status_code=403, detail="只有任课教师可以处理求助")
        project = get_project(db, user, project_id, lock=True)
    else:
        project = get_project(db, user, project_id, write=True, lock=True)
    if project.assignment_id is None:
        raise HTTPException(status_code=422, detail="个人练习项目不能向任课教师求助")
    if body.action == "resolve" and get_assignment(db, user, project.assignment_id, lock=True).deleted_at:
        raise HTTPException(409, "请先从回收站恢复作业")
    if body.action == "request":
        if project.help_requested_at is None or project.help_resolved_at is not None:
            project.help_requested_at = utcnow()
            project.help_resolved_at = None
    elif body.action == "cancel":
        project.help_requested_at = None
        project.help_resolved_at = None
    elif project.help_requested_at is not None and project.help_resolved_at is None:
        project.help_resolved_at = utcnow()
    db.commit()
    db.refresh(project)
    return serialize_project(project, read_only=_read_only(db, user, project))


@router.get("/teacher/my-sources")
def my_sources(db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_teacher(user)
    return [serialize_project(p) for p in db.scalars(select(Project).where(
        Project.owner_id == user.id, Project.deleted_at.is_(None), Project.is_preview.is_(False),
    ).order_by(Project.updated_at.desc()))]


@router.get("/teacher/my-sources/{project_id}")
def saved_template(project_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.services.workspace import make_snapshot

    require_teacher(user)
    project = get_project(db, user, project_id, lock=True)
    if project.owner_id != user.id or project.is_preview:
        raise HTTPException(404, "仅可使用自己的练习")
    return make_snapshot(db, project)
