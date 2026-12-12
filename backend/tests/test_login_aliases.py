"""Student English-name aliases resolve to the existing account and credentials."""
# ruff: noqa: F811 -- pytest injects the imported fixture by its name.
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.models import User
from app.routes import auth as auth_routes
from test_auth_teaching import ORIGIN, PASSWORD, site  # noqa: F401


def student_profile(site, key="student1", *, username="demo9003", name="alex", active=True,
                    must_change_password=False, password=None):
    with Session(site["engine"]) as db:
        student = db.get(User, site["users"][key])
        student.username, student.name = username, name
        student.active, student.must_change_password = active, must_change_password
        if password is not None:
            student.password_hash = hash_password(password)
        original_hash = student.password_hash
        db.commit()
    return original_hash


def login_attempt(site, identifier, password=PASSWORD):
    client = TestClient(site["app"], headers={"Origin": ORIGIN})
    return client, client.post("/api/auth/login", json={"username": identifier, "password": password})


@pytest.mark.parametrize("identifier", ["demo9003", " DEMO9003 ", "alex", " ALEX ", "\talex\n"])
def test_student_username_and_unique_english_name_preserve_the_account(site, identifier):
    original_hash = student_profile(site, name="  alex  ")
    client, response = login_attempt(site, identifier)
    assert response.status_code == 200, response.text
    assert response.json()["id"] == site["users"]["student1"]
    assert response.json()["username"] == "demo9003"
    assert response.json()["role"] == "student"
    assert client.get("/api/auth/me").json()["id"] == site["users"]["student1"]
    with Session(site["engine"]) as db:
        assert db.get(User, site["users"]["student1"]).password_hash == original_hash


@pytest.mark.parametrize("active", [True, False])
def test_existing_username_never_falls_back_to_another_students_name(site, active):
    student_profile(site, password="alias-account-original-password")
    student_profile(site, "student2", username="alex", name="AnotherName", active=active,
                    password="actual-username-original-password")
    _, response = login_attempt(site, " ALEX ", "alias-account-original-password")
    assert response.status_code == 401
    _, exact = login_attempt(site, "alex", "actual-username-original-password")
    assert exact.status_code == (200 if active else 401)
    if active:
        assert exact.json()["id"] == site["users"]["student2"]
    _, original = login_attempt(site, "demo9003", "alias-account-original-password")
    assert original.status_code == 200
    assert original.json()["id"] == site["users"]["student1"]


@pytest.mark.parametrize("second_active", [True, False])
def test_duplicate_english_names_never_choose_an_account_by_its_password(site, second_active, monkeypatch):
    student_profile(site, username="demo9001", name="demo_02")
    student_profile(site, "student2", username="demo9002", name=" DEMO_02 ", active=second_active,
                    password="second-students-original-password")
    verified_hashes = []
    original_verify = auth_routes.verify_password

    def verify(encoded, password):
        verified_hashes.append(encoded)
        return original_verify(encoded, password)

    monkeypatch.setattr(auth_routes, "verify_password", verify)
    for password in (PASSWORD, "second-students-original-password"):
        _, response = login_attempt(site, " Demo_02 ", password)
        assert response.status_code == 401
        assert set(response.json()) == {"detail"} and "学号" in response.json()["detail"]
    assert verified_hashes == [auth_routes._dummy_hash, auth_routes._dummy_hash]
    assert login_attempt(site, "demo9001")[1].status_code == 200
    assert login_attempt(site, "demo9002", "second-students-original-password")[1].status_code == (
        200 if second_active else 401
    )


@pytest.mark.parametrize("name,identifier", [("9900003", "9900003"), ("2alex", "2alex"), ("a", "a"), ("\u212ajm", "kjm")])
def test_non_english_display_names_are_not_login_aliases(site, name, identifier):
    student_profile(site, name=name)
    assert login_attempt(site, identifier)[1].status_code == 401
    assert login_attempt(site, "demo9003")[1].status_code == 200


def test_alias_failures_have_the_same_response_without_leaking_identity(site):
    student_profile(site)
    _, wrong = login_attempt(site, "alex", "incorrect-original-password")
    _, missing = login_attempt(site, "nobody_here")
    student_profile(site, active=False)
    _, disabled = login_attempt(site, "alex")
    with Session(site["engine"]) as db:
        db.get(User, site["users"]["teacher1"]).name = "TeacherDisplay"
        db.commit()
    _, teacher_alias = login_attempt(site, "TeacherDisplay")
    assert wrong.status_code == missing.status_code == disabled.status_code == teacher_alias.status_code == 401
    assert wrong.json() == missing.json() == disabled.json() == teacher_alias.json()
    assert "demo9003" not in wrong.text and "alex" not in wrong.text
    assert site["login"]().get("/api/auth/me").json()["role"] == "teacher"


def test_alias_and_username_access_the_same_projects_and_renaming_keeps_original_username(site):
    student_profile(site)
    alias = site["login"]("alex")
    project = alias.post("/api/projects", json={"name": "Existing account workspace"}).json()
    url = f'/api/projects/{project["id"]}'
    original = site["login"]("demo9003")
    assert original.get(f"{url}/workspace").status_code == 200
    assert project["id"] in {item["id"] for item in original.get("/api/projects").json()}
    assert site["login"]("student2").get(f"{url}/workspace").status_code == 404
    assert alias.patch("/api/auth/me", json={"name": "New_Name.2"}).status_code == 200
    assert login_attempt(site, "alex")[1].status_code == 401
    assert site["login"](" new_name.2 ").get(f"{url}/workspace").status_code == 200
    assert site["login"]("demo9003").get(f"{url}/workspace").status_code == 200


def test_alias_login_preserves_the_initial_password_change_requirement(site):
    student_profile(site, must_change_password=True)
    student = site["login"]("alex")
    assert student.get("/api/auth/me").json()["must_change_password"] is True
    assert student.get("/api/projects").status_code == 403
    assert student.post("/api/auth/password", json={
        "current_password": PASSWORD, "new_password": "student-chosen-after-first-login",
    }).status_code == 204
    for identifier in ("alex", "demo9003"):
        assert site["login"](identifier, "student-chosen-after-first-login").get("/api/projects").status_code == 200


def test_teacher_reset_revokes_both_login_routes_and_reuses_the_same_new_password(site):
    student_profile(site)
    by_name, by_username = site["login"]("alex"), site["login"]("demo9003")
    teacher = site["login"]()
    response = teacher.post(f'/api/classes/{site["class_id"]}/students/{site["users"]["student1"]}/reset-password')
    assert response.status_code == 200, response.text
    temporary = response.json()["temporary_password"]
    assert by_name.get("/api/auth/me").status_code == 401
    assert by_username.get("/api/auth/me").status_code == 401
    for identifier in ("alex", "demo9003"):
        assert login_attempt(site, identifier)[1].status_code == 401
        recovered = site["login"](identifier, temporary)
        assert recovered.get("/api/auth/me").json()["must_change_password"] is True
        assert recovered.get("/api/projects").status_code == 403


def test_username_and_alias_share_one_failed_login_budget(site):
    student_profile(site)
    for index in range(15):
        identifier = " DEMO9003 " if index % 2 else " ALEX "
        assert login_attempt(site, identifier, "wrong-original-password")[1].status_code == 401
    for identifier in ("demo9003", "alex"):
        assert login_attempt(site, identifier)[1].status_code == 429


def test_successful_login_clears_the_shared_account_failure_budget(site):
    student_profile(site)
    for index in range(14):
        identifier = "demo9003" if index % 2 else "alex"
        assert login_attempt(site, identifier, "wrong-original-password")[1].status_code == 401
    assert login_attempt(site, "alex")[1].status_code == 200
    assert login_attempt(site, "demo9003", "wrong-original-password")[1].status_code == 401


def test_unknown_identity_limits_ignore_case_and_outer_whitespace(site):
    for index in range(15):
        identifier = " NOBODY_HERE " if index % 2 else "nobody_here"
        assert login_attempt(site, identifier)[1].status_code == 401
    assert login_attempt(site, "Nobody_Here")[1].status_code == 429
