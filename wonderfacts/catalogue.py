"""Part 2: store, match, fetch, pull and audit. PostgreSQL does all of it."""
import hashlib
import json
from pathlib import Path

import asyncpg

from .config import settings
from .pipeline import SAFETY_TIER, Run, same_words
from .text import content_words, delete_keys, edit_distance, topic_key

SAME_POINT = 0.95      # at store time, this close with the same numbers is a repeat
RETRY_AFTER = "7 days"  # how long an empty topic stays empty before it is tried again

# One statement picks the facts and records them as seen. If two requests for one reader
# race, the primary key lets only one of them have each fact.
FETCH = """
WITH picked AS MATERIALIZED (
  SELECT s.fact_id, s.score FROM shelf s
  WHERE s.topic_id = $1 AND s.min_age <= $3 AND s.safety <= $4
    AND NOT EXISTS (SELECT 1 FROM seen x WHERE x.reader = $2 AND x.fact_id = s.fact_id)
  ORDER BY s.score DESC, s.fact_id LIMIT $5
), marked AS (
  INSERT INTO seen (reader, fact_id) SELECT $2, fact_id FROM picked ORDER BY score DESC, fact_id
  ON CONFLICT DO NOTHING RETURNING fact_id
)
SELECT f.id, f.text, f.min_age, f.safety, f.score
FROM marked m JOIN facts f ON f.id = m.fact_id WHERE f.status = 'live'
ORDER BY f.score DESC, f.id"""

MATCH = """
SELECT t.id, t.qid, t.title, t.description, t.popularity, t.last_run_at
FROM aliases a JOIN topics t ON t.id = a.topic_id
WHERE a.key = $1 ORDER BY t.popularity DESC, t.id LIMIT 6"""


def reader_hash(reader: str) -> int:
    return int.from_bytes(hashlib.sha256(reader.encode()).digest()[:8], "big", signed=True)


def claim_key(text: str) -> str:
    return " ".join(sorted(content_words(text)))


def vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.5f}" for x in v) + "]"


class Catalogue:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @classmethod
    async def open(cls, url: str | None = None, size: int | None = None) -> "Catalogue":
        n = size or settings.pool_size
        pool = await asyncpg.create_pool(url or settings.database_url, min_size=min(2, n), max_size=n,
                                         command_timeout=30)
        return cls(pool)

    async def close(self):
        await self.pool.close()

    async def migrate(self):
        async with self.pool.acquire() as c, c.transaction():
            await c.execute("SELECT pg_advisory_xact_lock(7001)")
            await c.execute((Path(__file__).parent / "schema.sql").read_text())

    # -- matching ------------------------------------------------------------
    async def match(self, c, name: str) -> tuple[list[dict], str]:
        """Topics for a name, likeliest first, and how it was matched."""
        key = topic_key(name)
        if not key:
            return [], "none"
        if rows := await c.fetch(MATCH, key):
            return [dict(r) for r in rows], "name"
        if len(key) < 3:
            return [], "none"
        near = [r["key"] for r in await c.fetch(
            "SELECT DISTINCT key FROM alias_typos WHERE typo = ANY($1::text[]) LIMIT 50", list(delete_keys(key)))]
        limit = 1 if len(key) < 6 else 2
        scored = [(d, k) for k in near if (d := edit_distance(key, k)) <= limit]
        # In short names a changed letter is usually another word (cat, car), so only
        # a swapped, missing or extra letter counts as a typo there.
        if len(key) <= 4:
            scored = [(d, k) for d, k in scored if len(k) != len(key) or sorted(k) == sorted(key)]
        if not scored and len(key) >= 6:
            rows = await c.fetch("SELECT key FROM aliases WHERE key % $1 ORDER BY similarity(key, $1) DESC LIMIT 10", key)
            scored = [(d, r["key"]) for r in rows if (d := edit_distance(key, r["key"])) <= 2]
        if not scored:
            return [], "none"
        best = min(d for d, _ in scored)
        rows = await c.fetch(
            """SELECT DISTINCT t.id, t.qid, t.title, t.description, t.popularity, t.last_run_at FROM aliases a
               JOIN topics t ON t.id = a.topic_id WHERE a.key = ANY($1::text[])
               ORDER BY t.popularity DESC, t.id LIMIT 6""", [k for d, k in scored if d == best])
        return [dict(r) for r in rows], "spelling"

    # -- fetching ------------------------------------------------------------
    async def fetch(self, topic: str, reader: str, age: int, strict: bool, n: int, topic_id: int | None = None) -> dict:
        async with self.pool.acquire() as c:
            if topic_id:
                rows = await c.fetch("SELECT id, qid, title, description, popularity, last_run_at FROM topics WHERE id = $1", topic_id)
                found, how = [dict(r) for r in rows], "id"
            else:
                found, how = await self.match(c, topic)
            if not found:
                return {"status": "unknown_topic", "topic": None, "facts": [], "other_meanings": []}
            t, tier, who = found[0], 0 if strict else 1, reader_hash(reader)
            rows = await c.fetch(FETCH, t["id"], who, age, tier, n)
            status, hint = "ok", None
            if not rows and t["last_run_at"] is None:
                status = "unknown_topic"      # a meaning we know of but have not read about yet
            elif not rows:
                left = await c.fetch("""SELECT DISTINCT s.min_age, s.safety, s.min_age <= $2 AND s.safety <= $3 AS fits
                    FROM shelf s WHERE s.topic_id = $1 ORDER BY 2, 1""", t["id"], age, tier)
                status = "all_seen" if any(r["fits"] for r in left) else "no_facts"
                if left and status == "no_facts":
                    hint = {"age": "6-8" if left[0]["min_age"] == 6 else "9-12",
                            "safety": "strict" if left[0]["safety"] == 0 else "standard"}
        return {"status": status, "matched_by": how, "has_facts_at": hint,
                "topic": {"id": t["id"], "title": t["title"], "description": t["description"]},
                "facts": [{"id": r["id"], "text": r["text"], "min_age": r["min_age"],
                           "safety": "strict" if r["safety"] == 0 else "standard"} for r in rows],
                "other_meanings": [{"id": o["id"], "title": o["title"], "description": o["description"]}
                                   for o in found[1:]]}

    # -- storing -------------------------------------------------------------
    async def neighbours(self, vector: list[float] | None, text: str, k: int = 3, c=None) -> list[dict]:
        """Stored facts closest to this one: by meaning, or by wording if there is no vector."""
        db = c or self.pool
        if vector is None:
            return [dict(r) for r in await db.fetch(
                """SELECT f.id, f.text, f.status, f.pull_reason, t.qid AS topic_qid, similarity(f.text, $1) AS similarity
                   FROM facts f JOIN topics t ON t.id = f.topic_id WHERE f.text % $1 OR f.claim_key = $2
                   ORDER BY similarity DESC LIMIT $3""", text, claim_key(text), k + 2)]
        q = """SELECT f.id, f.text, f.status, f.pull_reason, t.qid AS topic_qid, 1 - n.d AS similarity
               FROM (SELECT fact_id, v <=> $1::halfvec AS d FROM fact_vectors ORDER BY v <=> $1::halfvec LIMIT $2) n
               JOIN facts f ON f.id = n.fact_id JOIN topics t ON t.id = f.topic_id
               UNION
               SELECT f.id, f.text, f.status, f.pull_reason, t.qid, 1.0
               FROM facts f JOIN topics t ON t.id = f.topic_id WHERE f.claim_key = $3
               ORDER BY similarity DESC"""
        return [dict(r) for r in await db.fetch(q, vec(vector), k, claim_key(text))]

    async def store(self, run: Run) -> dict:
        """Save a run's kept facts. Stores take turns, so two runs cannot both add one fact."""
        t = run.resolved
        if t is None:
            return {"stored": 0, "refused": []}
        refused, stored = [], 0
        async with self.pool.acquire() as c, c.transaction():
            await c.execute("SELECT pg_advisory_xact_lock(7002)")
            tid = await self.save_topic(c, t.qid, t.title, t.description, t.popularity, t.aliases)
            # Remember the other meanings of an ambiguous name, so a fetch can offer them.
            for o in t.other_meanings:
                await self.save_topic(c, o["qid"], o["title"], o["description"], o["popularity"], [t.query])
            await c.execute("UPDATE topics SET last_run_at = now() WHERE id = $1", tid)
            for f in run.kept:
                if f.fact_id:
                    continue
                clash = next((h for h in await self.neighbours(f.vector, f.text, c=c) if h["similarity"] >= SAME_POINT
                              and same_words(f.text, h["text"]) or claim_key(f.text) == claim_key(h["text"])), None)
                if clash:
                    f.fact_id = clash["id"] if clash["status"] == "live" else None
                    refused.append({"text": f.text, "repeats": clash["id"], "stored_text": clash["text"]})
                    continue
                tier = SAFETY_TIER[f.safety]
                f.fact_id = await c.fetchval(
                    "INSERT INTO facts (topic_id, text, claim_key, score, min_age, safety) "
                    "VALUES ($1,$2,$3,$4,$5,$6) RETURNING id", tid, f.text, claim_key(f.text), f.score, f.min_age, tier)
                await c.execute("INSERT INTO fact_audit VALUES ($1,$2,$3,$4,$5,$6,$7)", f.fact_id,
                                json.dumps(f.evidence), json.dumps(f.checks),
                                json.dumps(sorted({x.model for x in run.calls})),
                                run.lines()[0]["prompt_version"], run.run_id, f.cost_usd)
                if f.vector:
                    await c.execute("INSERT INTO fact_vectors VALUES ($1, $2::halfvec)", f.fact_id, vec(f.vector))
                await c.execute("INSERT INTO shelf VALUES ($1,$2,$3,$4,$5)", tid, f.score, f.fact_id, f.min_age, tier)
                await c.execute("INSERT INTO fact_events (fact_id, event, actor) VALUES ($1,'stored',$2)",
                                f.fact_id, f"run {run.run_id}")
                stored += 1
        return {"stored": stored, "refused": refused, "topic_id": tid}

    async def fill_vectors(self, llm) -> int:
        """Add vectors for facts stored while the embedding quota was used up."""
        rows = await self.pool.fetch("""SELECT f.id, f.text FROM facts f LEFT JOIN fact_vectors v ON v.fact_id = f.id
                                        WHERE v.fact_id IS NULL ORDER BY f.id LIMIT 50""")
        if rows:
            vs = await llm.embed([r["text"] for r in rows], [])
            await self.pool.executemany("INSERT INTO fact_vectors VALUES ($1, $2::halfvec) ON CONFLICT DO NOTHING",
                                        [(r["id"], vec(v)) for r, v in zip(rows, vs)])
        return len(rows)

    async def save_topic(self, c, qid, title, description, popularity, names) -> int:
        tid = await c.fetchval(
            """INSERT INTO topics (qid, title, description, popularity) VALUES ($1,$2,$3,$4)
               ON CONFLICT (qid) DO UPDATE SET title = EXCLUDED.title, description = EXCLUDED.description,
               popularity = EXCLUDED.popularity RETURNING id""", qid, title, description, popularity)
        keys = {k for n in [title, *names] if (k := topic_key(n))}
        await c.executemany("INSERT INTO aliases VALUES ($1,$2) ON CONFLICT DO NOTHING", [(k, tid) for k in keys])
        await c.executemany("INSERT INTO alias_typos VALUES ($1,$2) ON CONFLICT DO NOTHING",
                            [(d, k) for k in keys for d in delete_keys(k)])
        return tid

    # -- pulling and auditing --------------------------------------------------
    async def pull(self, fact_id: int, reason: str, actor: str) -> bool:
        """Takes effect for the next fetch. The text and vector stay, so the same wrong
        fact cannot come back in other words."""
        async with self.pool.acquire() as c, c.transaction():
            done = await c.fetchval("UPDATE facts SET status='pulled', pull_reason=$2 WHERE id=$1 AND status='live' "
                                    "RETURNING id", fact_id, reason)
            if not done:
                return False
            await c.execute("DELETE FROM shelf WHERE fact_id = $1", fact_id)
            await c.execute("INSERT INTO fact_events (fact_id, event, reason, actor) VALUES ($1,'pulled',$2,$3)",
                            fact_id, reason, actor)
        return True

    async def audit(self, fact_id: int) -> dict | None:
        r = await self.pool.fetchrow(
            """SELECT f.id, f.text, f.status, f.pull_reason, f.score, f.min_age, f.safety, f.created_at,
                      t.title AS topic, t.qid, a.evidence, a.checks, a.models, a.prompt_version, a.run_id, a.cost_usd
               FROM facts f JOIN topics t ON t.id = f.topic_id LEFT JOIN fact_audit a ON a.fact_id = f.id
               WHERE f.id = $1""", fact_id)
        if not r:
            return None
        ev = await self.pool.fetch("SELECT event, reason, actor, at FROM fact_events WHERE fact_id=$1 ORDER BY id", fact_id)
        d = dict(r)
        for k in ("evidence", "checks", "models"):
            d[k] = json.loads(d[k]) if d[k] else None
        return d | {"history": [dict(e) for e in ev]}

    # -- queue -----------------------------------------------------------------
    async def enqueue(self, topic: str, origin: str) -> int | None:
        """Queue a topic once. Returns None if a fetch asks for a topic just found empty."""
        key = topic_key(topic)
        if origin == "fetch" and await self.pool.fetchval(
                "SELECT EXISTS (SELECT 1 FROM runs WHERE key=$1 AND status='done' AND kept=0 "
                f"AND finished_at > now() - interval '{RETRY_AFTER}')", key):
            return None
        return await self.pool.fetchval(
            """WITH new AS (INSERT INTO runs (key, topic, origin) VALUES ($1,$2,$3)
                 ON CONFLICT (key) WHERE status IN ('queued','running') DO NOTHING RETURNING id)
               SELECT id FROM new UNION ALL
               SELECT id FROM runs WHERE key=$1 AND status IN ('queued','running') LIMIT 1""", key, topic[:100], origin)

    async def take(self):
        """Next job, visitors first. A job whose worker died is picked up again."""
        return await self.pool.fetchrow(
            """UPDATE runs SET status='running', started_at=now() WHERE id = (
                 SELECT id FROM runs WHERE status='queued'
                    OR (status='running' AND started_at < now() - interval '10 minutes')
                 ORDER BY (origin='visitor') DESC, id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING id, topic, origin""")

    async def finish(self, run_id: int, kept: int | None, result: dict | None, error: str | None = None):
        await self.pool.execute("UPDATE runs SET status=$2, kept=$3, result=$4, error=$5, finished_at=now() WHERE id=$1",
                                run_id, "failed" if error else "done", kept, json.dumps(result) if result else None, error)

    async def run_status(self, run_id: int) -> dict | None:
        r = await self.pool.fetchrow("SELECT id, topic, status, kept, result, error FROM runs WHERE id=$1", run_id)
        return dict(r) | {"result": json.loads(r["result"]) if r["result"] else None} if r else None
