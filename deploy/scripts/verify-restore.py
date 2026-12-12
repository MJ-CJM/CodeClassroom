#!/usr/bin/env python3
"""Compare all business rows in an isolated restore, without printing row data.

Run after writes have stopped for the backup/verification window. Counts alone
cannot establish that source trees, immutable snapshots, hashes and scores match.
"""
import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

TABLES = (
    "users", "sessions", "classes", "class_members", "assignments", "projects",
    "template_corrections", "nodes", "submissions", "runs", "materials", "material_reads", "material_practices", "alembic_version",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", help="new database created by restore-check.sh")
    parser.add_argument("--env-file", help="optional existing Compose environment file")
    args = parser.parse_args()
    if not re.fullmatch(r"classroom_restore_[a-z0-9_]+", args.database):
        parser.error("database must start classroom_restore_ and contain only lowercase letters/digits/_")
    root = Path(__file__).resolve().parents[2]
    command = ["docker", "compose"]
    if args.env_file:
        command += ["--env-file", str(Path(args.env_file).resolve())]

    def fingerprint(database, table):
        query = f'SELECT row_to_json(t)::text FROM public."{table}" AS t ORDER BY row_to_json(t)::text'
        result = subprocess.run(
            command + ["exec", "-T", "postgres", "psql", "-U", "classroom", "-d", database,
                       "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", query],
            cwd=root, capture_output=True, check=True,
        )
        return len(result.stdout.splitlines()), hashlib.sha256(result.stdout).digest()

    failed = False
    for table in TABLES:
        live = fingerprint("classroom", table)
        restored = fingerprint(args.database, table)
        same = live == restored
        failed |= not same
        print(f"{table}: source={live[0]}, restored={restored[0]}, {'MATCH' if same else 'DIFFERENT'}")
    if failed:
        print("Comparison failed. Check whether writes occurred after the backup; do not replace the live DB.", file=sys.stderr)
        return 1
    print("All business rows and migration version match, including password hashes, source, snapshots and feedback.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError:
        print("Database comparison failed; check Compose access and database names. No row data was printed.", file=sys.stderr)
        sys.exit(1)
