"""Malformed text must return a safe response instead of a PostgreSQL/UTF-8 500."""

import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.models import Assignment, Run
from test_auth_teaching import site as site


@pytest.mark.parametrize("invalid", ["\x00", "\ud800"])
def test_student_standard_input_rejects_unstorable_text_without_creating_a_run(site, invalid):
    student = site["login"]("student1")
    project = student.post("/api/projects", json={"name": "Text validation"}).json()
    body = {"expected_revision": project["revision"], "idempotency_key": str(uuid4()), "stdin": invalid}
    response = student.post(
        f'/api/projects/{project["id"]}/runs',
        content=json.dumps(body, ensure_ascii=True), headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text
    assert "UTF-8" in response.json()["detail"]
    with Session(site["engine"]) as db:
        assert db.scalar(select(func.count()).select_from(Run)) == 0
    # A rejected malformed request must not poison the session or create the
    # active-run reservation that would reject this valid request.
    body["stdin"] = "你好\n"
    body["idempotency_key"] = str(uuid4())
    assert student.post(f'/api/projects/{project["id"]}/runs', json=body).status_code == 202


@pytest.mark.parametrize("field", ["title", "description", "test_input", "test_output", "template", "extra_key"])
@pytest.mark.parametrize("invalid", ["\x00", "\ud800"])
def test_teacher_nested_assignment_text_fails_before_database_or_error_serialization(site, field, invalid):
    teacher = site["login"]()
    body = {"title": "Safe title"}
    if field in {"title", "description"}:
        body[field] = invalid
    elif field in {"test_input", "test_output"}:
        body["tests_json"] = [{"stdin" if field == "test_input" else "expected_output": invalid}]
    elif field == "template":
        body["template_json"] = {"nodes": [{"path": "src", "kind": "directory", "unknown": invalid}]}
    else:
        body[invalid] = "ignored fields must not reach validation error serialization"
    response = teacher.post(
        f'/api/classes/{site["class_id"]}/assignments',
        content=json.dumps(body, ensure_ascii=True), headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text
    assert "UTF-8" in response.json()["detail"]
    with Session(site["engine"]) as db:
        assert db.scalar(select(func.count()).select_from(Assignment)) == 0


@pytest.mark.parametrize("invalid", ["\x00", "\ud800"])
def test_operator_password_policy_matches_request_text_storage_policy(invalid):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as error:
        hash_password("valid-length-" + invalid)
    assert error.value.status_code == 422
