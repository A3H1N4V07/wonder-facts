"""Command line:  python -m wonderfacts run octopus "the moon" --out samples/facts.jsonl"""
import argparse
import asyncio
import json
import sys

from .catalogue import Catalogue
from .llm import LLM, ModelError
from .pipeline import Pipeline
from .sources import Sources


async def main():
    p = argparse.ArgumentParser(prog="wonderfacts")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="put topics through the pipeline")
    r.add_argument("topics", nargs="+")
    r.add_argument("--out", help="write one JSON object per candidate")
    r.add_argument("--store", action="store_true", help="save kept facts (needs DATABASE_URL)")
    r.add_argument("--fresh", action="store_true", help="ignore cached model and source answers")
    r.add_argument("--pass", dest="passes", type=int, default=0, help="read a later part of the article")
    sub.add_parser("migrate", help="create the tables")
    a = p.parse_args()

    cat = None
    if a.cmd == "migrate" or a.store:
        cat = await Catalogue.open()
        await cat.migrate()
    if a.cmd == "run":
        llm, src = LLM(use_cache=not a.fresh), Sources(use_cache=not a.fresh)
        out = open(a.out, "w") if a.out else None
        for t in a.topics:
            try:
                run = await Pipeline(llm, src, cat).run(t, a.passes)
            except ModelError as e:
                print(f"\n{t}: skipped, {e}", file=sys.stderr)
                continue
            if cat:
                await cat.store(run)
            s = run.summary()
            print(f"\n{t} -> {(s['resolved_topic'] or {}).get('title')}: kept {s['kept']}, rejected {s['rejected']}, "
                  f"${s['cost_per_1000_kept_usd']}/1000 kept, {s['seconds']}s {s['note']}", file=sys.stderr)
            for c in run.kept:
                print(f"  + {c.text}", file=sys.stderr)
            for c in run.rejected:
                print(f"  - {c.text}  [{'; '.join(c.reasons)}]", file=sys.stderr)
            for line in run.lines():
                print(json.dumps(line, ensure_ascii=False), file=out or sys.stdout)
        if out:
            out.close()
        await llm.close()
        await src.close()
    if cat:
        await cat.close()


if __name__ == "__main__":
    asyncio.run(main())
