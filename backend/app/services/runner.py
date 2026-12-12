"""Adapter for an operator-verified, separately hosted Judge0 installation.

Nothing in this module executes student code locally. Generated shell scripts are
archive contents only. HTTP fakes test the adapter, never certify a sandbox.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import ipaddress
import json
import re
import shlex
import stat
import unicodedata
import zipfile
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


class RunnerError(Exception):
    """A platform/runner failure, not a student-code verdict."""


class DispatchUncertain(RunnerError):
    """A POST may have been accepted. Never blindly dispatch it again."""


class RunnerDisabled(RunnerError):
    pass


class RunnerTerminalError(RunnerError):
    """The remote task is known terminal, but its result cannot be accepted."""


class InvalidProject(RunnerError):
    pass


@dataclass(frozen=True)
class ExecutionPolicy:
    cpu_seconds: float = 2
    wall_seconds: float = 5
    compile_seconds: int = 15
    memory_kib: int = 524288
    processes: int = 64
    stream_bytes: int = 32768
    compile_output_bytes: int = 65536
    image_digest: str = ""
    toolchain: str = "java17"
    script_version: str = "java17-multifile-v1"

    @classmethod
    def from_settings(cls, settings):
        return cls(
            cpu_seconds=settings.cpu_time_limit,
            wall_seconds=settings.wall_time_limit,
            compile_seconds=settings.compile_time_limit,
            memory_kib=settings.memory_limit,
            processes=settings.max_processes_and_or_threads,
            stream_bytes=min(settings.output_limit_bytes // 2, 32768),
            image_digest=settings.runner_image_digest,
            toolchain=settings.runner_toolchain,
            script_version="java17-sandbox-v1" if settings.runner_mode == "sandbox" else "java17-multifile-v1",
        )

    def snapshot(self):
        return dict(self.__dict__)


def runner_enabled(settings) -> bool:
    """Configuration gate only; a true value is not a completed live probe."""
    try:
        sandbox = settings.runner_mode == "sandbox"
        url = getattr(settings, "sandbox_url", "") if sandbox else settings.judge0_url
        token = getattr(settings, "sandbox_token", "") if sandbox else settings.judge0_token
        parsed = urlsplit(url)
        host = parsed.hostname
        if (
            not host
            or parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            return False
        if host in {"localhost", "host.docker.internal", "gateway.docker.internal"} or host.endswith(
            ".localhost"
        ):
            return False
        try:
            address = ipaddress.ip_address(host)
            if address.is_loopback or address.is_unspecified:
                return False
        except ValueError:
            pass
    except ValueError:
        return False
    return bool(
        settings.runner_mode in {"judge0", "sandbox"}
        and settings.runner_verified
        and url
        and token
        and re.search(r"(?:^|@)sha256:[0-9a-f]{64}$", settings.runner_image_digest)
        and settings.runner_toolchain == "java17"
    )


def _path(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or "\\" in value:
        raise RunnerError("Invalid snapshot path")
    parts = value.split("/")
    if len(parts) > 10 or any(
        not p or p in (".", "..") or len(p) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in p)
        for p in parts
    ):
        raise RunnerError("Invalid snapshot path")
    if parts[0] in {"compile", "run", ".codeclassroom"}:
        raise RunnerError("Snapshot overrides a reserved execution path")
    return tuple(parts)


def build_bundle(snapshot: dict) -> bytes:
    """Create a deterministic ZIP from checked text nodes; accept no ZIP input."""
    if snapshot.get("toolchain", "java17") != "java17":
        raise RunnerError("Unsupported toolchain")
    root = snapshot.get("source_root", "src")
    if root != ".":
        _path(root)
    main = snapshot.get("main_class", "Main")
    starts = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Sc", "Pc"}
    continues = starts | {"Mn", "Mc", "Nd"}
    if (
        not isinstance(main, str)
        or len(main) > 256
        or any(
            not part
            or unicodedata.category(part[0]) not in starts
            or any(unicodedata.category(c) not in continues for c in part)
            for part in main.split(".")
        )
    ):
        raise RunnerError("Invalid Java main class")
    nodes = snapshot.get("nodes")
    if not isinstance(nodes, list) or not 0 <= len(nodes) <= 200:
        raise RunnerError("Invalid snapshot node count")
    entries: dict[str, tuple[str, bytes]] = {}
    size = 0
    for node in nodes:
        if not isinstance(node, dict):
            raise RunnerError("Invalid snapshot node")
        path = node.get("path")
        _path(path)
        kind = node.get("kind")
        if path in entries or kind not in {"file", "directory"}:
            raise RunnerError("Duplicate or invalid snapshot entry")
        content = node.get("content", "")
        if kind == "file" and (not isinstance(content, str) or "\x00" in content):
            raise RunnerError("Only UTF-8 text files are supported")
        try:
            payload = content.encode("utf-8") if kind == "file" else b""
        except UnicodeError as exc:
            raise RunnerError("Invalid UTF-8 text") from exc
        size += len(payload)
        if len(payload) > 256 * 1024 or size > 2 * 1024 * 1024:
            raise RunnerError("Snapshot exceeds text size limits")
        entries[path] = (kind, payload)
    for path in entries:
        parts = path.split("/")
        for index in range(1, len(parts)):
            if entries.get("/".join(parts[:index]), (None,))[0] != "directory":
                raise RunnerError("Snapshot parent is missing or not a directory")
    if root != "." and entries.get(root, (None,))[0] != "directory":
        raise RunnerError("Source root is not a directory")
    prefix = "" if root == "." else root + "/"
    sources = sorted(
        p
        for p, (kind, _) in entries.items()
        if kind == "file" and p.startswith(prefix) and p.endswith(".java")
    )
    if not sources:
        raise InvalidProject("源码目录下没有 Java 文件。")
    # Every file argument starts './': filenames cannot become javac flags/@files.
    compile_lines = [
        "#!/bin/bash",
        "set -eu",
        "mkdir -p -- .codeclassroom/classes",
        "javac -J-Xmx256m -encoding UTF-8 -proc:none -d .codeclassroom/classes "
        + " ".join(shlex.quote("./" + p) for p in sources),
    ]
    for path, (kind, _) in sorted(entries.items()):
        if kind != "file" or not path.startswith(prefix) or path.endswith(".java"):
            continue
        # Do not let user text shadow compiled classes or introduce class archives.
        if path.lower().endswith((".class", ".jar", ".zip")):
            continue
        relative = path[len(prefix) :]
        target = ".codeclassroom/classes/" + relative
        parent = target.rsplit("/", 1)[0]
        compile_lines += [
            "mkdir -p -- " + shlex.quote(parent),
            "cp -- " + shlex.quote("./" + path) + " " + shlex.quote(target),
        ]
    scripts = {
        "compile": "\n".join(compile_lines) + "\n",
        "run": "#!/bin/bash\nset -eu\nexec java -Xmx256m -Xss1m "
        "-XX:ActiveProcessorCount=2 -Dfile.encoding=UTF-8 "
        "-cp .codeclassroom/classes " + shlex.quote(main) + "\n",
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for path, (kind, payload) in sorted(entries.items()):
            info = zipfile.ZipInfo(path + ("/" if kind == "directory" else ""))
            info.create_system = 3
            info.external_attr = (
                (stat.S_IFDIR | 0o755) if kind == "directory" else (stat.S_IFREG | 0o644)
            ) << 16
            archive.writestr(info, payload)
        for name, script in scripts.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o755) << 16
            archive.writestr(info, script.encode())
    return output.getvalue()


def snapshot_hash(snapshot: dict) -> str:
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


class DisabledRunner:
    def submit(self, snapshot, stdin):
        raise RunnerDisabled("代码执行服务尚未启用或尚未通过隔离验证；代码与提交已保存。")

    def poll(self, token):
        raise RunnerDisabled("代码执行服务尚未启用。")


class Judge0Runner:
    def __init__(self, settings, *, client: httpx.Client | None = None):
        if not runner_enabled(settings):
            raise RunnerDisabled("代码执行服务尚未启用或尚未通过隔离验证。")
        parsed = urlsplit(settings.judge0_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise RunnerError("Invalid isolated runner URL")
        self.settings = settings
        self.policy = ExecutionPolicy.from_settings(settings)
        self.client = client or httpx.Client(timeout=httpx.Timeout(10, connect=3), trust_env=False)
        self._owns_client = client is None
        self.base = settings.judge0_url.rstrip("/")
        self.headers = {"X-Auth-Token": settings.judge0_token}
        self._checked = False

    def close(self):
        if self._owns_client:
            self.client.close()

    def _request(self, method, path, **kwargs):
        try:
            with self.client.stream(method, self.base + path, headers=self.headers, **kwargs) as response:
                content = bytearray()
                for part in response.iter_bytes():
                    content.extend(part)
                    if len(content) > getattr(self, "response_limit", 256 * 1024):
                        if method == "POST":
                            raise DispatchUncertain("派发响应超过限制，执行状态未知。")
                        raise RunnerError("Runner response exceeds the safety limit")
                if response.status_code >= 500:
                    if method == "POST":
                        raise DispatchUncertain("派发响应异常，执行状态未知；不会盲目重复执行。")
                    raise RunnerError("执行服务暂时不可用。")
                if response.status_code not in {200, 201}:
                    raise RunnerError("执行服务拒绝了请求，请联系教师或运维。")
                return json.loads(content)
        except (httpx.TransportError, ValueError) as exc:
            if method == "POST":
                raise DispatchUncertain("派发响应丢失，执行状态未知；不会盲目重复执行。") from exc
            raise RunnerError("执行服务连接或响应异常。") from exc

    def verify_configuration(self):
        about = self._request("GET", "/about")
        if not isinstance(about, dict):
            raise RunnerError("执行服务版本响应错误。")
        version = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:$|[-+])", str(about.get("version", "")))
        if not version or tuple(map(int, version.groups())) < (1, 13, 1):
            raise RunnerError("执行服务版本未满足已知安全修复要求，已停止派发。")
        config = self._request("GET", "/config_info")
        if not isinstance(config, dict):
            raise RunnerError("执行服务配置响应错误。")
        required_false = (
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
        if (
            any(config.get(key) is not False for key in required_false)
            or config.get("enable_additional_files") is not True
        ):
            raise RunnerError("执行服务安全配置与平台要求不一致，已停止派发。")
        # Judge0 compiles with MAX_* globals, not the per-submission runtime budget.
        upper_bounds = {
            "max_cpu_time_limit": self.policy.compile_seconds,
            "max_wall_time_limit": self.policy.compile_seconds,
            "max_memory_limit": self.policy.memory_kib,
            "max_max_processes_and_or_threads": self.policy.processes,
            "max_max_file_size": self.policy.compile_output_bytes // 1024,
        }
        for key, upper in upper_bounds.items():
            value = config.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= upper:
                raise RunnerError("执行服务编译限额未通过核查，已停止派发。")
        self._checked = True

    def submit(self, snapshot: dict, stdin: str) -> str:
        if not self._checked:
            self.verify_configuration()
        if len(stdin.encode("utf-8")) > 65536:
            raise RunnerError("Standard input exceeds 64 KiB")
        frozen = snapshot.get("execution_policy")
        if frozen and frozen != self.policy.snapshot():
            raise RunnerError("执行工具链或限制已改变；该任务不能用不同规则运行。")
        body = {
            "language_id": self.settings.judge0_language_id,
            "additional_files": base64.b64encode(build_bundle(snapshot)).decode("ascii"),
            "stdin": base64.b64encode(stdin.encode()).decode("ascii"),
            "enable_network": False,
            "enable_per_process_and_thread_time_limit": False,
            "enable_per_process_and_thread_memory_limit": False,
            "cpu_time_limit": self.policy.cpu_seconds,
            "cpu_extra_time": 0,
            "wall_time_limit": self.policy.wall_seconds,
            "memory_limit": self.policy.memory_kib,
            "max_processes_and_or_threads": self.policy.processes,
            # A hard limit per output file: together stdout/stderr cannot exceed 64 KiB.
            "max_file_size": max(1, self.policy.stream_bytes // 1024),
            "number_of_runs": 1,
            "redirect_stderr_to_stdout": False,
        }
        payload = self._request(
            "POST", "/submissions", params={"base64_encoded": "true", "wait": "false"}, json=body
        )
        token = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,100}", token):
            raise DispatchUncertain("执行服务未返回可恢复的任务编号。")
        return token

    def poll(self, token: str) -> dict | None:
        if not re.fullmatch(r"[A-Za-z0-9-]{1,100}", token):
            raise RunnerError("Invalid runner token")
        data = self._request(
            "GET",
            "/submissions/" + token,
            params={
                "base64_encoded": "true",
                "fields": "status,stdout,stderr,compile_output,exit_code,exit_signal,time,memory",
            },
        )
        if not isinstance(data, dict) or not isinstance(data.get("status"), dict):
            raise RunnerError("执行服务状态响应格式错误，远端状态尚未确认。")
        status = data["status"].get("id")
        if type(status) is not int or status not in range(1, 15):
            raise RunnerError("执行服务返回未知状态，远端状态尚未确认。")
        if status in {1, 2}:
            return None
        if status == 13:
            raise RunnerTerminalError("执行服务内部故障。")
        verdict = {
            3: "success",
            4: "wrong_answer",
            5: "time_limit",
            6: "compile_error",
            8: "resource_limit",
        }.get(status, "runtime_error")
        result = {"verdict": verdict}
        for key, maximum in (
            ("stdout", self.policy.stream_bytes),
            ("stderr", self.policy.stream_bytes),
            ("compile_output", self.policy.compile_output_bytes),
        ):
            try:
                raw = base64.b64decode(data.get(key) or "", validate=True)
            except (TypeError, ValueError, binascii.Error) as exc:
                raise RunnerTerminalError("执行服务输出编码错误。") from exc
            if len(raw) > maximum:
                raise RunnerTerminalError("执行服务未遵守输出硬限制，结果已拒绝。")
            result[key] = raw.decode("utf-8", errors="replace")
        return result


class SandboxRunner(Judge0Runner):
    """Authenticated gateway; every Java invocation gets a fresh restricted Linux container."""

    response_limit = 1024 * 1024

    def __init__(self, settings, *, client=None):
        if settings.runner_mode != "sandbox" or not runner_enabled(settings):
            raise RunnerDisabled("代码执行服务尚未启用或尚未通过隔离验证。")
        self.settings = settings
        self.policy = ExecutionPolicy.from_settings(settings)
        self.client = client or httpx.Client(timeout=httpx.Timeout(10, connect=3), trust_env=False)
        self._owns_client = client is None
        self.base = settings.sandbox_url.rstrip("/")
        self.headers = {"X-Auth-Token": settings.sandbox_token}
        self._checked = False

    def verify_configuration(self):
        config = self._request("GET", "/configuration")
        if not isinstance(config, dict) or config.get("policy") != self.policy.snapshot():
            raise RunnerError("执行服务工具链或资源限制不匹配，已停止派发。")
        if config.get("network") != "none" or config.get("read_only") is not True or config.get("uid") != 10001:
            raise RunnerError("执行服务隔离配置不匹配，已停止派发。")
        self._checked = True

    def submit(self, snapshot, stdin):
        if not self._checked:
            self.verify_configuration()
        build_bundle(snapshot)  # The same path, class name, count and text-size validation.
        if len(stdin.encode()) > 65536:
            raise RunnerError("Standard input exceeds 64 KiB")
        if snapshot.get("execution_policy") and snapshot["execution_policy"] != self.policy.snapshot():
            raise RunnerError("执行工具链或限制已改变；该任务不能用不同规则运行。")
        result = self._request("POST", "/jobs", json={"snapshot": snapshot, "stdin": stdin})
        token = result.get("token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
            raise DispatchUncertain("执行服务未返回可恢复的任务编号。")
        return token

    def poll(self, token):
        if not re.fullmatch(r"[a-f0-9]{32}", token):
            raise RunnerError("Invalid runner token")
        data = self._request("GET", "/jobs/" + token)
        if not isinstance(data, dict) or data.get("status") not in {"queued", "running", "finished", "platform_error"}:
            raise RunnerError("执行服务状态响应错误。")
        if data["status"] in {"queued", "running"}:
            return None
        if data["status"] == "platform_error":
            raise RunnerTerminalError("执行服务内部故障。")
        result = data.get("result")
        if not isinstance(result, dict) or result.get("verdict") not in {"success", "compile_error", "runtime_error", "time_limit", "resource_limit"}:
            raise RunnerTerminalError("执行服务结果格式错误。")
        for key, maximum in (("stdout", self.policy.stream_bytes), ("stderr", self.policy.stream_bytes), ("compile_output", self.policy.compile_output_bytes)):
            value = result.get(key, "")
            if not isinstance(value, str) or len(value.encode()) > maximum:
                raise RunnerTerminalError("执行服务未遵守输出限制。")
        return result


def make_runner(settings):
    if not runner_enabled(settings):
        return DisabledRunner()
    return SandboxRunner(settings) if settings.runner_mode == "sandbox" else Judge0Runner(settings)
