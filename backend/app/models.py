from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Integer, JSON, String, Text, UniqueConstraint, func, false,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow():
    return datetime.now(timezone.utc)


def new_id():
    return str(uuid4())


class Base(DeclarativeBase):
    pass


J = JSON().with_variant(JSONB, "postgresql")
DT = DateTime(timezone=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(12))
    password_hash: Mapped[str] = mapped_column(Text)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (
        CheckConstraint("role IN ('student','teacher')", name="user_role"),
        Index("user_username_lower_unique", func.lower(username), unique=True),
    )


class SessionToken(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DT)


class Classroom(Base):
    __tablename__ = "classes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(100))
    teacher_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    archived_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)


class ClassMember(Base):
    __tablename__ = "class_members"
    class_id: Mapped[str] = mapped_column(ForeignKey("classes.id"), primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Assignment(Base):
    __tablename__ = "assignments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    class_id: Mapped[str] = mapped_column(ForeignKey("classes.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    template_json: Mapped[dict] = mapped_column(J, default=dict)
    tests_json: Mapped[list] = mapped_column(J, default=list)
    toolchain: Mapped[str] = mapped_column(String(64), default="java17")
    deadline: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    allow_late: Mapped[bool] = mapped_column(Boolean, default=True)
    published_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DT)
    updated_at: Mapped[datetime | None] = mapped_column(DT)
    revision: Mapped[int] = mapped_column(Integer, server_default="1")
    template_version: Mapped[int] = mapped_column(Integer, server_default="1")


class TemplateCorrection(Base):
    __tablename__ = "template_corrections"
    assignment_id: Mapped[str] = mapped_column(ForeignKey("assignments.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    previous_template: Mapped[dict] = mapped_column(J)
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class Project(Base):
    template_version: Mapped[int | None] = mapped_column(Integer)
    is_preview: Mapped[bool] = mapped_column(Boolean, server_default=false())
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    assignment_id: Mapped[str | None] = mapped_column(ForeignKey("assignments.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    source_root: Mapped[str] = mapped_column(String(1024), default="src")
    main_class: Mapped[str] = mapped_column(String(256), default="Main")
    revision: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    help_requested_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    help_resolved_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    last_mutation_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_mutation_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    __table_args__ = (UniqueConstraint("owner_id", "assignment_id", name="project_owner_assignment"),)


class Material(Base):
    __tablename__ = "materials"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    class_id: Mapped[str] = mapped_column(ForeignKey("classes.id"), index=True)
    kind: Mapped[str] = mapped_column(String(12), default="tip")
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text, default="")
    template_json: Mapped[dict] = mapped_column(J, default=dict)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    published_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    __table_args__ = (
        CheckConstraint("kind IN ('tip','note','code')", name="material_kind"),
        CheckConstraint("revision >= 1", name="material_revision"),
        Index("material_class_feed", "class_id", "pinned", "updated_at"),
    )


class MaterialRead(Base):
    __tablename__ = "material_reads"
    material_id: Mapped[str] = mapped_column(ForeignKey("materials.id"), primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    read_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    __table_args__ = (CheckConstraint("revision >= 1", name="material_read_revision"),)


class MaterialPractice(Base):
    __tablename__ = "material_practices"
    material_id: Mapped[str] = mapped_column(ForeignKey("materials.id"), primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))


class Node(Base):
    __tablename__ = "nodes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(12))
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="node_project_id"),
        ForeignKeyConstraint(["project_id", "parent_id"], ["nodes.project_id", "nodes.id"], name="node_parent_project", deferrable=True, initially="DEFERRED"),
        Index("node_sibling_name", "project_id", func.coalesce(parent_id, ""), "name", unique=True),
        CheckConstraint("kind IN ('file','directory')", name="node_kind"),
        CheckConstraint("(kind = 'directory' AND content IS NULL) OR (kind = 'file' AND content IS NOT NULL)", name="node_content"),
    )


class Submission(Base):
    __tablename__ = "submissions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    snapshot_json: Mapped[dict] = mapped_column(J)
    submitted_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    is_late: Mapped[bool] = mapped_column(Boolean, default=False)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feedback: Mapped[str] = mapped_column(Text, default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="submission_number"),
        UniqueConstraint("project_id", "idempotency_key", name="submission_idempotency"),
        UniqueConstraint("project_id", "id", name="submission_project_id"),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="submission_score"),
    )


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    submission_id: Mapped[str | None] = mapped_column(String(36), nullable=True, unique=True)
    mode: Mapped[str] = mapped_column(String(12), default="manual")
    snapshot_json: Mapped[dict] = mapped_column(J)
    test_config_json: Mapped[list] = mapped_column(J, default=list)
    stdin: Mapped[str] = mapped_column(Text, default="")
    idempotency_key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    result_json: Mapped[dict | None] = mapped_column(J, nullable=True)
    tokens_json: Mapped[list] = mapped_column(J, default=list)
    lease_until: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "submission_id"], ["submissions.project_id", "submissions.id"], name="run_submission_project"),
        UniqueConstraint("project_id", "mode", "idempotency_key", name="run_idempotency"),
        CheckConstraint("(mode = 'manual' AND submission_id IS NULL) OR (mode = 'judge' AND submission_id IS NOT NULL)", name="run_mode"),
        CheckConstraint("status IN ('queued','dispatching','running','finished','platform_error')", name="run_status"),
    )
