#!/usr/bin/env python3
"""Lose a real gateway POST response at the adapter boundary, without redispatch.

Only run after other QA clients finish. The host verifies gateway counts between
two helper phases; helpers use a random PostgreSQL schema inside the QA worker.
Private remote tokens stay in a mode-0600 temporary file inside that container.
This injects application-layer response loss, not a physical HTTP disconnection.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def write_state(path, state, *, exclusive=False):
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump(state, output)


def inside(phase, state_path):
    from app.config import settings
    from app.models import Base, Project, Run, User, utcnow
    from app.services.execution import aware, create_manual_run
    from app.services.runner import (
        DispatchUncertain,
        RunnerTerminalError,
        SandboxRunner,
    )
    from app.services.workspace import initialize_nodes
    from app.worker import ExecutionWorker
    from fastapi import HTTPException
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    require(settings.runner_mode == "sandbox" and settings.runner_verified, "enabled real sandbox required")
    require(re.fullmatch(r"/tmp/codeclassroom-dispatch-loss-[a-f0-9]{32}\.json", state_path), "invalid private state path")
    state = {} if phase == "prepare" else json.loads(Path(state_path).read_text())
    schema = "dispatch_loss_" + uuid4().hex if phase == "prepare" else state["schema"]
    require(re.fullmatch(r"dispatch_loss_[a-f0-9]{32}", schema), "isolated schema required")
    admin = create_engine(settings.database_url, pool_pre_ping=True)
    engine = create_engine(settings.database_url, pool_pre_ping=True,
                           connect_args={"options": f"-csearch_path={schema}"})
    factory = sessionmaker(engine, expire_on_commit=False)
    config = settings.model_copy(update={"worker_concurrency": 2, "task_timeout_seconds": 15,
                                         "queue_timeout_seconds": 60, "lease_seconds": 30})
    worker = ExecutionWorker(factory, config=config)
    runner = SandboxRunner(settings)

    def private_remote_terminal(token, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = runner.poll(token)
            except RunnerTerminalError:
                return True
            if result is not None:
                return True
            time.sleep(.2)
        return False

    def cleanup():
        if state.get("dispatch_started") and not state.get("private_token"):
            return False  # A genuinely ambiguous remote POST requires operator follow-up.
        for field in ("private_token", "other_private_token"):
            if state.get(field) and not private_remote_terminal(state[field]):
                return False
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        Path(state_path).unlink(missing_ok=True)
        return True

    try:
        if phase == "cleanup":
            return {"cleanup_confirmed": cleanup()}
        if phase == "prepare":
            with admin.begin() as connection:
                connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            state = {"schema": schema, "dispatch_started": False}
            write_state(state_path, state, exclusive=True)
            Base.metadata.create_all(engine)
            with factory() as db:
                users = [User(username="dispatch_alice", name="Synthetic Alice", role="student",
                              password_hash="unused-synthetic-fixture", must_change_password=False),
                         User(username="dispatch_bob", name="Synthetic Bob", role="student",
                              password_hash="unused-synthetic-fixture", must_change_password=False)]
                db.add_all(users)
                db.flush()
                projects = []
                for user in users:
                    project = Project(owner_id=user.id, name="Synthetic response-loss check")
                    db.add(project)
                    initialize_nodes(db, project, {
                        "source_root": "src", "main_class": "Main", "nodes": [
                            {"path": "src", "kind": "directory"},
                            {"path": "src/Main.java", "kind": "file", "content":
                             'public class Main { public static void main(String[] args) { System.out.println("REAL_DISPATCH_LOSS_CHECK"); } }'},
                        ],
                    })
                    projects.append(project)
                run = create_manual_run(db, users[0], projects[0].id, 0, "", "unknown-response")
                db.commit()
                state.update(alice_id=users[0].id, bob_id=users[1].id,
                             alice_project=projects[0].id, bob_project=projects[1].id, run_id=run.id)
            write_state(state_path, state)
            claimed = worker.claim_next()
            require(claimed and claimed[0] == state["run_id"], "synthetic task was not claimed")

            class DiscardSuccessfulResponse:
                posts = 0

                def submit(self, snapshot, stdin):
                    self.posts += 1
                    state["dispatch_started"] = True
                    write_state(state_path, state)
                    token = runner.submit(snapshot, stdin)  # Real authenticated HTTP POST and Java execution.
                    state["private_token"] = token
                    write_state(state_path, state)
                    raise DispatchUncertain("Acceptance injection discarded a successful real POST response")

            discarded = DiscardSuccessfulResponse()
            require(worker.advance(*claimed, discarded), "injected uncertainty was not retained")
            for _ in range(5):
                require(worker.advance(*claimed, discarded), "unknown task stopped before its deadline")
                time.sleep(.1)
            require(discarded.posts == 1, "unknown dispatch was repeated")
            with factory() as db:
                unknown = db.get(Run, state["run_id"])
                require(unknown.status == "dispatching", "unknown task must retain an active reservation")
                require(unknown.tokens_json[0]["state"] == "uncertain" and not unknown.tokens_json[0].get("token"),
                        "private token leaked into the business task")
            require(private_remote_terminal(state["private_token"]), "private real job did not terminate")
            # Confirm that the remote job actually ran Java successfully, not just failed terminally.
            remote = runner.poll(state["private_token"])
            require(remote and remote.get("verdict") == "success"
                    and remote.get("stdout") == "REAL_DISPATCH_LOSS_CHECK\n", "real remote Java result mismatch")
            return {"phase": "prepared", "real_post_calls": discarded.posts,
                    "unknown_token_persisted": False, "unknown_state": "dispatching",
                    "private_remote_terminal_confirmed": True, "repeated_advance_without_redispatch": 5}

        require(phase == "finish", "unknown helper phase")
        with factory() as db:
            bob = db.get(User, state["bob_id"])
            other = create_manual_run(db, bob, state["bob_project"], 0, "", "other-student")
            db.commit()
            other_id = other.id
        claimed = worker.claim_next()
        require(claimed and claimed[0] == other_id, "other student could not obtain a remaining slot")

        class KnownResponse:
            posts = 0

            def submit(self, snapshot, stdin):
                self.posts += 1
                token = runner.submit(snapshot, stdin)
                state["other_private_token"] = token
                write_state(state_path, state)
                return token

            def poll(self, token):
                return runner.poll(token)

        known = KnownResponse()
        deadline = time.monotonic() + 30
        while worker.advance(*claimed, known):
            require(time.monotonic() < deadline, "other student's real execution did not finish")
            time.sleep(.2)
        with factory() as db:
            other = db.get(Run, other_id)
            require(other.status == "finished" and other.result_json["verdict"] == "success"
                    and other.result_json.get("stdout") == "REAL_DISPATCH_LOSS_CHECK\n",
                    "other student did not complete real Java while unknown reservation was retained")
            unknown = db.get(Run, state["run_id"])
            expiry = aware(unknown.started_at).timestamp() + config.task_timeout_seconds
        require(known.posts == 1, "other student's task was dispatched more than once")
        while utcnow().timestamp() <= expiry + .1:
            time.sleep(.2)
        worker.claim_next()  # Independent 15-second test deadline; no changes to deployed worker settings.
        with factory() as db:
            unknown = db.get(Run, state["run_id"])
            require(unknown.status == "platform_error" and unknown.result_json.get("quarantined") is True,
                    "expired unknown execution did not retain its reservation")
            alice = db.get(User, state["alice_id"])
            try:
                create_manual_run(db, alice, state["alice_project"], 0, "", "before-confirmed-release")
            except HTTPException as error:
                require(error.status_code == 409, "unexpected quarantine rejection")
                db.rollback()
            else:
                raise AssertionError("unknown owner was admitted before operator confirmation")
        require(private_remote_terminal(state["private_token"]), "operator cannot confirm remote termination")
        worker.release_quarantine(state["run_id"], confirmed=True)
        with factory() as db:
            unknown = db.get(Run, state["run_id"])
            require(unknown.status == "platform_error" and unknown.result_json.get("quarantined") is False,
                    "confirmed operator release did not clear only the reservation")
            alice = db.get(User, state["alice_id"])
            admitted = create_manual_run(db, alice, state["alice_project"], 0, "", "after-confirmed-release")
            db.commit()
            require(admitted.status == "queued", "original owner could not create a task after confirmed release")
        require(cleanup(), "remote termination could not be confirmed for safe schema cleanup")
        return {"phase": "finished", "other_student_real_success": True, "other_student_posts": known.posts,
                "unknown_deadline_seconds": config.task_timeout_seconds, "unknown_quarantined": True,
                "blocked_before_operator_confirmation": True, "confirmed_operator_release": True,
                "original_owner_admitted_after_release": True, "cleanup_confirmed": True}
    finally:
        runner.close()
        engine.dispose()
        admin.dispose()


def host(args):
    env_path = Path(args.env_file)
    require(stat.S_IMODE(env_path.stat().st_mode) == 0o600, "QA env file must have mode 0600")
    env = dict(line.split("=", 1) for line in env_path.read_text().splitlines()
               if line and not line.startswith("#") and "=" in line)
    project = env.get("COMPOSE_PROJECT_NAME", "").strip().strip("\"'")
    require(re.fullmatch(r"[a-z0-9_-]+", project) and "qa" in project, "explicit QA Compose project required")
    worker_container, executor_container = project + "-worker-1", project + "-executor-1"

    def docker(*command, input_text=None, timeout=90):
        completed = subprocess.run(["docker", *command], input=input_text, capture_output=True,
                                   text=True, timeout=timeout, check=True)
        return completed.stdout.strip()

    for container, service in ((worker_container, "worker"), (executor_container, "executor")):
        labels = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", container))
        require(labels.get("com.docker.compose.project") == project
                and labels.get("com.docker.compose.service") == service, "container does not belong to the QA stack")
    state_path = "/tmp/codeclassroom-dispatch-loss-" + uuid4().hex + ".json"
    source = Path(__file__).read_text()

    def helper(phase):
        raw = docker("exec", "-i", worker_container, "python", "-", "--inside", phase, state_path,
                     input_text=source)
        result = json.loads(raw)
        require(result.get("status") != "FAIL", "isolated helper failed (details deliberately redacted)")
        return result

    def gateway_counts():
        raw = docker("exec", executor_container, "python", "-c",
                     "import json,sqlite3; c=sqlite3.connect('file:/data/jobs.sqlite3?mode=ro',uri=True); "
                     "print(json.dumps({'total':c.execute('SELECT count(*) FROM jobs').fetchone()[0],"
                     "'active':c.execute(\"SELECT count(*) FROM jobs WHERE status IN ('queued','running')\").fetchone()[0]})); c.close()")
        return json.loads(raw)

    start = time.monotonic()
    report = {"status": "FAIL", "scenario": "A15 application-level loss of a real dispatch response",
              "injection": "real authenticated POST response discarded at adapter boundary; no physical HTTP disconnect",
              "isolation": "random PostgreSQL schema in the dedicated QA stack",
              "timestamp_utc": datetime.now(UTC).isoformat(), "checks": []}
    started_helper = False
    stage = "idle-precondition"
    try:
        before = gateway_counts()
        require(before["active"] == 0, "other QA executions are active; postpone this count-sensitive exercise")
        stage = "discard-real-response"
        started_helper = True
        prepared = helper("prepare")
        stage = "first-gateway-count"
        after_unknown = gateway_counts()
        require(after_unknown["total"] == before["total"] + 1, "unknown dispatch did not add exactly one gateway job")
        report["checks"].append({"name": "real POST accepted, unknown retained, no redispatch", "status": "PASS",
                                 "gateway_jobs_added": 1, **prepared})
        stage = "other-student-and-confirmed-release"
        finished = helper("finish")
        stage = "final-gateway-count"
        after_other = gateway_counts()
        require(after_other["total"] == after_unknown["total"] + 1,
                "other student did not add exactly one gateway job or unrelated clients were active")
        require(after_other["active"] == 0, "real sandbox executions remain active")
        report["checks"].append({"name": "other student runs and operator releases confirmed terminal reservation",
                                 "status": "PASS", "gateway_jobs_added": 1, **finished})
        report.update(status="PASS", gateway_jobs_added_total=2)
    except Exception as error:  # noqa: BLE001 -- redact SQL, request bodies and credentials on every failure path.
        report["error_type"] = type(error).__name__  # Never serialize errors containing SQL, credentials or source.
        report["stage"] = stage
        if isinstance(error, subprocess.CalledProcessError):
            try:
                report["helper_error_type"] = json.loads(error.stdout).get("error_type", "unknown")
            except (ValueError, TypeError):
                pass
        if started_helper:
            try:
                report["failure_cleanup"] = helper("cleanup")
            except Exception:  # noqa: BLE001 -- preserve private state when safe remote cleanup is unconfirmed.
                report["failure_cleanup"] = {"status": "NOT_RUN", "private_state_retained_for_operator": True}
        else:
            report.update(status="NOT_RUN", reason="QA gateway is busy or its idle precondition could not be verified")
    report["seconds"] = round(time.monotonic() - start, 3)
    destination = Path(args.report)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "report": str(destination.resolve()),
                      "seconds": report["seconds"]}, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 2


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--inside":
        try:
            print(json.dumps(inside(sys.argv[2], sys.argv[3])))
        except Exception as error:  # noqa: BLE001 -- never expose SQL, gateway tokens or source in helper stderr.
            print(json.dumps({"status": "FAIL", "error_type": type(error).__name__}))
            return 2
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default="/tmp/codeclassroom-qa.env")
    parser.add_argument("--report", default="artifacts/acceptance/dispatch-loss.json")
    return host(parser.parse_args())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001 -- keep outermost subprocess/config errors credential-free.
        print(json.dumps({"status": "FAIL", "error_type": type(error).__name__}), file=sys.stderr)
        sys.exit(2)
