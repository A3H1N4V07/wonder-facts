"""Settings, all from environment variables, with defaults that run locally."""
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "postgresql://postgres@localhost:5432/wonderfacts")
    # First model is used; the rest are fallbacks when it is out of quota or down.
    generators: list[str] = field(default_factory=lambda: _list("GENERATOR_MODELS", "gemini-3.1-flash-lite,gemini-3.5-flash-lite"))
    verifiers: list[str] = field(default_factory=lambda: _list("VERIFIER_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite"))
    # Second opinion, only for facts the verifier is unsure about. Empty = reject them.
    escalation: list[str] = field(default_factory=lambda: _list("ESCALATION_MODELS", ""))
    # Last look at the facts about to be kept, without showing the evidence. Empty = off.
    doubters: list[str] = field(default_factory=lambda: _list("DOUBT_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite"))
    embedder: str = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
    candidates: int = int(os.getenv("CANDIDATES", "16"))
    max_kept: int = 10
    source_chars: int = int(os.getenv("SOURCE_CHARS", "16000"))
    min_fun: int = int(os.getenv("MIN_FUN", "3"))
    cache_dir: Path = Path(os.getenv("CACHE_DIR", str(ROOT / ".cache")))
    admin_token: str = os.getenv("ADMIN_TOKEN", "")
    # Protects the free model quota on the public URL.
    runs_per_ip_hour: int = int(os.getenv("RUNS_PER_IP_HOUR", "60"))
    runs_per_day: int = int(os.getenv("RUNS_PER_DAY", "150"))
    # A free host sleeps when nobody visits. Between these UTC hours the app visits itself.
    public_url: str = os.getenv("RENDER_EXTERNAL_URL", "")
    awake_hours: str = os.getenv("KEEP_AWAKE_UTC", "3-18")
    worker: bool = os.getenv("RUN_WORKER", "1") == "1"
    pool_size: int = int(os.getenv("DB_POOL_SIZE", "10"))


settings = Settings()


def registry() -> dict:
    with open(ROOT / "models.toml", "rb") as f:
        return tomllib.load(f)
