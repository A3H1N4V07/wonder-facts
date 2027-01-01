"""Open-loop load test of GET /api/facts.

Requests start on a fixed clock whether or not earlier ones came back, so a slow server
cannot hide by slowing the test down. Latency is the server's own Server-Timing value,
as the brief asks; the client's view is reported next to it.

  python -m loadtest.run --url http://localhost:8000 --rate 500 --seconds 30
"""
import argparse
import asyncio
import json
import random
import time
from collections import Counter

import aiohttp

from .fill import name


def pct(xs, p):
    return round(sorted(xs)[min(len(xs) - 1, int(len(xs) * p))], 2) if xs else None


def typo(s: str) -> str:
    i = random.randrange(1, len(s) - 1)
    return s[:i] + s[i + 1] + s[i] + s[i + 2:]


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--rate", type=int, default=500)
    p.add_argument("--seconds", type=int, default=30)
    p.add_argument("--warmup", type=int, default=5)
    p.add_argument("--topics", type=int, default=40000)
    p.add_argument("--readers", type=int, default=5_000_000)
    p.add_argument("--typos", type=float, default=0.05, help="share of misspelt topics")
    p.add_argument("--out")
    a = p.parse_args()
    server, client, kinds, repeats, late = [], [], Counter(), 0, 0
    given: dict[str, set] = {}

    async def one(s, measure, due):
        nonlocal repeats
        # Popular topics get most of the traffic (Zipf-like).
        t = name(int(a.topics * random.random() ** 3))
        if random.random() < a.typos:
            t = typo(t)
        # One reader in ten is a busy one, so that repeats would show up.
        r = f"busy{random.randrange(200)}" if random.random() < .1 else f"u{random.randrange(a.readers)}"
        q = {"topic": t, "reader": r, "age": random.choice(["6-8", "9-12"]),
             "safety": random.choice(["strict", "standard"]), "n": "3"}
        try:
            async with s.get(a.url + "/api/facts", params=q) as resp:
                body = await resp.json()
                ms = float(resp.headers["Server-Timing"].split("dur=")[1])
                kind = body["status"] if resp.status == 200 else f"http {resp.status}"
        except Exception as e:
            kinds[type(e).__name__] += 1
            return
        ids = {f["id"] for f in body.get("facts", [])}
        had = given.setdefault(r, set())
        repeats += len(had & ids)
        had |= ids
        if measure:
            kinds[kind] += 1
            server.append(ms)
            client.append((time.perf_counter() - due) * 1000)

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=20)) as s:
        t0, tasks = time.perf_counter(), set()
        for i in range(a.rate * (a.warmup + a.seconds)):
            due = t0 + i / a.rate
            wait = due - time.perf_counter()
            if wait > 0:
                await asyncio.sleep(wait)
            elif wait < -0.05:
                late += 1
            t = asyncio.create_task(one(s, i >= a.rate * a.warmup, due))
            tasks.add(t)
            t.add_done_callback(tasks.discard)
        await asyncio.gather(*tasks)
        took = time.perf_counter() - t0
    res = {"target_rate": a.rate, "achieved_rate": round(a.rate * (a.warmup + a.seconds) / took),
           "measured_requests": len(server), "results": dict(kinds), "facts_repeated_to_a_reader": repeats,
           "starts_over_50ms_late": late,
           "server_ms": {k: pct(server, v) for k, v in (("p50", .5), ("p95", .95), ("p99", .99), ("p99.9", .999))},
           "client_ms": {k: pct(client, v) for k, v in (("p50", .5), ("p95", .95), ("p99", .99))}}
    print(json.dumps(res))
    if a.out:
        with open(a.out, "a") as f:
            f.write(json.dumps(res) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
