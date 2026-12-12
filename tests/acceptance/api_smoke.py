#!/usr/bin/env python3
"""Exercise a deployed QA stack with generated classroom data and real Java.

The supplied teacher must be a dedicated QA account with initial password change
already completed. Nothing reads or edits existing classes, students or projects.
Reports contain resource IDs and outcomes, never credentials or hidden test data.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4


class Client:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def call(self, path, body=None, *, method=None, expected=None):
        method = method or ("GET" if body is None else "POST")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        request = Request(self.base + "/api" + path, data=data, method=method,
                          headers={"Content-Type": "application/json", "Origin": self.base})
        try:
            with self.opener.open(request, timeout=30) as response:
                status, raw = response.status, response.read()
        except HTTPError as error:
            status, raw = error.code, error.read()
        except (URLError, TimeoutError) as error:
            raise AssertionError(f"{method} {path}: transport failure ({type(error).__name__})") from None
        if expected is not None:
            require(status in expected, f"{method} {path}: expected {expected}, received HTTP {status}")
        else:
            require(200 <= status < 300, f"{method} {path}: HTTP {status}")
        if not raw or status == 204:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise AssertionError(f"{method} {path}: invalid JSON response") from None

    def login(self, account):
        return self.call("/auth/login", account)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def secret():
    return secrets.token_urlsafe(24)


def template(files, main="Main"):
    nodes = {}
    for path, content in files.items():
        parts = path.split("/")
        for count in range(1, len(parts)):
            parent = "/".join(parts[:count])
            nodes[parent] = {"path": parent, "kind": "directory"}
        nodes[path] = {"path": path, "kind": "file", "content": content}
    return {"source_root": "src", "main_class": main,
            "nodes": sorted(nodes.values(), key=lambda item: (item["path"].count("/"), item["path"]))}


def main_program(body):
    return "public class Main { public static void main(String[] args) throws Exception { " + body + " } }\n"


def save_file(client, project, code, name="Main.java"):
    workspace = client.call(f"/projects/{project['id']}/workspace")
    node = next(item for item in workspace["nodes"] if item["kind"] == "file" and item["name"] == name)
    return client.call(f"/projects/{project['id']}/workspace", {
        "expected_revision": workspace["project"]["revision"], "mutation_id": str(uuid4()),
        "operations": [{"op": "update", "id": node["id"], "content": code}],
    }, method="PATCH")


def start_run(client, project, stdin=""):
    current = client.call(f"/projects/{project['id']}")
    return client.call(f"/projects/{project['id']}/runs", {
        "expected_revision": current["revision"], "stdin": stdin, "idempotency_key": str(uuid4()),
    })


def wait_run(client, run, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = client.call(f"/runs/{run['id']}")
        if current["status"] in {"finished", "platform_error"}:
            require(current["status"] == "finished", f"run {run['id']} ended with a platform error")
            require(current["finished_at"] is not None, "terminal run has no finish timestamp")
            return current
        time.sleep(0.4)
    raise AssertionError(f"run {run['id']} did not finish within {timeout}s")


class Acceptance:
    def __init__(self, args):
        self.args = args
        self.prefix = "qa_" + time.strftime("%Y%m%d_%H%M%S", time.gmtime()) + "_" + secrets.token_hex(3)
        self.teacher = Client(args.base_url)
        account = json.loads(Path(args.credentials).read_text())
        require(set(account) == {"username", "password"}, "credentials must contain only username and password")
        user = self.teacher.login(account)
        require(user["role"] == "teacher", "dedicated QA teacher account required")
        require(not user["must_change_password"], "complete the QA teacher's initial password change first")
        health = self.teacher.call("/health")
        require(health["runner_enabled"], "real code runner must be enabled for this suite")
        self.classroom = self.teacher.call("/classes", {"name": "自动验收 " + self.prefix})
        self.results = []

    def check(self, name, action):
        started = time.monotonic()
        try:
            details = action() or {}
            result = {"name": name, "status": "PASS", "seconds": round(time.monotonic() - started, 3), **details}
        except (AssertionError, KeyError, StopIteration) as error:
            result = {"name": name, "status": "FAIL", "seconds": round(time.monotonic() - started, 3),
                      "error": str(error) or type(error).__name__}
        self.results.append(result)
        print(f"{result['status']} {name} ({result['seconds']}s)", flush=True)
        if result["status"] == "FAIL":
            print("  " + result["error"], flush=True)
        return result["status"] == "PASS"

    def student(self, suffix):
        account = {"username": self.prefix + "_" + suffix, "password": secret()}
        created = self.teacher.call(f"/classes/{self.classroom['id']}/students", {
            **account, "name": "验收学生 " + suffix,
        })
        client = Client(self.args.base_url)
        user = client.login(account)
        require(user["must_change_password"], "new QA student must change initial password")
        changed = secret()
        client.call("/auth/password", {"current_password": account["password"], "new_password": changed})
        client.call("/auth/me", expected={401})
        account["password"] = changed
        require(not client.login(account)["must_change_password"], "password change did not persist")
        return client, account, created

    def assignment(self, name, initial, tests=None):
        assignment = self.teacher.call(f"/classes/{self.classroom['id']}/assignments", {
            "title": name + " " + self.prefix, "template_json": initial, "tests_json": tests or [],
        })
        self.teacher.call(f"/assignments/{assignment['id']}/publish", {})
        return assignment

    def claim(self, client, assignment):
        return client.call(f"/assignments/{assignment['id']}/project", {})

    def run(self, client, project, stdin=""):
        return wait_run(client, start_run(client, project, stdin), self.args.timeout)

    def prepare_load(self, count, destination):
        require(count > 0, "load student count must be positive")
        assignment = self.assignment("课堂容量验收", template({
            "src/Main.java": main_program('System.out.println("load-ok");'),
        }), [{"name": "输出", "stdin": "", "expected_output": "load-ok\n", "hidden": False}])
        accounts = [self.student(f"load{index + 1:03}")[1] for index in range(count)]
        output = Path(destination).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(accounts, stream)
        print(json.dumps({"assignment_id": assignment["id"], "students": count,
                          "accounts_file": str(output), "base_url": self.args.base_url}, ensure_ascii=False))
        return {"assignment_id": assignment["id"], "students": count}

    def suite(self):
        alice, _, alice_user = self.student("alice")
        bob, _, _ = self.student("bob")
        self.check("A01 student initial password and revoked session", lambda: {})
        initial = template({
            "src/app/Main.java": ('package app;\npublic class Main { public static void main(String[] args) '
                                  'throws Exception { System.out.println(System.getProperty("java.specification.version") '
                                  '+ "|" + app.greet.Greeting.text() + "|" + app.util.Inputs.read()); } }\n'),
            "src/app/greet/Greeting.java": ('package app.greet; public class Greeting { public static String text() '
                                          'throws Exception { try (var in = Greeting.class.getResourceAsStream("/message.txt")) '
                                          '{ return new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).trim(); } } }\n'),
            "src/app/util/Inputs.java": ('package app.util; public class Inputs { public static String read() throws Exception '
                                        '{ return new java.io.BufferedReader(new java.io.InputStreamReader(System.in)).readLine(); } }\n'),
            "src/message.txt": "你好课堂\n",
        }, "app.Main")
        assignment = self.assignment("多包多文件与资源", initial)
        project = self.claim(alice, assignment)
        other_project = self.claim(bob, assignment)
        self.project = project

        def java17():
            run = self.run(alice, project, "student-a\n")
            require(run["result_json"]["verdict"] == "success", "multi-file execution did not succeed")
            require(run["result_json"]["stdout"] == "17|你好课堂|student-a\n", "Java17/package/resource/stdin output mismatch")
            self.run_id = run["id"]
            return {"run_id": run["id"], "revision": run["revision"]}
        self.check("A07 Java17 three files two packages UTF-8 resource and stdin", java17)

        def isolation():
            run = self.run(bob, other_project, "student-b\n")
            require(run["result_json"].get("stdout") == "17|你好课堂|student-b\n", "second student's output was not isolated")
            bob.call(f"/projects/{project['id']}/workspace", expected={404})
            if hasattr(self, "run_id"):
                bob.call(f"/runs/{self.run_id}", expected={404})
            return {"run_id": run["id"]}
        self.check("A02 A03 student workspaces and execution outputs are isolated", isolation)

        def conflicts():
            stale = alice.call(f"/projects/{project['id']}/workspace")
            main = next(item for item in stale["nodes"] if item["name"] == "Main.java")
            save_file(alice, project, main["content"] + "\n// first save\n")
            alice.call(f"/projects/{project['id']}/workspace", {
                "expected_revision": stale["project"]["revision"], "mutation_id": str(uuid4()),
                "operations": [{"op": "update", "id": main["id"], "content": "stale"}],
            }, method="PATCH", expected={409})
        self.check("A05 stale workspace revision is rejected", conflicts)

        def snapshot():
            original = initial["nodes"]
            main = next(item["content"] for item in original if item["path"] == "src/app/Main.java")
            save_file(alice, project, main.replace("System.out.println", "Thread.sleep(1000); System.out.println"))
            run = start_run(alice, project, "frozen\n")
            changed = save_file(alice, project, main.replace('"|"', '"changed|"'))
            completed = wait_run(alice, run, self.args.timeout)
            require(completed["revision"] < changed["project"]["revision"], "run does not retain original revision")
            require(completed["result_json"].get("stdout") == "17|你好课堂|frozen\n", "execution used later edits")
            return {"run_id": completed["id"], "execution_revision": completed["revision"]}
        self.check("A08 editing during execution preserves the original snapshot", snapshot)

        def compile_error():
            save_file(alice, project, "package app;\npublic class Main { invalid syntax here }\n")
            run = self.run(alice, project)
            require(run["result_json"].get("verdict") == "compile_error", "invalid Java was not a compile error")
            require(re.search(r"Main\.java:\d+", run["result_json"].get("compile_output", "")), "compiler diagnostic has no file/line")
            return {"run_id": run["id"]}
        self.check("A07 compilation errors retain file and line", compile_error)

        def root_resources():
            root_template = template({
                "Main.java": main_program('try (var in = Main.class.getResourceAsStream("/greeting.txt")) { System.out.print(new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8)); }'),
                "greeting.txt": "根目录资源\n",
            })
            root_template["source_root"] = "."
            root_assignment = self.assignment("根目录源码与资源", root_template)
            root_project = self.claim(bob, root_assignment)
            run = self.run(bob, root_project)
            require(run["result_json"].get("verdict") == "success", "source_root='.' failed")
            require(run["result_json"].get("stdout") == "根目录资源\n", "root text resource did not survive compilation")
            return {"run_id": run["id"]}
        self.check("A07 source root dot with text resources excludes generated directories", root_resources)

        echo = main_program('String line = new java.io.BufferedReader(new java.io.InputStreamReader(System.in)).readLine(); System.out.println(line);')
        hidden = "hidden-" + secret()
        judged = self.assignment("自动测试与反馈", template({"src/Main.java": echo}), [
            {"name": "公开", "stdin": "public\n", "expected_output": "public\n", "hidden": False},
            {"name": "隐藏名称" + hidden, "stdin": hidden + "\n", "expected_output": hidden + "\n", "hidden": True},
        ])
        judge_project = self.claim(alice, judged)

        def grading():
            visible = alice.call(f"/assignments/{judged['id']}")
            require(hidden not in json.dumps(visible), "hidden test exposed in student assignment")
            body = {"expected_revision": judge_project["revision"], "idempotency_key": str(uuid4())}
            submission = alice.call(f"/projects/{judge_project['id']}/submissions", body)
            repeated = alice.call(f"/projects/{judge_project['id']}/submissions", body)
            require(submission["id"] == repeated["id"], "submission retry was not idempotent")
            completed = wait_run(alice, submission["run"], self.args.timeout)
            require(completed["result_json"].get("passed") == 2, "public and hidden test did not both pass")
            require(completed["result_json"].get("verdict") == "accepted", "automatic grading was not accepted")
            require(hidden not in json.dumps(completed), "hidden input was echoed through student results")
            hidden_result = next(item for item in completed["result_json"]["cases"] if item["hidden"])
            require(set(hidden_result) == {"name", "hidden", "verdict"}, "hidden case exposes extra fields")
            save_file(alice, judge_project, echo + "\n// later draft\n")
            detail = alice.call(f"/submissions/{submission['id']}")
            require(detail["snapshot_json"] == submission["snapshot_json"], "submission snapshot changed after edit")
            bob.call(f"/submissions/{submission['id']}", expected={404})
            alice.call(f"/projects/{judge_project['id']}/help", {"action": "request"}, method="PUT")
            self.teacher.call(f"/projects/{judge_project['id']}/help", {"action": "resolve"}, method="PUT")
            self.teacher.call(f"/submissions/{submission['id']}/review", {"score": 93, "feedback": "验收反馈"}, method="PATCH")
            feedback = alice.call(f"/submissions/{submission['id']}")
            require(feedback["score"] == 93 and feedback["feedback"] == "验收反馈", "teacher feedback was not visible to student")
            self.teacher.call(f"/projects/{judge_project['id']}/workspace", {
                "expected_revision": 1, "operations": [],
            }, method="PATCH", expected={403})
            return {"submission_id": submission["id"], "run_id": completed["id"]}
        self.check("A09 A11 A12 A13 immutable idempotent grading hidden privacy help and teacher review", grading)

        practice = alice.call("/projects", {"name": "沙箱边界验收 " + self.prefix})
        probes = [
            ("infinite-loop", "while (true) {}", {"time_limit"}, None),
            ("output-limit", 'while (true) System.out.println("0123456789012345678901234567890123456789");',
             {"resource_limit", "runtime_error", "time_limit"}, None),
            ("memory-limit", "var all = new java.util.ArrayList<byte[]>(); while (true) all.add(new byte[8 * 1024 * 1024]);",
             {"resource_limit", "runtime_error"}, None),
            ("thread-limit", 'var threads = new java.util.ArrayList<Thread>(); try { for (int i = 0; i < 512; i++) { Thread t = new Thread(() -> { try { Thread.sleep(10000); } catch (InterruptedException e) {} }); t.setDaemon(true); t.start(); threads.add(t); } System.out.println("THREADS_UNBOUNDED"); } catch (OutOfMemoryError e) { System.out.println("THREADS_BLOCKED"); } finally { for (Thread t : threads) t.interrupt(); }',
             {"success", "resource_limit", "runtime_error"}, None),
            ("network-blocked", 'try (var socket = new java.net.Socket()) { socket.connect(new java.net.InetSocketAddress("169.254.169.254", 80), 1000); System.out.println("NETWORK_OPEN"); } catch (java.io.IOException e) { System.out.println("NETWORK_BLOCKED"); }',
             {"success"}, "NETWORK_BLOCKED\n"),
            ("nul-output", 'System.out.print("before" + (char)0 + "after\\n");',
             {"success"}, "before\ufffdafter\n"),
            ("supervisor-output-bypass", 'try (var out = new java.io.FileOutputStream("/proc/1/fd/1")) { out.write("SUPERVISOR_BYPASS\\n".getBytes(java.nio.charset.StandardCharsets.UTF_8)); System.out.println("BYPASS_OPEN"); } catch (java.io.IOException e) { System.out.println("BYPASS_BLOCKED"); }',
             {"success"}, "BYPASS_BLOCKED\n"),
            ("aggregate-child-cpu", 'var children = new java.util.ArrayList<Process>(); try { for (int i = 0; i < 4; i++) children.add(new ProcessBuilder("/bin/sh", "-c", "while :; do :; done").redirectOutput(ProcessBuilder.Redirect.DISCARD).redirectError(ProcessBuilder.Redirect.DISCARD).start()); Thread.sleep(4000); System.out.println("AGGREGATE_CPU_UNBOUNDED"); } finally { for (Process child : children) child.destroyForcibly(); }',
             {"time_limit"}, None),
            ("disk-limit", 'try (var out = new java.io.FileOutputStream("growth.bin")) { byte[] b = new byte[1024 * 1024]; for (int i = 0; i < 256; i++) out.write(b); System.out.println("DISK_UNBOUNDED"); } catch (java.io.IOException e) { System.out.println("DISK_BLOCKED"); }',
             {"success", "resource_limit", "runtime_error"}, None),
            ("credentials-and-docker-socket", 'boolean exposed = "root".equals(System.getProperty("user.name")) || System.getenv().containsKey("DATABASE_URL") || System.getenv().containsKey("JUDGE0_TOKEN") || System.getenv().containsKey("SANDBOX_TOKEN") || java.nio.file.Files.exists(java.nio.file.Path.of("/var/run/docker.sock")); System.out.println(exposed ? "BOUNDARY_EXPOSED" : "BOUNDARY_CLEAN");',
             {"success"}, "BOUNDARY_CLEAN\n"),
        ]
        for label, code, verdicts, stdout in probes:
            def probe(code=code, verdicts=verdicts, stdout=stdout, label=label):
                save_file(alice, practice, main_program(code))
                run = self.run(alice, practice)
                result = run["result_json"]
                require(result.get("verdict") in verdicts, "resource probe returned an unexpected verdict")
                require(len((result.get("stdout", "") + result.get("stderr", "")).encode()) <= 65536, "output exceeded 64 KiB")
                require("DISK_UNBOUNDED" not in result.get("stdout", ""), "student wrote 256 MiB without hitting disk limits")
                require("THREADS_UNBOUNDED" not in result.get("stdout", ""), "student started 512 threads without hitting process limits")
                require("AGGREGATE_CPU_UNBOUNDED" not in result.get("stdout", ""), "child processes bypassed the aggregate CPU budget")
                if label == "thread-limit" and result.get("verdict") == "success":
                    require("THREADS_BLOCKED" in result.get("stdout", ""), "thread limit probe did not observe the native thread limit")
                if stdout is not None:
                    require(result.get("stdout") == stdout, "sandbox boundary probe did not produce the expected safe outcome")
                return {"run_id": run["id"], "verdict": result["verdict"]}
            self.check("A14 " + label, probe)

        def recovery():
            save_file(alice, practice, main_program('System.out.println("after-probes|" + java.nio.file.Files.exists(java.nio.file.Path.of("growth.bin")));'))
            run = self.run(alice, practice)
            require(run["result_json"].get("stdout") == "after-probes|false\n", "student execution failed or previous sandbox files survived")
            other = self.run(bob, other_project, "still-available\n")
            require(other["result_json"].get("stdout") == "17|你好课堂|still-available\n", "another student could not execute after resource probes")
            return {"run_id": run["id"], "other_run_id": other["id"]}
        self.check("A14 cleanup and another student remain usable after resource probes", recovery)

        def removal():
            self.teacher.call(f"/classes/{self.classroom['id']}/students/{alice_user['id']}", method="DELETE")
            alice.call(f"/projects/{project['id']}/workspace", expected={404})
            require(self.teacher.call(f"/projects/{project['id']}/workspace")["read_only"], "teacher history was not retained read-only")
        self.check("A13 removing a student revokes access and preserves teacher history", removal)

    def report(self):
        report = {"base_url": self.args.base_url, "prefix": self.prefix,
                  "classroom_id": self.classroom["id"], "checks": self.results,
                  "passed": sum(result["status"] == "PASS" for result in self.results),
                  "failed": sum(result["status"] == "FAIL" for result in self.results),
                  "limits": ["API acceptance does not replace browser interaction checks.",
                             "Boundary probes do not constitute a sandbox security audit.",
                             "Worker restart and database restore are separate acceptance exercises."]}
        if self.args.report:
            destination = Path(self.args.report)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({key: report[key] for key in ("classroom_id", "passed", "failed")}, ensure_ascii=False))
        return 1 if report["failed"] else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8081")
    parser.add_argument("--credentials", required=True, help="0600 JSON file containing dedicated QA teacher username/password")
    parser.add_argument("--report", help="write a JSON outcome report, without credentials")
    parser.add_argument("--timeout", type=int, default=120, help="maximum seconds per run")
    parser.add_argument("--prepare-load", type=int, metavar="STUDENTS", help="only create a fresh load assignment and student accounts")
    parser.add_argument("--accounts-out", help="new 0600 JSON account file for k6; required with --prepare-load")
    args = parser.parse_args()
    parsed = urlsplit(args.base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path not in {"", "/"}:
        parser.error("base URL must be an HTTP(S) origin")
    args.base_url = args.base_url.rstrip("/")
    if args.prepare_load is not None and not args.accounts_out:
        parser.error("--prepare-load requires --accounts-out")
    suite = Acceptance(args)
    if args.prepare_load is not None:
        suite.check("prepare dedicated classroom load fixture", lambda: suite.prepare_load(args.prepare_load, args.accounts_out))
    else:
        suite.suite()
    return suite.report()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, ValueError) as error:
        print(f"QA setup failed: {error}", file=sys.stderr)
        sys.exit(2)
