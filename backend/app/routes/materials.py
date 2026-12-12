"""Teacher broadcasts scoped to active class memberships; never modify student work."""

from io import BytesIO
from typing import Literal
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.auth import current_user, get_classroom, require_teacher
from app.db import get_db
from app.models import ClassMember, Classroom, Material, MaterialPractice, MaterialRead, Project, User, utcnow
from app.routes.projects import serialize_project
from app.schemas import RequestBody
from app.services.workspace import initialize_nodes, validate_template

router = APIRouter(tags=["materials"])


class MaterialFile(RequestBody):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(max_length=256 * 1024)


class MaterialBody(RequestBody):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["tip", "note", "code"] = "tip"
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(default="", max_length=50000)
    files: list[MaterialFile] = Field(default_factory=list, max_length=50)
    source_root: str = Field(default="src", max_length=1024)
    main_class: str = Field(default="Main", max_length=256)
    pinned: bool = False
    status: Literal["draft", "published"] = "draft"

    @field_validator("title")
    @classmethod
    def title_text(cls, value):
        value = value.strip()
        if not value or any(ord(c) < 32 for c in value):
            raise ValueError("请输入有效的资料标题")
        return value


class MaterialUpdate(MaterialBody):
    expected_revision: int = Field(ge=1, strict=True)


class MaterialVersion(RequestBody):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, strict=True)


def template_for(body):
    nodes = {}
    for file in body.files:
        if file.path in nodes:
            raise HTTPException(422, "文件路径重复，或与目录冲突")
        nodes[file.path] = {"path": file.path, "kind": "file", "content": file.content}
    # Explicit parents preserve the workspace validator's path/size boundaries.
    for path in list(nodes) + ([body.source_root] if body.source_root != "." else []):
        parts = path.split("/")
        end = len(parts) if path == body.source_root else len(parts) - 1
        for i in range(1, end + 1):
            parent = "/".join(parts[:i])
            if parent in nodes and nodes[parent]["kind"] != "directory":
                raise HTTPException(422, "文件路径与目录冲突")
            nodes[parent] = {"path": parent, "kind": "directory"}
    template = validate_template(
        {"source_root": body.source_root, "main_class": body.main_class, "nodes": list(nodes.values())}
    )
    if body.status == "published":
        if not body.body.strip() and not body.files:
            raise HTTPException(422, "请填写资料正文或添加案例文件后发布")
        if body.kind == "code" and not any(
            n["kind"] == "file"
            and n["path"].endswith(".java")
            and (template["source_root"] == "." or n["path"].startswith(template["source_root"] + "/"))
            for n in template["nodes"]
        ):
            raise HTTPException(422, "案例代码需在源码目录内包含至少一个 Java 文件")
    return template


def material_for(db, user, material_id, *, write=False, lock=False):
    # Always lock class before material, matching classroom membership writers.
    item = db.get(Material, material_id)
    if item is None:
        raise HTTPException(404, "资源不存在或不可访问")
    classroom = get_classroom(db, user, item.class_id, write=write, lock=lock)
    if lock:
        item = db.scalar(
            select(Material)
            .where(Material.id == material_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if user.role == "student" and item.published_at is None:
        raise HTTPException(404, "资源不存在或不可访问")
    if write and classroom.archived_at:
        raise HTTPException(403, "班级已归档，课堂资料仅可查看")
    return item


def check_revision(item, expected):
    if item.revision != expected:
        raise HTTPException(409, "资料已被更新，请刷新后重试；你的编辑内容未被覆盖")


def serialize_material(db, user, item, *, full=False):
    read = db.get(MaterialRead, (item.id, user.id)) if user.role == "student" else None
    data = {
        k: getattr(item, k)
        for k in (
            "id",
            "class_id",
            "kind",
            "title",
            "pinned",
            "revision",
            "published_at",
            "created_at",
            "updated_at",
        )
    }
    files = [n for n in item.template_json.get("nodes", []) if n["kind"] == "file"]
    data.update(
        preview=item.body[:180],
        file_count=len(files),
        unread=bool(user.role == "student" and (not read or read.revision < item.revision)),
    )
    if user.role == "teacher":
        data["student_count"] = db.scalar(
            select(func.count())
            .select_from(ClassMember)
            .where(ClassMember.class_id == item.class_id, ClassMember.active.is_(True))
        )
        data["read_count"] = db.scalar(
            select(func.count())
            .select_from(MaterialRead)
            .join(
                ClassMember,
                and_(
                    ClassMember.student_id == MaterialRead.student_id, ClassMember.class_id == item.class_id
                ),
            )
            .where(
                MaterialRead.material_id == item.id,
                MaterialRead.revision == item.revision,
                ClassMember.active.is_(True),
            )
        )
    if full:
        data.update(
            body=item.body,
            files=[{"path": n["path"], "content": n["content"]} for n in files],
            source_root=item.template_json.get("source_root", "src"),
            main_class=item.template_json.get("main_class", "Main"),
        )
    return data


@router.get("/materials/unread")
def unread(user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.role != "student":
        return []
    rows = db.execute(
        select(Material.class_id, func.count())
        .join(
            ClassMember,
            and_(
                ClassMember.class_id == Material.class_id,
                ClassMember.student_id == user.id,
                ClassMember.active.is_(True),
            ),
        )
        .outerjoin(
            MaterialRead, and_(MaterialRead.material_id == Material.id, MaterialRead.student_id == user.id)
        )
        .where(
            Material.published_at.is_not(None),
            or_(MaterialRead.revision.is_(None), MaterialRead.revision < Material.revision),
        )
        .group_by(Material.class_id)
    )
    return [{"class_id": class_id, "unread_count": count} for class_id, count in rows]


@router.get("/classes/{class_id}/materials")
def materials(
    class_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    kind: Literal["all", "tip", "note", "code"] = "all",
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    get_classroom(db, user, class_id)
    query = select(Material).where(Material.class_id == class_id)
    if user.role == "student":
        query = query.where(Material.published_at.is_not(None))
    if kind != "all":
        query = query.where(Material.kind == kind)
    if q.strip():
        query = query.where(Material.title.icontains(q.strip(), autoescape=True))
    return [
        serialize_material(db, user, item)
        for item in db.scalars(
            query.order_by(Material.pinned.desc(), Material.updated_at.desc(), Material.id)
            .limit(limit)
            .offset(offset)
        )
    ]


@router.post("/classes/{class_id}/materials", status_code=201)
def create_material(
    class_id: str, body: MaterialBody, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    require_teacher(user)
    classroom = get_classroom(db, user, class_id, write=True, lock=True)
    if classroom.archived_at:
        raise HTTPException(403, "班级已归档，不能发布资料")
    template = template_for(body)
    item = Material(
        class_id=class_id,
        kind=body.kind,
        title=body.title,
        body=body.body,
        template_json=template,
        pinned=body.pinned,
        published_at=utcnow() if body.status == "published" else None,
    )
    db.add(item)
    db.commit()
    return serialize_material(db, user, item, full=True)


@router.get("/materials/{material_id}")
def detail(material_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return serialize_material(db, user, material_for(db, user, material_id), full=True)


@router.put("/materials/{material_id}")
def update_material(
    material_id: str, body: MaterialUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    require_teacher(user)
    item = material_for(db, user, material_id, write=True, lock=True)
    check_revision(item, body.expected_revision)
    template = template_for(body)
    for key in ("kind", "title", "body", "pinned"):
        setattr(item, key, getattr(body, key))
    item.template_json = template
    item.revision += 1
    item.updated_at = utcnow()
    item.published_at = utcnow() if body.status == "published" else None
    db.commit()
    return serialize_material(db, user, item, full=True)


@router.post("/materials/{material_id}/read", status_code=204)
def mark_read(
    material_id: str, body: MaterialVersion, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    if user.role != "student":
        raise HTTPException(403, "此操作仅对学生开放")
    item = material_for(db, user, material_id, lock=True)
    check_revision(item, body.expected_revision)
    receipt = db.get(MaterialRead, (item.id, user.id))
    if receipt is None:
        db.add(MaterialRead(material_id=item.id, student_id=user.id, revision=item.revision))
    else:
        receipt.revision = item.revision
        receipt.read_at = utcnow()
    db.commit()


@router.get("/materials/{material_id}/download")
def download(material_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = material_for(db, user, material_id)
    files = [n for n in item.template_json["nodes"] if n["kind"] == "file"]
    if not files:
        raise HTTPException(422, "此资料没有案例文件可下载")
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        for file in files:
            archive.writestr(file["path"], file["content"].encode("utf-8"))
    return Response(
        data.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=classroom-material.zip; filename*=UTF-8''"
            + quote(item.title + ".zip", safe="")
        },
    )


@router.post("/materials/{material_id}/practice", status_code=201)
def practice(
    material_id: str, body: MaterialVersion, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    if user.role != "student":
        raise HTTPException(403, "此操作仅对学生开放")
    item = material_for(db, user, material_id, lock=True)
    if db.get(Classroom, item.class_id).archived_at:
        raise HTTPException(403, "班级已归档，不能新建练习副本")
    check_revision(item, body.expected_revision)
    if item.kind != "code":
        raise HTTPException(422, "只有案例代码可以创建练习副本")
    existing = db.get(MaterialPractice, (item.id, user.id, item.revision))
    project = db.get(Project, existing.project_id) if existing else None
    if project and not project.deleted_at:
        return serialize_project(project)
    project = Project(owner_id=user.id, name=item.title[:100], started_at=utcnow())
    db.add(project)
    initialize_nodes(db, project, item.template_json)
    if existing:
        existing.project_id = project.id
    else:
        db.add(
            MaterialPractice(
                material_id=item.id, student_id=user.id, revision=item.revision, project_id=project.id
            )
        )
    db.commit()
    return serialize_project(project)
