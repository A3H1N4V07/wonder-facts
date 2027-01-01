import random

from evals.common import corrupt, wilson


def test_corruption_changes_the_claim():
    for t in ["An octopus has 9 brains.", "Octopuses have three hearts.", "The blue whale is the largest animal."]:
        broken = corrupt(t, random.Random(1))
        assert broken and all(x != t for _, x in broken)


def test_wilson_is_not_overconfident():
    w = wilson(300, 300)
    assert w["value"] == 1 and 0.98 < w["low"] < 0.99
