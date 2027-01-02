"""Audit recorded check outcomes without calling a model."""
import argparse
import json
from pathlib import Path

from wonderfacts.pipeline import CHECKS


def summarize(records):
    # Rejected candidates can lack positive verdicts for unrelated checks.
    # Absence tells us neither that a check ran nor that it passed.
    result = {}
    for name in CHECKS:
        values = [checks.get(name, {}).get("pass") for checks in records]
        passed = sum(v is True for v in values)
        failed = sum(v is False for v in values)
        observed = passed + failed
        result[name] = dict(passed=passed, failed=failed, missing=len(values) - observed,
                            rate=round(passed / observed, 3) if observed else None)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows or any("checks" not in row for row in rows):
        parser.error("Expected candidate JSONL with a checks object on every row")
    print(f"{len(rows)} candidates")
    print("check     passed  failed  missing")
    for name, s in summarize([row["checks"] for row in rows]).items():
        print(f"{name:8} {s['passed']:7} {s['failed']:7} {s['missing']:8}")


if __name__ == "__main__":
    main()
