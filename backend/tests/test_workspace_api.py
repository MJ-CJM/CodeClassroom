"""Project API regression tests with actual authorization and an isolated database.

Only the session identity dependency is substituted: project/class membership
checks, workspace transactions, template copies and snapshots use production code.
TEST_DATABASE_URL selects an isolated PostgreSQL schema for every test; SQLite is
the default. Concurrent row-lock tests are covered by the full HTTP test suite.
"""

import os
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import auth, models
from app.db import get_db
from app.routes.projects import router
from app.routes.executions import router as executions_router
from app.services.workspace import make_snapshot


def new_id():
    return str(uuid4())


ASSIGNMENT_TEMPLATE = {
    "source_root": "src",
    "main_class": "demo.Main",
    "nodes": [
        {"path": "src", "kind": "directory"},
        {"path": "src/demo", "kind": "directory"},
        {"path": "src/demo/Main.java", "kind": "file", "content": "package demo; class Main {}"},
        {"path": "empty", "kind": "directory"},
    ],
}


@pytest.fixture
def workspace_api():
    url = os.environ.get("TEST_DATABASE_URL")
    schema = "workspace_test_" + uuid4().hex
    if url:
        engine = create_engine(url, pool_pre_ping=True)
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))

        @event.listens_for(engine, "checkout")
        def select_test_schema(connection, _record, _proxy):
            with connection.cursor() as cursor:
                cursor.execute(f'SET search_path TO "{schema}"')
            connection.commit()
    else:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

    models.User.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)

    def user(username, role):
        value = models.User(
            id=new_id(), username=username, name=username, role=role,
            password_hash="not-used-by-this-fixture", must_change_password=False, active=True,
        )
        db.add(value)
        return value

    student = user("student-a", "student")
    peer = user("student-b", "student")
    outsider = user("student-other-class", "student")
    teacher = user("teacher-a", "teacher")
    other_teacher = user("teacher-b", "teacher")
    db.flush()
    classroom = models.Classroom(id=new_id(), name="Java 1", teacher_id=teacher.id)
    db.add(classroom)
    db.flush()
    db.add_all([
        models.ClassMember(class_id=classroom.id, student_id=student.id, active=True),
        models.ClassMember(class_id=classroom.id, student_id=peer.id, active=True),
    ])
    assignment = models.Assignment(
        id=new_id(), class_id=classroom.id, title="Packages", description="Write Java",
        template_json=deepcopy(ASSIGNMENT_TEMPLATE), tests_json=[],
        published_at=models.utcnow(), toolchain="java17",
    )
    db.add(assignment)
    db.commit()
    identity = {"user": student}

    def current_identity():
        return identity["user"]

    def database():
        try:
            yield db
        except Exception:
            db.rollback()
            raise

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.include_router(executions_router, prefix="/api")
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[auth.current_user] = current_identity
    app.dependency_overrides[auth.authenticated_user] = current_identity

    @contextmanager
    def as_user(value):
        old = identity["user"]
        identity["user"] = value
        try:
            yield
        finally:
            identity["user"] = old

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client, db=db, student=student, peer=peer, outsider=outsider,
            teacher=teacher, other_teacher=other_teacher, classroom=classroom,
            assignment=assignment, as_user=as_user,
        )
    db.close()
    if url:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    engine.dispose()


def create_practice(api, name="My project"):
    response = api.client.post("/api/projects", json={"name": name})
    assert response.status_code in (200, 201), response.text
    return response.json()


def claim_assignment(api):
    response = api.client.post(f"/api/assignments/{api.assignment.id}/project")
    assert response.status_code in (200, 201), response.text
    return response.json()


def workspace(api, project):
    response = api.client.get(f"/api/projects/{project['id']}/workspace")
    assert response.status_code == 200, response.text
    return response.json()


def save(api, project, operations, *, revision=None, mutation_id=None):
    body = {
        "expected_revision": project["revision"] if revision is None else revision,
        "operations": operations,
    }
    if mutation_id is not None:
        body["mutation_id"] = mutation_id
    return api.client.patch(f"/api/projects/{project['id']}/workspace", json=body)


def paths(state):
    by_id = {node["id"]: node for node in state["nodes"]}

    def node_path(node):
        parent = node["parent_id"]
        return f"{node_path(by_id[parent])}/{node['name']}" if parent else node["name"]

    return {node_path(node): node for node in state["nodes"]}


def denied(response):
    assert response.status_code in (403, 404), response.text


def test_personal_projects_isolate_students_and_allow_read_only_teachers(workspace_api):
    api = workspace_api
    own = create_practice(api, "Same name")
    with api.as_user(api.peer):
        other = create_practice(api, "Same name")
        assert other["id"] != own["id"]
        denied(api.client.get(f"/api/projects/{own['id']}/workspace"))
        assert [item["id"] for item in api.client.get("/api/projects").json()] == [other["id"]]
    with api.as_user(api.teacher):
        assert workspace(api, own)["read_only"] is True
        denied(api.client.patch(f"/api/projects/{own['id']}", json={"name": "Stolen"}))
        denied(api.client.delete(f"/api/projects/{own['id']}"))
    for stranger in (api.other_teacher, api.outsider):
        with api.as_user(stranger):
            denied(api.client.get(f"/api/projects/{own['id']}/workspace"))
            denied(api.client.patch(f"/api/projects/{own['id']}", json={"name": "Stolen"}))
            denied(api.client.delete(f"/api/projects/{own['id']}"))
    assert workspace(api, own)["project"]["name"] == "Same name"


def test_private_project_rename_and_soft_delete_do_not_affect_other_projects(workspace_api):
    api = workspace_api
    own = create_practice(api)
    kept = create_practice(api, "Keep")
    response = api.client.patch(f"/api/projects/{own['id']}", json={"name": "Renamed"})
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Renamed"
    assert api.client.delete(f"/api/projects/{own['id']}").status_code == 204
    denied(api.client.get(f"/api/projects/{own['id']}/workspace"))
    assert [item["id"] for item in api.client.get("/api/projects").json()] == [kept["id"]]
    assert api.db.get(models.Project, own["id"]).deleted_at is not None


def test_claim_is_idempotent_and_each_student_gets_an_independent_template(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    assert claim_assignment(api)["id"] == own["id"]
    own_state = workspace(api, own)
    assert own["started_at"] is None
    assert set(paths(own_state)) == {node["path"] for node in ASSIGNMENT_TEMPLATE["nodes"]}
    with api.as_user(api.peer):
        peer = claim_assignment(api)
        peer_state = workspace(api, peer)
    assert own["id"] != peer["id"]
    assert {node["id"] for node in own_state["nodes"]}.isdisjoint(
        {node["id"] for node in peer_state["nodes"]}
    )
    file_id = paths(own_state)["src/demo/Main.java"]["id"]
    response = save(api, own, [{"op": "update", "id": file_id, "content": "changed"}])
    assert response.status_code == 200, response.text
    with api.as_user(api.peer):
        assert paths(workspace(api, peer))["src/demo/Main.java"]["content"] == "package demo; class Main {}"
    assert api.assignment.template_json == ASSIGNMENT_TEMPLATE


def test_claim_can_initialize_a_template_listed_children_first(workspace_api):
    api = workspace_api
    template = deepcopy(ASSIGNMENT_TEMPLATE)
    template["nodes"].reverse()
    api.assignment.template_json = template
    api.db.commit()
    own = claim_assignment(api)
    assert set(paths(workspace(api, own))) == {node["path"] for node in template["nodes"]}


def test_assignment_access_allows_owner_teacher_practice_but_keeps_student_work_read_only(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    file_id = paths(workspace(api, own))["src/demo/Main.java"]["id"]
    with api.as_user(api.teacher):
        state = workspace(api, own)
        assert state["read_only"] is True
        denied(save(api, own, [{"op": "update", "id": file_id, "content": "Teacher change"}]))
        teacher_project = claim_assignment(api)
        teacher_state = workspace(api, teacher_project)
        assert teacher_state["read_only"] is False
        teacher_file = paths(teacher_state)["src/demo/Main.java"]["id"]
        changed = save(api, teacher_project, [{"op": "update", "id": teacher_file, "content": "class Main {}"}])
        assert changed.status_code == 200, changed.text
        run = api.client.post(f"/api/projects/{teacher_project['id']}/runs", json={"expected_revision": 1, "idempotency_key": str(uuid4())})
        assert run.status_code == 202, run.text
    for stranger in (api.peer, api.outsider, api.other_teacher):
        with api.as_user(stranger):
            denied(api.client.get(f"/api/projects/{own['id']}/workspace"))
            denied(api.client.get(f"/api/projects/{teacher_project['id']}/workspace"))
    with api.as_user(api.outsider):
        denied(api.client.post(f"/api/assignments/{api.assignment.id}/project"))
    response = api.client.delete(f"/api/projects/{own['id']}")
    assert response.status_code in (400, 403, 409, 422), response.text


def test_removing_membership_revokes_access_but_retains_teacher_history(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    member = api.db.scalar(select(models.ClassMember).where(
        models.ClassMember.class_id == api.classroom.id,
        models.ClassMember.student_id == api.student.id,
    ))
    member.active = False
    api.db.commit()
    denied(api.client.get(f"/api/projects/{own['id']}/workspace"))
    denied(api.client.post(f"/api/assignments/{api.assignment.id}/project"))
    with api.as_user(api.teacher):
        assert workspace(api, own)["project"]["id"] == own["id"]


@pytest.mark.parametrize("archived_resource", ["assignment", "classroom"])
def test_archived_work_is_read_only_and_cannot_be_newly_claimed(workspace_api, archived_resource):
    api = workspace_api
    own = claim_assignment(api)
    file_id = paths(workspace(api, own))["src/demo/Main.java"]["id"]
    getattr(api, archived_resource).archived_at = models.utcnow()
    api.db.commit()
    assert workspace(api, own)["read_only"] is True
    denied(save(api, own, [{"op": "update", "id": file_id, "content": "late change"}]))
    assert claim_assignment(api)["id"] == own["id"]
    with api.as_user(api.peer):
        response = api.client.post(f"/api/assignments/{api.assignment.id}/project")
        assert response.status_code in (403, 409), response.text


def test_batch_save_increments_once_and_old_revision_cannot_overwrite(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    state = workspace(api, own)
    source_id = paths(state)["src"]["id"]
    file_id = paths(state)["src/demo/Main.java"]["id"]
    response = save(api, own, [
        {"op": "update", "id": file_id, "content": "new code"},
        {"op": "create", "id": new_id(), "parent_id": source_id, "name": "resources", "kind": "directory"},
        {"op": "configure", "source_root": "src", "main_class": "demo.Other"},
    ])
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["project"]["revision"] == own["revision"] + 1
    assert saved["project"]["started_at"] is not None
    conflict = save(api, own, [{"op": "update", "id": file_id, "content": "stale code"}])
    assert conflict.status_code == 409, conflict.text
    latest = workspace(api, own)
    assert paths(latest)["src/demo/Main.java"]["content"] == "new code"
    assert latest["project"]["revision"] == saved["project"]["revision"]


def test_noop_save_does_not_start_student_or_increment_revision(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    file = paths(workspace(api, own))["src/demo/Main.java"]
    response = save(api, own, [{"op": "update", "id": file["id"], "content": file["content"]}])
    assert response.status_code == 200, response.text
    assert response.json()["project"]["revision"] == own["revision"]
    assert response.json()["project"]["started_at"] is None


def test_invalid_later_operation_rolls_back_entire_batch(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    before = workspace(api, own)
    file_id = paths(before)["src/demo/Main.java"]["id"]
    response = save(api, own, [
        {"op": "update", "id": file_id, "content": "must not survive"},
        {"op": "create", "id": new_id(), "parent_id": None, "name": "src", "kind": "directory"},
    ])
    assert response.status_code in (409, 422), response.text
    after = workspace(api, own)
    assert paths(after) == paths(before)
    assert after["project"]["revision"] == before["project"]["revision"]
    assert after["project"]["started_at"] is None


@pytest.mark.parametrize("operation", [
    {"op": [], "id": "00000000-0000-0000-0000-000000000001"},
    {"op": {}, "id": "00000000-0000-0000-0000-000000000001"},
    {"op": "create", "id": "00000000-0000-0000-0000-000000000001", "parent_id": None, "name": "bad", "kind": {}},
])
def test_malformed_operation_fields_return_validation_errors(workspace_api, operation):
    api = workspace_api
    own = claim_assignment(api)
    before = workspace(api, own)
    response = save(api, own, [operation])
    assert response.status_code == 422, response.text
    assert paths(workspace(api, own)) == paths(before)


def test_response_loss_replay_returns_original_save_without_reapplying(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    mutation_id = new_id()
    operations = [{"op": "create", "id": new_id(), "parent_id": None, "name": "notes.txt", "kind": "file", "content": "hello"}]
    first = save(api, own, operations, mutation_id=mutation_id)
    assert first.status_code == 200, first.text
    retry = save(api, own, operations, mutation_id=mutation_id)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    assert workspace(api, own)["project"]["revision"] == own["revision"] + 1
    different = save(api, own, [{**operations[0], "content": "different"}], mutation_id=mutation_id)
    assert different.status_code == 409, different.text
    assert paths(workspace(api, own))["notes.txt"]["content"] == "hello"


def test_an_old_mutation_retry_cannot_undo_a_later_successful_save(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    file_id = paths(workspace(api, own))["src/demo/Main.java"]["id"]
    mutation_id = new_id()
    operations = [{"op": "update", "id": file_id, "content": "first"}]
    first = save(api, own, operations, mutation_id=mutation_id)
    assert first.status_code == 200, first.text
    second = save(api, first.json()["project"], [
        {"op": "update", "id": file_id, "content": "second"},
    ], mutation_id=new_id())
    assert second.status_code == 200, second.text
    assert second.json()["project"]["started_at"] == first.json()["project"]["started_at"]
    retry = save(api, own, operations, mutation_id=mutation_id)
    assert retry.status_code == 409, retry.text
    assert paths(workspace(api, own))["src/demo/Main.java"]["content"] == "second"


def test_response_loss_retry_after_archive_recovers_without_a_new_write(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    file_id = paths(workspace(api, own))["src/demo/Main.java"]["id"]
    mutation_id = new_id()
    operations = [{"op": "update", "id": file_id, "content": "already saved"}]
    accepted = save(api, own, operations, mutation_id=mutation_id)
    assert accepted.status_code == 200, accepted.text
    api.assignment.archived_at = models.utcnow()
    api.db.commit()
    recovered = save(api, own, operations, mutation_id=mutation_id)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["project"]["revision"] == accepted.json()["project"]["revision"]
    assert recovered.json()["read_only"] is True
    denied(save(api, recovered.json()["project"], operations, mutation_id=new_id()))


@pytest.mark.parametrize("operation", ["update", "delete", "move", "create"])
def test_foreign_node_identifiers_cannot_change_either_project(workspace_api, operation):
    api = workspace_api
    own = claim_assignment(api)
    other = create_practice(api, "Other project of same owner")
    own_before = workspace(api, own)
    other_before = workspace(api, other)
    foreign_file = next(node for node in other_before["nodes"] if node["kind"] == "file")
    foreign_dir = next(node for node in other_before["nodes"] if node["kind"] == "directory")
    if operation == "update":
        op = {"op": "update", "id": foreign_file["id"], "content": "wrong project"}
    elif operation == "delete":
        op = {"op": "delete", "id": foreign_file["id"]}
    elif operation == "move":
        own_file = paths(own_before)["src/demo/Main.java"]
        op = {"op": "move", "id": own_file["id"], "parent_id": foreign_dir["id"], "name": "Main.java"}
    else:
        op = {"op": "create", "id": new_id(), "parent_id": foreign_dir["id"], "name": "Injected.java", "kind": "file", "content": ""}
    response = save(api, own, [op])
    assert response.status_code in (403, 404, 422), response.text
    assert paths(workspace(api, own)) == paths(own_before)
    assert paths(workspace(api, other)) == paths(other_before)


def test_directory_cannot_move_into_itself_or_its_descendant(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    before = workspace(api, own)
    src = paths(before)["src"]
    demo = paths(before)["src/demo"]
    for destination in (src, demo):
        response = save(api, own, [{"op": "move", "id": src["id"], "parent_id": destination["id"], "name": "src"}])
        assert response.status_code == 422, response.text
        assert paths(workspace(api, own)) == paths(before)


def test_moving_subtree_validates_depth_of_every_descendant(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    parent_id = None
    operations = []
    names = []
    for index in range(8):
        node_id = new_id()
        name = f"level-{index}"
        names.append(name)
        operations.append({"op": "create", "id": node_id, "parent_id": parent_id, "name": name, "kind": "directory"})
        parent_id = node_id
    created = save(api, own, operations)
    assert created.status_code == 200, created.text
    before = created.json()
    src = paths(before)["src"]
    response = save(api, before["project"], [
        {"op": "move", "id": src["id"], "parent_id": parent_id, "name": "src"},
        {"op": "configure", "source_root": "/".join([*names, "src"]), "main_class": "demo.Main"},
    ])
    assert response.status_code == 422, response.text
    assert paths(workspace(api, own)) == paths(before)
    assert workspace(api, own)["project"]["revision"] == before["project"]["revision"]


def test_a_file_cannot_be_used_as_a_parent_directory(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    before = workspace(api, own)
    file_id = paths(before)["src/demo/Main.java"]["id"]
    response = save(api, own, [{
        "op": "create", "id": new_id(), "parent_id": file_id,
        "name": "nested.txt", "kind": "file", "content": "invalid",
    }])
    assert response.status_code == 422, response.text
    assert paths(workspace(api, own)) == paths(before)


def test_database_also_rejects_duplicate_root_names(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    api.db.add(models.Node(
        id=new_id(), project_id=own["id"], parent_id=None, name="src", kind="directory", content=None,
    ))
    with pytest.raises(IntegrityError):
        api.db.commit()
    api.db.rollback()
    assert set(paths(workspace(api, own))) == {node["path"] for node in ASSIGNMENT_TEMPLATE["nodes"]}


def test_database_also_rejects_cross_project_parent_relationships(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    other = create_practice(api)
    foreign_parent = next(node for node in workspace(api, other)["nodes"] if node["kind"] == "directory")
    api.db.add(models.Node(
        id=new_id(), project_id=own["id"], parent_id=foreign_parent["id"],
        name="foreign-child", kind="directory", content=None,
    ))
    with pytest.raises(IntegrityError):
        api.db.commit()
    api.db.rollback()
    assert set(paths(workspace(api, own))) == {node["path"] for node in ASSIGNMENT_TEMPLATE["nodes"]}


def test_source_directory_rename_requires_configuration_in_same_batch(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    before = workspace(api, own)
    src = paths(before)["src"]
    rename = {"op": "move", "id": src["id"], "parent_id": None, "name": "source"}
    invalid = save(api, own, [rename])
    assert invalid.status_code == 422, invalid.text
    assert paths(workspace(api, own)) == paths(before)
    valid = save(api, own, [rename, {"op": "configure", "source_root": "source", "main_class": "demo.Main"}])
    assert valid.status_code == 200, valid.text
    assert "source/demo/Main.java" in paths(valid.json())
    assert valid.json()["project"]["source_root"] == "source"
    assert valid.json()["project"]["revision"] == own["revision"] + 1


def test_batch_can_swap_sibling_names_without_transient_unique_collisions(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    parent_id = paths(workspace(api, own))["src/demo"]["id"]
    first_id, second_id = new_id(), new_id()
    created = save(api, own, [
        {"op": "create", "id": first_id, "parent_id": parent_id, "name": "First.java", "kind": "file", "content": "first content"},
        {"op": "create", "id": second_id, "parent_id": parent_id, "name": "Second.java", "kind": "file", "content": "second content"},
    ])
    assert created.status_code == 200, created.text
    response = save(api, created.json()["project"], [
        {"op": "move", "id": first_id, "parent_id": parent_id, "name": "Second.java"},
        {"op": "move", "id": second_id, "parent_id": parent_id, "name": "First.java"},
    ])
    assert response.status_code == 200, response.text
    swapped = paths(workspace(api, own))
    assert swapped["src/demo/First.java"]["id"] == second_id
    assert swapped["src/demo/First.java"]["content"] == "second content"
    assert swapped["src/demo/Second.java"]["id"] == first_id
    assert swapped["src/demo/Second.java"]["content"] == "first content"
    assert response.json()["project"]["revision"] == created.json()["project"]["revision"] + 1


def test_recursive_delete_removes_descendants_and_preserves_other_nodes(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    before = workspace(api, own)
    demo_id = paths(before)["src/demo"]["id"]
    response = save(api, own, [{"op": "delete", "id": demo_id}])
    assert response.status_code == 200, response.text
    assert set(paths(response.json())) == {"src", "empty"}
    assert set(paths(workspace(api, own))) == {"src", "empty"}


def test_snapshot_preserves_empty_directories_multifile_content_and_revision(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    state = workspace(api, own)
    demo_id = paths(state)["src/demo"]["id"]
    response = save(api, own, [
        {"op": "create", "id": new_id(), "parent_id": demo_id, "name": "Student.java", "kind": "file", "content": "package demo; class Student {}"},
        {"op": "create", "id": new_id(), "parent_id": demo_id, "name": "message.txt", "kind": "file", "content": "你好\n"},
    ])
    assert response.status_code == 200, response.text
    project = api.db.get(models.Project, own["id"])
    snapshot = make_snapshot(api.db, project)
    frozen = deepcopy(snapshot)
    assert snapshot["schema_version"] == 1
    assert snapshot["revision"] == response.json()["project"]["revision"]
    assert snapshot["source_root"] == "src"
    assert snapshot["main_class"] == "demo.Main"
    assert snapshot["toolchain"] == "java17"
    by_path = {node["path"]: node for node in snapshot["nodes"]}
    assert by_path["empty"]["kind"] == "directory"
    assert by_path["src/demo/Student.java"]["content"] == "package demo; class Student {}"
    assert by_path["src/demo/message.txt"]["content"] == "你好\n"
    main_id = paths(response.json())["src/demo/Main.java"]["id"]
    changed = save(api, response.json()["project"], [{"op": "update", "id": main_id, "content": "after snapshot"}])
    assert changed.status_code == 200, changed.text
    assert snapshot == frozen


def test_help_lifecycle_and_role_boundaries(workspace_api):
    api = workspace_api
    own = claim_assignment(api)
    endpoint = f"/api/projects/{own['id']}/help"
    denied(api.client.put(endpoint, json={"action": "resolve"}))
    requested = api.client.put(endpoint, json={"action": "request"})
    assert requested.status_code == 200, requested.text
    assert requested.json()["help_requested_at"] is not None
    assert requested.json()["help_resolved_at"] is None
    with api.as_user(api.peer):
        denied(api.client.put(endpoint, json={"action": "cancel"}))
    with api.as_user(api.other_teacher):
        denied(api.client.put(endpoint, json={"action": "resolve"}))
    with api.as_user(api.teacher):
        denied(api.client.put(endpoint, json={"action": "request"}))
        resolved = api.client.put(endpoint, json={"action": "resolve"})
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["help_resolved_at"] is not None
    requested_again = api.client.put(endpoint, json={"action": "request"})
    assert requested_again.status_code == 200, requested_again.text
    assert requested_again.json()["help_resolved_at"] is None
    cancelled = api.client.put(endpoint, json={"action": "cancel"})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["help_requested_at"] is None
    practice = create_practice(api)
    invalid = api.client.put(f"/api/projects/{practice['id']}/help", json={"action": "request"})
    assert invalid.status_code in (400, 403, 422), invalid.text
