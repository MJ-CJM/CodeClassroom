"""Full HTTP/auth tests; TEST_DATABASE_URL selects disposable PostgreSQL schemas."""
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import hash_password
from app.db import get_db
from app.models import Base, Classroom, ClassMember, User

PASSWORD = "integration-original-password"
HASH = hash_password(PASSWORD)
ORIGIN = "http://localhost:8080"


@pytest.fixture
def site():
    from app.main import app
    from app.routes.auth import _attempts
    _attempts.clear()
    url = os.environ.get("TEST_DATABASE_URL")
    schema = "test_" + uuid4().hex
    if url:
        engine = create_engine(url, pool_pre_ping=True)
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))

        @event.listens_for(engine, "checkout")
        def set_schema(connection, record, proxy):
            with connection.cursor() as cursor:
                cursor.execute(f'SET search_path TO "{schema}"')
            connection.commit()
    else:
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def foreign_keys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        users = {}
        for username, role in [("teacher1", "teacher"), ("teacher2", "teacher"), ("student1", "student"), ("student2", "student")]:
            users[username] = User(username=username, name=username, role=role, password_hash=HASH, must_change_password=False)
        db.add_all(users.values())
        db.flush()
        classroom = Classroom(name="First class", teacher_id=users["teacher1"].id)
        db.add(classroom)
        db.flush()
        db.add_all([ClassMember(class_id=classroom.id, student_id=users[name].id) for name in ("student1", "student2")])
        db.commit()
        class_id = classroom.id
        ids = {k: v.id for k, v in users.items()}

    def database():
        with Session(engine, expire_on_commit=False) as db:
            try:
                yield db
            except Exception:
                db.rollback()
                raise

    app.dependency_overrides[get_db] = database

    def login(username="teacher1", password=PASSWORD):
        client = TestClient(app, headers={"Origin": ORIGIN})
        response = client.post("/api/auth/login", json={"username": username, "password": password})
        assert response.status_code == 200, response.text
        return client

    yield {"app": app, "login": login, "engine": engine, "class_id": class_id, "users": ids}
    app.dependency_overrides.clear()
    if url:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    engine.dispose()


def create_assignment(site, *, tests=None, deadline=None, allow_late=True):
    teacher = site["login"]()
    result = teacher.post(f'/api/classes/{site["class_id"]}/assignments', json={
        "title": "Class exercise", "description": "Print a line", "tests_json": tests or [],
        "deadline": deadline, "allow_late": allow_late,
    })
    assert result.status_code == 201, result.text
    assignment = result.json()
    response = teacher.post(f'/api/assignments/{assignment["id"]}/publish')
    assert response.status_code == 200, response.text
    return assignment


def test_origin_check_and_cookie_policy(site):
    client = TestClient(site["app"])
    assert client.post("/api/auth/login", json={"username": "teacher1", "password": PASSWORD}).status_code == 403
    assert client.post("/api/auth/login", headers={"Origin": "https://evil.invalid"}, json={"username": "teacher1", "password": PASSWORD}).status_code == 403
    response = client.post("/api/auth/login", headers={"Origin": ORIGIN}, json={"username": "teacher1", "password": PASSWORD})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/api" in cookie
    assert not {"password", "password_hash", "token", "token_hash"}.intersection(response.json())
    assert PASSWORD not in response.text


def test_password_reset_flow_revokes_old_sessions(site):
    first, second = site["login"]("student1"), site["login"]("student1")
    response = first.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": "integration-changed-password"})
    assert response.status_code == 204, response.text
    assert first.get("/api/auth/me").status_code == 401
    assert second.get("/api/auth/me").status_code == 401
    assert site["login"]("student1", "integration-changed-password").get("/api/auth/me").status_code == 200


def test_username_login_and_existing_account_lookup_ignore_case(site):
    student = site["login"]("STUDENT1")
    assert student.get("/api/auth/me").json()["username"] == "student1"
    teacher = site["login"]()
    assert teacher.post(f'/api/classes/{site["class_id"]}/students', json={
        "mode": "existing", "username": "STUDENT2",
    }).status_code == 201
    collision = teacher.post(f'/api/classes/{site["class_id"]}/students', json={
        "mode": "create", "username": "Student1", "name": "Duplicate", "password": "another-password",
    })
    assert collision.status_code == 409


def test_numeric_student_username_login_is_independent_of_display_name(site):
    teacher = site["login"]()
    created = teacher.post(f'/api/classes/{site["class_id"]}/students', json={
        "mode": "create", "username": "2026001", "name": "Leo", "password": "numeric-student-initial",
    })
    assert created.status_code == 201, created.text
    student = site["login"]("2026001", "numeric-student-initial")
    identity = student.get("/api/auth/me")
    assert identity.status_code == 200, identity.text
    assert identity.json()["id"] == created.json()["id"]
    assert identity.json()["username"] == "2026001"
    assert identity.json()["name"] == "Leo"
    assert identity.json()["role"] == "student"


def test_created_student_forced_change_and_existing_account_not_reset(site):
    teacher = site["login"]()
    body = {"username": "new_student", "name": "New student", "password": "new-student-initial"}
    response = teacher.post(f'/api/classes/{site["class_id"]}/students', json=body)
    assert response.status_code == 201, response.text
    student = site["login"]("new_student", "new-student-initial")
    assert student.get("/api/auth/me").json()["must_change_password"] is True
    assert student.get("/api/projects").status_code == 403
    assert student.post("/api/auth/password", json={"current_password": "new-student-initial", "new_password": "changed-student-password"}).status_code == 204
    student = site["login"]("new_student", "changed-student-password")
    assert student.get("/api/projects").status_code == 200
    body.update(name="Hijacked", password="teacher-cannot-reset")
    collision = teacher.post(f'/api/classes/{site["class_id"]}/students', json=body)
    assert collision.status_code == 409
    assert "原密码" in collision.json()["detail"]
    assert teacher.post(f'/api/classes/{site["class_id"]}/students', json={
        "mode": "existing", "username": "new_student",
    }).status_code == 201
    student = site["login"]("new_student", "changed-student-password")
    assert student.get("/api/auth/me").json()["name"] == "New student"


def test_student_creation_mode_never_silently_enrolls_an_existing_account(site):
    teacher = site["login"]()
    classroom = teacher.post("/api/classes", json={"name": "New class"}).json()
    endpoint = f'/api/classes/{classroom["id"]}/students'
    response = teacher.post(endpoint, json={
        "mode": "create", "username": "student1", "name": "Wrong person", "password": "new-initial-password",
    })
    assert response.status_code == 409
    assert teacher.get(endpoint).json() == []
    assert site["login"]("student1").get("/api/auth/me").json()["name"] == "student1"
    assert teacher.post(endpoint, json={"mode": "existing", "username": "unknown_student"}).status_code == 404
    assert teacher.get(endpoint).json() == []
    assert teacher.post(endpoint, json={
        "mode": "existing", "username": "student1", "password": "cannot-reset-password",
    }).status_code == 422
    assert teacher.get(endpoint).json() == []
    response = teacher.post(endpoint, json={"mode": "existing", "username": "student1"})
    assert response.status_code == 201
    assert response.json()["id"] == site["users"]["student1"]
    assert len(teacher.get(endpoint).json()) == 1


def test_hidden_tests_and_published_rules_are_not_exposed_or_mutated(site):
    assignment = create_assignment(site, tests=[{"name": "Public", "stdin": "1", "expected_output": "2", "hidden": False}, {"name": "Secret", "stdin": "NEVER-EXPOSE-INPUT", "expected_output": "NEVER-EXPOSE-ANSWER", "hidden": True}])
    student = site["login"]("student1")
    response = student.get(f'/api/assignments/{assignment["id"]}')
    assert response.status_code == 200
    assert "NEVER-EXPOSE" not in response.text
    assert len(response.json()["tests_json"]) == 1
    teacher = site["login"]()
    assert teacher.patch(f'/api/assignments/{assignment["id"]}', json={"tests_json": [], "expected_revision": 2}).status_code == 409
    assert teacher.patch(f'/api/assignments/{assignment["id"]}', json={"description": "Corrected wording", "expected_revision": 2}).status_code == 200
    assert site["login"]("teacher2").get(f'/api/assignments/{assignment["id"]}').status_code == 404


def test_private_project_isolation_and_class_removal_history(site):
    assignment = create_assignment(site)
    student = site["login"]("student1")
    peer = site["login"]("student2")
    teacher = site["login"]()
    private = student.post("/api/projects", json={"name": "Private"}).json()
    assert teacher.get(f'/api/projects/{private["id"]}/workspace').json()["read_only"] is True
    assert peer.get(f'/api/projects/{private["id"]}/workspace').status_code == 404
    project = student.post(f'/api/assignments/{assignment["id"]}/project').json()
    assert teacher.get(f'/api/projects/{project["id"]}/workspace').json()["read_only"] is True
    response = teacher.delete(f'/api/classes/{site["class_id"]}/students/{site["users"]["student1"]}')
    assert response.status_code == 204
    assert student.get(f'/api/projects/{project["id"]}/workspace').status_code == 404
    assert teacher.get(f'/api/projects/{project["id"]}/workspace').status_code == 200
    assert student.get(f'/api/projects/{private["id"]}/workspace').status_code == 200
    assert teacher.get(f'/api/projects/{private["id"]}/workspace').status_code == 404


def test_submit_durable_idempotent_and_snapshot_immutable(site):
    assignment = create_assignment(site, tests=[{"stdin": "", "expected_output": "Hello", "hidden": True}])
    student = site["login"]("student1")
    teacher = site["login"]()
    project = student.post(f'/api/assignments/{assignment["id"]}/project').json()
    state = student.get(f'/api/projects/{project["id"]}/workspace').json()
    file = next(n for n in state["nodes"] if n["kind"] == "file")
    body = {"expected_revision": project["revision"], "idempotency_key": str(uuid4())}
    response = student.post(f'/api/projects/{project["id"]}/submissions', json=body)
    assert response.status_code in (200, 201), response.text
    submission = response.json()
    saved = student.patch(f'/api/projects/{project["id"]}/workspace', json={"expected_revision": project["revision"], "operations": [{"op": "update", "id": file["id"], "content": "changed after submission"}]})
    assert saved.status_code == 200, saved.text
    retry = student.post(f'/api/projects/{project["id"]}/submissions', json=body)
    assert retry.status_code in (200, 201), retry.text
    assert retry.json()["id"] == submission["id"]
    assert "changed after submission" not in str(retry.json()["snapshot_json"])
    conflicting = student.post(f'/api/projects/{project["id"]}/submissions', json={**body, "expected_revision": saved.json()["project"]["revision"]})
    assert conflicting.status_code == 409
    review = teacher.patch(f'/api/submissions/{submission["id"]}/review', json={"score": 88, "feedback": "Keep practicing"})
    assert review.status_code == 200, review.text
    assert student.get(f'/api/submissions/{submission["id"]}').json()["score"] == 88


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="real PostgreSQL is required for row locking")
def test_postgres_concurrent_saves_have_one_winner(site):
    client = site["login"]("student1")
    other = site["login"]("student1")
    project = client.post("/api/projects", json={"name": "Concurrent saves"}).json()
    state = client.get(f'/api/projects/{project["id"]}/workspace').json()
    file = next(n for n in state["nodes"] if n["kind"] == "file")

    def save(pair):
        c, value = pair
        return c.patch(f'/api/projects/{project["id"]}/workspace', json={"expected_revision": project["revision"], "mutation_id": str(uuid4()), "operations": [{"op": "update", "id": file["id"], "content": value}]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(save, [(client, "first"), (other, "second")]))
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]


@pytest.mark.parametrize("length,expected", [(7, 422), (8, 201), (128, 201), (129, 422)])
def test_student_password_length_boundaries(site, length, expected):
    teacher = site["login"]()
    password = "S" * length
    username = "boundary_student"
    response = teacher.post(f'/api/classes/{site["class_id"]}/students', json={
        "username": username, "name": "Synthetic student", "password": password,
    })
    assert response.status_code == expected
    if expected == 201:
        assert site["login"](username, password).get("/api/auth/me").status_code == 200
    else:
        from sqlalchemy import select
        with Session(site["engine"]) as db:
            assert db.scalar(select(User).where(User.username == username)) is None


@pytest.mark.parametrize("length,expected", [(7, 422), (8, 204), (128, 204), (129, 422)])
def test_change_password_length_boundaries(site, length, expected):
    student = site["login"]("student1")
    password = "N" * length
    response = student.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": password})
    assert response.status_code == expected
    if expected == 204:
        assert student.get("/api/auth/me").status_code == 401
        assert site["login"]("student1", password).get("/api/auth/me").status_code == 200
    else:
        assert site["login"]("student1").get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("command", ["create-teacher", "reset-password"])
@pytest.mark.parametrize("length", [7, 8, 128, 129])
def test_cli_interactive_password_boundaries(site, monkeypatch, command, length):
    from fastapi import HTTPException
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker
    from app import cli
    from app.auth import verify_password
    monkeypatch.delenv("INITIAL_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(bind=site["engine"], expire_on_commit=False))
    prompts = []
    def enter(prompt):
        prompts.append(prompt)
        return "C" * length
    monkeypatch.setattr(cli.getpass, "getpass", enter)
    username = "cli_teacher" if command == "create-teacher" else "student1"
    argv = ["cli", command, username]
    if command == "create-teacher":
        argv += ["--name", "Synthetic teacher"]
    monkeypatch.setattr("sys.argv", argv)
    if length in (7, 129):
        with pytest.raises(HTTPException) as error:
            cli.main()
        assert error.value.status_code == 422
    else:
        cli.main()
    assert len(prompts) == 2
    assert "8–128" in prompts[0]
    with Session(site["engine"]) as db:
        user = db.scalar(select(User).where(User.username == username))
        if length in (8, 128):
            assert user.must_change_password is True
            assert verify_password(user.password_hash, "C" * length)
        elif command == "create-teacher":
            assert user is None
        else:
            assert verify_password(user.password_hash, PASSWORD)


def test_eight_character_initial_password_then_forced_change(site):
    teacher = site["login"]()
    response = teacher.post(f'/api/classes/{site["class_id"]}/students', json={
        "username": "eight_student", "name": "Synthetic student", "password": "Init1234",
    })
    assert response.status_code == 201
    student = site["login"]("eight_student", "Init1234")
    assert student.get("/api/projects").status_code == 403
    response = student.post("/api/auth/password", json={"current_password": "Init1234", "new_password": "Next1234"})
    assert response.status_code == 204
    assert student.get("/api/auth/me").status_code == 401
    student = site["login"]("eight_student", "Next1234")
    assert student.get("/api/auth/me").json()["must_change_password"] is False
    assert student.get("/api/projects").status_code == 200
