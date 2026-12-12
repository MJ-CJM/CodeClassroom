"""Real request boundaries, publication lifecycle and independent student copies."""

# ruff: noqa: F811
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest

from test_auth_teaching import site  # noqa: F401


def create(site, **updates):
    body = {"title": "课堂提示", "body": "先思考边界，再写循环。", "status": "published", **updates}
    response = site["login"]().post(f"/api/classes/{site['class_id']}/materials", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def update_body(item, **updates):
    return {k: item[k] for k in ("title", "kind", "body", "files", "source_root", "main_class", "pinned")} | {
        "status": "published" if item["published_at"] else "draft",
        "expected_revision": item["revision"],
        **updates,
    }


def code(site, **updates):
    return create(
        site,
        kind="code",
        title="多文件 Java 案例",
        files=[
            {
                "path": "src/demo/Main.java",
                "content": "package demo; public class Main { public static void main(String[] args) { System.out.println(Helper.message()); } }",
            },
            {
                "path": "src/demo/Helper.java",
                "content": 'package demo; class Helper { static String message() { return "课堂案例"; } }',
            },
            {"path": "src/message.txt", "content": "中文资源\n"},
        ],
        main_class="demo.Main",
        **updates,
    )


def test_draft_publish_unread_receipts_update_and_withdraw(site):
    teacher = site["login"]()
    student = site["login"]("student1")
    item = create(site, status="draft")
    url = f"/api/materials/{item['id']}"
    listing = f"/api/classes/{site['class_id']}/materials"
    assert student.get(listing).json() == []
    assert student.get(url).status_code == 404
    item = teacher.put(url, json=update_body(item, status="published")).json()
    assert student.get("/api/materials/unread").json() == [{"class_id": site["class_id"], "unread_count": 1}]
    assert student.get(url).json()["unread"] is True  # GET does not create a receipt.
    assert teacher.get(url).json()["read_count"] == 0
    for _ in range(2):
        assert student.post(url + "/read", json={"expected_revision": item["revision"]}).status_code == 204
    assert student.get("/api/materials/unread").json() == []
    assert teacher.get(url).json()["read_count"] == 1
    newer = teacher.put(url, json=update_body(item, body="更新后的提示")).json()
    assert student.post(url + "/read", json={"expected_revision": item["revision"]}).status_code == 409
    assert teacher.put(url, json=update_body(item, body="过期覆盖")).status_code == 409
    assert student.get(url).json()["unread"] is True
    assert teacher.get(url).json()["read_count"] == 0
    assert teacher.put(url, json=update_body(newer, status="draft")).status_code == 200
    assert student.get(url).status_code == 404
    assert student.get(url + "/download").status_code == 404
    assert student.post(url + "/read", json={"expected_revision": newer["revision"]}).status_code == 404
    assert student.get("/api/materials/unread").json() == []


def test_scope_mutations_and_removed_membership(site):
    item = code(site)
    url = f"/api/materials/{item['id']}"
    teacher = site["login"]()
    stranger = site["login"]("teacher2")
    student = site["login"]("student1")
    other = stranger.post("/api/classes", json={"name": "另一个课堂"}).json()
    assert (
        stranger.post(f"/api/classes/{other['id']}/students", json={"username": "student2"}).status_code
        == 201
    )
    outside = stranger.post(
        f"/api/classes/{other['id']}/materials",
        json={"title": "别班资料", "body": "private", "status": "published"},
    ).json()
    assert student.get(f"/api/materials/{outside['id']}").status_code == 404
    assert len(student.get("/api/materials/unread").json()) == 1
    assert stranger.get(f"/api/classes/{site['class_id']}/materials").status_code == 404
    for path in (url, url + "/download"):
        assert stranger.get(path).status_code == 404
    assert stranger.put(url, json=update_body(item)).status_code == 404
    assert student.put(url, json=update_body(item)).status_code == 403
    assert (
        student.post(f"/api/classes/{site['class_id']}/materials", json={"title": "偷发资料"}).status_code
        == 403
    )
    assert teacher.post(url + "/practice", json={"expected_revision": 1}).status_code == 403
    assert (
        teacher.delete(f"/api/classes/{site['class_id']}/students/{site['users']['student1']}").status_code
        == 204
    )
    for path in (url, url + "/download", f"/api/classes/{site['class_id']}/materials"):
        assert student.get(path).status_code == 404
    for suffix in ("/read", "/practice"):
        assert student.post(url + suffix, json={"expected_revision": 1}).status_code == 404
    assert student.get("/api/materials/unread").json() == []


def test_practice_copies_are_per_student_and_revision_never_overwrite_saved_work(site):
    item = code(site)
    teacher = site["login"]()
    student = site["login"]("student1")
    peer = site["login"]("student2")
    url = f"/api/materials/{item['id']}"
    body = {"expected_revision": item["revision"]}
    own = student.post(url + "/practice", json=body).json()
    assert own["assignment_id"] is None and own["main_class"] == "demo.Main"
    assert student.post(url + "/practice", json=body).json()["id"] == own["id"]
    other = peer.post(url + "/practice", json=body).json()
    assert other["id"] != own["id"]
    workspace = student.get(f"/api/projects/{own['id']}/workspace").json()
    file = next(n for n in workspace["nodes"] if n["name"] == "Helper.java")
    assert (
        student.patch(
            f"/api/projects/{own['id']}/workspace",
            json={
                "expected_revision": 0,
                "operations": [{"op": "update", "id": file["id"], "content": "// student's own draft"}],
            },
        ).status_code
        == 200
    )
    assert student.post(url + "/practice", json=body).json()["revision"] == 1
    assert peer.get(f"/api/projects/{own['id']}/workspace").status_code == 404
    newer = teacher.put(url, json=update_body(item, body="第二版说明")).json()
    assert student.post(url + "/practice", json=body).status_code == 409
    copied = student.post(url + "/practice", json={"expected_revision": newer["revision"]}).json()
    assert copied["id"] not in {own["id"], other["id"]}
    saved = student.get(f"/api/projects/{own['id']}/workspace").json()
    assert any(n["content"] == "// student's own draft" for n in saved["nodes"])
    teacher.put(url, json=update_body(newer, status="draft"))
    assert student.get(f"/api/projects/{own['id']}/workspace").status_code == 200
    assert student.post(url + "/practice", json={"expected_revision": newer["revision"]}).status_code == 404


def test_archive_blocks_broadcasts_and_copies_but_preserves_read_and_download(site):
    item = code(site)
    teacher = site["login"]()
    student = site["login"]("student1")
    url = f"/api/materials/{item['id']}"
    assert teacher.patch(f"/api/classes/{site['class_id']}", json={"archived": True}).status_code == 200
    assert (
        teacher.post(f"/api/classes/{site['class_id']}/materials", json={"title": "new"}).status_code == 403
    )
    assert teacher.put(url, json=update_body(item)).status_code == 403
    assert student.post(url + "/practice", json={"expected_revision": item["revision"]}).status_code == 403
    assert student.get(url).status_code == 200
    assert student.post(url + "/read", json={"expected_revision": item["revision"]}).status_code == 204
    assert student.get(url + "/download").status_code == 200


def test_zip_download_exact_paths_and_utf8_content(site):
    item = code(site)
    student = site["login"]("student1")
    response = student.get(f"/api/materials/{item['id']}/download")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers["content-disposition"]
    with ZipFile(BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {f["path"] for f in item["files"]}
        for file in item["files"]:
            assert archive.read(file["path"]).decode() == file["content"]


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "  "},
        {"body": "", "status": "published"},
        {"kind": "code", "files": []},
        {"body": "bad\u0000text"},
        {"files": [{"path": "../escape.txt", "content": "bad"}]},
        {"files": [{"path": "/etc/passwd", "content": "bad"}]},
        {"files": [{"path": "src\\Main.java", "content": "bad"}]},
        {"files": [{"path": "src/Main.java", "content": "x" * (256 * 1024 + 1)}]},
        {"files": [{"path": "src/Main.java", "content": "x"}, {"path": "src/Main.java", "content": "y"}]},
        {"files": [{"path": "src", "content": "file cannot be a directory"}]},
        {"files": [{"path": "compile/platform.py", "content": "bad"}]},
        {"files": [{"path": f"file{i}.txt", "content": ""} for i in range(51)]},
        {"files": [{"path": f"file{i}.txt", "content": "x" * (256 * 1024)} for i in range(9)]},
        {
            "kind": "code",
            "source_root": "src",
            "files": [{"path": "elsewhere/Main.java", "content": "// outside source"}],
        },
    ],
)
def test_invalid_content_is_rejected_atomically(site, bad):
    teacher = site["login"]()
    endpoint = f"/api/classes/{site['class_id']}/materials"
    result = teacher.post(
        endpoint, json={"title": "Invalid material", "body": "text", "status": "published", **bad}
    )
    assert result.status_code == 422, result.text
    assert teacher.get(endpoint).json() == []


def test_literal_search_filters_pinned_order_and_pagination(site):
    first = create(site, title="100% literal _ tip")
    pinned = create(site, kind="note", title="置顶笔记", pinned=True)
    create(site, title="ordinary tip")
    student = site["login"]("student1")
    endpoint = f"/api/classes/{site['class_id']}/materials"
    assert student.get(endpoint).json()[0]["id"] == pinned["id"]
    assert [x["id"] for x in student.get(endpoint, params={"q": "100%"}).json()] == [first["id"]]
    assert [x["id"] for x in student.get(endpoint, params={"kind": "note"}).json()] == [pinned["id"]]
    assert (
        len({student.get(endpoint, params={"limit": 1, "offset": i}).json()[0]["id"] for i in range(3)}) == 3
    )
    assert student.get("/api/materials/" + str(uuid4())).status_code == 404


def test_postgresql_concurrent_edit_copy_and_read_are_serialized(site):
    if site["engine"].dialect.name != "postgresql":
        pytest.skip("PostgreSQL row locks required")
    item = code(site)
    teacher = site["login"]()
    student = site["login"]("student1")
    url = f"/api/materials/{item['id']}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda n: teacher.put(url, json=update_body(item, body=f"edit {n}")), range(2))
        )
    assert sorted(r.status_code for r in results) == [200, 409]
    current = teacher.get(url).json()
    body = {"expected_revision": current["revision"]}
    with ThreadPoolExecutor(max_workers=3) as pool:
        copies = list(pool.map(lambda _: student.post(url + "/practice", json=body), range(3)))
    assert all(r.status_code == 201 for r in copies)
    assert len({r.json()["id"] for r in copies}) == 1
    with ThreadPoolExecutor(max_workers=3) as pool:
        reads = list(pool.map(lambda _: student.post(url + "/read", json=body), range(3)))
    assert all(r.status_code == 204 for r in reads)
    assert teacher.get(url).json()["read_count"] == 1
