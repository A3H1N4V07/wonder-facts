import pytest

from evals import readability_analysis as analysis


def test_cutoff_includes_boundary_and_excludes_rejected_rows(monkeypatch):
    monkeypatch.setattr(analysis, "reading_grade", float)
    rows = [{"status": "kept", "text": "8"}, {"status": "kept", "text": "9"},
            {"status": "rejected", "text": "3"}]
    assert list(analysis.retention(rows, (8, 9))) == [(8, 1, 1, 0.5), (9, 0, 2, 1)]


def test_empty_kept_set():
    with pytest.raises(ValueError, match="No kept"):
        list(analysis.retention([]))
