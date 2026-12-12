#!/usr/bin/env python3
"""Print only row counts and full-row SHA256 fingerprints of the application DB.

Run with the API container's existing DATABASE_URL environment variable. This
script never reads .env files and needs only the psycopg dependency already in
that container. For example, stream this file into each API container with
``docker compose exec -T api python - < deploy/scripts/database-fingerprint.py``.

Like verify-restore.py, every column comes from PostgreSQL row_to_json, rows are
sorted, and a newline terminates every row before hashing. Here JSON keys and
numbers are additionally canonicalized in Python, UTF-8 byte ordering replaces
database collation, and PostgreSQL timestamps use UTC/ISO formatting. This makes
logical ARM64/AMD64 restores comparable without exposing source or credentials.
JSON strings retain their exact Unicode contents; numbers retain full precision.

All tables are read in one REPEATABLE READ, READ ONLY transaction. Stop writers
before the source fingerprint/backup window and keep the restored DB untouched
until comparison; separate invocations cannot otherwise share a snapshot. This
checks table contents, not schema, indexes, constraints, grants, or sequences.
Canonical rows for one table are held in memory while sorting.
"""

import argparse
from decimal import Decimal
import hashlib
import json
import os
import sys


TABLES = (
    "users", "sessions", "classes", "class_members", "assignments", "projects",
    "template_corrections", "nodes", "submissions", "runs", "materials", "material_reads", "material_practices", "alembic_version",
)


def canonical_number(value):
    """Use one exact JSON representation without Decimal context rounding."""
    number = value if isinstance(value, Decimal) else Decimal(value)
    if not number.is_finite():
        raise ValueError("Non-finite JSON number")
    sign, digits, exponent = number.as_tuple()
    if not any(digits):
        return "0"
    digits = list(digits)
    while digits[-1] == 0:
        digits.pop()
        exponent += 1
    coefficient = ("-" if sign else "") + "".join(str(digit) for digit in digits)
    return coefficient + (f"e{exponent}" if exponent else "")


def canonical_json(value):
    """Serialize parsed PostgreSQL JSON deterministically, without float loss."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, Decimal)):
        return canonical_number(value)
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(
            canonical_json(key) + ":" + canonical_json(value[key])
            for key in sorted(value)
        ) + "}"
    raise TypeError("Unsupported JSON value")


def reject_non_json_number(value):
    raise ValueError("Non-standard JSON number")


def fingerprint_rows(rows):
    """Return counts and SHA256 only; never return or print canonical row data."""
    canonical_rows = []
    for row in rows:
        parsed = json.loads(row, parse_float=Decimal, parse_constant=reject_non_json_number)
        if not isinstance(parsed, dict):
            raise ValueError("Expected a row object")
        canonical_rows.append(canonical_json(parsed).encode("utf-8") + b"\n")
    canonical_rows.sort()
    digest = hashlib.sha256()
    for row in canonical_rows:
        digest.update(row)
    return {"rows": len(canonical_rows), "sha256": digest.hexdigest()}


def database_fingerprints(database_url, tables):
    # Import only after --self-test, which runs with the Python standard library.
    import psycopg

    if database_url.startswith("postgresql+psycopg://"):
        database_url = "postgresql://" + database_url[len("postgresql+psycopg://"):]
    result = {}
    with psycopg.connect(database_url, autocommit=True) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.execute("SET LOCAL TIME ZONE 'UTC'")
            connection.execute("SET LOCAL DateStyle TO 'ISO, YMD'")
            connection.execute("SET LOCAL IntervalStyle TO 'iso_8601'")
            connection.execute("SET LOCAL extra_float_digits TO 3")
            for table in tables:
                # Table names come exclusively from the fixed allowlist above.
                with connection.cursor(name=f"fingerprint_{table}") as cursor:
                    cursor.execute(f'SELECT row_to_json(t)::text FROM public."{table}" AS t')
                    result[table] = fingerprint_rows(row[0] for row in cursor)
    return result


def self_test():
    """Synthetic data only: no imports, connections, or environment access."""
    first = [
        '{"id":"2","nested":{"b":100.00,"a":[true,null,"\\u4e2d\\ntext"]}}',
        '{"id":"1","value":9007199254740993,"small":0.00100}',
    ]
    reordered = [
        '{ "small": 1e-3, "value": 9007199254740993, "id": "1" }',
        '{"nested":{"a":[true,null,"中\\ntext"],"b":1e2},"id":"2"}',
    ]
    reference = fingerprint_rows(first)
    assert reference == fingerprint_rows(reordered), "Ordering/formatting changed the digest"
    assert reference["rows"] == 2
    assert reference != fingerprint_rows(first + first[:1]), "Duplicate row was lost"
    assert reference != fingerprint_rows(first[:1]), "Missing row was lost"
    changed = [first[0], first[1].replace("9007199254740993", "9007199254740992")]
    assert reference != fingerprint_rows(changed), "Integer precision was lost"
    assert fingerprint_rows(['{"n":123456789012345678901234567890.000}']) == fingerprint_rows(
        ['{"n":123456789012345678901234567890}']
    ), "Decimal context rounded the number"
    assert fingerprint_rows(['{"n":-0.00}']) == fingerprint_rows(['{"n":0}'])
    assert fingerprint_rows(['{"n":null}']) != fingerprint_rows(['{}'])
    assert fingerprint_rows(['{"n":true}']) != fingerprint_rows(['{"n":1}'])
    assert fingerprint_rows([]) == {"rows": 0, "sha256": hashlib.sha256(b"").hexdigest()}
    try:
        fingerprint_rows(['{"n":NaN}'])
    except ValueError:
        pass
    else:
        raise AssertionError("Non-standard JSON number was accepted")
    print("Self-test passed: ordering, Unicode, exact numbers, duplicates, and content changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--exclude-sessions", action="store_true",
        help="omit sessions only; defaults to all business tables plus alembic_version",
    )
    parser.add_argument("--self-test", action="store_true", help="run synthetic standard-library checks only")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is required in the API container environment.", file=sys.stderr)
        return 1
    tables = tuple(table for table in TABLES if not (args.exclude_sessions and table == "sessions"))
    # Buffer the complete result so errors cannot produce a partial manifest.
    result = database_fingerprints(database_url, tables)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Driver exceptions may contain URLs, SQL, or data. Keep them private.
        print(
            "Database fingerprint failed. Check DATABASE_URL, read access, and required tables. "
            "No row data or connection details were printed.",
            file=sys.stderr,
        )
        sys.exit(1)
