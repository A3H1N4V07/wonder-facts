import pytest
from fakes import FakeLLM, FakeSources, topic, verdict

from wonderfacts.checks import code_checks, topic_allowed
from wonderfacts.llm import parse_json
from wonderfacts.pipeline import Pipeline, same_words
from wonderfacts.sources import select_passages
from wonderfacts.text import edit_distance, sentences, topic_key

SRC = ["Octopuses have three hearts and blue blood.", "An octopus has nine brains, one in each arm.",
       "Octopuses can squeeze through tiny gaps."]


async def run(facts, verdicts=None, **kw):
    return await Pipeline(FakeLLM(facts, verdicts), FakeSources(topic(source=SRC * 8, **kw))).run("octopus")


@pytest.mark.parametrize("a,b", [("volcanoes", "volcano"), ("The Moon", "moon"), ("cows", "cow"), ("Foxes", "fox"),
                                 ("octopi", "octopus"), ("octopuses", "octopus"), ("zombies", "zombie"), ("prizes", "prize"), ("Mars", "mars"), ("POKÉMON", "pokemon"), ("T. rex", "t rex"),
                                 ("the", "the"), ("東京", "東京")])
def test_topic_names(a, b):
    assert topic_key(a) == b


def test_edit_distance_counts_a_swap_once():
    assert edit_distance("cwo", "cow") == 1 and edit_distance("octapus", "octopus") == 1


def test_brief_examples_rejected_by_code_alone():
    ev = "An octopus has three hearts."
    assert "clear" in code_checks("They have three of them.", ev)
    assert "true" in code_checks("An octopus has four hearts.", ev)
    assert "safe" in code_checks("Octopuses like to drink beer.", ev)
    assert "clear" in code_checks("An octopus has hearts. It has three.", ev)
    assert "clear" in code_checks("An octopus " + "x" * 140 + ".", ev)
    assert "true" in code_checks("An octopus has hearts.", "")
    assert "clear" in code_checks("Other scientists say an octopus has hearts.", ev)
    assert code_checks("Octopuses have three hearts.", ev) == {}


def test_brief_repeat_example():
    assert same_words("Octopus hearts: three of them.", "Octopuses have three hearts.")
    assert not same_words("Octopuses have two hearts.", "Octopuses have three hearts.")


def test_unsafe_topics():
    assert not topic_allowed("porn") and topic_allowed("Essex") and topic_allowed("octopus")


def test_sentences_and_json():
    assert len(sentences("Dr. Smith met J. Doe. They ran!")) == 2
    assert parse_json('Sure:\n```json\n{"a": [1]}\n``` done') == {"a": [1]}


def test_passages_skip_sections_and_later_passes_are_new():
    text = "Lead paragraph " + "x" * 80 + ".\n== References ==\n" + "Hidden reference " * 8 + ".\n== Life ==\n" + \
        "\n".join(f"Paragraph {i} " + "word " * 40 + "end." for i in range(10))
    a, b = select_passages(text, 900), select_passages(text, 900, 1)
    assert a and b and not {s.text for s in a} & {s.text for s in b}
    assert not any("Hidden" in s.text for s in a + b)
    assert select_passages(text, 900, 99) == []


async def test_kept_fact_has_evidence_checks_and_cost():
    r = await run([("Octopuses have three hearts.", [1])])
    (c,) = r.kept
    assert c.evidence[0]["quote"] == SRC[0]
    assert set(c.checks) == {"true", "safe", "fun", "age", "clear", "neutral", "new"}
    assert r.lines()[0]["cost_usd"] == pytest.approx(0.003) and r.lines()[0]["rank"] == 1


@pytest.mark.parametrize("bad,check", [({"true": "no"}, "true"), ({"true": "unsure"}, "true"), ({"safe": "no"}, "safe"),
                                       ({"fun": 2}, "fun"), ({"age": 0}, "age"), ({"clear": False}, "clear"),
                                       ({"neutral": False}, "neutral")])
async def test_one_failed_check_rejects_with_a_reason(bad, check):
    r = await run([("Octopuses have three hearts.", [1])], [verdict(1, **bad)])
    assert not r.kept and r.rejected[0].checks[check]["pass"] is False and r.rejected[0].reasons


async def test_silence_is_not_a_pass():
    r = await run([("Octopuses have three hearts.", [1])], [])
    assert not r.kept and "no answer" in r.rejected[0].reasons[0]


async def test_repeats_within_a_run():
    r = await run([("Octopuses have three hearts.", [1]), ("Three hearts have octopuses.", [1]),
                   ("An octopus has nine brains.", [2])])
    assert len(r.kept) == 2 and "new" in r.rejected[0].checks


async def test_repeat_of_a_rejected_claim_is_not_a_repeat():
    r = await run([("Octopuses have three hearts.", [1]), ("An octopus has nine brains.", [2])],
                  [verdict(1, fun=1), verdict(2, dup="C1")])
    assert [c.text for c in r.kept] == ["An octopus has nine brains."]


async def test_best_first_and_at_most_ten():
    words = "ant bat cod dog eel fox gnu hen ibex jay kiwi lion".split()
    facts = [(f"Octopuses can squeeze past a {w}.", [3]) for w in words]
    r = await run(facts, [verdict(i, fun=3 + i % 3) for i in range(1, 13)])
    assert len(r.kept) == 10 and [c.score for c in r.kept] == sorted((c.score for c in r.kept), reverse=True)
    assert len(r.rejected) == 2 and "best 10" in r.rejected[0].reasons[0]


async def test_no_article_and_unsafe_topic_return_nothing():
    r = await Pipeline(FakeLLM([]), FakeSources()).run("zzqx")
    assert not r.kept and r.note == "no article"
    r = await Pipeline(FakeLLM([]), FakeSources()).run("porn")
    assert "not suitable" in r.note and r.cost_usd == 0


async def test_living_person_gets_the_stricter_prompt():
    llm = FakeLLM([("Octopuses have three hearts.", [1])])
    await Pipeline(llm, FakeSources(topic(source=SRC * 3, living_person=True))).run("x")
    assert all("living person" in p for step, p in llm.prompts if step != "doubt")


def test_topic_kind_sets_the_framing_rules():
    from wonderfacts.prompts import notes
    t = topic()
    assert notes(t) == ""
    t.description = "fictional giant monster"
    assert "fictional" in notes(t)
    t.description = "Hindu god of beginnings"
    assert "religion" in notes(t)


async def test_second_look_can_reject():
    llm = FakeLLM([("Octopuses have three hearts.", [1]), ("An octopus has nine brains.", [2])], wrong=["C2", "C9"])
    r = await Pipeline(llm, FakeSources(topic(source=SRC * 3))).run("octopus")
    assert [c.text for c in r.kept] == ["Octopuses have three hearts."] and "second look" in r.rejected[0].reasons[0]


@pytest.mark.parametrize("fact", ["The Great Wall is not visible to the naked eye from the Moon.",
                                  "It takes 5 hours for light to reach Pluto.", "There are mountains of ice on Pluto."])
def test_good_facts_that_code_once_rejected(fact):
    assert code_checks(fact, fact) == {}


@pytest.mark.parametrize("fact", ["A detached foot in a boot was found on Mount Everest.",
                                  "Over 200 bodies remain on Mount Everest."])
def test_remains_are_not_for_children(fact):
    assert "safe" in code_checks(fact, fact)


def test_size_words():
    assert "true" not in code_checks("Dinosaurs died out 66 million years ago.", "Dinosaurs died out 66 Ma.")
    assert "true" in code_checks("Dinosaurs died out 66 million years ago.", "Dinosaurs died out 66 thousand years ago.")


def test_awake_hours():
    from wonderfacts.api import awake_now
    assert awake_now("3-18", 3) and awake_now("3-18", 17)
    assert not awake_now("3-18", 18) and not awake_now("", 5)
    
async def test_friendly_message_when_nothing_is_kept():
    r = await run([("Octopuses have three hearts.", [1])], [verdict(1, fun=1)])
    assert r.kept == []
    assert "try another topic" in r.note      
