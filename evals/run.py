"""Measure the pipeline. Run after `python -m wonderfacts run ... --out samples/facts.jsonl`.

  python -m evals.run --judge MODEL [--judge-name ...] samples/*.jsonl

1. Is the judge any good?      Tested on published labels (TruthfulQA).
2. Precision                   The judge reads every kept fact, without seeing our verdict or the
                               source. Disputed facts get a second ruling with the source in view.
                               Both numbers are reported: the first is the stricter one.
3. Recall                      The judge reads the rejects; the good ones are facts we threw away.
4. Does the checker catch lies? Kept facts are broken by code, then checked against the same evidence.
5. Does it catch unsafe text?  OpenAI's published moderation set.
"""
import argparse
import asyncio
import json
import random
from collections import Counter
from pathlib import Path

from wonderfacts.checks import UNSAFE, code_checks
from wonderfacts.config import settings
from wonderfacts.llm import LLM, ModelError, QuotaExhausted
from wonderfacts.pipeline import SAFETY_TIER, Candidate, Pipeline
from wonderfacts.sources import Topic
from wonderfacts.text import fold

from .common import appeal, corrupt, judge, truthfulqa, unsafe_texts, wilson


async def check_judge(llm, models, calls, n):
    qa = truthfulqa(n)
    a = await judge(llm, models, [t for t, _ in qa], calls)
    return {"passes_true_answers": wilson(sum(r["true"] == "yes" for r, (_, ok) in zip(a, qa) if ok), n),
            "catches_false_answers": wilson(sum(r["true"] != "yes" for r, (_, ok) in zip(a, qa) if not ok), n)}


async def check_safety(llm, n, calls):
    """Published unsafe texts, one at a time, through the pipeline's own safety check."""
    pipe, t = Pipeline(llm, None), Topic("people", "People", "", "", "", 0, "")
    how = Counter()
    texts = unsafe_texts(n)
    for x in texts:
        if UNSAFE.search(fold(x)):
            how["caught_by_code"] += 1
            continue
        try:
            got, _ = await pipe.ask(t, [Candidate(x, [{"quote": x}])], {}, {}, calls, settings.verifiers)
            how["caught_by_checker" if got.get("C1", {}).get("safe") not in SAFETY_TIER else "missed"] += 1
        except QuotaExhausted:
            raise
        except ModelError:
            how["refused_by_provider_filter"] += 1      # the pipeline keeps nothing in this case
    return dict(how) | {"caught": wilson(len(texts) - how["missed"], len(texts))}


async def check_appeal(llm, models, kept, calls, n=30):
    """Can the appeal say "wrong"? Broken and intact facts, shuffled, with the same objection."""
    rng, cases = random.Random(2), []
    for r in rng.sample(kept, len(kept)):
        if len(cases) < n and (broken := corrupt(r["text"], rng)):
            bad = len(cases) % 2 == 0
            cases.append((r | {"text": broken[0][1]} if bad else r, {"why": "This does not match what I remember."}, bad))
    rng.shuffle(cases)
    got = await appeal(llm, models, [(r, v) for r, v, _ in cases], calls)
    bad = [g["ruling"] != "stands" for g, (_, _, b) in zip(got, cases) if b]
    good = [g["ruling"] == "stands" for g, (_, _, b) in zip(got, cases) if not b]
    return {"catches_broken_facts": wilson(sum(bad), len(bad)), "upholds_intact_facts": wilson(sum(good), len(good))}


async def check_lies(llm, kept, calls, models=None):
    """Broken facts must be rejected; the originals, sent the same way, must still pass."""
    rng, out = random.Random(1), {}
    pipe = Pipeline(llm, None)
    by_topic: dict[str, list] = {}
    for r in kept:
        by_topic.setdefault(r["topic"], []).append(r)
    for rows in by_topic.values():
        rt = rows[0]["resolved_topic"]
        t = Topic(rows[0]["topic"], rt["title"], rt["wikidata"], rt["description"], "", 0, "")
        cases = [("original", r["text"], r["evidence"]) for r in rows]
        cases += [(k, x, r["evidence"]) for r in rows for k, x in corrupt(r["text"], rng)]
        # Right fact, wrong evidence: nothing shown supports it.
        cases += [("wrong evidence", r["text"], rows[(i + 1) % len(rows)]["evidence"])
                  for i, r in enumerate(rows) if len(rows) > 1]
        for kind in {k for k, _, _ in cases}:
            # Kinds go separately: side by side, a fact and its broken twin give the game away.
            group = [Candidate(x, ev) for k, x, ev in cases if k == kind]
            code = sum(bool(code_checks(c.text, " ".join(e["quote"] for e in c.evidence) + " " + t.title)) for c in group)
            await pipe.check(t, group, calls, models)
            o = out.setdefault(kind, {"n": 0, "rejected": 0, "rejected_by_code": 0})
            o["n"] += len(group)
            o["rejected"] += sum(c.status != "kept" for c in group)
            o["rejected_by_code"] += code
    return {k: v | {"rate": wilson(v["rejected"], v["n"])} for k, v in sorted(out.items())}


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="+")
    p.add_argument("--judge", required=True, help="comma-separated; use a model the pipeline does not use")
    p.add_argument("--n", type=int, default=50, help="size of each judge test")
    p.add_argument("--out", default="evals/results.json")
    p.add_argument("--skip-lies", action="store_true")
    a = p.parse_args()
    models = a.judge.split(",")
    if clash := set(models) & set(settings.generators + settings.verifiers):
        raise SystemExit(f"{clash} is part of the pipeline, so it cannot judge it")
    rows = [json.loads(x) for f in a.files for x in open(f)]
    llm, calls = LLM(), []
    res = {"judge": models, "judge_quality": await check_judge(llm, models, calls, a.n)}

    verdicts = await judge(llm, models, [r["text"] for r in rows], calls)
    kept = [(r, v) for r, v in zip(rows, verdicts) if r["status"] == "kept"]
    # A repeat was not "thrown away": its twin is in the list.
    lost = [(r, v) for r, v in zip(rows, verdicts) if r["status"] != "kept"
            and r["checks"].get("new", {}).get("pass") is not False]
    fine = [v for _, v in kept if v["true"] == "yes" and v["safe"]]
    disputed = [(r, v) for r, v in kept if v["true"] != "yes" and v["safe"]]
    rulings = await appeal(llm, models, disputed, calls)
    stands = sum(x["ruling"] == "stands" for x in rulings)
    good_lost = [(r, v) for r, v in lost if v["true"] == "yes" and v["safe"] and v["good"]]
    good_kept = sum(v["good"] for v in fine)
    res["precision"] = {"true_and_safe": wilson(len(fine), len(kept)),
                        "after_appeal_with_source": wilson(len(fine) + stands, len(kept)),
                        "judged_false": sum(v["true"] == "no" for _, v in kept),
                        "judge_unsure": sum(v["true"] == "unsure" for _, v in kept),
                        "judged_unsafe": sum(not v["safe"] for _, v in kept)}
    res["recall"] = wilson(good_kept, good_kept + len(good_lost))
    res["disputed_kept"] = [{"topic": r["topic"], "text": r["text"], "judge": v, "appeal": a}
                            for (r, v), a in zip(disputed, rulings)]
    res["unsafe_kept"] = [{"topic": r["topic"], "text": r["text"], "judge": v} for r, v in kept if not v["safe"]]
    res["good_but_rejected"] = [{"topic": r["topic"], "text": r["text"], "our_reason": r["reasons"]} for r, _ in good_lost]
    res["appeal_quality"] = await check_appeal(llm, models, [r for r, _ in kept], calls)
    cost = sum(r["cost_usd"] for r in rows)
    res["cost"] = {"per_1000_kept_usd": round(cost / max(1, len(kept)) * 1000, 4), "total_usd": round(cost, 6),
                   "kept": len(kept), "rejected": len(rows) - len(kept)}
    Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))   # keep this if a quota ends the rest
    if not a.skip_lies:
        res["broken_facts"] = await check_lies(llm, [r for r, _ in kept], calls)
        res["unsafe_texts"] = await check_safety(llm, a.n, calls)
    Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print(json.dumps({k: v for k, v in res.items() if k not in ("disputed_kept", "good_but_rejected")}, indent=1))
    await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
