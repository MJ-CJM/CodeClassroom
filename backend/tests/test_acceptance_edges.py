"""HTTP acceptance edges; no worker or real code execution is started here."""

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import COOKIE_NAME, token_digest
from app.models import ClassMember, SessionToken, User
from test_auth_teaching import ORIGIN, create_assignment, site as site


def publish_assignment(teacher, class_id):
    response = teacher.post(
        f"/api/classes/{class_id}/assignments",
        json={"title": "Other class exercise", "tests_json": []},
    )
    assert response.status_code == 201, response.text
    assignment = response.json()
    published = teacher.post(f'/api/assignments/{assignment["id"]}/publish')
    assert published.status_code == 200, published.text
    return assignment


def claim_project(student, assignment):
    response = student.post(f'/api/assignments/{assignment["id"]}/project')
    assert response.status_code == 200, response.text
    return response.json()


def submit_project(student, project):
    response = student.post(
        f'/api/projects/{project["id"]}/submissions',
        json={"expected_revision": project["revision"], "idempotency_key": str(uuid4())},
    )
    assert response.status_code == 201, response.text
    return response.json()


def save_file(student, project, content):
    response = student.get(f'/api/projects/{project["id"]}/workspace')
    assert response.status_code == 200, response.text
    workspace = response.json()
    node = next(node for node in workspace["nodes"] if node["kind"] == "file")
    response = student.patch(
        f'/api/projects/{project["id"]}/workspace',
        json={
            "expected_revision": workspace["project"]["revision"],
            "mutation_id": str(uuid4()),
            "operations": [{"op": "update", "id": node["id"], "content": content}],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["project"]["revision"] == workspace["project"]["revision"] + 1
    return response.json()["project"]


def test_explicit_logout_revokes_replayed_cookie_but_preserves_other_session(site):
    student = site["login"]("student1")
    other_session = site["login"]("student1")
    old_cookie = student.cookies.get(COOKIE_NAME)
    assert old_cookie
    assert student.get("/api/auth/me").status_code == 200

    response = student.post("/api/auth/logout")
    assert response.status_code == 204, response.text
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert student.get("/api/auth/me").status_code == 401

    # Replaying a copied credential proves server-side revocation, independently
    # of whether the browser correctly deleted its own cookie.
    replay = TestClient(
        site["app"], headers={"Origin": ORIGIN, "Cookie": f"{COOKIE_NAME}={old_cookie}"}
    )
    assert replay.get("/api/auth/me").status_code == 401
    assert replay.get("/api/projects").status_code == 401
    assert replay.patch("/api/auth/me", json={"name": "Must not change"}).status_code == 401
    with Session(site["engine"]) as db:
        assert db.get(SessionToken, token_digest(old_cookie)) is None
        assert db.get(User, site["users"]["student1"]).name == "student1"
    assert other_session.get("/api/auth/me").status_code == 200
    assert site["login"]("student1").get("/api/auth/me").status_code == 200


def test_other_class_teacher_cannot_read_runs_submissions_or_review(site):
    teacher = site["login"]("teacher1")
    other_teacher = site["login"]("teacher2")
    own_class = other_teacher.post("/api/classes", json={"name": "Second teacher's class"})
    assert own_class.status_code == 201, own_class.text
    assignment = create_assignment(
        site, tests=[{"stdin": "private-input", "expected_output": "private-answer", "hidden": True}]
    )
    student = site["login"]("student1")
    project = claim_project(student, assignment)
    response = student.post(
        f'/api/projects/{project["id"]}/runs',
        json={"expected_revision": project["revision"], "idempotency_key": str(uuid4())},
    )
    assert response.status_code == 202, response.text
    manual_run = response.json()
    submission = submit_project(student, project)
    response = teacher.get(f'/api/projects/{project["id"]}/runs')
    assert response.status_code == 200, response.text
    runs = response.json()
    assert {run["mode"] for run in runs} == {"manual", "judge"}
    assert manual_run["id"] in {run["id"] for run in runs}

    review_url = f'/api/submissions/{submission["id"]}/review'
    reviewed = teacher.patch(review_url, json={"score": 74, "feedback": "Original teacher feedback"})
    assert reviewed.status_code == 200, reviewed.text
    persisted = teacher.get(f'/api/submissions/{submission["id"]}')
    assert persisted.status_code == 200, persisted.text
    authorized_review = persisted.json()
    assert authorized_review["score"] == 74
    assert authorized_review["feedback"] == "Original teacher feedback"
    blocked_paths = [
        f'/api/projects/{project["id"]}/runs',
        f'/api/projects/{project["id"]}/submissions',
        f'/api/submissions/{submission["id"]}',
        f'/api/assignments/{assignment["id"]}/progress',
        *(f'/api/runs/{run["id"]}' for run in runs),
    ]
    for path in blocked_paths:
        # Positive controls prevent an absent resource from giving a false pass.
        assert teacher.get(path).status_code == 200, path
        denied = other_teacher.get(path)
        assert denied.status_code == 404, (path, denied.text)
        assert "private-input" not in denied.text and "private-answer" not in denied.text
    denied = other_teacher.patch(review_url, json={"score": 100, "feedback": "Unauthorized edit"})
    assert denied.status_code == 404, denied.text
    unchanged = teacher.get(f'/api/submissions/{submission["id"]}').json()
    for field in ("score", "feedback", "reviewed_at"):
        assert unchanged[field] == authorized_review[field]


def test_removing_one_membership_preserves_other_class_and_private_workspace(site):
    teacher = site["login"]("teacher1")
    other_teacher = site["login"]("teacher2")
    student = site["login"]("student1")
    response = other_teacher.post("/api/classes", json={"name": "Continuing class"})
    assert response.status_code == 201, response.text
    other_class = response.json()
    response = other_teacher.post(
        f'/api/classes/{other_class["id"]}/students', json={"username": "student1"}
    )
    assert response.status_code == 201, response.text
    first_assignment = create_assignment(site)
    other_assignment = publish_assignment(other_teacher, other_class["id"])
    first_project = claim_project(student, first_assignment)
    other_project = claim_project(student, other_assignment)
    first_submission = submit_project(student, first_project)
    other_submission = submit_project(student, other_project)
    response = student.post("/api/projects", json={"name": "Independent practice"})
    assert response.status_code == 201, response.text
    private_project = response.json()
    assert {row["id"] for row in student.get("/api/classes").json()} == {
        site["class_id"], other_class["id"]
    }

    response = teacher.delete(f'/api/classes/{site["class_id"]}/students/{site["users"]["student1"]}')
    assert response.status_code == 204, response.text
    assert student.get("/api/auth/me").status_code == 200
    assert {row["id"] for row in student.get("/api/classes").json()} == {other_class["id"]}
    assert {row["id"] for row in student.get("/api/assignments").json()} == {other_assignment["id"]}
    assert {row["id"] for row in student.get("/api/projects").json()} == {
        other_project["id"], private_project["id"]
    }
    for path in (
        f'/api/classes/{site["class_id"]}/assignments',
        f'/api/assignments/{first_assignment["id"]}',
        f'/api/projects/{first_project["id"]}',
        f'/api/projects/{first_project["id"]}/workspace',
        f'/api/projects/{first_project["id"]}/submissions',
        f'/api/submissions/{first_submission["id"]}',
    ):
        assert student.get(path).status_code == 404, path
        assert teacher.get(path).status_code == 200, path
    denied = student.patch(
        f'/api/projects/{first_project["id"]}/workspace',
        json={
            "expected_revision": first_project["revision"],
            "operations": [{"op": "configure", "source_root": "src", "main_class": "Main"}],
        },
    )
    assert denied.status_code == 404, denied.text
    for path in (
        f'/api/classes/{other_class["id"]}/assignments',
        f'/api/assignments/{other_assignment["id"]}',
        f'/api/projects/{other_project["id"]}/workspace',
        f'/api/submissions/{other_submission["id"]}',
    ):
        assert student.get(path).status_code == 200, path
    updated = save_file(student, other_project, "// Still enrolled in this class")
    assert submit_project(student, updated)["number"] == 2
    save_file(student, private_project, "// Private practice remains writable")
    with Session(site["engine"]) as db:
        student_id = site["users"]["student1"]
        assert db.get(ClassMember, (site["class_id"], student_id)).active is False
        assert db.get(ClassMember, (other_class["id"], student_id)).active is True
        assert db.get(User, student_id).active is True
