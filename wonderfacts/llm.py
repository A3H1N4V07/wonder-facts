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

GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"
OPENAI_COMPATIBLE = {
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
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            return decoder.raw_decode(text[m.start():])[0]
        except json.JSONDecodeError:
            continue
    raise ValueError("no JSON in model output")


class LLM:
    def __init__(self, use_cache: bool = True, client: httpx.AsyncClient | None = None):
        self.reg = registry()
        self.use_cache = use_cache
        self.http = client or httpx.AsyncClient(timeout=90)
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
        body = {"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": t}]},
                              "taskType": "SEMANTIC_SIMILARITY", "outputDimensionality": 256}
                             for t in texts]}
        key = self._key("embed", model, body)
        call = Call("embed", model)
        data = self._read(key)
        if data is None:
            t0 = time.monotonic()
            data, call.attempts = await self._post(
                model, f"{GEMINI}/{model}:batchEmbedContents", body, self._gemini_headers(),
                self.reg["embeddings"].get(model, {}).get("rpm", 60))
            call.seconds = time.monotonic() - t0
            self._write(key, data)
        else:
            call.cached = True
        # The embedding API reports no token count; about 4 characters per token.
        call.input_tokens = sum(math.ceil(len(t) / 4) for t in texts)
        call.cost_usd = call.input_tokens * self.reg["embeddings"].get(model, {}).get("input", 0) / 1e6
        calls.append(call)
        return [normalise(e["values"]) for e in data["embeddings"]]

    # -- internals ---------------------------------------------------------
    async def _one(self, step, model, prompt, schema, max_tokens, calls):
        spec = self.reg["models"].get(model)
        if spec is None:
            raise ModelError(f"{model} is not in models.toml")
        key = self._key("json", model, [prompt, schema, max_tokens])
        for parse_try in range(2):
            call = Call(step, model)
            t0 = time.monotonic()
            hit = self._read(key)
            if hit:
                text, call.input_tokens, call.output_tokens = hit["text"], hit["in"], hit["out"]
                call.cached = True
            else:
                fn = self._gemini if spec["provider"] == "gemini" else self._openai
                text, call.input_tokens, call.output_tokens, call.attempts = await fn(
                    model, spec, prompt, schema, max_tokens)
                call.seconds = time.monotonic() - t0
            # A cached answer keeps its original price, so reports never show a false $0.
            call.cost_usd = (call.input_tokens * spec["input"] + call.output_tokens * spec["output"]) / 1e6
            calls.append(call)
            try:
                out = parse_json(text)
            except ValueError:
                if parse_try:
                    raise ModelError(f"{model} did not return JSON")
                continue
            if not call.cached:
                self._write(key, {"text": text, "in": call.input_tokens, "out": call.output_tokens})
            return out

    def _gemini_headers(self):
        return {"x-goog-api-key": os.getenv("GEMINI_API_KEY", "")}

    async def _gemini(self, model, spec, prompt, schema, max_tokens):
        cfg = {"temperature": 0, "seed": 7, "maxOutputTokens": max_tokens}
        if spec.get("json_mode", True):
            cfg["responseMimeType"] = "application/json"
            if schema:
                cfg["responseSchema"] = schema
        thinking = spec.get("thinking")
        if isinstance(thinking, str):
            cfg["thinkingConfig"] = {"thinkingLevel": thinking}
        elif thinking is not None:
            cfg["thinkingConfig"] = {"thinkingBudget": thinking}
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": cfg}
        data, attempts = await self._post(model, f"{GEMINI}/{model}:generateContent", body,
                                          self._gemini_headers(), spec.get("rpm", 10))
        usage = data.get("usageMetadata", {})
        cands = data.get("candidates") or [{}]
        parts = cands[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        # Thinking tokens are billed as output.
        out = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
        return text, usage.get("promptTokenCount", 0), out, attempts

    async def _openai(self, model, spec, prompt, schema, max_tokens):
        base, env = OPENAI_COMPATIBLE[spec["provider"]]
        body = {"model": spec.get("id", model), "temperature": 0, "seed": 7, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}], **spec.get("extra", {})}
        data, attempts = await self._post(model, f"{base}/chat/completions", body,
                                          {"Authorization": f"Bearer {os.getenv(env, '')}"}, spec.get("rpm", 10))
        u = data.get("usage") or {}
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return text, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), attempts

    async def _post(self, model, url, body, headers, rpm):
        for attempt in range(1, 5):
            await self._wait_turn(model, rpm)
            try:
                r = await self.http.post(url, json=body, headers=headers)
            except httpx.TransportError as e:
                if attempt == 4:
                    raise ModelError(f"{model}: {type(e).__name__}") from e
                await asyncio.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                return r.json(), attempt
            if r.status_code == 429:
                if "PerDay" in r.text or attempt == 4:
                    raise QuotaExhausted(f"{model}: free quota used up")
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
