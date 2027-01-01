"""Compare models in each job. Every model sees the same topics, sources and prompts.

  python -m bench.run --generators a,b,c --verifiers x,y --topics octopus Mercury ...

Writers are compared with the checker held fixed. Checkers are compared on facts whose
right answer is known: kept facts, and the same facts broken by code (see evals).
Speed is measured on fresh calls only; the wait for free-tier limits is not counted.
"""
import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path

from evals.run import check_lies
from wonderfacts.config import settings
from wonderfacts.llm import LLM, ModelError
from wonderfacts.pipeline import CHECKS, Pipeline
from wonderfacts.sources import Sources


def speed(calls):
    xs = sorted(c.seconds for c in calls if not c.cached)
    return {"p50_s": round(xs[len(xs) // 2], 2), "max_s": round(xs[-1], 2), "calls": len(xs)} if xs else None


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--generators", default="")
    p.add_argument("--verifiers", default="")
    p.add_argument("--topics", nargs="+", required=True)
    p.add_argument("--kept", default="samples/facts.jsonl", help="facts used to test checkers")
    p.add_argument("--out", default="bench/results.json")
    a = p.parse_args()
    llm, src = LLM(), Sources()
    topics = [await src.resolve(t) for t in a.topics]
    res = {"topics": a.topics, "fixed_verifier": settings.verifiers, "writers": {}, "checkers": {}}
    for m in filter(None, a.generators.split(",")):
        calls, cands, errors = [], [], 0
        for t in topics:
            try:
                got = await Pipeline(llm, src).generate(t, calls, [m])
                await Pipeline(llm, src).check(t, got, calls)
                cands += got
            except ModelError as e:
                errors += 1
                print(m, t.title, e)
        kept = sum(c.status == "kept" for c in cands)
        fails = Counter(k for c in cands for k, v in c.checks.items() if not v["pass"])
        mine = [c for c in calls if c.step == "generate"]
        res["writers"][m] = {
            "candidates": len(cands), "kept": kept, "kept_share": round(kept / len(cands), 3) if cands else None,
            "pass_rate": {k: round(1 - fails[k] / len(cands), 3) for k in CHECKS} if cands else None,
            "pipeline_cost_per_1000_kept": round(sum(c.cost_usd for c in calls) / kept * 1000, 4) if kept else None,
            "writer_cost_per_1000_kept": round(sum(c.cost_usd for c in mine) / kept * 1000, 4) if kept else None,
            "speed": speed(mine), "failed_topics": errors}
    kept_rows = [r for r in map(json.loads, open(a.kept)) if r["status"] == "kept"] if a.verifiers else []
    for m in filter(None, a.verifiers.split(",")):
        calls, before = [], settings.verifiers
        settings.verifiers = [m]
        try:
            r = await check_lies(llm, kept_rows, calls)
            mine = [c for c in calls if c.step == "verify"]
            res["checkers"][m] = {"rejects": r, "cost_usd": round(sum(c.cost_usd for c in mine), 6), "speed": speed(mine)}
        except ModelError as e:
            res["checkers"][m] = {"error": str(e)}
        finally:
            settings.verifiers = before
    Path(a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))
    await llm.close()
    await src.close()


if __name__ == "__main__":
    asyncio.run(main())
