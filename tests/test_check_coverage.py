from bench.run import fact_rows, writer_report
from wonderfacts.pipeline import Candidate


def test_missing_is_distinct_from_pass_and_failure():
    candidates = [
        Candidate("A", [], checks={"safe": {"pass": True}}),
        Candidate("B", [], checks={"safe": {"pass": False}}),
        Candidate("C", [], checks={"clear": {"pass": False}}),
    ]
    runs = [{"topic": "demo", "cands": candidates, "calls": []}]
    report = writer_report(runs)
    assert report["pass_rate"]["safe"] == 0.5
    assert report["check_outcomes"]["safe"] == {
        "passed": 1, "failed": 1, "missing": 1, "rate": 0.5
    }
    assert report["pass_rate"]["fun"] is None
    assert report["pass_rate"]["clear"] == 0
    assert fact_rows({"model": runs})[2]["checks"] == candidates[2].checks


def test_no_completed_topics():
    report = writer_report([])
    assert report["pass_rate"] is None
    assert report["check_outcomes"]["safe"]["missing"] == 0
