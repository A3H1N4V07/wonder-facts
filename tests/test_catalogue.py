import asyncio

from fakes import FakeLLM, FakeSources, topic, verdict

from wonderfacts.llm import ModelError
from wonderfacts.pipeline import Pipeline

SRC = ["Octopuses have three hearts.", "An octopus has nine brains.", "Octopuses can squeeze through tiny gaps."]
FACTS = [(s, [i]) for i, s in enumerate(SRC, 1)]


async def add(cat, t, facts=FACTS):
    run = await Pipeline(FakeLLM(facts), FakeSources(t), cat).run(t.title)
    return run, await cat.store(run)


async def octopus(cat):
    return await add(cat, topic(names=["octopuses", "octopi", "devilfish"], source=SRC * 4))


async def get(cat, name, reader="r", age=6, strict=True, n=10, **kw):
    return await cat.fetch(name, reader, age, strict, n, **kw)


async def test_matching(cat):
    await octopus(cat)
    for name, how in [("Octopuses", "name"), ("the octopus", "name"), ("devilfish", "name"), ("octapus", "spelling"),
                      ("octopsu", "spelling"), ("octtopus", "spelling")]:
        r = await get(cat, name, reader=name, n=1)
        assert (r["status"], r["matched_by"]) == ("ok", how), name
    assert (await get(cat, "giraffe"))["status"] == "unknown_topic"


async def test_short_names_do_not_drift_to_other_words(cat):
    await add(cat, topic("Cattle", "Q2", ["cow"], source=["Cows have best friends."] * 6), [("Cows have best friends.", [1])])
    assert (await get(cat, "cwo"))["topic"]["title"] == "Cattle"
    assert (await get(cat, "cob"))["status"] == "unknown_topic"


async def test_same_name_different_things(cat):
    a = ["Mercury is the smallest planet."]
    b = ["Mercury is a metal that flows like water."]
    await add(cat, topic("Mercury (planet)", "Q3", ["mercury"], 200, source=a * 6), [(a[0], [1])])
    await add(cat, topic("Mercury (element)", "Q4", ["mercury"], 100, source=b * 6), [(b[0], [1])])
    r = await get(cat, "mercury")
    assert r["topic"]["title"] == "Mercury (planet)" and r["other_meanings"][0]["title"] == "Mercury (element)"
    r = await get(cat, "", topic_id=r["other_meanings"][0]["id"])
    assert "metal" in r["facts"][0]["text"]


async def test_never_twice_even_when_requests_race(cat):
    await octopus(cat)
    rs = await asyncio.gather(*(get(cat, "octopus", n=1) for _ in range(10)))
    ids = [f["id"] for r in rs for f in r["facts"]]
    assert len(ids) == len(set(ids))
    while (r := await get(cat, "octopus", n=1))["facts"]:
        ids.append(r["facts"][0]["id"])
    assert sorted(ids) == [1, 2, 3] and r["status"] == "all_seen"


async def test_age_and_safety_filters(cat):
    await octopus(cat)
    await cat.pool.execute("UPDATE shelf SET min_age = 9 WHERE fact_id = 1")
    await cat.pool.execute("UPDATE shelf SET safety = 1 WHERE fact_id = 2")
    assert {f["id"] for f in (await get(cat, "octopus", "a"))["facts"]} == {3}
    assert {f["id"] for f in (await get(cat, "octopus", "b", age=9))["facts"]} == {1, 3}
    assert {f["id"] for f in (await get(cat, "octopus", "c", age=9, strict=False))["facts"]} == {1, 2, 3}


async def test_rerun_reuses_and_other_topic_is_refused(cat):
    first, s1 = await octopus(cat)
    again, s2 = await octopus(cat)
    assert s1["stored"] == 3 and s2["stored"] == 0
    assert {c.text for c in again.kept} == {c.text for c in first.kept} and all(c.fact_id for c in again.kept)
    t = topic("Cephalopod", "Q9", source=["Octopus hearts: three of them."] * 6)
    run, _ = await add(cat, t, [("Octopus hearts: three of them.", [1])])
    assert not run.kept and "repeats stored fact" in run.rejected[0].reasons[0]


async def test_racing_runs_store_a_fact_once(cat):
    runs = [await Pipeline(FakeLLM(FACTS), FakeSources(topic(source=SRC * 4)), cat).run("octopus") for _ in range(4)]
    out = await asyncio.gather(*(cat.store(r) for r in runs))
    assert sum(o["stored"] for o in out) == 3
    assert await cat.pool.fetchval("SELECT count(*) FROM facts") == 3


async def test_pull_is_immediate_recorded_and_permanent(cat):
    await octopus(cat)
    assert await cat.pull(1, "source was wrong", "robin") and not await cat.pull(1, "again", "robin")
    assert 1 not in {f["id"] for f in (await get(cat, "octopus"))["facts"]}
    a = await cat.audit(1)
    assert a["evidence"][0]["quote"] and a["checks"]["true"]["pass"]
    assert a["history"][-1]["reason"] == "source was wrong" and a["history"][-1]["actor"] == "robin"
    run, _ = await octopus(cat)
    assert any("was pulled" in c.reasons[0] for c in run.rejected)


async def test_queue_dedupes_and_remembers_empty_topics(cat):
    a = await cat.enqueue("Wombats", "fetch")
    assert await cat.enqueue("wombat", "fetch") == a
    job = await cat.take()
    assert job["id"] == a and await cat.take() is None
    await cat.finish(a, 0, {})
    assert await cat.enqueue("wombat", "fetch") is None and await cat.enqueue("wombat", "visitor") != a


async def test_other_meanings_are_offered_before_they_have_facts(cat):
    src = ["Mercury is the smallest planet."]
    t = topic("Mercury (planet)", "Q3", ["mercury"], 200, source=src * 6, other_meanings=[
        {"title": "Mercury (element)", "qid": "Q4", "description": "metal", "popularity": 100}])
    t.query = "Mercury"
    await add(cat, t, [(src[0], [1])])
    r = await get(cat, "mercury")
    assert r["topic"]["title"] == "Mercury (planet)" and r["other_meanings"][0]["title"] == "Mercury (element)"
    r = await get(cat, "", topic_id=r["other_meanings"][0]["id"])
    assert r["status"] == "unknown_topic" and r["topic"]["title"] == "Mercury (element)"


async def test_says_which_settings_have_facts(cat):
    await octopus(cat)
    await cat.pool.execute("UPDATE shelf SET min_age = 9")
    r = await get(cat, "octopus")
    assert r["status"] == "no_facts" and r["has_facts_at"] == {"age": "9-12", "safety": "strict"}


async def test_repeats_are_still_caught_without_embeddings(cat):
    class NoEmbeddings(FakeLLM):
        async def embed(self, texts, calls):
            raise ModelError("quota")
    await octopus(cat)
    new = "Octopuses have got three separate hearts."
    llm = NoEmbeddings([(new, [1]), ("Octopuses taste with their suckers.", [2])], [verdict(1, dup="S1"), verdict(2)])
    t = topic("Cephalopod", "Q9", source=[new, "Octopuses taste with their suckers."] * 4)
    run = await Pipeline(llm, FakeSources(t), cat).run("cephalopod")
    assert "similar stored fact S1" in llm.prompts[1][1]
    assert [c.text for c in run.kept] == ["Octopuses taste with their suckers."]
    assert (await cat.store(run))["stored"] == 1
    assert await cat.fill_vectors(FakeLLM([])) == 1 and await cat.fill_vectors(FakeLLM([])) == 0
