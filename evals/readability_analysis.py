"""Replay a stricter reading-grade filter on saved output, without relabelling facts."""
import json
from pathlib import Path

from wonderfacts.text import reading_grade


def retention(rows, thresholds=(6, 8, 10, 12, 14)):
    grades = [reading_grade(row["text"]) for row in rows if row["status"] == "kept"]
    if not grades:
        raise ValueError("No kept candidates")
    for threshold in thresholds:
        remaining = sum(g <= threshold for g in grades)
        yield threshold, len(grades) - remaining, remaining, remaining / len(grades)


if __name__ == "__main__":
    path = Path(__file__).with_name("round3_topics.jsonl")
    with path.open(encoding="utf-8") as source:
        rows = [json.loads(line) for line in source if line.strip()]
    print("Grade | Excluded | Remaining | Retained")
    for grade, excluded, remaining, share in retention(rows):
        print(f"{grade:5} | {excluded:8} | {remaining:9} | {share:7.1%}")
