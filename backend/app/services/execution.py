"""Transactional snapshots, idempotent requests, and safe result projections."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta, timezone
import re

from fastapi import HTTPException
from sqlalchemy import func, select, text

from app.auth import get_project
from app.config import settings
from app.models import Assignment, Project, Run, Submission, User, utcnow
from app.schemas import validate_text
from app.services.runner import ExecutionPolicy, snapshot_hash

ACTIVE = ("queued", "dispatching", "running")
TERMINAL = ("finished", "platform_error")
STUDENT_FAILURES = {"compile_error", "runtime_error", "time_limit", "resource_limit", "wrong_answer"}


def normalize_result(result, policy):
    """Keep runner output valid for UTF-8/JSONB and within its frozen byte budget."""
    result = deepcopy(result)
    truncated = False
    for key, budget in (
        ("stdout", policy["stream_bytes"]),
        ("stderr", policy["stream_bytes"]),
        ("compile_output", policy["compile_output_bytes"]),
    ):
        if key not in result:
            continue
        value = result[key]
        # Both a NUL and a lone surrogate are unrepresentable in PostgreSQL
        # JSONB. Replacement can itself expand a byte count, so bound afterward.
        value = re.sub(r"[\x00\ud800-\udfff]", "\ufffd", value)
        encoded = value.encode("utf-8")
        if len(encoded) > budget:
            truncated = True
            value = encoded[:budget].decode("utf-8", "ignore")
        result[key] = value
    if truncated:
        result["verdict"] = "resource_limit"
    return result


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def lock_owner(db, user):
    db.scalar(select(User).where(User.id == user.id).with_for_update())


def request_digest(revision, stdin=None):
    data = {"expected_revision": revision}
    if stdin is not None:
        data["stdin"] = stdin
    return snapshot_hash(data)


def _existing(db, model, project_id, key, digest, *, mode=None):
    query = select(model).where(model.project_id == project_id, model.idempotency_key == key)
    if mode:
        query = query.where(model.mode == mode)
    item = db.scalar(query)
    if item and item.request_hash != digest:
        raise HTTPException(409, "同一幂等键不能用于不同内容，请重新发起操作")
    return item


def _snapshot(db, project, revision):
    if project.revision != revision:
        raise HTTPException(409, "项目已被其他页面修改，请同步后重试")
    from app.services.workspace import make_snapshot

    result = deepcopy(make_snapshot(db, project))
    result["execution_policy"] = ExecutionPolicy.from_settings(settings).snapshot()
    return result


def create_manual_run(db, user, project_id, revision, stdin, key, *, preview=None):
    lock_owner(db, user)
    project = get_project(db, user, project_id, lock=True)
    input_bytes = validate_text(stdin).encode("utf-8")
    if len(input_bytes) > 65536:
        raise HTTPException(422, "标准输入不得超过 64 KiB")
    digest = request_digest(revision, stdin)
    if preview is not None:
        if not project.is_preview or user.role != "teacher":
            raise HTTPException(403, "仅支持教师试跑")
        digest = snapshot_hash({"template": preview, "stdin": stdin})
    previous = _existing(db, Run, project.id, key, digest, mode="manual")
    if previous:
        return previous
    if preview is None:
        get_project(db, user, project_id, write=True)
    quarantined = db.scalar(
        select(Run.id)
        .join(Project, Run.project_id == Project.id)
        .where(Project.owner_id == user.id, Run.result_json["quarantined"].as_boolean().is_(True))
        .limit(1)
    )
    if quarantined:
        raise HTTPException(409, "上次执行状态尚未确认，请联系教师或运维核对后重试")
    active = db.scalar(
        select(Run.id)
        .join(Project, Run.project_id == Project.id)
        .where(Project.owner_id == user.id, Run.mode == "manual", Run.status.in_(ACTIVE))
        .limit(1)
    )
    if active:
        raise HTTPException(409, "已有手动运行任务尚未结束", headers={"Retry-After": "2"})
    # Serialize the global manual-queue admission check across different students.
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(1128483905)"))
    waiting = db.scalar(
        select(func.count()).select_from(Run).where(Run.mode == "manual", Run.status == "queued")
    )
    if waiting >= settings.queue_limit:
        raise HTTPException(429, "运行队列已满，请稍后重试", headers={"Retry-After": "5"})
    snapshot = _snapshot(db, project, revision) if preview is None else {
        **preview, "schema_version": 1, "revision": revision, "toolchain": "java17",
        "execution_policy": ExecutionPolicy.from_settings(settings).snapshot(),
    }
    run = Run(
        project_id=project.id,
        mode="manual",
        snapshot_json=snapshot,
        test_config_json=[],
        stdin=stdin,
        idempotency_key=key,
        request_hash=digest,
        status="queued",
        tokens_json=[],
    )
    db.add(run)
    db.flush()
    return run


def create_submission(db, user, project_id, revision, key):
    lock_owner(db, user)
    project = get_project(db, user, project_id, lock=True)
    if not project.assignment_id:
        raise HTTPException(422, "个人练习不能正式提交")
    digest = request_digest(revision)
    previous = _existing(db, Submission, project.id, key, digest)
    if previous:
        return previous
    get_project(db, user, project_id, write=True)
    # One frozen policy and test set are copied into the same durable transaction.
    assignment = db.scalar(
        select(Assignment)
        .where(Assignment.id == project.assignment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if assignment.archived_at:
        raise HTTPException(403, "作业已归档，历史仅可查看")
    now = utcnow()
    late = bool(assignment.deadline and now > aware(assignment.deadline))
    if late and not assignment.allow_late:
        raise HTTPException(403, "作业已截止且不允许补交")
    recent = db.scalar(
        select(func.count())
        .select_from(Submission)
        .join(Project, Submission.project_id == Project.id)
        .where(Project.owner_id == user.id, Submission.submitted_at >= now - timedelta(minutes=1))
    )
    if recent >= 6:
        raise HTTPException(429, "提交过于频繁，请稍后再试", headers={"Retry-After": "60"})
    snapshot = _snapshot(db, project, revision)
    number = (
        db.scalar(select(func.max(Submission.number)).where(Submission.project_id == project.id)) or 0
    ) + 1
    item = Submission(
        project_id=project.id,
        number=number,
        snapshot_json=snapshot,
        submitted_at=now,
        is_late=late,
        idempotency_key=key,
        request_hash=digest,
    )
    db.add(item)
    db.flush()
    if assignment.tests_json:
        db.add(
            Run(
                project_id=project.id,
                submission_id=item.id,
                mode="judge",
                snapshot_json=deepcopy(snapshot),
                test_config_json=deepcopy(assignment.tests_json),
                stdin="",
                idempotency_key="submission:" + item.id,
                request_hash=digest,
                status="queued",
                tokens_json=[],
            )
        )
        db.flush()
    return item


def project_result(run: Run, *, teacher=False):
    """Allowlist all fields; never serialize the runner's internal JSON wholesale."""
    raw = run.result_json
    if not raw:
        return None
    safe = {key: raw[key] for key in ("verdict", "passed", "total") if key in raw}
    if "message" in raw:
        if run.mode == "manual" or teacher:
            safe["message"] = raw["message"]
        elif run.status == "platform_error":
            safe["message"] = "判题服务暂时未能完成；正式提交已保存，请联系教师。"
    if run.mode == "manual" or teacher:
        safe.update({key: raw[key] for key in ("stdout", "stderr", "compile_output") if key in raw})
    if "cases" in raw:
        safe["cases"] = []
        for index, case in enumerate(raw["cases"]):
            hidden = bool(case.get("hidden"))
            item = {
                "name": f"隐藏测试 {index + 1}"
                if hidden and not teacher
                else case.get("name", f"测试 {index + 1}"),
                "hidden": hidden,
                "verdict": ("accepted" if case.get("verdict") == "accepted" else "failed")
                if hidden and not teacher
                else case.get("verdict", "pending"),
            }
            if teacher or not hidden:
                item.update(
                    {
                        key: case[key]
                        for key in ("stdin", "expected_output", "stdout", "stderr", "compile_output")
                        if key in case
                    }
                )
            safe["cases"].append(item)
    return safe


def serialize_run(run, *, teacher=False):
    return {
        "id": run.id,
        "project_id": run.project_id,
        "submission_id": run.submission_id,
        "mode": run.mode,
        "status": run.status,
        "revision": run.snapshot_json.get("revision"),
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "result_json": project_result(run, teacher=teacher),
    }


def run_summary_query():
    return select(
        Run.id,
        Run.project_id,
        Run.submission_id,
        Run.mode,
        Run.status,
        Run.snapshot_json["revision"].as_integer().label("revision"),
        Run.created_at,
        Run.started_at,
        Run.finished_at,
        Run.result_json["verdict"].as_string().label("verdict"),
        Run.result_json["passed"].as_integer().label("passed"),
        Run.result_json["total"].as_integer().label("total"),
    )


def serialize_run_summary(row):
    result = {
        key: getattr(row, key) for key in ("verdict", "passed", "total") if getattr(row, key) is not None
    }
    return {
        **{
            key: getattr(row, key)
            for key in (
                "id",
                "project_id",
                "submission_id",
                "mode",
                "status",
                "revision",
                "created_at",
                "started_at",
                "finished_at",
            )
        },
        "result_json": result or None,
    }


def submission_summary_query():
    return select(
        Submission.id,
        Submission.project_id,
        Submission.number,
        Submission.submitted_at,
        Submission.is_late,
        Submission.score,
        Submission.feedback,
        Submission.reviewed_at,
        Submission.snapshot_json["revision"].as_integer().label("revision"),
    )


def serialize_submission(db, item, *, teacher=False, include_snapshot=True):
    if include_snapshot:
        run = db.scalar(select(Run).where(Run.submission_id == item.id))
        run_json = serialize_run(run, teacher=teacher) if run else None
    else:
        row = db.execute(run_summary_query().where(Run.submission_id == item.id)).first()
        run_json = serialize_run_summary(row) if row else None
    # Snapshot contains source and non-secret execution policy, never hidden tests.
    result = {
        "id": item.id,
        "project_id": item.project_id,
        "number": item.number,
        "revision": item.snapshot_json.get("revision") if include_snapshot else item.revision,
        "submitted_at": item.submitted_at,
        "is_late": item.is_late,
        "score": item.score,
        "feedback": item.feedback,
        "reviewed_at": item.reviewed_at,
        "run": run_json,
    }
    if include_snapshot:
        result["snapshot_json"] = item.snapshot_json
    return result


def compare_output(actual: str, expected: str) -> bool:
    def normalize(value):
        return value.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")

    return normalize(actual) == normalize(expected)


def aggregate_results(cases):
    passed = sum(case.get("verdict") == "accepted" for case in cases)
    failures = [case.get("verdict") for case in cases if case.get("verdict") != "accepted"]
    return {
        "verdict": failures[0] if failures else "accepted",
        "passed": passed,
        "total": len(cases),
        "cases": cases,
    }
