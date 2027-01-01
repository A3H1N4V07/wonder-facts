"""Model calls: providers, rate limits, retries, response cache and cost logging.

Every call returns a Call record. Costs use paid list prices (models.toml), and
retries and failed parses are counted, because the brief's budget includes them.
"""
import asyncio
import hashlib
import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass

import httpx

from .config import registry, settings

# All three speak the same protocol, so one client serves every provider.
PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}


class ModelError(RuntimeError):
    pass


class QuotaExhausted(ModelError):
    pass


@dataclass
class Call:
    step: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    attempts: int = 1
    cached: bool = False

    def dict(self) -> dict:
        d = asdict(self)
        d["cost_usd"] = round(d["cost_usd"], 8)
        d["seconds"] = round(d["seconds"], 3)
        return d


def parse_json(text: str):
    """Parse a model's JSON, tolerating code fences and text around it."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    m = re.search(r"[\[{]", text)
    if not m:
        raise ValueError("no JSON in model output")
    # Only from the first bracket: trying later ones would turn a cut-off answer into a
    # small valid piece of itself.
    return json.JSONDecoder().raw_decode(text[m.start():])[0]


class LLM:
    def __init__(self, use_cache: bool = True, client: httpx.AsyncClient | None = None):
        self.reg = registry()
        self.use_cache = use_cache
        self.http = client or httpx.AsyncClient(timeout=180)
        self._next: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def close(self):
        await self.http.aclose()

    # -- public -----------------------------------------------------------
    async def json(self, step: str, models: list[str], prompt: str, calls: list[Call],
                   schema: dict | None = None, max_tokens: int = 4096):
        """Ask for JSON. Falls back along `models` when one is out of quota or down."""
        last: Exception | None = None
        for model in models:
            try:
                return await self._one(step, model, prompt, schema, max_tokens, calls), model
            except ModelError as e:
                last = e
        raise last or ModelError("no model configured")

    async def embed(self, texts: list[str], calls: list[Call]) -> list[list[float]]:
        """256-number vectors: a quarter of the storage, for the repeat check only."""
        if not texts:
            return []
        if settings.embedder == "hash":
            return [hash_embedding(t) for t in texts]
        model = settings.embedder
        body = {"model": model, "input": texts, "dimensions": 256}
        key = self._key("embed", model, body)
        call = Call("embed", model)
        data = self._read(key)
        if data is None:
            data, call.attempts, call.seconds = await self._post(
                model, f"{PROVIDERS['gemini'][0]}/embeddings", body, self._auth("gemini"),
                self.reg["embeddings"].get(model, {}).get("rpm", 60))
            self._write(key, data)
        else:
            call.cached = True
        # When no token count comes back, assume about 4 characters per token.
        call.input_tokens = (data.get("usage") or {}).get("prompt_tokens") or sum(math.ceil(len(t) / 4) for t in texts)
        call.cost_usd = call.input_tokens * self.reg["embeddings"].get(model, {}).get("input", 0) / 1e6
        calls.append(call)
        return [normalise(e["embedding"]) for e in sorted(data["data"], key=lambda e: e.get("index", 0))]

    # -- internals ---------------------------------------------------------
    async def _one(self, step, model, prompt, schema, max_tokens, calls):
        spec = self.reg["models"].get(model)
        if spec is None:
            raise ModelError(f"{model} is not in models.toml")
        key = self._key("json", model, [prompt, schema, max_tokens])
        for parse_try in range(2):
            call = Call(step, model)
            hit = self._read(key)
            if hit:
                text, call.input_tokens, call.output_tokens = hit["text"], hit["in"], hit["out"]
                call.cached, call.seconds = True, hit.get("s", 0.0)    # the time it took when it was fresh
            else:
                text, call.input_tokens, call.output_tokens, call.attempts, call.seconds = await self._chat(
                    model, spec, prompt, schema, max_tokens)
            # A cached answer keeps its original price, so reports never show a false $0.
            call.cost_usd = (call.input_tokens * spec["input"] + call.output_tokens * spec["output"]) / 1e6
            calls.append(call)
            try:
                out = parse_json(text)
            except ValueError:
                if parse_try:
                    raise ModelError(f"{model} returned no complete JSON ({call.output_tokens} tokens out)")
                continue
            if not call.cached:
                self._write(key, {"text": text, "in": call.input_tokens, "out": call.output_tokens, "s": call.seconds})
            return out

    def _auth(self, provider):
        return {"Authorization": f"Bearer {os.getenv(PROVIDERS[provider][1]) or 'not-set'}"}

    async def _chat(self, model, spec, prompt, schema, max_tokens):
        body = {"model": spec.get("id", model), "temperature": 0, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}], **spec.get("extra", {})}
        if spec.get("json_mode", True) and schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        data, attempts, seconds = await self._post(model, f"{PROVIDERS[spec['provider']][0]}/chat/completions", body,
                                          self._auth(spec["provider"]), spec.get("rpm", 10))
        u = data.get("usage") or {}
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        given = u.get("prompt_tokens", 0)
        # Total minus input, because some providers leave billed thinking tokens out of "completion".
        return text, given, max(u.get("completion_tokens", 0), u.get("total_tokens", 0) - given), attempts, seconds

    async def _post(self, model, url, body, headers, rpm):
        for attempt in range(1, 5):
            await self._wait_turn(model, rpm)
            t0 = time.monotonic()    # the answer's own time, without our wait for a free-tier slot
            try:
                r = await self.http.post(url, json=body, headers=headers)
            except httpx.TransportError as e:
                if attempt == 4:
                    raise ModelError(f"{model}: {type(e).__name__}") from e
                await asyncio.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                return r.json(), attempt, time.monotonic() - t0
            if r.status_code == 429:
                if "PerDay" in r.text:
                    raise QuotaExhausted(f"{model}: free quota used up")
                if attempt == 4:
                    raise QuotaExhausted(f"{model}: still over the per-minute limit after {attempt} tries")
                m = re.search(r'"retryDelay":\s*"(\d+)', r.text)
                await asyncio.sleep(min(int(m.group(1)) + 1 if m else 5 * 2 ** attempt, 65))
            elif r.status_code >= 500 and attempt < 4:
                await asyncio.sleep(2 ** attempt)
            else:
                raise ModelError(f"{model}: HTTP {r.status_code} {r.text[:200]}")
        raise ModelError(f"{model}: retries used up")

    async def _wait_turn(self, model, rpm):
        """Space calls evenly so that a burst never trips the per-minute limit."""
        async with self._lock:
            now = time.monotonic()
            at = max(now, self._next.get(model, 0))
            self._next[model] = at + 60 / rpm
        await asyncio.sleep(max(0, at - now))

    def _key(self, kind, model, payload) -> str:
        raw = json.dumps([kind, model, payload], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _read(self, key):
        p = settings.cache_dir / "llm" / f"{key}.json"
        return json.loads(p.read_text()) if self.use_cache and p.exists() else None

    def _write(self, key, value):
        if not self.use_cache:
            return
        p = settings.cache_dir / "llm" / f"{key}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(value))


def normalise(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def hash_embedding(text: str, dims: int = 256) -> list[float]:
    """Offline stand-in for tests and load tests. Sees shared words, not meaning."""
    from .text import content_words
    v = [0.0] * dims
    for w in content_words(text):
        h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "big")
        v[h % dims] += 1.0 if h >> 63 else -1.0
    return normalise(v)
