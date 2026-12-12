#!/usr/bin/env python3
"""Run pinned official k6 in Docker and capture classroom resource samples."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

K6_IMAGE = "grafana/k6@sha256:e66db15b860113878fa74670e31f5e274830b7b6e42c8bff28b2f2d86a257603"


def read_command(arguments):
    return subprocess.run(arguments, check=True, capture_output=True, text=True, timeout=15).stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assignment", required=True, type=UUID)
    parser.add_argument("--accounts", required=True, type=Path)
    parser.add_argument("--students", type=int, default=40)
    parser.add_argument("--base-url", default="http://host.docker.internal:8081")
    parser.add_argument("--origin", default="http://127.0.0.1:8081")
    parser.add_argument("--scope", default="codeclassroom-qa")
    parser.add_argument("--run-p95-ms", type=int, default=120000)
    parser.add_argument("--grade-p95-ms", type=int, default=180000)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/v1-acceptance"))
    args = parser.parse_args()
    if args.students < 1:
        parser.error("students must be positive")
    root = Path(__file__).resolve().parents[2]
    accounts = args.accounts.resolve()
    if not accounts.is_file():
        parser.error("accounts file does not exist")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = f"k6-{args.students}"
    command = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
               "-v", f"{root / 'tests'}:/tests:ro", "-v", f"{accounts}:/accounts.json:ro",
               "-v", f"{output}:/results", K6_IMAGE, "run", "--quiet", "--summary-export",
               f"/results/{name}.json", "-e", f"BASE_URL={args.base_url}",
               "-e", f"ORIGIN={args.origin}", "-e", f"ASSIGNMENT_ID={args.assignment}",
               "-e", "ACCOUNTS_FILE=/accounts.json", "-e", f"STUDENTS={args.students}",
               "-e", f"RUN_P95_MS={args.run_p95_ms}", "-e", f"GRADE_P95_MS={args.grade_p95_ms}",
               "/tests/load/classroom.js"]
    engine = json.loads(read_command(["docker", "info", "--format", "{{json .}} "]))
    evidence = {"students": args.students, "scope": args.scope, "k6_image": K6_IMAGE,
                "engine": {key: engine[key] for key in ("OSType", "Architecture", "NCPU", "MemTotal", "ServerVersion")},
                "run_p95_ms_limit": args.run_p95_ms, "grade_p95_ms_limit": args.grade_p95_ms,
                "samples": []}
    container_ids = read_command(["docker", "ps", "--filter", f"label=com.docker.compose.project={args.scope}", "-q"]).splitlines()
    if container_ids:
        image_records = read_command(["docker", "inspect", "--format",
                                      '{"name":{{json .Name}},"image_id":{{json .Image}}}', *container_ids])
        evidence["runtime_images"] = [json.loads(line) for line in image_records.splitlines() if line]
    started = time.monotonic()
    log = output / f"{name}.log"
    with log.open("w") as stream:
        process = subprocess.Popen(command, cwd=root, stdout=stream, stderr=subprocess.STDOUT)
        try:
            while process.poll() is None:
                if time.monotonic() - started > 540:
                    process.terminate()
                    raise TimeoutError("classroom load exceeded the 9-minute test envelope")
                try:
                    names = read_command(["docker", "ps", "--filter", f"label=codeclassroom.sandbox={args.scope}",
                                          "--format", "{{.Names}} "]).splitlines()
                    raw = read_command(["docker", "stats", "--no-stream", "--format", "{{json .}} "])
                    evidence["samples"].append({"elapsed_seconds": round(time.monotonic() - started, 3),
                                                "active_sandboxes": len(names),
                                                "containers": [json.loads(line) for line in raw.splitlines() if line]})
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
                    evidence["samples"].append({"elapsed_seconds": round(time.monotonic() - started, 3),
                                                "sampling_error": True})
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            evidence["exit_code"] = process.returncode
            evidence["elapsed_seconds"] = round(time.monotonic() - started, 3)
            evidence["max_active_sandboxes"] = max((item.get("active_sandboxes", 0) for item in evidence["samples"]), default=0)
            (output / f"{name}-resources.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(log.read_text())
    print(json.dumps({"students": args.students, "exit_code": process.returncode,
                      "elapsed_seconds": evidence["elapsed_seconds"],
                      "max_active_sandboxes": evidence["max_active_sandboxes"]}))
    return process.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError, TimeoutError) as error:
        print(f"Load test setup failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(2)
