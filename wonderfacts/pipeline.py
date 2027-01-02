"""Part 1: a topic in, checked facts out.

  resolve -> write candidates -> free code checks -> find look-alikes
          -> one batched model check -> (second opinion if unsure)
          -> one last look without the evidence -> rank

Three model calls per topic in the normal case. Every candidate, kept or not,
comes out with its evidence, the result of each check and its share of the cost.
"""
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Protocol

from . import prompts
from .checks import code_checks, topic_allowed
from .config import settings
from .llm import LLM, Call, ModelError
from .sources import NoSource, Sources, Topic
from .text import content_words, jaccard, numbers, reading_grade

CHECKS = ("true", "safe", "fun", "age", "clear", "neutral", "new")
LOOKALIKE = 0.80        # closer than this: ask the checker if it is the same point
SAFETY_TIER = {"strict": 0, "standard": 1}


class Neighbours(Protocol):
    async def neighbours(self, vector: list[float] | None, text: str) -> list[dict]:
        """Stored facts closest in meaning: id, text, similarity, topic_qid, status."""


@dataclass
class Candidate:
    text: str
    evidence: list[dict]
    status: str = "pending"
    score: float = 0.0
    checks: dict = field(default_factory=dict)   # name -> {"pass", "by", "detail"}
    reasons: list[str] = field(default_factory=list)
    min_age: int | None = None
    safety: str | None = None
    fact_id: int | None = None                   # set when stored, or already stored
    cost_usd: float = 0.0
    vector: list[float] | None = None

    def fail(self, check: str, by: str, why: str):
        self.status = "rejected"
        self.checks[check] = {"pass": False, "by": by, "detail": why}
        self.reasons.append(f"{check}: {why}")

    def ok(self, check: str, by: str, detail=""):
        self.checks.setdefault(check, {"pass": True, "by": by, "detail": detail})


@dataclass
class Run:
    topic: str
    run_id: str
    resolved: Topic | None
    kept: list[Candidate]
    rejected: list[Candidate]
    calls: list[Call]
    seconds: float
    note: str = ""

    @property
    def cost_usd(self) -> float:
        return sum(c.cost_usd for c in self.calls)

    def lines(self) -> list[dict]:
        """One JSON object per candidate: kept first, best first."""
        r = self.resolved
        base = {"topic": self.topic, "run_id": self.run_id,
                "resolved_topic": r and {"title": r.title, "wikidata": r.qid, "description": r.description},
                "prompt_version": prompts.PROMPT_VERSION}
        out = []
        for rank, c in enumerate(self.kept + self.rejected, 1):
            d = asdict(c)
            d.pop("vector")
            d["cost_usd"] = round(c.cost_usd, 8)
            out.append(base | {"rank": rank if c.status == "kept" else None} | d
                       | {"models": sorted({x.model for x in self.calls})})
        return out

    def summary(self) -> dict:
        r = self.resolved
        n = len(self.kept)
        return {"topic": self.topic, "run_id": self.run_id, "note": self.note,
                "resolved_topic": r and {"title": r.title, "wikidata": r.qid, "description": r.description,
                                         "source": r.url, "living_person": r.living_person},
                "other_meanings": r.other_meanings if r else [],
                "kept": n, "rejected": len(self.rejected), "cost_usd": round(self.cost_usd, 8),
                "cost_per_1000_kept_usd": round(self.cost_usd / n * 1000, 4) if n else None,
                "seconds": round(self.seconds, 2), "calls": [c.dict() for c in self.calls]}


class Pipeline:
    def __init__(self, llm: LLM, sources: Sources, catalogue: Neighbours | None = None):
        self.llm, self.sources, self.catalogue = llm, sources, catalogue

    async def run(self, query: str, passes: int = 0) -> Run:
        t0, calls, cands, topic, note = time.monotonic(), [], [], None, ""
        if not topic_allowed(query):
            note = "topic is not suitable for children"
        else:
            try:
                topic = await self.sources.resolve(query, passes)
                if not topic.sentences:
                    note = "nothing left to read about this topic"
                elif not topic_allowed(topic.title):
                    note = "topic is not suitable for children"
                else:
                    cands = await self.generate(topic, calls)
                    await self.check(topic, cands, calls)
                    if not any(c.status == "kept" for c in cands):
                        note = "We found no facts good enough to share, so please try another topic"
            except NoSource as e:
                note = str(e)
        kept = sorted((c for c in cands if c.status == "kept"), key=lambda c: (-c.score, c.text))
        for c in kept[settings.max_kept:]:
            c.status = "rejected"
            c.reasons.append(f"good, but not in the best {settings.max_kept}")
        # Everything spent on the topic is shared across ALL candidates here; dividing the
        # run's total by the facts kept gives the brief's cost per kept fact.
        total = sum(c.cost_usd for c in calls)
        for c in cands:
            c.cost_usd = total / len(cands)
        return Run(query, uuid.uuid4().hex[:12], topic, kept[:settings.max_kept],
                   [c for c in cands if c.status != "kept"], calls, time.monotonic() - t0, note)

    async def generate(self, topic: Topic, calls: list[Call], models: list[str] | None = None) -> list[Candidate]:
        # A short article cannot hold many facts; asking for 16 would invite padding.
        n = min(settings.candidates, max(2, len(topic.sentences) // 2))
        prompt = prompts.GENERATE.format(
            title=topic.title, description=topic.description or "no description", n=n, rules=prompts.RULES,
            extra=prompts.notes(topic),
            source="\n".join(f"[{s.id}] {s.text}" for s in topic.sentences))
        out, _ = await self.llm.json("generate", models or settings.generators, prompt, calls,
                                     prompts.GENERATE_SCHEMA)
        by_id = {s.id: s for s in topic.sentences}
        cands = []
        items = out.get("facts", []) if isinstance(out, dict) else out
        for item in items[:n]:
            if not isinstance(item, dict) or not isinstance(item.get("t"), str):
                continue
            ids = item.get("s") if isinstance(item.get("s"), list) else []
            ev = [{"quote": by_id[i].text, "section": by_id[i].section, "url": topic.url,
                   "revision": topic.revision, "retrieved_at": topic.retrieved_at,
                   "licence": "CC BY-SA 4.0", "sentence": i}
                  for i in dict.fromkeys(ids[:3]) if isinstance(i, int) and i in by_id]
            cands.append(Candidate(" ".join(item["t"].split()), ev))
        return cands

    async def check(self, topic: Topic, cands: list[Candidate], calls: list[Call],
                    models: list[str] | None = None) -> None:
        for c in cands:
            failed = code_checks(c.text, " ".join(e["quote"] for e in c.evidence) + " " + topic.title
                                 if c.evidence else "")
            for name, why in failed.items():
                c.fail(name, "code", why)
        alive = [c for c in cands if c.status == "pending"]
        if not alive:
            return
        stored: dict[str, dict] = {}
        near: dict[int, list[str]] = {}
        try:
            vectors = await self.llm.embed([c.text for c in alive], calls)
        except ModelError:
            vectors = [None] * len(alive)    # the catalogue then compares wording instead
        for c, v in zip(alive, vectors):
            c.vector = v
            if not self.catalogue:
                continue
            for hit in await self.catalogue.neighbours(v, c.text):
                if same_words(c.text, hit["text"]):
                    self.repeat(c, hit, topic, "code")
                    break
                if v is None or hit["similarity"] >= LOOKALIKE:
                    sid = next((k for k, s in stored.items() if s["id"] == hit["id"]), f"S{len(stored) + 1}")
                    stored[sid] = hit
                    near.setdefault(id(c), []).append(sid)
        alive = [c for c in alive if c.status == "pending"]
        for i, c in enumerate(alive):
            if any(same_words(c.text, e.text) for e in alive[:i] if e.status == "pending"):
                c.fail("new", "code", "repeats an earlier candidate")
        alive = [c for c in alive if c.status == "pending"]
        if alive:
            results, model = await self.ask(topic, alive, near, stored, calls, models or settings.verifiers)
            self.apply(topic, alive, results, stored, model)
            unsure = [c for c in alive if c.status == "unsure"]
            if unsure and settings.escalation:
                results, model = await self.ask(topic, unsure, near, stored, calls, settings.escalation, "second_opinion")
                self.apply(topic, unsure, results, stored, model)
            for c in alive:
                if c.status == "unsure":
                    c.fail("true", "model", "checker could not confirm it")
            if settings.doubters:
                await self.doubt(topic, [c for c in alive if c.status == "kept"], calls)

    async def doubt(self, topic: Topic, cands: list[Candidate], calls: list[Call]) -> None:
        """A quote can mislead its reader, so look once more without it. Costs little,
        because the answer lists only the facts that seem wrong."""
        if not cands:
            return
        prompt = prompts.DOUBT.format(title=topic.title, description=topic.description or "no description",
                                      claims="\n".join(f"C{i}: {c.text}" for i, c in enumerate(cands, 1)))
        out, model = await self.llm.json("doubt", settings.doubters, prompt, calls, prompts.DOUBT_SCHEMA)
        for r in out["wrong"]:
            n = str(r["id"]).lstrip("C")
            if n.isdigit() and 1 <= int(n) <= len(cands):
                cands[int(n) - 1].fail("true", model, f"second look: {r['why']}"[:160])

    async def ask(self, topic, cands, near, stored, calls, models, step="verify"):
        """One call checks every candidate. The checker sees the claim and its quoted
        evidence, not the writer's instructions, and is asked to find faults."""
        block = []
        for i, c in enumerate(cands, 1):
            block.append(f"C{i}: {c.text}\n  evidence: " + " | ".join(e["quote"] for e in c.evidence))
            for sid in near.get(id(c), []):
                block.append(f"  similar stored fact {sid}: {stored[sid]['text']}")
        prompt = prompts.VERIFY.format(
            title=topic.title, description=topic.description or "no description",
            extra=prompts.notes(topic), claims="\n".join(block))
        out, model = await self.llm.json(step, models, prompt, calls, prompts.VERIFY_SCHEMA)
        items = out.get("results", []) if isinstance(out, dict) else out
        return {str(r.get("id", "")).strip(): r for r in items if isinstance(r, dict)}, model

    def apply(self, topic, cands, results, stored, by):
        for i, c in enumerate(cands, 1):
            r = results.get(f"C{i}")
            c.status = "pending"
            if r is None:
                c.fail("true", by, "checker gave no answer")      # silence is never a pass
                continue
            why = str(r.get("why") or "")[:160]
            truth, safe = str(r.get("true")).lower(), str(r.get("safe")).lower()
            fun = r.get("fun") if isinstance(r.get("fun"), int) else 0
            if truth not in ("yes", "unsure"):
                c.fail("true", by, why or "not supported by the evidence")
            if safe not in SAFETY_TIER:
                c.fail("safe", by, why or "not safe for children")
            if fun < settings.min_fun:
                c.fail("fun", by, f"fun {fun}/5" + (f", {why}" if why else ""))
            if r.get("age") not in (6, 9):
                c.fail("age", by, why or "too hard for 6 to 12")
            if r.get("clear") is not True:
                c.fail("clear", by, why or "unclear on its own")
            if r.get("neutral") is not True:
                c.fail("neutral", by, why or "belief or fiction stated as fact")
            dup = str(r.get("dup") or "").strip()
            if dup in stored:
                self.repeat(c, stored[dup], topic, by)
            elif dup.startswith("C") and dup[1:].isdigit() and 1 <= int(dup[1:]) < i \
                    and cands[int(dup[1:]) - 1].status != "rejected":
                c.fail("new", by, f"same point as: {cands[int(dup[1:]) - 1].text}")
            if c.status == "rejected":
                continue
            c.min_age, c.safety = r["age"], safe
            if truth == "unsure":
                c.status = "unsure"
                continue
            c.status = "kept"
            for name in CHECKS:
                c.ok(name, by, {"fun": f"{fun}/5", "safe": safe, "age": f"{c.min_age}+"}.get(name, ""))
            # Fun decides the order; easier reading breaks ties.
            c.score = round(fun * 20 - max(0.0, reading_grade(c.text)), 3)

    def repeat(self, c: Candidate, hit: dict, topic: Topic, by: str):
        """A rerun meets its own earlier facts. Those are reused, not refused, so a rerun
        gives a comparable list without storing anything twice."""
        if hit["status"] == "live" and hit["topic_qid"] == topic.qid:
            c.fact_id = hit["id"]
            c.ok("new", by, f"already stored as fact {hit['id']}, reused")
        elif hit["status"] == "pulled":
            c.fail("new", by, f"repeats fact {hit['id']}, which was pulled: {hit.get('pull_reason') or ''}")
        else:
            c.fail("new", by, f"repeats stored fact {hit['id']}: {hit['text']}")


def same_words(a: str, b: str) -> bool:
    """Obvious repeats: the same key words in any order, and the same numbers."""
    return numbers(a) == numbers(b) and jaccard(content_words(a), content_words(b)) >= 0.8
