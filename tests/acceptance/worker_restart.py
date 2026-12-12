#!/usr/bin/env python3
"""Interrupt a QA worker or gateway after token persistence; verify no redispatch.

Run in an otherwise idle QA stack. Gateway job-count comparison requires other
test clients to be paused. Existing classroom records are never read or edited.
"""

import argparse
import re
import subprocess
import sys
import time

from api_smoke import Acceptance, main_program, require, start_run, template, wait_run


def docker(*arguments):
    result = subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True, timeout=30)
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8081")
    parser.add_argument("--credentials", required=True)
    parser.add_argument("--worker-container", default="codeclassroom-qa-worker-1")
    parser.add_argument("--executor-container", default="codeclassroom-qa-executor-1")
    parser.add_argument("--fault", choices=("worker-kill", "executor-pause"), default="worker-kill")
    parser.add_argument("--report", default="artifacts/acceptance/worker-restart.json")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    for container in (args.worker_container, args.executor_container):
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", container) or "qa" not in container.lower():
            parser.error("container names must explicitly identify a QA stack")
    suite = Acceptance(args)
    client, _, _ = suite.student("restart")
    assignment = suite.assignment("Worker中断恢复", template({
        "src/Main.java": main_program('Thread.sleep(3000); System.out.println("same-job-after-restart");'),
    }))
    project = suite.claim(client, assignment)

    def count_jobs():
        return int(docker("exec", args.executor_container, "python", "-c",
                          "import sqlite3; c=sqlite3.connect('file:/data/jobs.sqlite3?mode=ro',uri=True); "
                          "print(c.execute('SELECT count(*) FROM jobs').fetchone()[0]); c.close()"))

    def recover():
        before = count_jobs()
        run = start_run(client, project)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            observed = client.call(f"/runs/{run['id']}")
            if observed["status"] == "running":
                break
            require(observed["status"] not in {"finished", "platform_error"}, "task ended before worker interruption")
            time.sleep(0.1)
        else:
            raise AssertionError("run did not reach the persisted-token running state")
        require(count_jobs() == before + 1, "gateway did not record exactly one dispatched job")
        stopped = paused = False
        try:
            if args.fault == "worker-kill":
                docker("kill", "--signal", "KILL", args.worker_container)
                stopped = True
                docker("start", args.worker_container)
                stopped = False
            else:
                docker("pause", args.executor_container)
                paused = True
                # Exceeds the adapter's 10-second HTTP read timeout, forcing
                # transient poll failure while preserving its known token.
                time.sleep(15)
                docker("unpause", args.executor_container)
                paused = False
            completed = wait_run(client, run, args.timeout)
        finally:
            if stopped:
                docker("start", args.worker_container)
            if paused:
                docker("unpause", args.executor_container)
        require(completed["result_json"].get("verdict") == "success", "recovered run was not successful")
        require(completed["result_json"].get("stdout") == "same-job-after-restart\n", "recovered run output mismatch")
        require(count_jobs() == before + 1, "worker recovery dispatched the task more than once, or other tests were active")
        same = client.call(f"/runs/{run['id']}")
        require(same == completed, "late worker activity changed the completed result")
        return {"run_id": run["id"], "gateway_jobs_added": 1,
                "worker_container": args.worker_container, "fault": args.fault,
                "recovery": "persisted token, same job"}

    name = ("A15 abrupt worker termination recovers the same token without duplicate dispatch"
            if args.fault == "worker-kill" else "A15 gateway outage recovers the known token without duplicate dispatch")
    suite.check(name, recover)
    return suite.report()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"QA worker-restart exercise failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(2)
