from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user, get_assignment, get_project, require_teacher, serialize_user
from app.db import get_db
from app.models import ClassMember, Project, Run, Submission, User, utcnow
from app.schemas import RequestBody
from app.services.execution import (
    STUDENT_FAILURES,
    create_manual_run,
    create_submission,
    serialize_run,
    run_summary_query,
    serialize_run_summary,
    serialize_submission,
    submission_summary_query,
)

router = APIRouter()


class RunRequest(RequestBody):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    stdin: str = Field(default="", max_length=65536)
    idempotency_key: str = Field(min_length=1, max_length=100)

class SubmissionRequest(RequestBody):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    idempotency_key: str = Field(min_length=1, max_length=100)


class ReviewRequest(RequestBody):
    model_config = ConfigDict(extra="forbid")
    score: int = Field(ge=0, le=100, strict=True)
    feedback: str = Field(default="", max_length=10000)


@router.post("/projects/{project_id}/runs", status_code=202)
def run_project(
    project_id: str, body: RunRequest, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    item = create_manual_run(db, user, project_id, body.expected_revision, body.stdin, body.idempotency_key)
    db.commit()
    return serialize_run(item)


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    item = db.get(Run, run_id)
    if not item:
        raise HTTPException(404, "资源不存在或不可访问")
    get_project(db, user, item.project_id)
    return serialize_run(item, teacher=user.role == "teacher")


@router.get("/projects/{project_id}/runs")
def list_runs(
    project_id: str,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    get_project(db, user, project_id)
    rows = db.execute(
        run_summary_query()
        .where(Run.project_id == project_id)
        .order_by(Run.created_at.desc(), Run.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [serialize_run_summary(row) for row in rows]


@router.post("/projects/{project_id}/submissions", status_code=201)
def submit_project(
    project_id: str,
    body: SubmissionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    item = create_submission(db, user, project_id, body.expected_revision, body.idempotency_key)
    db.commit()
    return serialize_submission(db, item)


@router.get("/projects/{project_id}/submissions")
def list_submissions(
    project_id: str,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    get_project(db, user, project_id)
    rows = db.execute(
        submission_summary_query()
        .where(Submission.project_id == project_id)
        .order_by(Submission.number.desc())
        .limit(limit)
        .offset(offset)
    )
    return [
        serialize_submission(db, row, teacher=user.role == "teacher", include_snapshot=False) for row in rows
    ]


@router.get("/submissions/{submission_id}")
def get_submission(submission_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    item = db.get(Submission, submission_id)
    if not item:
        raise HTTPException(404, "资源不存在或不可访问")
    get_project(db, user, item.project_id)
    return serialize_submission(db, item, teacher=user.role == "teacher")


@router.patch("/submissions/{submission_id}/review")
def review_submission(
    submission_id: str, body: ReviewRequest, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    require_teacher(user)
    item = db.scalar(select(Submission).where(Submission.id == submission_id).with_for_update())
    if not item:
        raise HTTPException(404, "资源不存在或不可访问")
    project = get_project(db, user, item.project_id)
    if get_assignment(db, user, project.assignment_id, write=True, lock=True).deleted_at:
        raise HTTPException(409, "请先从回收站恢复作业")
    item.score, item.feedback, item.reviewed_at = body.score, body.feedback, utcnow()
    db.commit()
    return serialize_submission(db, item, teacher=True)


@router.get("/assignments/{assignment_id}/progress")
def assignment_progress(
    assignment_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    require_teacher(user)
    assignment = get_assignment(db, user, assignment_id, write=True)
    from app.routes.projects import serialize_project

    members = db.execute(
        select(User, ClassMember.active)
        .join(ClassMember, ClassMember.student_id == User.id)
        .where(ClassMember.class_id == assignment.class_id)
        .order_by(User.username)
    )
    result = []
    for student, member_active in members:
        project = db.scalar(
            select(Project).where(Project.owner_id == student.id, Project.assignment_id == assignment.id)
        )
        latest_run = latest_submission = None
        failures = 0
        if project:
            latest_run = db.execute(
                run_summary_query()
                .where(Run.project_id == project.id)
                .order_by(Run.created_at.desc(), Run.id.desc())
                .limit(1)
            ).first()
            latest_submission = db.execute(
                submission_summary_query()
                .where(Submission.project_id == project.id)
                .order_by(Submission.number.desc())
                .limit(1)
            ).first()
            # Count consecutive manual code executions, not duplicate grading of
            # the same source or platform faults. Judge pass counts are separate.
            completed = db.scalars(
                select(Run.result_json["verdict"].as_string())
                .where(Run.project_id == project.id, Run.mode == "manual", Run.status == "finished")
                .order_by(Run.created_at.desc(), Run.id.desc())
            )
            for verdict in completed:
                if verdict not in STUDENT_FAILURES:
                    break
                failures += 1
        result.append(
            {
                "student": serialize_user(student),
                "member_active": member_active,
                "project": serialize_project(project, read_only=True) if project else None,
                "latest_run": serialize_run_summary(latest_run) if latest_run else None,
                "latest_submission": serialize_submission(
                    db, latest_submission, teacher=True, include_snapshot=False
                )
                if latest_submission
                else None,
                "consecutive_failures": failures,
            }
        )
    return result


class TrialRequest(RequestBody):
    template_json: dict
    stdin: str = Field(default="", max_length=65536)
    idempotency_key: str = Field(min_length=1, max_length=100)


@router.post("/classes/{class_id}/template-trials", status_code=202)
def trial(class_id: str, body: TrialRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.auth import get_classroom
    from app.services.execution import lock_owner
    from app.services.workspace import validate_template

    require_teacher(user)
    if get_classroom(db, user, class_id, write=True).archived_at:
        raise HTTPException(403, "请先恢复班级")
    template = validate_template(body.template_json)
    # One private queue anchor per teacher. No workspace nodes or assignment progress.
    lock_owner(db, user)
    project = db.scalar(select(Project).where(Project.owner_id == user.id, Project.is_preview.is_(True)))
    if not project:
        project = Project(owner_id=user.id, name="模板试跑", is_preview=True)
        db.add(project)
        db.flush()
    run = create_manual_run(db, user, project.id, 0, body.stdin, body.idempotency_key, preview=template)
    db.commit()
    return serialize_run(run, teacher=True)
