"""Transactional, bounded project trees and immutable execution snapshots.

All writers serialize on the project row. Tree operations are first applied to a
detached in-memory tree, so invalid batches never leave partially changed nodes.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Assignment, Node, Project, utcnow

MAX_NODES = 200
MAX_FILE_BYTES = 256 * 1024
MAX_PROJECT_BYTES = 2 * 1024 * 1024
MAX_DEPTH = 10
MAX_NAME_LENGTH = 100
# These paths belong to the platform-generated runner, never to student input.
RESERVED_ROOT_NAMES = {"compile", "run", ".codeclassroom"}
JAVA_KEYWORDS = set(
    "abstract assert boolean break byte case catch char class const continue default "
    "do double else enum extends final finally float for goto if implements import "
    "instanceof int interface long native new package private protected public return "
    "short static strictfp super switch synchronized this throw throws transient try "
    "void volatile while _ true false null".split()
)

DEFAULT_TEMPLATE = {
    "source_root": "src",
    "main_class": "Main",
    "nodes": [
        {"path": "src", "kind": "directory"},
        {
            "path": "src/Main.java",
            "kind": "file",
            "content": (
                "public class Main {\n"
                "    public static void main(String[] args) {\n"
                '        System.out.println("Hello, world!");\n'
                "    }\n"
                "}\n"
            ),
        },
    ],
}


def invalid(message: str) -> None:
    raise HTTPException(status_code=422, detail=message)


def _name(value: Any) -> str:
    if not isinstance(value, str):
        invalid("文件或目录名称必须是文本")
    value = unicodedata.normalize("NFC", value)
    if (
        not value
        or len(value) > MAX_NAME_LENGTH
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or any(unicodedata.category(char).startswith("C") for char in value)
    ):
        invalid("文件或目录名称不合法（最多 100 字符，不能包含路径分隔符或控制字符）")
    return value


def _path(value: Any, *, root_allowed: bool = False) -> str:
    if root_allowed and value == ".":
        return "."
    if not isinstance(value, str) or not value or value.startswith("/"):
        invalid("路径必须是项目内的相对路径")
    parts = [_name(part) for part in value.split("/")]
    if len(parts) > MAX_DEPTH or parts[0] in RESERVED_ROOT_NAMES:
        invalid("路径层级过深或使用了平台保留路径")
    return "/".join(parts)


def _main_class(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        invalid("请填写完整的 Java 启动类名称，例如 demo.Main")
    starts = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Sc", "Pc"}
    continues = starts | {"Mn", "Mc", "Nd"}
    for part in value.split("."):
        if not part or part in JAVA_KEYWORDS or unicodedata.category(part[0]) not in starts:
            invalid("Java 启动类名称不合法")
        if any(unicodedata.category(char) not in continues for char in part):
            invalid("Java 启动类名称不合法")
    return value


def _content(value: Any) -> str:
    if not isinstance(value, str):
        invalid("文件内容必须是 UTF-8 文本")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        invalid("文件内容必须是有效的 UTF-8 文本")
    if "\x00" in value or size > MAX_FILE_BYTES:
        invalid("文件必须是文本，且大小不能超过 256 KiB")
    return value


def _uuid(value: Any) -> str:
    try:
        if not isinstance(value, str):
            raise ValueError
        parsed = str(UUID(value))
        if parsed != value:
            raise ValueError
        return parsed
    except (ValueError, AttributeError):
        invalid("节点 ID 必须是标准 UUID")


@dataclass(frozen=True)
class TreeNode:
    id: str
    parent_id: str | None
    name: str
    kind: str
    content: str | None


def _read_tree(db: Session, project_id: str) -> dict[str, TreeNode]:
    rows = db.execute(
        select(Node.id, Node.parent_id, Node.name, Node.kind, Node.content).where(
            Node.project_id == project_id
        )
    ).all()
    return {row.id: TreeNode(*row) for row in rows}


def _tree_paths(tree: dict[str, TreeNode]) -> dict[str, str]:
    if len(tree) > MAX_NODES:
        invalid("每个项目最多包含 200 个文件和目录")
    paths: dict[str, str] = {}
    visiting: set[str] = set()
    siblings: set[tuple[str | None, str]] = set()
    total_bytes = 0
    for node in tree.values():
        if node.kind not in {"file", "directory"}:
            invalid("节点类型只能是 file 或 directory")
        if _name(node.name) != node.name:
            invalid("节点名称必须使用规范化的 Unicode 文本")
        key = (node.parent_id, node.name)
        if key in siblings:
            invalid("同一目录内不能出现重名的文件或目录")
        siblings.add(key)
        if node.kind == "file":
            total_bytes += len(_content(node.content).encode("utf-8"))
        elif node.content is not None:
            invalid("目录不能包含文件内容")
    if total_bytes > MAX_PROJECT_BYTES:
        invalid("项目文本总量不能超过 2 MiB")

    def visit(node_id: str) -> str:
        if node_id in paths:
            return paths[node_id]
        if node_id in visiting:
            invalid("目录不能移动到自身或后代目录")
        visiting.add(node_id)
        node = tree[node_id]
        if node.parent_id is None:
            path = node.name
        else:
            parent = tree.get(node.parent_id)
            if parent is None or parent.kind != "directory":
                invalid("父节点必须是当前项目中的目录")
            path = visit(parent.id) + "/" + node.name
        _path(path)
        paths[node_id] = path
        visiting.remove(node_id)
        return path

    for node_id in tree:
        visit(node_id)
    return paths


def _validate_config(
    tree: dict[str, TreeNode], paths: dict[str, str], source_root: Any, main_class: Any
) -> tuple[str, str]:
    root = _path(source_root, root_allowed=True)
    main = _main_class(main_class)
    if root != "." and not any(
        paths[node.id] == root and node.kind == "directory" for node in tree.values()
    ):
        invalid("源码目录不存在；请同时修改源码目录设置")
    return root, main


def _snapshot_nodes(tree: dict[str, TreeNode], paths: dict[str, str]) -> list[dict]:
    result = []
    for node in sorted(tree.values(), key=lambda item: paths[item.id]):
        entry = {"path": paths[node.id], "kind": node.kind}
        if node.kind == "file":
            entry["content"] = node.content
        result.append(entry)
    return result


def validate_template(template: Any) -> dict:
    """Validate a path-based template/snapshot and return its canonical tree.

    Snapshot metadata is deliberately ignored here; it is created server-side.
    Parent directories must be explicit, so empty directories survive snapshots.
    """
    if not isinstance(template, dict) or not isinstance(template.get("nodes"), list):
        invalid("项目模板必须包含 nodes 数组")
    if len(template["nodes"]) > MAX_NODES:
        invalid("每个项目最多包含 200 个文件和目录")
    by_path: dict[str, dict] = {}
    for raw in template["nodes"]:
        if not isinstance(raw, dict):
            invalid("项目节点格式不合法")
        path = _path(raw.get("path"))
        if path in by_path:
            invalid("项目模板包含重复路径")
        kind = raw.get("kind")
        if not isinstance(kind, str) or kind not in {"directory", "file"}:
            invalid("节点类型只能是 file 或 directory")
        content = _content(raw.get("content", "")) if kind == "file" else None
        if kind == "directory" and raw.get("content") is not None:
            invalid("目录不能包含文件内容")
        by_path[path] = {"kind": kind, "content": content}
    tree = {}
    for path, raw in by_path.items():
        parent, _, name = path.rpartition("/")
        if parent and (parent not in by_path or by_path[parent]["kind"] != "directory"):
            invalid("模板的父目录必须显式存在，且必须是目录")
        tree[path] = TreeNode(path, parent or None, name, raw["kind"], raw["content"])
    paths = _tree_paths(tree)
    root, main = _validate_config(
        tree, paths, template.get("source_root", "src"), template.get("main_class", "Main")
    )
    return {"source_root": root, "main_class": main, "nodes": _snapshot_nodes(tree, paths)}


def initialize_nodes(db: Session, project: Project, template: dict) -> None:
    """Initialize a new project from a validated, copied template; never commit."""
    template = validate_template(template)
    db.flush()
    if db.scalar(select(Node.id).where(Node.project_id == project.id).limit(1)):
        invalid("只能为尚未初始化的项目导入模板")
    project.source_root = template["source_root"]
    project.main_class = template["main_class"]
    ids = {node["path"]: str(uuid4()) for node in template["nodes"]}
    for depth in range(1, MAX_DEPTH + 1):
        for node in template["nodes"]:
            path = node["path"]
            if len(path.split("/")) != depth:
                continue
            parent, _, name = path.rpartition("/")
            db.add(Node(
                id=ids[path], project_id=project.id, parent_id=ids.get(parent),
                name=name, kind=node["kind"], content=node.get("content"),
            ))
        db.flush()


def make_snapshot(db: Session, project: Project) -> dict:
    """Read one consistent project revision; caller owns the transaction."""
    db.flush()
    project = db.scalar(
        select(Project).where(Project.id == project.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if project is None:
        raise HTTPException(status_code=404, detail="资源不存在或不可访问")
    tree = _read_tree(db, project.id)
    paths = _tree_paths(tree)
    root, main = _validate_config(tree, paths, project.source_root, project.main_class)
    assignment = db.get(Assignment, project.assignment_id) if project.assignment_id else None
    return {
        "schema_version": 1,
        "revision": project.revision,
        "source_root": root,
        "main_class": main,
        "toolchain": assignment.toolchain if assignment is not None else "java17",
        "nodes": _snapshot_nodes(tree, paths),
    }


def workspace_nodes(db: Session, project: Project) -> list[dict]:
    tree = _read_tree(db, project.id)
    paths = _tree_paths(tree)
    return [
        {
            "id": node.id, "project_id": project.id, "parent_id": node.parent_id,
            "name": node.name, "kind": node.kind, "content": node.content,
        }
        for node in sorted(tree.values(), key=lambda item: paths[item.id])
    ]


def apply_operations(
    db: Session, project: Project, expected_revision: int,
    operations: list[dict], mutation_id: str | None = None,
) -> Project:
    """Apply an atomic save with optimistic revision and last-request recovery."""
    project = db.scalar(
        select(Project).where(Project.id == project.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if project is None:
        raise HTTPException(status_code=404, detail="资源不存在或不可访问")
    request_hash = hashlib.sha256(json.dumps(
        {"expected_revision": expected_revision, "operations": operations},
        sort_keys=True, ensure_ascii=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    if mutation_id and mutation_id == project.last_mutation_id:
        if request_hash != project.last_mutation_hash:
            raise HTTPException(status_code=409, detail="同一 mutation_id 不能用于不同保存内容")
        return project
    if expected_revision != project.revision:
        raise HTTPException(status_code=409, detail={
            "message": "项目已在其他窗口修改，请保留本地内容后处理冲突",
            "revision": project.revision,
        })
    if not isinstance(operations, list) or len(operations) > 1000:
        invalid("一次保存最多包含 1000 个操作")
    original = _read_tree(db, project.id)
    old_paths = _tree_paths(original)
    tree = dict(original)
    source_root, main_class = project.source_root, project.main_class
    for operation in operations:
        if not isinstance(operation, dict):
            invalid("工作区操作格式不合法")
        op = operation.get("op")
        if not isinstance(op, str):
            invalid("工作区操作必须指定有效的 op")
        if op == "configure":
            source_root = operation.get("source_root")
            main_class = operation.get("main_class")
            continue
        node_id = _uuid(operation.get("id"))
        if op == "create":
            if node_id in tree:
                invalid("节点 ID 已存在")
            # A foreign ID must not turn an otherwise valid local batch into an
            # integrity error, or reveal the other project's content.
            if node_id not in original and db.scalar(select(Node.id).where(Node.id == node_id)):
                invalid("节点 ID 不可用")
            kind = operation.get("kind")
            if not isinstance(kind, str) or kind not in {"file", "directory"}:
                invalid("节点类型只能是 file 或 directory")
            if kind == "directory" and operation.get("content") is not None:
                invalid("目录不能包含文件内容")
            parent = operation.get("parent_id")
            parent = _uuid(parent) if parent is not None else None
            tree[node_id] = TreeNode(
                node_id, parent, _name(operation.get("name")), kind,
                _content(operation.get("content", "")) if kind == "file" else None,
            )
        elif op in {"update", "move", "delete"}:
            node = tree.get(node_id)
            if node is None:
                invalid("节点不存在或不属于当前项目")
            if op == "update":
                if node.kind != "file":
                    invalid("只有文件可以更新内容")
                tree[node_id] = replace(node, content=_content(operation.get("content")))
            elif op == "move":
                parent = operation.get("parent_id")
                parent = _uuid(parent) if parent is not None else None
                tree[node_id] = replace(node, parent_id=parent, name=_name(operation.get("name")))
                # Reject cycles at the operation that introduces them, even if
                # a later deletion could conceal the malformed intermediate tree.
                cursor, seen = parent, {node_id}
                while cursor is not None:
                    if cursor in seen:
                        invalid("目录不能移动到自身或后代目录")
                    seen.add(cursor)
                    ancestor = tree.get(cursor)
                    if ancestor is None:
                        break
                    cursor = ancestor.parent_id
            else:
                removed = {node_id}
                while True:
                    children = {n.id for n in tree.values() if n.parent_id in removed}
                    if children <= removed:
                        break
                    removed |= children
                for removed_id in removed:
                    tree.pop(removed_id, None)
        else:
            invalid("未知工作区操作")
    paths = _tree_paths(tree)
    source_root, main_class = _validate_config(tree, paths, source_root, main_class)
    changed = tree != original or source_root != project.source_root or main_class != project.main_class
    if changed:
        # A bounded whole-tree replacement allows atomic rename/swap batches
        # without transient sibling-name collisions. IDs remain stable.
        for depth in range(MAX_DEPTH, 0, -1):
            ids = [node_id for node_id, path in old_paths.items() if len(path.split("/")) == depth]
            if ids:
                db.execute(delete(Node).where(Node.project_id == project.id, Node.id.in_(ids)))
        for depth in range(1, MAX_DEPTH + 1):
            for node in tree.values():
                if len(paths[node.id].split("/")) == depth:
                    db.add(Node(
                        id=node.id, project_id=project.id, parent_id=node.parent_id,
                        name=node.name, kind=node.kind, content=node.content,
                    ))
            db.flush()
        project.source_root = source_root
        project.main_class = main_class
        project.revision += 1
        project.updated_at = utcnow()
        if project.started_at is None:
            project.started_at = project.updated_at
    project.last_mutation_id = mutation_id
    project.last_mutation_hash = request_hash if mutation_id else None
    db.flush()
    return project
