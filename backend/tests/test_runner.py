"""Adapter/packaging tests only: these do not certify a real execution sandbox."""

import base64
import io
import json
import shlex
import stat
import zipfile

import httpx
import pytest

from app.config import Settings
from app.services.runner import (
    DisabledRunner,
    DispatchUncertain,
    ExecutionPolicy,
    InvalidProject,
    Judge0Runner,
    RunnerDisabled,
    RunnerError,
    RunnerTerminalError,
    build_bundle,
    make_runner,
)


def sample_snapshot():
    return {
        "schema_version": 1,
        "revision": 4,
        "toolchain": "java17",
        "source_root": "src",
        "main_class": "demo.Main",
        "nodes": [
            {"path": "src", "kind": "directory"},
            {"path": "src/demo", "kind": "directory"},
            {"path": "src/util", "kind": "directory"},
            {
                "path": "src/demo/Main.java",
                "kind": "file",
                "content": 'package demo; import util.Helper; public class Main { public static void main(String[] args) { System.out.println(Helper.greet(new Student("同学").name())); } }',
            },
            {
                "path": "src/demo/Student.java",
                "kind": "file",
                "content": "package demo; public record Student(String name) {}",
            },
            {
                "path": "src/util/Helper.java",
                "kind": "file",
                "content": 'package util; public final class Helper { public static String greet(String name) { return "你好，" + name; } }',
            },
            {"path": "src/demo/message.txt", "kind": "file", "content": "你好"},
        ],
    }


def enabled_settings():
    return Settings(
        runner_mode="judge0",
        runner_verified=True,
        runner_image_digest="sha256:" + "a" * 64,
        judge0_token="fake-test-token",
        judge0_url="http://isolated-runner.test",
    )


def safe_configuration():
    return {
        "version": "1.13.1",
        **{
            key: False
            for key in (
                "enable_network",
                "allow_enable_network",
                "enable_callbacks",
                "enable_compiler_options",
                "enable_command_line_arguments",
                "enable_per_process_and_thread_time_limit",
                "enable_per_process_and_thread_memory_limit",
                "allow_enable_per_process_and_thread_time_limit",
                "allow_enable_per_process_and_thread_memory_limit",
            )
        },
        "enable_additional_files": True,
        "max_cpu_time_limit": 15,
        "max_wall_time_limit": 15,
        "max_memory_limit": 524288,
        "max_max_processes_and_or_threads": 64,
        "max_max_file_size": 64,
    }


def test_bundle_is_deterministic_multifile_and_preserves_empty_directories():
    snapshot = sample_snapshot()
    snapshot["nodes"].append({"path": "empty", "kind": "directory"})
    first = build_bundle(snapshot)
    assert first == build_bundle(snapshot)
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        assert "empty/" in archive.namelist()
        assert archive.read("src/demo/message.txt").decode() == "你好"
        compile_text = archive.read("compile").decode()
        assert "./src/demo/Main.java" in compile_text and "./src/util/Helper.java" in compile_text
        assert "-proc:none" in compile_text
        assert "cp -- ./src/demo/message.txt .codeclassroom/classes/demo/message.txt" in compile_text
        assert "-Xmx256m" in archive.read("run").decode()
        for info in archive.infolist():
            assert not stat.S_ISLNK(info.external_attr >> 16)


@pytest.mark.parametrize(
    "path",
    [
        "../outside",
        "/absolute",
        "compile",
        "run",
        ".codeclassroom/pwn",
        "src/../run",
        "src//x",
        "src/a\\b",
        "src/new\nline",
        "src/\x00x",
    ],
)
def test_bundle_rejects_escape_and_reserved_paths(path):
    snapshot = sample_snapshot()
    snapshot["nodes"].append({"path": path, "kind": "file", "content": "bad"})
    with pytest.raises(RunnerError):
        build_bundle(snapshot)


def test_bundle_quotes_file_arguments_and_accepts_unicode_root_source():
    snapshot = {
        "toolchain": "java17",
        "source_root": ".",
        "main_class": "你好",
        "nodes": [
            {"path": "你好.java", "kind": "file", "content": "class 你好 {}"},
            {"path": "-Xplugin; $(bad).java", "kind": "file", "content": "class X {}"},
        ],
    }
    with zipfile.ZipFile(io.BytesIO(build_bundle(snapshot))) as archive:
        javac_line = archive.read("compile").decode().splitlines()[3]
        assert "./-Xplugin; $(bad).java" in shlex.split(javac_line)
        assert "./你好.java" in shlex.split(javac_line)


def test_disabled_is_default_and_verification_alone_does_not_enable():
    assert isinstance(make_runner(Settings()), DisabledRunner)
    assert isinstance(make_runner(Settings(runner_mode="judge0", runner_verified=True)), DisabledRunner)
    with pytest.raises(RunnerDisabled):
        Judge0Runner(Settings())


def test_real_adapter_protocol_uses_server_zip_and_fixed_budgets():
    calls = []

    def handle(request):
        calls.append(request)
        if request.url.path == "/about":
            return httpx.Response(200, json={"version": "1.13.1"})
        if request.url.path == "/config_info":
            return httpx.Response(200, json=safe_configuration())
        if request.method == "POST":
            body = json.loads(request.content)
            assert request.headers["X-Auth-Token"] == "fake-test-token"
            assert body["language_id"] == 89 and body["enable_network"] is False
            assert body["max_file_size"] == 32 and body["cpu_extra_time"] == 0
            assert "source_code" not in body and "expected_output" not in body
            assert base64.b64decode(body["stdin"]).decode() == "输入"
            assert request.url.params["wait"] == "false"
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(body["additional_files"]))) as archive:
                assert "compile" in archive.namelist()
            return httpx.Response(201, json={"token": "abc-123"})
        return httpx.Response(200, json={"status": {"id": 3}, "stdout": base64.b64encode(b"ok\n").decode()})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = Judge0Runner(enabled_settings(), client=client)
    assert adapter.submit(sample_snapshot(), "输入") == "abc-123"
    assert adapter.poll("abc-123")["stdout"] == "ok\n"
    assert len(calls) == 4


def test_adapter_rejects_unsafe_network_or_compile_configuration():
    config = safe_configuration()
    config["allow_enable_network"] = True
    adapter = Judge0Runner(
        enabled_settings(),
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=config))),
    )
    with pytest.raises(RunnerError):
        adapter.submit(sample_snapshot(), "")
    config["allow_enable_network"] = False
    config["max_max_file_size"] = 1024
    with pytest.raises(RunnerError):
        adapter.submit(sample_snapshot(), "")


def test_adapter_does_not_silently_change_frozen_policy():
    adapter = Judge0Runner(
        enabled_settings(),
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=safe_configuration()))
        ),
    )
    snapshot = sample_snapshot()
    snapshot["execution_policy"] = ExecutionPolicy(image_digest="sha256:" + "b" * 64).snapshot()
    with pytest.raises(RunnerError):
        adapter.submit(snapshot, "")


def test_lost_post_response_is_uncertain_and_output_breach_is_rejected():
    def handle(request):
        if request.url.path == "/about":
            return httpx.Response(200, json={"version": "1.13.1"})
        if request.url.path == "/config_info":
            return httpx.Response(200, json=safe_configuration())
        if request.method == "POST":
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(
            200, json={"status": {"id": 3}, "stdout": base64.b64encode(b"x" * 32769).decode()}
        )

    adapter = Judge0Runner(enabled_settings(), client=httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(DispatchUncertain):
        adapter.submit(sample_snapshot(), "")
    with pytest.raises(RunnerError):
        adapter.poll("known-token")


def test_empty_legal_project_has_student_diagnostic():
    with pytest.raises(InvalidProject, match="没有 Java 文件"):
        build_bundle({"toolchain": "java17", "source_root": ".", "main_class": "Main", "nodes": []})


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:2358",
        "http://127.0.0.1:2358",
        "http://[::1]:2358",
        "http://host.docker.internal:2358",
    ],
)
def test_adapter_rejects_obvious_business_host_execution(url):
    config = enabled_settings()
    config.judge0_url = url
    assert isinstance(make_runner(config), DisabledRunner)


def test_adapter_rejects_version_before_known_escape_patches():
    adapter = Judge0Runner(
        enabled_settings(),
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"version": "1.13.0"}))
        ),
    )
    with pytest.raises(RunnerError, match="安全修复"):
        adapter.submit(sample_snapshot(), "")


@pytest.mark.parametrize(
    "payload",
    [[], {}, {"status": None}, {"status": {"id": 999}}, {"status": {"id": "3"}}, {"status": {"id": True}}],
)
def test_unknown_status_is_not_evidence_that_remote_execution_stopped(payload):
    adapter = Judge0Runner(
        enabled_settings(),
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))),
    )
    with pytest.raises(RunnerError) as error:
        adapter.poll("known-token")
    assert not isinstance(error.value, RunnerTerminalError)
