"""Real PostgreSQL regressions for credential verification/revocation races.

Each test owns a disposable schema. A verifier barrier and PostgreSQL's reported
lock wait make the interleaving deterministic instead of relying on a fast sleep.
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.db import get_db
from app.models import Base, ClassMember, Classroom, SessionToken, User
from app.routes import auth as auth_routes
from app.routes import classes as class_routes

OLD_PASSWORD = "concurrency-original-password"
FIRST_PASSWORD = "concurrency-first-new-password"
SECOND_PASSWORD = "concurrency-second-new-password"
pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="requires a disposable PostgreSQL test database"
)


@pytest.fixture
def auth_pg():
    engine = create_engine(os.environ["TEST_DATABASE_URL"], pool_pre_ping=True)
    schema = "auth_concurrency_" + uuid4().hex
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))

    @event.listens_for(engine, "checkout")
    def choose_schema(connection, _record, _proxy):
        with connection.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}"')
        connection.commit()

    Base.metadata.create_all(engine)
    username = "race_" + uuid4().hex
    with Session(engine) as db:
        user = User(
            username=username, name="Concurrency student", role="student",
            password_hash=hash_password(OLD_PASSWORD), active=True, must_change_password=False,
        )
        db.add(user)
        db.flush()
        user_id = user.id
        db.commit()

    app = FastAPI()
    app.include_router(auth_routes.router, prefix="/api")
    pids, events = {}, {}

    def database(request: Request):
        with Session(engine, expire_on_commit=False) as db:
            label = request.headers.get("X-Test-Request")
            if label:
                pids[label] = db.scalar(text("SELECT pg_backend_pid()"))
                events[label].set()
            try:
                yield db
            except Exception:
                db.rollback()
                raise

    app.dependency_overrides[get_db] = database

    def client(*, logged_in=False):
        value = TestClient(app)
        if logged_in:
            response = value.post("/api/auth/login", json={"username": username, "password": OLD_PASSWORD})
            assert response.status_code == 200, response.text
        return value

    def tracked(label):
        events[label] = Event()
        return {"X-Test-Request": label}

    def wait_until_blocked_or_finished(label, future):
        assert events[label].wait(10), "Concurrent request never opened its database transaction"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if future.done():
                return "finished"
            with engine.connect() as observer:
                waiting = observer.scalar(text(
                    "SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"
                ), {"pid": pids[label]})
            if waiting == "Lock":
                return "blocked"
            time.sleep(0.01)
        pytest.fail("Concurrent request neither completed nor reached the expected PostgreSQL lock")

    try:
        yield SimpleNamespace(
            app=app, client=client, engine=engine, username=username, user_id=user_id,
            tracked=tracked, wait_until_blocked_or_finished=wait_until_blocked_or_finished,
        )
    finally:
        app.dependency_overrides.clear()
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def pause_first_verification(monkeypatch):
    entered, release = Event(), Event()
    guard = Lock()
    first = True
    original = auth_routes.verify_password

    def verify(encoded, password):
        nonlocal first
        with guard:
            pause = first
            first = False
        if pause:
            entered.set()
            assert release.wait(15), "Verification barrier was not released"
        return original(encoded, password)

    monkeypatch.setattr(auth_routes, "verify_password", verify)
    return entered, release


def assert_no_sessions(auth_pg):
    with Session(auth_pg.engine) as db:
        count = db.scalar(select(func.count()).select_from(SessionToken).where(
            SessionToken.user_id == auth_pg.user_id,
        ))
    assert count == 0, "A session authenticated with the old password survived revocation"


def test_old_password_login_cannot_create_a_session_after_password_revocation(auth_pg, monkeypatch):
    changing_client = auth_pg.client(logged_in=True)
    logging_in_client = auth_pg.client()
    entered, release = pause_first_verification(monkeypatch)
    headers = auth_pg.tracked("change-password")

    with ThreadPoolExecutor(max_workers=2) as pool:
        login = pool.submit(logging_in_client.post, "/api/auth/login", json={
            "username": auth_pg.username, "password": OLD_PASSWORD,
        })
        try:
            assert entered.wait(10), "Login did not reach credential verification"
            change = pool.submit(changing_client.post, "/api/auth/password", headers=headers, json={
                "current_password": OLD_PASSWORD, "new_password": FIRST_PASSWORD,
            })
            ordering = auth_pg.wait_until_blocked_or_finished("change-password", change)
        finally:
            release.set()
        login_response = login.result(timeout=15)
        change_response = change.result(timeout=15)

    assert ordering == "blocked", "Password change bypassed the in-flight login's user lock"
    assert login_response.status_code == 200, login_response.text
    assert change_response.status_code == 204, change_response.text
    assert_no_sessions(auth_pg)
    assert logging_in_client.get("/api/auth/me").status_code == 401
    assert changing_client.get("/api/auth/me").status_code == 401
    check = auth_pg.client()
    assert check.post("/api/auth/login", json={
        "username": auth_pg.username, "password": OLD_PASSWORD,
    }).status_code == 401
    assert check.post("/api/auth/login", json={
        "username": auth_pg.username, "password": FIRST_PASSWORD,
    }).status_code == 200


def test_waiting_password_change_refreshes_the_preloaded_user_hash(auth_pg, monkeypatch):
    first_client = auth_pg.client(logged_in=True)
    second_client = auth_pg.client(logged_in=True)
    entered, release = pause_first_verification(monkeypatch)
    headers = auth_pg.tracked("second-change")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_client.post, "/api/auth/password", json={
            "current_password": OLD_PASSWORD, "new_password": FIRST_PASSWORD,
        })
        try:
            assert entered.wait(10), "First password change did not reach verification"
            second = pool.submit(second_client.post, "/api/auth/password", headers=headers, json={
                "current_password": OLD_PASSWORD, "new_password": SECOND_PASSWORD,
            })
            ordering = auth_pg.wait_until_blocked_or_finished("second-change", second)
        finally:
            release.set()
        first_response = first.result(timeout=15)
        second_response = second.result(timeout=15)

    assert ordering == "blocked", "Concurrent password changes were not serialized"
    assert first_response.status_code == 204, first_response.text
    assert second_response.status_code == 400, second_response.text
    assert_no_sessions(auth_pg)
    assert first_client.get("/api/auth/me").status_code == 401
    assert second_client.get("/api/auth/me").status_code == 401
    check = auth_pg.client()
    assert check.post("/api/auth/login", json={
        "username": auth_pg.username, "password": SECOND_PASSWORD,
    }).status_code == 401
    assert check.post("/api/auth/login", json={
        "username": auth_pg.username, "password": FIRST_PASSWORD,
    }).status_code == 200


@pytest.mark.parametrize("use_alias", [False, True])
def test_teacher_reset_waits_for_old_password_login_and_revokes_its_session(auth_pg, monkeypatch, use_alias):
    auth_pg.app.include_router(class_routes.router, prefix="/api")
    teacher_name = "teacher_" + uuid4().hex
    alias = "Student_" + uuid4().hex
    with Session(auth_pg.engine) as db:
        db.get(User, auth_pg.user_id).name = alias
        teacher = User(
            username=teacher_name, name="Recovery teacher", role="teacher",
            password_hash=hash_password(OLD_PASSWORD), must_change_password=False,
        )
        db.add(teacher)
        db.flush()
        classroom = Classroom(name="Recovery class", teacher_id=teacher.id)
        db.add(classroom)
        db.flush()
        class_id = classroom.id
        db.add(ClassMember(class_id=class_id, student_id=auth_pg.user_id))
        db.commit()
    teacher_client = TestClient(auth_pg.app)
    assert teacher_client.post("/api/auth/login", json={
        "username": teacher_name, "password": OLD_PASSWORD,
    }).status_code == 200
    logging_in_client = auth_pg.client()
    entered, release = pause_first_verification(monkeypatch)
    headers = auth_pg.tracked("teacher-reset")
    endpoint = f"/api/classes/{class_id}/students/{auth_pg.user_id}/reset-password"

    with ThreadPoolExecutor(max_workers=2) as pool:
        login = pool.submit(logging_in_client.post, "/api/auth/login", json={
            "username": alias if use_alias else auth_pg.username, "password": OLD_PASSWORD,
        })
        try:
            assert entered.wait(10), "Login did not reach credential verification"
            reset = pool.submit(teacher_client.post, endpoint, headers=headers)
            ordering = auth_pg.wait_until_blocked_or_finished("teacher-reset", reset)
        finally:
            release.set()
        login_response = login.result(timeout=15)
        reset_response = reset.result(timeout=15)

    assert ordering == "blocked", "Teacher reset bypassed the in-flight login's user lock"
    assert login_response.status_code == 200, login_response.text
    assert reset_response.status_code == 200, reset_response.text
    assert_no_sessions(auth_pg)
    assert logging_in_client.get("/api/auth/me").status_code == 401
    assert teacher_client.get("/api/auth/me").status_code == 200
    check = auth_pg.client()
    assert check.post("/api/auth/login", json={
        "username": auth_pg.username, "password": OLD_PASSWORD,
    }).status_code == 401
    assert check.post("/api/auth/login", json={
        "username": auth_pg.username, "password": reset_response.json()["temporary_password"],
    }).status_code == 200
    assert check.get("/api/auth/me").json()["must_change_password"] is True


def test_waiting_alias_login_rechecks_a_concurrent_display_name_change(auth_pg):
    previous_alias, next_alias = "Previous_" + uuid4().hex, "Next_" + uuid4().hex
    with Session(auth_pg.engine) as db:
        db.get(User, auth_pg.user_id).name = previous_alias
        db.commit()
    client = auth_pg.client()
    headers = auth_pg.tracked("old-alias-login")
    with Session(auth_pg.engine) as changing:
        user = changing.scalar(select(User).where(User.id == auth_pg.user_id).with_for_update())
        user.name = next_alias
        changing.flush()
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(client.post, "/api/auth/login", headers=headers, json={
                "username": previous_alias, "password": OLD_PASSWORD,
            })
            try:
                ordering = auth_pg.wait_until_blocked_or_finished("old-alias-login", waiting)
            finally:
                changing.commit()
            response = waiting.result(timeout=15)
    assert ordering == "blocked", "Alias login did not wait for the pending display-name change"
    assert response.status_code == 401
    assert_no_sessions(auth_pg)
    for identifier in (next_alias, auth_pg.username):
        check = auth_pg.client()
        assert check.post("/api/auth/login", json={
            "username": identifier, "password": OLD_PASSWORD,
        }).status_code == 200
