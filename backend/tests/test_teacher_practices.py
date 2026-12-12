"""Real HTTP authorization for classroom inspection of saved personal work."""
# ruff: noqa: F811 -- pytest injects the imported fixture by its name.
from uuid import uuid4

from test_auth_teaching import create_assignment, site  # noqa: F401


def practice(client, name):
    response = client.post('/api/projects', json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def test_teacher_reads_personal_workspace_and_runs_but_cannot_change_or_execute(site):
    student = site["login"]("student1")
    teacher, stranger, peer = site["login"](), site["login"]("teacher2"), site["login"]("student2")
    teacher_project = practice(teacher, "教师课堂演示")
    teacher_url = f'/api/projects/{teacher_project["id"]}'
    teacher_state = teacher.get(f'{teacher_url}/workspace').json()
    assert teacher_state['read_only'] is False
    teacher_node = next(n for n in teacher_state['nodes'] if n['kind'] == 'file')
    teacher_saved = teacher.patch(f'{teacher_url}/workspace', json={
        "expected_revision": 0, "operations": [{"op": "update", "id": teacher_node['id'], "content": "class Demo {}"}],
    })
    assert teacher_saved.status_code == 200, teacher_saved.text
    reopened_teacher = site["login"]().get(f'{teacher_url}/workspace')
    assert reopened_teacher.status_code == 200, reopened_teacher.text
    assert reopened_teacher.json()['project']['revision'] == 1
    assert reopened_teacher.json()['read_only'] is False
    assert next(n for n in reopened_teacher.json()['nodes'] if n['id'] == teacher_node['id'])['content'] == "class Demo {}"
    teacher_run = teacher.post(f'{teacher_url}/runs', json={"expected_revision": 1, "idempotency_key": str(uuid4())})
    assert teacher_run.status_code == 202, teacher_run.text
    project = practice(student, "课堂自由练习")
    url = f'/api/projects/{project["id"]}'
    workspace = student.get(f'{url}/workspace').json()
    node = next(n for n in workspace['nodes'] if n['kind'] == 'file')
    saved = student.patch(f'{url}/workspace', json={
        "expected_revision": 0, "operations": [{"op": "update", "id": node['id'], "content": "// saved student draft"}],
    })
    assert saved.status_code == 200, saved.text
    reopened_student = site["login"]("student1").get(f'{url}/workspace')
    assert reopened_student.status_code == 200, reopened_student.text
    assert reopened_student.json()['project']['revision'] == 1
    assert reopened_student.json()['read_only'] is False
    assert next(n for n in reopened_student.json()['nodes'] if n['id'] == node['id'])['content'] == "// saved student draft"
    state = teacher.get(f'{url}/workspace')
    assert state.status_code == 200 and state.json()['read_only'] is True
    assert any(n['content'] == '// saved student draft' for n in state.json()['nodes'])
    accepted = student.post(f'{url}/runs', json={"expected_revision": 1, "idempotency_key": str(uuid4())})
    assert accepted.status_code == 202, accepted.text
    run_url = f'/api/runs/{accepted.json()["id"]}'
    assert teacher.get(run_url).status_code == 200
    assert teacher.get(f'{url}/runs').json()[0]['id'] == accepted.json()['id']
    for client in (stranger, peer):
        for path in (url, f'{url}/workspace', f'{url}/runs', run_url):
            assert client.get(path).status_code == 404, path
    for response in (
        teacher.patch(url, json={"name": "Changed"}), teacher.delete(url),
        teacher.patch(f'{url}/workspace', json={"expected_revision": 1, "operations": [{"op": "update", "id": node['id'], "content": "unauthorized"}]}),
        teacher.post(f'{url}/runs', json={"expected_revision": 1, "idempotency_key": str(uuid4())}),
    ):
        assert response.status_code == 403, response.text
    assert student.get(f'{url}/workspace').json()['project']['revision'] == 1
    assert project['id'] in {p['id'] for p in teacher.get('/api/projects').json()}


def test_class_project_list_filters_and_excludes_deleted_and_other_class_work(site):
    teacher, student, peer = site['login'](), site['login']('student1'), site['login']('student2')
    own, peer_project = practice(student, 'Alpha 100%'), practice(peer, 'Beta')
    removed = practice(student, 'Deleted')
    assert student.delete(f'/api/projects/{removed["id"]}').status_code == 204
    assignment = create_assignment(site)
    assigned = student.post(f'/api/assignments/{assignment["id"]}/project').json()
    other_class = teacher.post('/api/classes', json={"name": "Other class"}).json()
    teacher.post(f'/api/classes/{other_class["id"]}/students', json={"username": "student1"})
    other_assignment = teacher.post(f'/api/classes/{other_class["id"]}/assignments', json={"title": "Other class draft"}).json()
    teacher.post(f'/api/assignments/{other_assignment["id"]}/publish')
    other_project = student.post(f'/api/assignments/{other_assignment["id"]}/project').json()
    endpoint = f'/api/classes/{site["class_id"]}/projects'
    rows = teacher.get(endpoint).json()
    assert {p['id'] for p in rows} == {own['id'], peer_project['id'], assigned['id']}
    assert other_project['id'] not in {p['id'] for p in rows}
    assert all(p['read_only'] for p in rows)
    assert all('password_hash' not in p['student'] for p in rows)
    assert {p['id'] for p in teacher.get(endpoint, params={'kind': 'personal'}).json()} == {own['id'], peer_project['id']}
    assert [p['id'] for p in teacher.get(endpoint, params={'kind': 'assignment'}).json()] == [assigned['id']]
    assert {p['id'] for p in teacher.get(endpoint, params={'student_id': site['users']['student1']}).json()} == {own['id'], assigned['id']}
    assert [p['id'] for p in teacher.get(endpoint, params={'q': '100%'}).json()] == [own['id']]
    assert len(teacher.get(endpoint, params={'q': 'STUDENT1'}).json()) == 2
    pages = [teacher.get(endpoint, params={'limit': 1, 'offset': offset}).json()[0]['id'] for offset in range(3)]
    assert len(set(pages)) == 3
    assert teacher.get(endpoint, params={'student_id': str(uuid4())}).status_code == 404
    assert site['login']('teacher2').get(endpoint).status_code == 404
    assert student.get(endpoint).status_code == 403


def test_personal_access_is_revoked_after_last_teaching_membership_is_removed(site):
    teacher, other_teacher, student = site['login'](), site['login']('teacher2'), site['login']('student1')
    project = practice(student, 'Membership-bound practice')
    url = f'/api/projects/{project["id"]}/workspace'
    second_class = teacher.post('/api/classes', json={"name": "Same teacher"}).json()
    third_class = other_teacher.post('/api/classes', json={"name": "Different teacher"}).json()
    for client, classroom in ((teacher, second_class), (other_teacher, third_class)):
        assert client.post(f'/api/classes/{classroom["id"]}/students', json={"username": "student1"}).status_code == 201
        assert client.get(url).status_code == 200
    sid = site['users']['student1']
    teacher.delete(f'/api/classes/{site["class_id"]}/students/{sid}')
    assert teacher.get(url).status_code == 200
    teacher.delete(f'/api/classes/{second_class["id"]}/students/{sid}')
    assert teacher.get(url).status_code == 404
    assert project['id'] not in {p['id'] for p in teacher.get('/api/projects').json()}
    assert other_teacher.get(url).status_code == 200
    assert student.get(url).status_code == 200
    other_teacher.delete(f'/api/classes/{third_class["id"]}/students/{sid}')
    assert other_teacher.get(url).status_code == 404
    assert student.get(url).status_code == 200
