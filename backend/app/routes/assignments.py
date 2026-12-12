from copy import deepcopy
from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, field_validator
from sqlalchemy import select, or_, func
from sqlalchemy.orm import Session

from app.auth import current_user, get_assignment, get_classroom
from app.db import get_db
from app.models import Assignment, Classroom, ClassMember, User, Project, TemplateCorrection, Submission, utcnow
from app.schemas import RequestBody
from app.services.workspace import validate_template

router = APIRouter(tags=["assignments"])

DEFAULT_TEMPLATE = {
    "source_root": "src", "main_class": "Main", "nodes": [
        {"path": "src", "kind": "directory"},
        {"path": "src/Main.java", "kind": "file", "content": 'public class Main {\n    public static void main(String[] args) {\n        System.out.println("Hello, Java!");\n    }\n}\n'},
    ],
}


class TestCase(RequestBody):
    id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=100)
    name: str = Field(default="测试用例", min_length=1, max_length=100)
    stdin: str = Field(default="", max_length=65536)
    expected_output: str = Field(default="", max_length=65536)
    hidden: bool = False

    @field_validator("stdin", "expected_output")
    @classmethod
    def byte_limit(cls, value):
        if len(value.encode("utf-8")) > 65536:
            raise ValueError("输入或预期输出不能超过 64 KiB")
        return value


class AssignmentBody(RequestBody):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=65536)
    template_json: dict = Field(default_factory=lambda: deepcopy(DEFAULT_TEMPLATE))
    tests_json: list[TestCase] = Field(default_factory=list, max_length=10)
    deadline: datetime | None = None
    allow_late: bool = True

    @field_validator("deadline")
    @classmethod
    def aware(cls, value):
        if value and value.tzinfo is None:
            raise ValueError("截止时间必须包含时区")
        return value


class Revision(RequestBody):
    expected_revision: int = Field(ge=1, strict=True)


class Correction(Revision):
    note: str = Field(max_length=1000, min_length=1)
    template_json: dict


class AssignmentPatch(Revision):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=65536)
    template_json: dict | None = None
    tests_json: list[TestCase] | None = Field(default=None, max_length=10)
    deadline: datetime | None = None
    allow_late: bool | None = None
    archived: bool | None = None

    @field_validator("deadline")
    @classmethod
    def aware(cls, value):
        if value and value.tzinfo is None:
            raise ValueError("截止时间必须包含时区")
        return value


def serialize_assignment(item: Assignment, user: User):
    result = {key: getattr(item, key) for key in ("id", "class_id", "title", "description", "template_json", "deadline", "allow_late", "published_at", "archived_at", "toolchain", "deleted_at", "updated_at", "revision", "template_version")}
    result["tests_json"] = deepcopy(item.tests_json) if user.role == "teacher" else [deepcopy(t) for t in item.tests_json if not t.get("hidden", False)]
    return result


def validated_tests(tests: list[TestCase]):
    if len({t.id for t in tests}) != len(tests):
        raise HTTPException(422, "测试用例编号不能重复")
    return [t.model_dump() for t in tests]


def page(db, query, user, limit, offset):
    if user.role == "student":
        claimed = select(Project.id).where(
            Project.assignment_id == Assignment.id, Project.owner_id == user.id,
        ).exists()
        query = query.where(Assignment.published_at.is_not(None), or_(
            claimed, Assignment.archived_at.is_(None) & Classroom.archived_at.is_(None),
        ))
    rows = db.scalars(query.order_by(Assignment.title, Assignment.id)
                      .limit(max(1, min(limit, 200))).offset(max(0, offset)))
    items = {row.id: serialize_assignment(row, user) for row in rows}
    if user.role == "teacher" and items:
        # Historical copies count too: even a former student blocks withdrawal.
        for item in items.values():
            item.update(claimed=0, submitted=0, pending=0, demonstration=None)
        latest = select(func.max(Submission.number)).where(
            Submission.project_id == Project.id,
        ).correlate(Project).scalar_subquery()
        projects = select(Project, User.role, Submission.id, Submission.reviewed_at).join(
            User, User.id == Project.owner_id,
        ).outerjoin(Submission, (Submission.project_id == Project.id) & (Submission.number == latest)
        ).where(Project.assignment_id.in_(list(items)))
        for project, role, submitted, reviewed in db.execute(projects):
            item = items[project.assignment_id]
            if role == "student":
                item["claimed"] += 1
                item["submitted"] += int(bool(submitted))
                item["pending"] += int(bool(submitted and not reviewed))
            elif project.owner_id == user.id:
                item["demonstration"] = project.template_version or 0
    return list(items.values())


@router.get("/assignments")
def all_assignments(user: User = Depends(current_user), db: Session = Depends(get_db), limit: int = 100, offset: int = 0):
    query = select(Assignment).join(Classroom)
    if user.role == "teacher":
        query = query.where(Classroom.teacher_id == user.id)
    else:
        query = query.join(ClassMember).where(ClassMember.student_id == user.id, ClassMember.active.is_(True))
    return page(db, query, user, limit, offset)


@router.get("/classes/{class_id}/assignments")
def class_assignments(class_id: str, user: User = Depends(current_user), db: Session = Depends(get_db), limit: int = 100, offset: int = 0):
    get_classroom(db, user, class_id)
    query = select(Assignment).join(Classroom).where(Assignment.class_id == class_id)
    return page(db, query, user, limit, offset)


@router.post("/classes/{class_id}/assignments", status_code=201)
def create_assignment(class_id: str, body: AssignmentBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    classroom = get_classroom(db, user, class_id, write=True, lock=True)
    if classroom.archived_at:
        raise HTTPException(403, "班级已归档")
    template = validate_template(body.template_json)
    if not body.title.strip():
        raise HTTPException(422, "作业标题不能为空")
    item = Assignment(class_id=class_id, title=body.title.strip(), description=body.description, template_json=template, tests_json=validated_tests(body.tests_json), deadline=body.deadline, allow_late=body.allow_late, toolchain="java17")
    db.add(item)
    db.commit()
    return serialize_assignment(item, user)


@router.get("/assignments/{assignment_id}")
def assignment_detail(assignment_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = get_assignment(db, user, assignment_id)
    if user.role == "student" and (item.archived_at or db.get(Classroom, item.class_id).archived_at):
        if not db.scalar(select(Project.id).where(Project.owner_id == user.id, Project.assignment_id == item.id)):
            raise HTTPException(404, "资源不存在或不可访问")
    result = serialize_assignment(item, user)
    result["corrections"] = [dict(row) for row in db.execute(select(
        TemplateCorrection.version, TemplateCorrection.note, TemplateCorrection.created_at
    ).where(TemplateCorrection.assignment_id == item.id).order_by(TemplateCorrection.version)).mappings()]
    if user.role == "student" and result["corrections"]:
        project = db.scalar(select(Project).where(Project.owner_id == user.id, Project.assignment_id == item.id))
        if project and (project.template_version or 1) < item.template_version:
            baseline = db.get(TemplateCorrection, (item.id, (project.template_version or 1) + 1))
            if baseline:
                result["original_template"] = baseline.previous_template
    return result


def editable(db, user, assignment_id, revision, *, restoring=False):
    item = get_assignment(db, user, assignment_id, write=True, lock=True)
    if item.revision != revision:
        raise HTTPException(409, "作业已被修改，请保留编辑内容并刷新后核对")
    if bool(item.deleted_at) != restoring:
        raise HTTPException(409, "回收站状态已变化，请刷新后重试")
    if get_classroom(db, user, item.class_id, write=True, lock=True).archived_at:
        raise HTTPException(403, "请先恢复班级")
    return item


def save(db, item, user):
    item.revision += 1
    item.updated_at = utcnow()
    db.commit()
    return serialize_assignment(item, user)


@router.patch("/assignments/{assignment_id}")
def patch_assignment(assignment_id: str, body: AssignmentPatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = editable(db, user, assignment_id, body.expected_revision)
    fields = body.model_fields_set
    if item.published_at and fields.intersection({"template_json", "tests_json"}):
        raise HTTPException(409, "请使用更正模板，修改测试请复制为新草稿")
    if "template_json" in fields:
        if body.template_json is None:
            raise HTTPException(422, "模板不能为空")
        template = validate_template(body.template_json)
        if item.template_json != template:
            item.template_version += 1
            item.template_json = template
    if "tests_json" in fields:
        if body.tests_json is None:
            raise HTTPException(422, "测试配置不能为空")
        item.tests_json = validated_tests(body.tests_json)
    for key in ("title", "description", "deadline", "allow_late"):
        if key in fields:
            value = getattr(body, key)
            if key != "deadline" and value is None:
                raise HTTPException(422, "字段不能为空")
            if key == "title" and not value.strip():
                raise HTTPException(422, "标题不能为空")
            setattr(item, key, value.strip() if key == "title" else value)
    if body.archived is not None:
        item.archived_at = utcnow() if body.archived else None
    return save(db, item, user)


@router.post("/assignments/{assignment_id}/publish")
def publish(assignment_id: str, expected_revision: int = 1, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = editable(db, user, assignment_id, expected_revision)
    if item.archived_at or item.published_at:
        raise HTTPException(409, "仅可发布草稿")
    validate_template(item.template_json)
    item.published_at = utcnow()
    return save(db, item, user)


@router.delete("/assignments/{assignment_id}")
def trash(assignment_id: str, expected_revision: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = editable(db, user, assignment_id, expected_revision)
    item.deleted_at = utcnow()
    item.archived_at = item.archived_at or item.deleted_at
    return save(db, item, user)


@router.post("/assignments/{assignment_id}/restore")
def restore(assignment_id: str, expected_revision: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = editable(db, user, assignment_id, expected_revision, restoring=True)
    item.deleted_at = None
    if not item.published_at:
        item.archived_at = None
    return save(db, item, user)


@router.post("/assignments/{assignment_id}/withdraw")
def withdraw(assignment_id: str, expected_revision: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = editable(db, user, assignment_id, expected_revision)
    if not item.published_at or db.scalar(select(Project.id).join(User).where(
        Project.assignment_id == item.id, User.role == "student",
    ).limit(1)):
        raise HTTPException(409, "只有尚无学生领取的已发布作业可撤回")
    item.published_at = item.archived_at = None
    return save(db, item, user)


@router.post("/assignments/{assignment_id}/corrections")
def correct(assignment_id: str, body: Correction, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = editable(db, user, assignment_id, body.expected_revision)
    if not item.published_at or item.archived_at:
        raise HTTPException(409, "只能更正开放作答的作业")
    template = validate_template(body.template_json)
    if any(item.template_json[k] != template[k] for k in ("source_root", "main_class")):
        raise HTTPException(409, "修改入口或源码目录请复制为新草稿")
    if not body.note.strip() or template == item.template_json:
        raise HTTPException(422, "请修改模板并填写更正说明")
    item.template_version += 1
    db.add(TemplateCorrection(assignment_id=item.id, version=item.template_version,
                              previous_template=item.template_json, note=body.note.strip()))
    item.template_json = template
    return save(db, item, user)


@router.get("/assignments/{assignment_id}/template.zip")
def download_template(assignment_id: str, version: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from io import BytesIO
    from zipfile import ZipFile
    from fastapi import Response

    item = assignment_detail(assignment_id, user, db)
    if item["template_version"] != version:
        raise HTTPException(409, "模板已更新，请刷新后下载")
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for node in item["template_json"]["nodes"]:
            archive.writestr(node["path"] + ("/" if node["kind"] == "directory" else ""), node.get("content", ""))
    return Response(buffer.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="template-v{version}.zip"',
    })
