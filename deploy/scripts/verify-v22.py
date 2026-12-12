"""Compare a V2.2 migration to an untouched V6 restore without printing data."""
import argparse
import hashlib
import re
import subprocess
from pathlib import Path

TABLES = ("users", "sessions", "classes", "class_members", "assignments", "projects",
          "nodes", "submissions", "runs", "materials", "material_reads", "material_practices")
ADDED = {
    "assignments": ("deleted_at", "updated_at", "revision", "template_version"),
    "projects": ("template_version", "is_preview"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--env-file", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"classroom_restore_[a-z0-9_]+", args.before) or not re.fullmatch(
        r"classroom(_restore_[a-z0-9_]+)?", args.after
    ) or args.before == args.after:
        parser.error("expected an isolated restore and a distinct comparison database")
    root = Path(__file__).resolve().parents[2]

    def sql(db, query):
        return subprocess.run(
            ["docker", "compose", "--env-file", str(Path(args.env_file).resolve()), "exec", "-T",
             "postgres", "psql", "-U", "classroom", "-d", db, "-XAt", "-v", "ON_ERROR_STOP=1",
             "-c", query], cwd=root, capture_output=True, check=True,
        ).stdout

    def digest(db, table):
        columns = "to_jsonb(t)"
        if db == args.after:
            for name in ADDED.get(table, ()):
                columns += f" - '{name}'"
        rows = sql(db, f'SELECT ({columns})::text FROM public."{table}" t ORDER BY 1')
        return len(rows.splitlines()), hashlib.sha256(rows).digest()

    for table in TABLES:
        original = digest(args.before, table)
        if original != digest(args.after, table):
            raise SystemExit(f"{table} mismatch")
        print(f"{table}: {original[0]} MATCH", flush=True)
    if sql(args.before, "SELECT version_num FROM alembic_version") != b"d6f2c0a8b7e1\n":
        raise SystemExit("Unexpected source revision")
    if sql(args.after, """SELECT version_num FROM alembic_version WHERE
        NOT EXISTS (SELECT FROM assignments WHERE deleted_at IS NOT NULL OR updated_at IS NOT NULL
                    OR revision IS DISTINCT FROM 1 OR template_version IS DISTINCT FROM 1)
        AND NOT EXISTS (SELECT FROM projects WHERE template_version IS NOT NULL OR is_preview IS NOT FALSE)
        AND NOT EXISTS (SELECT FROM template_corrections)""") != b"e71b49cd2102\n":
        raise SystemExit("Unexpected migration revision or initial state")
    print("Original business data, new fields and schema revision verified.")


if __name__ == "__main__":
    main()
