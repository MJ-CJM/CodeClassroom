from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.models import Assignment, Base, Classroom, ClassMember, Project, Run, Submission, User, utcnow
from app.services.execution import (
    compare_output,
    create_manual_run,
    create_submission,
    normalize_result,
    project_result,
)
from app.services.runner import DisabledRunner, DispatchUncertain, ExecutionPolicy
from app.services.workspace import initialize_nodes
from app.worker import ExecutionWorker


@pytest.fixture
def environment():
    url = os.environ.get("TEST_DATABASE_URL")
    administrative = None
    if url:
        administrative = create_engine(url)
        schema = "test_execution_" + uuid4().hex
        with administrative.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    db = factory()
    teacher = User(
        username="teacher", name="T", role="teacher", password_hash="x", must_change_password=False
    )
    alice = User(username="alice", name="A", role="student", password_hash="x", must_change_password=False)
    bob = User(username="bob", name="B", role="student", password_hash="x", must_change_password=False)
    db.add_all([teacher, alice, bob])
    db.flush()
    classroom = Classroom(name="Class", teacher_id=teacher.id)
    db.add(classroom)
    db.flush()
    db.add_all([ClassMember(class_id=classroom.id, student_id=user.id) for user in (alice, bob)])
    assignment = Assignment(
        class_id=classroom.id,
        title="Task",
        published_at=utcnow(),
        tests_json=[
            {"id": "public", "name": "Example", "stdin": "1", "expected_output": "1\n", "hidden": False},
            {
                "id": "secret",
                "name": "secret-name",
                "stdin": "hidden-input",
                "expected_output": "2",
                "hidden": True,
            },
        ],
    )
    db.add(assignment)
    db.flush()
    template = {
        "source_root": "src",
        "main_class": "Main",
        "nodes": [
            {"path": "src", "kind": "directory"},
            {"path": "src/Main.java", "kind": "file", "content": "class Main {}"},
        ],
    }
    projects = []
    for user, assignment_id in ((alice, assignment.id), (alice, None), (bob, assignment.id)):
        project = Project(owner_id=user.id, assignment_id=assignment_id, name="Project")
        db.add(project)
        db.flush()
        initialize_nodes(db, project, template)
        projects.append(project)
    db.commit()
    yield {
        "db": db,
        "factory": factory,
        "teacher": teacher,
        "alice": alice,
        "bob": bob,
        "assignment": assignment,
        "projects": projects,
    }
    db.close()
    engine.dispose()
    if administrative is not None:
        with administrative.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        administrative.dispose()


def test_manual_idempotency_and_cross_project_owner_limit(environment):
    env = environment
    db = env["db"]
    first, practice, _ = env["projects"]
    run = create_manual_run(db, env["alice"], first.id, first.revision, "input", "same")
    db.commit()
    assert create_manual_run(db, env["alice"], first.id, first.revision, "input", "same").id == run.id
    with pytest.raises(HTTPException) as error:
        create_manual_run(db, env["alice"], first.id, first.revision, "changed", "same")
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        create_manual_run(db, env["alice"], practice.id, practice.revision, "", "other")
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        create_manual_run(db, env["bob"], first.id, first.revision, "", "theft")
    assert error.value.status_code == 404


def test_submission_is_durable_immutable_idempotent_and_separate_from_running(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    create_manual_run(db, env["alice"], project.id, project.revision, "", "manual")
    item = create_submission(db, env["alice"], project.id, project.revision, "submit")
    db.commit()
    original = deepcopy(item.snapshot_json)
    assert create_submission(db, env["alice"], project.id, project.revision, "submit").id == item.id
    judge = db.scalar(select(Run).where(Run.submission_id == item.id))
    assert judge.status == "queued" and judge.test_config_json[1]["stdin"] == "hidden-input"
    project.revision += 1
    db.commit()
    again = create_submission(db, env["alice"], project.id, project.revision, "new-submission")
    db.commit()
    assert again.number == 2 and again.score is None
    assert db.get(Submission, item.id).snapshot_json == original


def test_deadline_no_tests_and_stale_revision(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    assignment = env["assignment"]
    assignment.deadline = utcnow() - timedelta(seconds=1)
    assignment.allow_late = False
    db.commit()
    with pytest.raises(HTTPException) as error:
        create_submission(db, env["alice"], project.id, project.revision, "late")
    assert error.value.status_code == 403
    assignment.allow_late = True
    assignment.tests_json = []
    item = create_submission(db, env["alice"], project.id, project.revision, "late")
    db.commit()
    assert item.is_late and db.scalar(select(Run).where(Run.submission_id == item.id)) is None
    with pytest.raises(HTTPException) as error:
        create_manual_run(db, env["alice"], project.id, project.revision + 1, "", "stale")
    assert error.value.status_code == 409


def test_student_projection_never_leaks_hidden_raw_data(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    item = create_submission(db, env["alice"], project.id, project.revision, "submit")
    run = db.scalar(select(Run).where(Run.submission_id == item.id))
    run.result_json = {
        "verdict": "wrong_answer",
        "stdout": "secret-top",
        "tokens": ["secret-token"],
        "cases": [
            {
                "name": "secret-name",
                "hidden": True,
                "verdict": "wrong_answer",
                "stdin": "secret-input",
                "expected_output": "secret-expected",
                "stdout": "secret-output",
                "stderr": "secret-error",
                "compile_output": "secret-log",
            }
        ],
    }
    result = project_result(run)
    assert "secret" not in str(result)
    assert result["cases"][0] == {"name": "隐藏测试 1", "hidden": True, "verdict": "failed"}
    assert project_result(run, teacher=True)["cases"][0]["stdin"] == "secret-input"


def test_comparison_ignores_only_newlines_not_spaces():
    assert compare_output("hello\r\n", "hello")
    assert not compare_output("hello ", "hello")
    assert not compare_output("hello\nworld", "hello world")


def test_result_normalization_keeps_valid_utf8_and_marks_byte_truncation():
    policy = ExecutionPolicy(stream_bytes=8, compile_output_bytes=10).snapshot()
    result = normalize_result({
        "verdict": "success", "stdout": "a\x00\ud800z", "stderr": "正常输出", "compile_output": "x" * 11,
    }, policy)
    assert result["verdict"] == "resource_limit"
    assert result["stdout"] == "a\ufffd\ufffdz"
    assert result["stderr"] == "正常"
    assert result["compile_output"] == "x" * 10
    for key, limit in (("stdout", 8), ("stderr", 8), ("compile_output", 10)):
        assert "\x00" not in result[key]
        assert len(result[key].encode("utf-8")) <= limit
    intact = normalize_result({"verdict": "success", "stdout": "\x00\ud800"}, policy)
    assert intact == {"verdict": "success", "stdout": "\ufffd\ufffd"}


def test_worker_persists_normalized_external_result_and_tokens(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    run = create_manual_run(db, env["alice"], project.id, project.revision, "", "binary-output")
    db.commit()
    worker = ExecutionWorker(env["factory"], config=Settings())

    class InvalidTextRunner:
        def submit(self, snapshot, stdin):
            return "known-token"

        def poll(self, token):
            return {"verdict": "success", "stdout": "\x00" * 32768, "stderr": "\ud800", "compile_output": "\x00"}

    claimed = worker.claim_next()
    assert worker.advance(*claimed, InvalidTextRunner())
    assert worker.advance(*claimed, InvalidTextRunner())
    assert not worker.advance(*claimed, InvalidTextRunner())
    db.expire_all()
    saved = db.get(Run, run.id)
    assert saved.status == "finished"
    assert saved.result_json["verdict"] == "resource_limit"
    assert saved.result_json["stderr"] == "\ufffd"
    assert saved.result_json["compile_output"] == "\ufffd"
    assert len(saved.result_json["stdout"].encode("utf-8")) <= 32768
    assert saved.tokens_json[0]["result"] == saved.result_json


class FakeRunner:
    def __init__(self):
        self.submitted = []
        self.outputs = {}

    def submit(self, snapshot, stdin):
        token = f"token-{len(self.submitted)}"
        self.submitted.append((deepcopy(snapshot), stdin, token))
        self.outputs[token] = {
            "verdict": "success",
            "stdout": "1\n" if stdin == "1" else "wrong",
            "stderr": "",
            "compile_output": "",
        }
        return token

    def poll(self, token):
        return deepcopy(self.outputs[token])


def test_worker_serial_tests_recovery_tokens_and_fencing(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    item = create_submission(db, env["alice"], project.id, project.revision, "submit")
    db.commit()
    now = [utcnow()]
    worker = ExecutionWorker(env["factory"], config=Settings(), clock=lambda: now[0])
    claimed = worker.claim_next()
    assert claimed
    fake = FakeRunner()
    assert worker.advance(*claimed, fake)  # only case one POST
    assert len(fake.submitted) == 1
    now[0] += timedelta(seconds=31)
    reclaimed = worker.claim_next()
    assert reclaimed[0] == claimed[0] and reclaimed[1] > claimed[1]
    assert not worker.advance(*claimed, fake)  # stale worker cannot write
    assert worker.advance(*reclaimed, fake)  # known case one token GET; no duplicate POST
    assert len(fake.submitted) == 1
    assert worker.advance(*reclaimed, fake)  # case two POST
    assert worker.advance(*reclaimed, fake)  # case two GET
    assert not worker.advance(*reclaimed, fake)  # aggregate/finish
    db.expire_all()
    run = db.scalar(select(Run).where(Run.submission_id == item.id))
    assert run.status == "finished" and run.result_json["passed"] == 1
    assert len(run.tokens_json) == 2 and all(entry["token"] for entry in run.tokens_json)


def test_disabled_worker_and_uncertain_dispatch_are_platform_not_student_failures(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    run = create_manual_run(db, env["alice"], project.id, project.revision, "", "disabled")
    db.commit()
    worker = ExecutionWorker(env["factory"], config=Settings())
    claimed = worker.claim_next()
    assert not worker.advance(*claimed, DisabledRunner())
    db.expire_all()
    assert db.get(Run, run.id).status == "platform_error"
    run = create_manual_run(db, env["alice"], project.id, project.revision, "", "uncertain")
    db.commit()

    class Uncertain:
        count = 0

        def submit(self, *_):
            self.count += 1
            raise DispatchUncertain("lost")

    fake = Uncertain()
    claimed = worker.claim_next()
    assert worker.advance(*claimed, fake)
    assert worker.advance(*claimed, fake)
    assert fake.count == 1


def test_queue_and_processing_deadlines_are_independent(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    now = [utcnow()]
    run = create_manual_run(db, env["alice"], project.id, project.revision, "", "deadline")
    run.created_at = now[0] - timedelta(seconds=119)
    db.commit()
    worker = ExecutionWorker(env["factory"], config=Settings(), clock=lambda: now[0])
    claimed = worker.claim_next()
    assert claimed
    fake = FakeRunner()
    worker.advance(*claimed, fake)
    now[0] += timedelta(seconds=31)
    recovered = worker.claim_next()
    assert recovered  # not expired because its queue age exceeded 120
    now[0] += timedelta(seconds=270)
    assert worker.claim_next() is None
    db.expire_all()
    assert db.get(Run, run.id).status == "platform_error"


def test_expired_remote_lease_keeps_slot_and_is_recovered_before_older_queue(environment):
    env = environment
    db = env["db"]
    alice_project, _, bob_project = env["projects"]
    queued = create_manual_run(db, env["bob"], bob_project.id, bob_project.revision, "", "older-queue")
    active = create_manual_run(db, env["alice"], alice_project.id, alice_project.revision, "", "remote")
    now = utcnow()
    queued.created_at = now - timedelta(seconds=100)
    active.created_at = now - timedelta(seconds=60)
    active.started_at = now - timedelta(seconds=50)
    active.status = "running"
    active.lease_until = now - timedelta(seconds=1)
    active.attempt = 1
    active.tokens_json = [{"case_id": "manual", "token": "remote-token", "state": "running"}]
    db.commit()
    worker = ExecutionWorker(env["factory"], config=Settings(worker_concurrency=1), clock=lambda: now)
    recovered = worker.claim_next()
    assert recovered == (active.id, 2)
    assert worker.claim_next() is None
    db.expire_all()
    assert db.get(Run, queued.id).status == "queued"


def test_accepted_requests_remain_idempotent_after_archive(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    run = create_manual_run(db, env["alice"], project.id, project.revision, "", "manual")
    submission = create_submission(db, env["alice"], project.id, project.revision, "submit")
    env["assignment"].archived_at = utcnow()
    db.commit()
    assert create_manual_run(db, env["alice"], project.id, project.revision, "", "manual").id == run.id
    assert create_submission(db, env["alice"], project.id, project.revision, "submit").id == submission.id
    with pytest.raises(HTTPException) as error:
        create_submission(db, env["alice"], project.id, project.revision, "new")
    assert error.value.status_code == 403


def test_submission_refreshes_previously_loaded_deadline_after_lock(environment):
    env = environment
    db = env["db"]
    project = env["projects"][0]
    assert env["assignment"].deadline is None
    with env["factory"]() as other:
        other.execute(
            update(Assignment)
            .where(Assignment.id == env["assignment"].id)
            .values(deadline=utcnow() - timedelta(seconds=1), allow_late=False)
        )
        other.commit()
    with pytest.raises(HTTPException) as error:
        create_submission(db, env["alice"], project.id, project.revision, "after-deadline-change")
    assert error.value.status_code == 403


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="PostgreSQL row locks required")
def test_concurrent_manual_creation_is_one_per_owner_across_projects(environment):
    env = environment
    projects = env["projects"][:2]
    barrier = Barrier(2)

    def request(project_id):
        with env["factory"]() as db:
            user = db.get(User, env["alice"].id)
            barrier.wait(timeout=5)
            try:
                item = create_manual_run(db, user, project_id, 0, "", "concurrent")
                db.commit()
                return item.id
            except HTTPException as exc:
                db.rollback()
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request, [project.id for project in projects]))
    assert sum(isinstance(result, str) for result in results) == 1
    assert 409 in results


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="PostgreSQL advisory locks required")
def test_two_workers_respect_one_global_sandbox_slot(environment):
    env = environment
    for user, project in ((env["alice"], env["projects"][0]), (env["bob"], env["projects"][2])):
        create_manual_run(env["db"], user, project.id, project.revision, "", "queued")
    env["db"].commit()
    barrier = Barrier(2)

    def claim(_):
        worker = ExecutionWorker(env["factory"], config=Settings(worker_concurrency=1))
        barrier.wait(timeout=5)
        return worker.claim_next()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, range(2)))
    assert sum(result is not None for result in results) == 1


def test_execution_http_permissions_review_and_progress(environment):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.auth import current_user
    from app.db import get_db
    from app.routes.executions import router

    env = environment
    app = FastAPI()
    app.include_router(router, prefix="/api")
    holder = {"user": env["alice"]}

    def database():
        with env["factory"]() as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[current_user] = lambda: holder["user"]
    project = env["projects"][0]
    with TestClient(app) as client:
        response = client.post(
            f"/api/projects/{project.id}/submissions",
            json={"expected_revision": project.revision, "idempotency_key": "via-http"},
        )
        assert response.status_code == 201
        submission = response.json()
        assert submission["run"]["status"] == "queued"
        assert submission["snapshot_json"]["nodes"]
        assert "test_config_json" not in str(submission)
        assert "hidden-input" not in str(submission)
        assert (
            client.patch(f"/api/submissions/{submission['id']}/review", json={"score": 80}).status_code == 403
        )
        holder["user"] = env["bob"]
        assert client.get(f"/api/submissions/{submission['id']}").status_code == 404
        assert client.get(f"/api/runs/{submission['run']['id']}").status_code == 404
        holder["user"] = env["teacher"]
        review = client.patch(
            f"/api/submissions/{submission['id']}/review", json={"score": 80, "feedback": "继续加油"}
        )
        assert review.status_code == 200 and review.json()["score"] == 80
        assert (
            client.patch(f"/api/submissions/{submission['id']}/review", json={"score": True}).status_code
            == 422
        )
        with env["factory"]() as db:
            run = db.get(Run, submission["run"]["id"])
            run.status = "finished"
            run.result_json = {
                "verdict": "wrong_answer",
                "passed": 0,
                "total": 2,
                "cases": [
                    {
                        "hidden": True,
                        "stdout": "private-large-log",
                        "stdin": "private-input",
                        "verdict": "runtime_error",
                    }
                ],
            }
            db.execute(
                update(ClassMember).where(ClassMember.student_id == env["alice"].id).values(active=False)
            )
            db.commit()
        progress = client.get(f"/api/assignments/{env['assignment'].id}/progress")
        assert progress.status_code == 200 and len(progress.json()) == 2
        assert progress.json()[0]["latest_submission"]["feedback"] == "继续加油"
        assert progress.json()[0]["member_active"] is False
        assert "snapshot_json" not in progress.text and "private" not in progress.text
        summaries = client.get(f"/api/projects/{project.id}/submissions")
        assert summaries.status_code == 200
        assert "snapshot_json" not in summaries.text and "private" not in summaries.text
        assert summaries.json()[0]["revision"] == project.revision
        assert summaries.json()[0]["run"]["result_json"] == {
            "verdict": "wrong_answer",
            "passed": 0,
            "total": 2,
        }
        assert client.get(f"/api/submissions/{submission['id']}").json()["snapshot_json"]["nodes"]
        run_history = client.get(f"/api/projects/{project.id}/runs")
        assert run_history.status_code == 200
        assert "private" not in run_history.text and "snapshot_json" not in run_history.text
        assert run_history.json()[0]["result_json"] == {"verdict": "wrong_answer", "passed": 0, "total": 2}
        # Detailed output is still available after choosing a run explicitly.
        run_detail = client.get(f"/api/runs/{submission['run']['id']}")
        assert run_detail.status_code == 200
        assert run_detail.json()["result_json"]["cases"][0]["stdin"] == "private-input"
        holder["user"] = env["alice"]
        assert client.get(f"/api/submissions/{submission['id']}").status_code == 404
        with env["factory"]() as db:
            db.execute(
                update(ClassMember).where(ClassMember.student_id == env["alice"].id).values(active=True)
            )
            db.commit()
        assert client.get(f"/api/submissions/{submission['id']}").json()["score"] == 80
        assert (
            client.post(
                f"/api/projects/{project.id}/runs",
                json={"expected_revision": True, "idempotency_key": "bool"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/projects/{project.id}/submissions",
                json={"expected_revision": True, "idempotency_key": "bool"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/projects/{project.id}/runs",
                content=('{"expected_revision":0,"idempotency_key":"surrogate","stdin":"\\ud800"}'),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 422
        )


@pytest.mark.parametrize("token", ["known-token", None])
def test_business_timeout_keeps_remote_reservation_until_confirmed(environment, token):
    env = environment
    db = env["db"]
    alice, practice, bob = env["projects"]
    remote = create_manual_run(db, env["alice"], alice.id, alice.revision, "", "remote")
    queued = create_manual_run(db, env["bob"], bob.id, bob.revision, "", "queued")
    now = utcnow()
    remote.status, remote.started_at = "running", now - timedelta(seconds=301)
    remote.lease_until, remote.attempt = now - timedelta(seconds=1), 1
    remote.tokens_json = [{"case_id": "manual", "token": token, "state": "running" if token else "uncertain"}]
    db.commit()
    worker = ExecutionWorker(env["factory"], config=Settings(worker_concurrency=1), clock=lambda: now)
    assert worker.claim_next() is None
    db.expire_all()
    assert db.get(Run, remote.id).status == "platform_error"
    assert db.get(Run, remote.id).result_json["quarantined"] is True
    assert db.get(Run, queued.id).status == "queued"
    with pytest.raises(HTTPException) as error:
        create_manual_run(db, env["alice"], practice.id, practice.revision, "", "new")
    assert error.value.status_code == 409
    db.rollback()

    # Neither a timeout nor a still-running known token permits another dispatch.
    class ReadOnlyRunner:
        result = None
        polls = 0

        def poll(self, value):
            assert value == token
            self.polls += 1
            return self.result

    runner = ReadOnlyRunner()
    worker.reconcile_quarantines(runner)
    assert worker.claim_next() is None
    runner.result = {"verdict": "success"}
    worker.reconcile_quarantines(runner)
    if token:
        assert runner.polls == 2
    else:
        assert runner.polls == 0
        assert worker.claim_next() is None
        with pytest.raises(ValueError):
            worker.release_quarantine(remote.id)
        worker.release_quarantine(remote.id, confirmed=True)
    assert worker.claim_next()[0] == queued.id
    db.expire_all()
    assert db.get(Run, remote.id).status == "platform_error"
    assert db.get(Run, remote.id).result_json["quarantined"] is False


def test_cleanup_retains_unconfirmed_remote_slots(environment, monkeypatch):
    from app import cli

    env = environment
    db = env["db"]
    alice, _, bob = env["projects"]
    remote = create_manual_run(db, env["alice"], alice.id, alice.revision, "", "remote")
    finished = create_manual_run(db, env["bob"], bob.id, bob.revision, "", "finished")
    remote_id, finished_id = remote.id, finished.id
    for run in (remote, finished):
        run.status = "platform_error"
        run.created_at = utcnow() - timedelta(days=31)
    remote.result_json = {"verdict": "platform_error", "quarantined": True}
    finished.result_json = {"verdict": "platform_error"}
    db.commit()
    monkeypatch.setattr(cli, "SessionLocal", env["factory"])
    monkeypatch.setattr("sys.argv", ["cli", "cleanup-runs"])
    cli.main()
    with env["factory"]() as fresh:
        assert fresh.get(Run, remote_id) is not None
        assert fresh.get(Run, finished_id) is None


def test_empty_project_is_compile_error_not_platform_failure(environment):
    from app.services.runner import build_bundle

    env = environment
    project = env["projects"][0]
    run = create_manual_run(env["db"], env["alice"], project.id, project.revision, "", "empty")
    run.snapshot_json = {**run.snapshot_json, "source_root": ".", "nodes": []}
    env["db"].commit()
    worker = ExecutionWorker(env["factory"], config=Settings())

    class BundleOnly:
        def submit(self, snapshot, stdin):
            build_bundle(snapshot)
            raise AssertionError("An empty source tree cannot be dispatched")

    claimed = worker.claim_next()
    assert worker.advance(*claimed, BundleOnly())
    assert not worker.advance(*claimed, BundleOnly())
    env["db"].expire_all()
    saved = env["db"].get(Run, run.id)
    assert saved.status == "finished"
    assert saved.result_json["verdict"] == "compile_error"
    assert "没有 Java 文件" in saved.result_json["compile_output"]
