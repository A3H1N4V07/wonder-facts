"""The public API and the demo page. Fetches never call a model."""
import asyncio
import datetime
import logging
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .catalogue import Catalogue
from .checks import topic_allowed
from .config import settings
from .llm import LLM, ModelError
from .pipeline import Pipeline, same_words
from .sources import Sources

log = logging.getLogger("wonderfacts")
AGES = {"6-8": 6, "9-12": 9}


async def work(app: FastAPI):
    """Background worker. Runs beside the API here; at scale it is its own service."""
    pipe = Pipeline(app.state.llm, app.state.sources, app.state.cat)
    fill_at = time.monotonic() + 60
    while True:
        job = None
        try:
            job = await app.state.cat.take()
            if job is None:
                if time.monotonic() > fill_at:
                    fill_at = time.monotonic() + 1800
                    try:
                        await app.state.cat.fill_vectors(app.state.llm)
                    except ModelError as e:
                        log.warning("vectors not filled: %s", e)
                await asyncio.sleep(1)
                continue
            run = await pipe.run(job["topic"])
            stored = await app.state.cat.store(run)
            await app.state.cat.finish(job["id"], len(run.kept), {"summary": run.summary() | stored,
                                                                 "candidates": run.lines()})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("worker error")
            if job:
                msg = str(e) if isinstance(e, ModelError) else "the run failed; please try again"
                try:
                    await app.state.cat.finish(job["id"], None, None, msg)
                except Exception:
                    log.exception("could not record the failure")
            await asyncio.sleep(2)


def awake_now(hours: str, hour: int) -> bool:
    a, _, b = hours.partition("-")
    return a.isdigit() and b.isdigit() and int(a) <= hour < int(b)


async def keep_awake():
    """A free host stops an app after 15 quiet minutes, and waking it takes about 30 seconds."""
    async with httpx.AsyncClient(timeout=30) as http:
        while True:
            await asyncio.sleep(600)
            if awake_now(settings.awake_hours, datetime.datetime.now(datetime.UTC).hour):
                try:
                    await http.get(settings.public_url + "/healthz")
                except httpx.HTTPError as e:
                    log.warning("could not visit myself: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.cat = await Catalogue.open()
    await app.state.cat.migrate()
    app.state.llm, app.state.sources = LLM(), Sources()
    tasks = [asyncio.create_task(work(app))] if settings.worker else []
    if settings.public_url:
        tasks.append(asyncio.create_task(keep_awake()))
    yield
    for task in tasks:
        task.cancel()
    await app.state.llm.close()
    await app.state.sources.close()
    await app.state.cat.close()


app = FastAPI(title="Wonder Facts", lifespan=lifespan)
recent: dict[str, deque] = defaultdict(deque)


class Timing:
    """Adds the server's own time to every response. Plain ASGI, because FastAPI's
    middleware wrapper costs more than the query it would be timing."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        t0 = time.perf_counter()

        async def timed(msg):
            if msg["type"] == "http.response.start":
                ms = (time.perf_counter() - t0) * 1000
                msg["headers"] = [*msg.get("headers", []), (b"server-timing", f"app;dur={ms:.2f}".encode())]
            await send(msg)
        await self.inner(scope, receive, timed if scope["type"] == "http" else send)


app.add_middleware(Timing)


def client_ip(request: Request) -> str:
    # The host's proxy appends the real address last; earlier entries can be forged.
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[-1].strip() or (request.client.host if request.client else "?")


def admin(token: str | None):
    if not settings.admin_token or not secrets.compare_digest(token or "", settings.admin_token):
        raise HTTPException(403, "admin token needed")


class RunIn(BaseModel):
    topic: str = Field(min_length=1, max_length=100)


class PullIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    actor: str = Field("admin", max_length=80)


class CheckIn(BaseModel):
    text: str = Field(min_length=5, max_length=300)


@app.get("/", response_class=HTMLResponse)
async def page():
    return (Path(__file__).parent / "web" / "index.html").read_text()


@app.get("/healthz")
async def health():
    await app.state.cat.pool.fetchval("SELECT 1")
    return {"ok": True}


@app.get("/api/stats")
async def stats():
    r = await app.state.cat.pool.fetchrow(
        "SELECT (SELECT count(DISTINCT topic_id) FROM shelf) topics, (SELECT count(*) FROM facts WHERE status='live') facts, "
        "(SELECT count(*) FROM facts WHERE status='pulled') pulled")
    return dict(r) | {"generator": settings.generators, "verifier": settings.verifiers}


@app.post("/api/runs", status_code=202)
async def start_run(body: RunIn, request: Request):
    """Put a topic through the pipeline. Poll /api/runs/{id} for the result."""
    now, q = time.time(), recent[client_ip(request)]
    while q and q[0] < now - 3600:
        q.popleft()
    if len(q) >= settings.runs_per_ip_hour:
        raise HTTPException(429, "Too many topics this hour. Fetching still works.")
    await daily_limit()
    q.append(now)
    return {"id": await app.state.cat.enqueue(body.topic, "visitor")}


async def daily_limit():
    n = await app.state.cat.pool.fetchval("SELECT count(*) FROM runs WHERE created_at > now() - interval '1 day'")
    if n >= settings.runs_per_day:
        raise HTTPException(429, "Today's free model quota is used up. Fetching still works.")


@app.get("/api/runs/{run_id}")
async def get_run(run_id: int):
    if r := await app.state.cat.run_status(run_id):
        return r
    raise HTTPException(404, "no such run")


@app.get("/api/facts")
async def fetch(topic: str = Query("", max_length=100), reader: str = Query(min_length=1, max_length=100),
                age: str = Query("6-8", pattern="^(6-8|9-12)$"), safety: str = Query("strict", pattern="^(strict|standard)$"),
                n: int = Query(5, ge=1, le=20), topic_id: int | None = None):
    """Facts for one reader, best first, never repeated. An unknown topic answers at once
    and is queued for the pipeline."""
    if not topic and not topic_id:
        raise HTTPException(422, "give a topic")
    if topic and not topic_allowed(topic):
        return JSONResponse({"status": "not_suitable", "topic": None, "facts": [], "other_meanings": []})
    out = await app.state.cat.fetch(topic, reader, AGES[age], safety == "strict", n, topic_id)
    name = (out["topic"] or {}).get("title") or topic
    if out["status"] == "unknown_topic" and name:
        try:
            await daily_limit()
            out["status"] = "preparing" if await app.state.cat.enqueue(name, "fetch") else "no_facts"
        except HTTPException:
            pass
    return JSONResponse(out)   # already plain data; skips a slow re-check


@app.post("/api/facts/check-repeat")
async def check_repeat(body: CheckIn, x_admin_token: str | None = Header(None)):
    """Would the catalogue refuse this wording as a repeat?"""
    admin(x_admin_token)
    v = (await app.state.llm.embed([body.text], []))[0]
    hits = await app.state.cat.neighbours(v, body.text)
    return {"refused_by_code": any(same_words(body.text, h["text"]) for h in hits),
            "closest": [{k: h[k] for k in ("id", "text", "similarity", "status")} for h in hits]}


@app.get("/api/facts/{fact_id}/audit")
async def audit(fact_id: int):
    if r := await app.state.cat.audit(fact_id):
        return r
    raise HTTPException(404, "no such fact")


@app.post("/api/facts/{fact_id}/pull")
async def pull(fact_id: int, body: PullIn, x_admin_token: str | None = Header(None)):
    admin(x_admin_token)
    if not await app.state.cat.pull(fact_id, body.reason, body.actor):
        raise HTTPException(404, "no live fact with that id")
    return {"pulled": fact_id, "reason": body.reason}
