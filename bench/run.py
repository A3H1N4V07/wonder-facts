"""Compare models in each job. Every model sees the same topics, sources and prompts.

  EMBEDDING_MODEL=hash python -m bench.run --generators a,b --verifiers x,y --judge j \
      --topics-from evals/round3_topics.jsonl --gold evals/round3.json

Writers: the checker is held fixed, then a judge from outside the pipeline rates every
  kept fact. The facts of all writers are shuffled together, so it cannot tell whose is whose.
Checkers: facts that the judge approved must pass, including ones our own checker had
  rejected, and the same facts broken by code must not.
Speed is the model's own answer time. Waiting for a free-tier slot is not counted.
If the judge's quota ran out, judge the saved facts later:
  python -m bench.run --judge j --out bench/round2.json
Stopped runs resume from the cache (CACHE_DIR). Embeddings only matter with a catalogue,
so the offline ones are fine here; the real ones would add about $0.005 per 1,000 facts.
"""
import argparse
import asyncio
import json
import random
from collections import Counter
from pathlib import Path

import httpx

from bench.coverage_report import summarize
from evals.common import appeal, judge, wilson
from evals.run import check_lies
from wonderfacts.config import settings
from wonderfacts.llm import LLM, ModelError
from wonderfacts.pipeline import CHECKS, Pipeline
from wonderfacts.sources import Sources


def speed(calls):
    xs = sorted(c.seconds for c in calls if c.seconds)
    return {"p50_s": round(xs[len(xs) // 2], 2), "max_s": round(xs[-1], 2), "calls": len(xs)} if xs else None


def per_1000(calls, n):
    return round(sum(c.cost_usd for c in calls) / n * 1000, 4) if n else None


async def one_topic(llm, model, t):
    """A writer on a topic. Spending on a failed topic still counts."""
    calls, pipe = [], Pipeline(llm, None)
    try:
        cands = await pipe.generate(t, calls, [model])
    except ModelError as e:
        return {"topic": t.title, "calls": calls, "writer_error": str(e)[:200]}
    try:
        await pipe.check(t, cands, calls)
    except ModelError as e:
        return {"topic": t.title, "calls": calls, "checker_error": str(e)[:200]}
    return {"topic": t.title, "calls": calls, "cands": cands}


def writer_report(runs):
    done = [r for r in runs if "cands" in r]
    cands = [c for r in done for c in r["cands"]]
    counts = [sum(c.status == "kept" for c in r["cands"]) for r in done]
    kept, listed = sum(counts), sum(min(n, settings.max_kept) for n in counts)
    outcomes = summarize([c.checks for c in cands])
    calls = [c for r in runs for c in r["calls"]]
    mine = [c for c in calls if c.step == "generate"]
    return {"topics_done": len(done), "written": len(cands), "kept": kept,
            "kept_share": wilson(kept, len(cands)), "listed": listed,
            "listed_per_topic": round(listed / len(done), 1) if done else None,
            "check_outcomes": outcomes,
            "pass_rate": {k: outcomes[k]["rate"] for k in CHECKS} if cands else None,
            # The product lists at most 10 per topic, so that is what the cost is divided by.
            "pipeline_cost_per_1000_listed": per_1000(calls, listed),
            "writer_cost_per_1000_listed": per_1000(mine, listed), "speed": speed(mine),
            "writer_failures": {r["topic"]: r["writer_error"] for r in runs if "writer_error" in r},
            "checker_failures": {r["topic"]: r["checker_error"] for r in runs if "checker_error" in r}}


def fact_rows(runs):
    return [{"writer": m, "topic": r["topic"], "text": c.text, "status": c.status, "reasons": c.reasons, "checks": c.checks,
             "evidence": [{"quote": e["quote"], "retrieved_at": e["retrieved_at"]} for e in c.evidence]}
            for m, rs in runs.items() for r in rs for c in r.get("cands", [])]


async def judge_writers(llm, models, rows):
    """Blind: every writer's kept facts in one shuffled pile."""
    pile = [r for r in rows if r["status"] == "kept"]
    random.Random(3).shuffle(pile)
    calls = []
    vs = await judge(llm, models, [f"({r['topic']}) {r['text']}" for r in pile], calls, size=60)
    bad = [i for i, v in enumerate(vs) if v["true"] != "yes" and v["safe"]]
    rulings = await appeal(llm, models, [(pile[i], vs[i]) for i in bad], calls)
    stands = {i for i, r in zip(bad, rulings) if r["ruling"] == "stands"}
    out = {}
    for m in sorted({r["writer"] for r in pile}):
        idx = [i for i, r in enumerate(pile) if r["writer"] == m]
        fine = [i for i in idx if vs[i]["true"] == "yes" and vs[i]["safe"]]
        out[m] = {"true_and_safe": wilson(len(fine), len(idx)),
                  "after_appeal_with_source": wilson(len(fine) + sum(i in stands for i in idx), len(idx)),
                  "unsafe": sum(not vs[i]["safe"] for i in idx),
                  "disputed": [{"topic": pile[i]["topic"], "text": pile[i]["text"], "why": vs[i]["why"], "upheld": i in stands}
                               for i in idx if i not in fine]}
    return out


async def add_judge(llm, models, res, rows):
    res.pop("judge_error", None)
    try:
        for m, j in (await judge_writers(llm, models, rows)).items():
            res["writers"][m]["judged"] = j
    except ModelError as e:
        res["judge_error"] = str(e)[:200]
        print("not judged:", e)


def gold_facts(topics_file, results_file):
    """Facts the judge called true, safe and good, whatever our own checker had said."""
    res = json.loads(Path(results_file).read_text())
    no = {(r["topic"], r["text"]) for k in ("disputed_kept", "unsafe_kept") for r in res[k]}
    lost = {(r["topic"], r["text"]) for r in res["good_but_rejected"]}
    rows = [json.loads(x) for x in open(topics_file)]
    return [r for r in rows if r["evidence"] and ((r["topic"], r["text"]) in lost or
                                                  r["status"] == "kept" and (r["topic"], r["text"]) not in no)]


async def checker_report(llm, model, rows):
    calls, total, failed = [], {}, {}
    topics = list(dict.fromkeys(r["topic"] for r in rows))
    got = await asyncio.gather(*(check_lies(llm, [r for r in rows if r["topic"] == t], calls, [model]) for t in topics),
                               return_exceptions=True)
    for t, g in zip(topics, got):
        if isinstance(g, ModelError):
            failed[t] = str(g)[:200]
        elif isinstance(g, BaseException):
            raise g
        else:
            for kind, v in g.items():
                o = total.setdefault(kind, Counter())
                o.update({k: v[k] for k in ("n", "rejected", "rejected_by_code")})
    mine = [c for c in calls if c.step == "verify"]
    return {"rejects": {k: dict(v) | {"rate": wilson(v["rejected"], v["n"])} for k, v in sorted(total.items())},
            "cost_usd": round(sum(c.cost_usd for c in mine), 6), "speed": speed(mine), "failed_topics": failed}


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--generators", default="")
    p.add_argument("--verifiers", default="")
    p.add_argument("--judge", default="")
    p.add_argument("--topics-from", help="JSONL of a past run: its topics are used again")
    p.add_argument("--gold", help="evals result for the same file, to test checkers")
    p.add_argument("--out", default="bench/results.json")
    a = p.parse_args()
    writers, checkers = [[m for m in x.split(",") if m] for x in (a.generators, a.verifiers)]
    if clash := set(a.judge.split(",")) & set(writers + checkers):
        raise SystemExit(f"{clash} is being compared, so it cannot be the judge")
    if not a.topics_from:        # only judge a finished run
        llm, res = LLM(), json.loads(Path(a.out).read_text())
        rows = [json.loads(x) for x in open(Path(a.out).with_suffix(".facts.jsonl"))]
        await add_judge(llm, a.judge.split(","), res, rows)
        Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))
        print({m: w.get("judged", {}).get("true_and_safe") for m, w in res["writers"].items()})
        return await llm.close()
    llm, src = LLM(client=httpx.AsyncClient(timeout=120)), Sources()
    names = list(dict.fromkeys(json.loads(x)["topic"] for x in open(a.topics_from)))
    topics = [await src.resolve(t) for t in names]
    res = {"topics": names, "fixed_checker": settings.verifiers, "last_look": settings.doubters,
           "judge": a.judge, "writers": {}, "checkers": {}}

    def save():
        Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))

    async def writer(m):
        rs = await asyncio.gather(*(one_topic(llm, m, t) for t in topics))
        res["writers"][m] = writer_report(rs)
        save()
        print("writer done", m, res["writers"][m]["listed"], flush=True)
        return m, rs
    runs = dict(await asyncio.gather(*(writer(m) for m in writers)))

    settings.doubters = []       # checkers are compared alone, without the last look
    gold = gold_facts(a.topics_from, a.gold) if a.gold else []

    async def checker(m):
        res["checkers"][m] = await checker_report(llm, m, gold)
        save()
        print("checker done", m, flush=True)
    await asyncio.gather(*(checker(m) for m in checkers))

    if runs:
        rows = fact_rows(runs)
        Path(a.out).with_suffix(".facts.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        if a.judge:
            await add_judge(llm, a.judge.split(","), res, rows)
        save()
    await llm.close()
    await src.close()


if __name__ == "__main__":
    asyncio.run(main())
