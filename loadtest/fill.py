"""Fill a database with synthetic facts, to measure fetches at a realistic size.

  DATABASE_URL=.../wonderfacts_load python -m loadtest.fill --topics 40000 --per-topic 50 --seen 5000000

The facts are filler text. They are never mixed with real ones: the script refuses a
database that already holds facts.
"""
import argparse
import asyncio
import random
import time

from wonderfacts.catalogue import Catalogue
from wonderfacts.text import delete_keys, topic_key

ON = "b br c d f g gl h j k l m n p pr r s st t tr v w z".split()
VO = "a e i o u ai ea oo".split()


def name(i: int) -> str:
    r = random.Random(i)
    return "".join(r.choice(ON) + r.choice(VO) for _ in range(r.choice([2, 3, 3, 4]))) + r.choice(["n", "r", "l", "t"])


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--topics", type=int, default=40000)
    p.add_argument("--per-topic", type=int, default=50)
    p.add_argument("--readers", type=int, default=5_000_000)
    p.add_argument("--seen", type=int, default=5_000_000)
    a = p.parse_args()
    cat = await Catalogue.open(size=6)
    await cat.migrate()
    if await cat.pool.fetchval("SELECT EXISTS (SELECT 1 FROM facts)"):
        raise SystemExit("this database already holds facts; use an empty one")
    t0 = time.time()
    n, m = a.topics, a.per_topic
    async with cat.pool.acquire() as c:
        await c.copy_records_to_table("topics", columns=["qid", "title", "description", "popularity"], records=(
            (f"T{i}", name(i), "synthetic", i % 300) for i in range(n)))
        ids = {r["qid"]: r["id"] for r in await c.fetch("SELECT id, qid FROM topics")}
        # Five names per topic, as on Wikidata: the name itself and four others.
        al = {(topic_key(x), ids[f"T{i}"]) for i in range(n)
              for x in [name(i), *(name(10_000_000 + i * 4 + j) for j in range(4))]}
        await c.copy_records_to_table("aliases", columns=["key", "topic_id"], records=al)
        keys = {k for k, _ in al}
        await c.copy_records_to_table("alias_typos", columns=["typo", "key"],
                                      records=((d, k) for k in keys for d in delete_keys(k)))

    async def facts(part, parts):
        await cat.pool.execute(
            """INSERT INTO facts (topic_id, text, claim_key, score, min_age, safety)
               SELECT t.id, 'Synthetic fact ' || g || ' about ' || t.title || ', padded to the length of a real one.',
                      t.id || ':' || g, 40 + random() * 60, CASE WHEN random() < .6 THEN 6 ELSE 9 END, (random() < .25)::int
               FROM topics t, generate_series(1, $1::int) g WHERE t.id % $2 = $3""", m, parts, part, timeout=1200)
    await asyncio.gather(*(facts(i, 4) for i in range(4)))
    hi = await cat.pool.fetchval("SELECT max(id) FROM facts")

    async def seen(part, parts):
        # Same hash as reader_hash(), so filled histories belong to readers the test uses.
        await cat.pool.execute(
            """INSERT INTO seen SELECT ('x' || substr(encode(sha256(convert_to('u' || (random() * $1)::bigint, 'UTF8')), 'hex'), 1, 16))::bit(64)::bigint,
                      1 + (random() * ($2 - 1))::bigint FROM generate_series(1, $3) ON CONFLICT DO NOTHING""",
            a.readers, hi, a.seen // parts, timeout=1200)
    await asyncio.gather(
        cat.pool.execute("INSERT INTO shelf SELECT topic_id, score, id, min_age, safety FROM facts", timeout=1200),
        *(seen(i, 4) for i in range(4)))
    for t in ("topics", "aliases", "alias_typos", "facts", "shelf", "seen"):
        await cat.pool.execute(f"VACUUM ANALYZE {t}", timeout=1200)
    for r in await cat.pool.fetch("""SELECT c.relname, c.reltuples::bigint AS n, pg_total_relation_size(c.oid) AS b FROM pg_class c
            WHERE c.relname = ANY($1) OR c.relname LIKE 'seen\\__' OR c.relname LIKE 'seen\\___' ORDER BY b DESC""",
                                  ["topics", "aliases", "alias_typos", "facts", "shelf"]):
        if r["n"] > 0:
            print(f"{r['relname']:14}{r['n']:>12,} rows {r['b'] / 1e6:>9.1f} MB {r['b'] / r['n']:>6.0f} bytes/row")
    print(f"filled in {time.time() - t0:.0f}s")
    await cat.close()


if __name__ == "__main__":
    asyncio.run(main())
