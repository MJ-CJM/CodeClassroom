"""Teacher-scoped recovery without exposing existing account credentials."""
# ruff: noqa: F811 -- pytest injects the imported fixture by its name.
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import verify_password
from app.models import ClassMember, SessionToken, User
from test_auth_teaching import ORIGIN, PASSWORD, site  # noqa: F401


def reset_url(site, student_id=None):
    return f'/api/classes/{site["class_id"]}/students/{student_id or site["users"]["student1"]}/reset-password'


def test_teacher_reset_revokes_sessions_and_forces_student_to_choose_a_new_password(site, caplog):
    teacher = site["login"]()
    first, second = site["login"]("student1"), site["login"]("student1")
    peer = site["login"]("student2")
    with Session(site["engine"]) as db:
        previous_hash = db.get(User, site["users"]["student1"]).password_hash

    response = teacher.post(reset_url(site))
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"username", "temporary_password", "must_change_password"}
    assert response.json()["username"] == "student1"
    assert response.json()["must_change_password"] is True
    temporary = response.json()["temporary_password"]
    assert 8 <= len(temporary) <= 128 and temporary != PASSWORD
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert temporary not in caplog.text and previous_hash not in response.text
    with Session(site["engine"]) as db:
        student = db.get(User, site["users"]["student1"])
        assert student.password_hash != previous_hash
        assert student.password_hash != temporary
        assert verify_password(student.password_hash, temporary)
        assert student.must_change_password is True
        assert db.scalar(select(func.count()).select_from(SessionToken).where(
            SessionToken.user_id == student.id,
        )) == 0
    assert first.get("/api/auth/me").status_code == 401
    assert second.get("/api/auth/me").status_code == 401
    assert teacher.get("/api/auth/me").status_code == 200
    assert peer.get("/api/auth/me").status_code == 200

    check = TestClient(site["app"], headers={"Origin": ORIGIN})
    denied = check.post("/api/auth/login", json={"username": "student1", "password": PASSWORD})
    assert denied.status_code == 401
    assert temporary not in denied.text and previous_hash not in denied.text
    recovered = site["login"]("student1", temporary)
    assert recovered.get("/api/auth/me").json()["must_change_password"] is True
    assert recovered.get("/api/projects").status_code == 403
    assert recovered.post("/api/auth/password", json={
        "current_password": temporary, "new_password": "student-chosen-after-recovery",
    }).status_code == 204
    assert recovered.get("/api/auth/me").status_code == 401
    assert check.post("/api/auth/login", json={"username": "student1", "password": temporary}).status_code == 401
    assert site["login"]("student1", "student-chosen-after-recovery").get("/api/projects").status_code == 200
    listed = teacher.get(f'/api/classes/{site["class_id"]}/students')
    assert temporary not in listed.text and previous_hash not in listed.text
    assert "password_hash" not in listed.text and "temporary_password" not in listed.text


@pytest.mark.parametrize("actor,expected", [("student1", 403), ("teacher2", 404)])
def test_password_reset_requires_the_class_teacher_without_mutating_the_target(site, actor, expected):
    student = site["login"]("student1")
    with Session(site["engine"]) as db:
        previous_hash = db.get(User, site["users"]["student1"]).password_hash
    response = site["login"](actor).post(reset_url(site))
    assert response.status_code == expected
    assert set(response.json()) == {"detail"}
    assert previous_hash not in response.text
    with Session(site["engine"]) as db:
        assert db.get(User, site["users"]["student1"]).password_hash == previous_hash
    assert student.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("target_state", ["missing", "removed", "disabled", "teacher", "other_class"])
def test_password_reset_rejects_ineligible_targets_with_a_generic_error(site, target_state):
    teacher = site["login"]()
    target = site["users"]["student1"]
    if target_state == "missing":
        target = str(uuid4())
    elif target_state == "removed":
        assert teacher.delete(f'/api/classes/{site["class_id"]}/students/{target}').status_code == 204
    elif target_state == "disabled":
        with Session(site["engine"]) as db:
            db.get(User, target).active = False
            db.commit()
    elif target_state == "teacher":
        target = site["users"]["teacher2"]
        # A corrupted membership must not grant password-reset rights over a teacher.
        with Session(site["engine"]) as db:
            db.add(ClassMember(class_id=site["class_id"], student_id=target))
            db.commit()
    else:
        other_teacher = site["login"]("teacher2")
        other_class = other_teacher.post("/api/classes", json={"name": "Other class"}).json()
        created = other_teacher.post(f'/api/classes/{other_class["id"]}/students', json={
            "mode": "create", "username": "outside_student", "name": "Outside student",
            "password": "outside-student-initial",
        })
        assert created.status_code == 201, created.text
        target = created.json()["id"]
    with Session(site["engine"]) as db:
        before = db.get(User, target)
        previous_hash = before.password_hash if before else None
    response = teacher.post(reset_url(site, target))
    assert response.status_code == 404
    assert response.json() == {"detail": "资源不存在或不可访问"}
    with Session(site["engine"]) as db:
        after = db.get(User, target)
        assert (after.password_hash if after else None) == previous_hash


def test_password_reset_rejects_archived_classes(site):
    teacher = site["login"]()
    assert teacher.patch(f'/api/classes/{site["class_id"]}', json={"archived": True}).status_code == 200
    response = teacher.post(reset_url(site))
    assert response.status_code == 403
    assert response.json() == {"detail": "班级已归档"}
