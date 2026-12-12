"""Validate the complete tree before accepting templates or building snapshots."""

from copy import deepcopy

import pytest
from fastapi import HTTPException

from app.services.workspace import validate_template


def template_with(*extra_nodes):
    return {
        "source_root": "src",
        "main_class": "demo.Main",
        "nodes": [
            {"path": "src", "kind": "directory"},
            {"path": "src/demo", "kind": "directory"},
            {
                "path": "src/demo/Main.java",
                "kind": "file",
                "content": "package demo; public class Main {}",
            },
            *deepcopy(extra_nodes),
        ],
    }


def assert_invalid(template):
    with pytest.raises(HTTPException) as caught:
        validate_template(template)
    assert caught.value.status_code == 422


def test_accepts_multifile_package_empty_directory_and_unicode_text():
    template = template_with(
        {"path": "src/demo/Student.java", "kind": "file", "content": "学生"},
        {"path": "src/resources", "kind": "directory"},
        {"path": "README.md", "kind": "file", "content": "说明\n"},
    )
    before = deepcopy(template)
    validate_template(template)
    assert template == before, "Validation must not rewrite the teacher's template."


def test_root_source_directory_is_supported():
    validate_template(
        {
            "source_root": ".",
            "main_class": "Main",
            "nodes": [{"path": "Main.java", "kind": "file", "content": "class Main {}"}],
        }
    )


def test_template_nodes_need_not_be_listed_parent_first():
    template = template_with()
    template["nodes"].reverse()
    validate_template(template)


@pytest.mark.parametrize(
    "path",
    [
        "../Main.java",
        "/Main.java",
        "src/../Main.java",
        "src/./Main.java",
        "src//Main.java",
        "src\\Main.java",
        "src/bad\x00.java",
        "src/bad\n.java",
        "src/bad\x7f.java",
        "src/" + "a" * 101,
        "compile",
        "run",
    ],
)
def test_rejects_unsafe_or_reserved_paths(path):
    assert_invalid(template_with({"path": path, "kind": "file", "content": ""}))


@pytest.mark.parametrize(
    "extra_nodes",
    [
        [{"path": "src/demo/Main.java", "kind": "file", "content": "duplicate"}],
        [{"path": "src/demo", "kind": "file", "content": "duplicate directory"}],
        [{"path": "missing/Child.java", "kind": "file", "content": "missing parent"}],
        [{"path": "src/demo/Main.java/Child.java", "kind": "file", "content": "file parent"}],
        [{"path": "src/link", "kind": "symlink", "content": "outside"}],
    ],
)
def test_rejects_inconsistent_tree(extra_nodes):
    assert_invalid(template_with(*extra_nodes))


@pytest.mark.parametrize("kind", [[], {}, None, 1])
def test_malformed_node_kind_is_a_validation_error(kind):
    assert_invalid(template_with({"path": "src/bad", "kind": kind}))


@pytest.mark.parametrize("source_root", ["missing", "src/demo/Main.java", "../src", "/src"])
def test_source_root_must_identify_a_safe_existing_directory(source_root):
    template = template_with()
    template["source_root"] = source_root
    assert_invalid(template)


@pytest.mark.parametrize("main_class", ["", "demo.Main;whoami", "demo/Main", "demo..Main", "1Main"])
def test_main_class_must_be_a_java_qualified_name(main_class):
    template = template_with()
    template["main_class"] = main_class
    assert_invalid(template)


def test_rejects_tree_beyond_maximum_depth():
    nodes = [
        {"path": "/".join(["src", *[f"d{i}" for i in range(depth)]]), "kind": "directory"}
        for depth in range(1, 11)
    ]
    assert_invalid(template_with(*nodes))


def test_rejects_too_many_nodes_including_directories():
    nodes = [{"path": f"src/empty-{index}", "kind": "directory"} for index in range(198)]
    assert_invalid(template_with(*nodes))


def test_file_limit_counts_utf8_bytes_not_characters():
    assert_invalid(template_with({"path": "src/large.txt", "kind": "file", "content": "学" * 90_000}))


def test_total_project_limit_applies_across_individually_valid_files():
    nodes = [
        {"path": f"src/part-{index}.txt", "kind": "file", "content": "x" * 250_000}
        for index in range(9)
    ]
    assert_invalid(template_with(*nodes))
