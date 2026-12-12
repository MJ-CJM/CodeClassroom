from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from sqlalchemy.orm import Session

from app.models import Run, Project
from test_acceptance_edges import claim_project, save_file, submit_project
from test_auth_teaching import create_assignment, site as site


def test_corrections_and_trash(site):
    a = create_assignment(site)
    teacher, first, second = [site["login"](name) for name in ("teacher1", "student1", "student2")]
    url = "/api/assignments/" + a["id"]
    project = save_file(first, claim_project(first, a), "// independent")
    with Session(site["engine"]) as db:
        db.get(Project, project["id"]).template_version = None  # Pre-migration student
        db.commit()
    base = "/api/projects/" + project["id"]
    saved = first.get(base + "/workspace").json()
    submit_project(first, project)
    payload = {"expected_revision": 1, "idempotency_key": "retry"}
    submission = first.post(base + "/submissions", json=payload).json()
    review = f'/api/submissions/{submission["id"]}/review'
    assert teacher.patch(review, json={"score": 93, "feedback": "ok"}).is_success
    assert teacher.post(url + "/withdraw?expected_revision=2").status_code == 409
    edit = {"expected_revision": 2, "title": "Updated"}
    assert teacher.patch(url, json=edit).is_success
    assert teacher.patch(url, json=edit).status_code == 409
    template = deepcopy(a["template_json"])
    for revision in (3, 4):
        template["nodes"].append({"kind": "file", "path": f"src/F{revision}.java", "content": "// added"})
        body = {"expected_revision": revision, "template_json": template, "note": "add file"}
        endpoint = url + "/corrections"
        assert teacher.post(endpoint, json={**body, "note": " "}).status_code == 422
        assert teacher.post(endpoint, json={**body, "template_json": {**template, "main_class": "X"}}).status_code == 409
        assert site["login"]("teacher2").post(endpoint, json=body).status_code == 404
        assert teacher.post(endpoint, json=body).is_success
        assert teacher.post(endpoint, json=body).status_code == 409
    detail = first.get(url).json()
    assert detail["original_template"] == a["template_json"]
    assert len(detail["corrections"]) == 2
    assert first.get(base + "/workspace").json() == saved
    assert first.get(review[:-7]).json()["snapshot_json"] == submission["snapshot_json"]
    assert first.get(review[:-7]).json()["score"] == 93
    zip_url = url + "/template.zip?version=3"
    assert "src/F3.java" in ZipFile(BytesIO(first.get(zip_url).content)).namelist()
    counts = teacher.get("/api/assignments").json()[0]
    assert (counts["claimed"], counts["submitted"], counts["pending"]) == (1, 1, 0)
    assert second.delete(url + "?expected_revision=5").status_code == 404
    assert teacher.delete(url + "?expected_revision=5").is_success
    assert not second.get("/api/assignments").json()
    assert second.get(url).status_code == second.get(zip_url).status_code == 404
    assert second.post(url + "/project").status_code == 409
    assert first.get(base + "/workspace").json()["read_only"]
    assert first.post(base + "/submissions", json=payload).json()["id"] == submission["id"]
    for path in ("/runs", "/submissions"):
        assert first.post(base + path, json={**payload, "idempotency_key": "new"}).status_code == 403
    assert first.put(base + "/help", json={"action": "request"}).status_code == 403
    assert teacher.patch(review, json={"score": 0}).status_code == 409
    assert teacher.post(url + "/restore?expected_revision=6").json()["archived_at"]
    assert teacher.patch(url, json={"expected_revision": 7, "archived": False}).is_success
    assert claim_project(second, a)["template_version"] == 3
    assert first.get(base + "/workspace").json() == saved


def test_withdraw_teacher_demo_and_trial(site):
    a = create_assignment(site)
    teacher = site["login"]()
    demo = claim_project(teacher, a)
    url = "/api/assignments/" + a["id"]
    assert teacher.post(url + "/withdraw?expected_revision=2").is_success
    assert teacher.delete(url + "?expected_revision=3").is_success
    assert not teacher.post(url + "/restore?expected_revision=4").json()["archived_at"]
    assert teacher.post(url + "/publish?expected_revision=3").status_code == 409
    endpoint = f'/api/classes/{site["class_id"]}/template-trials'
    body = {"template_json": a["template_json"], "idempotency_key": "preview"}
    body["template_json"]["nodes"][1]["content"] = "// unsaved"
    run = teacher.post(endpoint, json=body).json()
    assert teacher.post(endpoint, json=body).json()["id"] == run["id"]
    with Session(site["engine"]) as db:
        assert db.get(Run, run["id"]).snapshot_json["nodes"][1]["content"] == "// unsaved"
    assert len(teacher.get("/api/projects").json()) == 1
    assert site["login"]("student1").post(endpoint, json=body).status_code == 403
    assert site["login"]("teacher2").get("/api/runs/" + run["id"]).status_code == 404
    assert teacher.get("/api/teacher/my-sources/" + demo["id"]).json()["nodes"][1]["content"] != "// unsaved"


def test_claim_races_withdraw(site):
    if site["engine"].dialect.name != "postgresql":
        pytest.skip("requires row locks")
    url = "/api/assignments/" + create_assignment(site)["id"]
    teacher, student = site["login"](), site["login"]("student1")
    with ThreadPoolExecutor(2) as pool:
        claim = pool.submit(student.post, url + "/project")
        withdraw = pool.submit(teacher.post, url + "/withdraw?expected_revision=2")
        assert (claim.result().status_code, withdraw.result().status_code) in {(200, 409), (404, 200)}
