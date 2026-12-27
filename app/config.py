"""Central settings, read from environment variables."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:  # load .env if present
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

ON_VERCEL = bool(os.getenv("VERCEL"))
# Vercel can only write to /tmp. Use Postgres (Neon) there for data that survives restarts.
_default_db = "sqlite:////tmp/twiggy.db" if ON_VERCEL else f"sqlite:///{ROOT / 'twiggy.db'}"
DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or _default_db
for _p in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_p):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len(_p):]
JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-change-me")
DATA_DIR = Path(os.getenv("TWIGGY_DATA_DIR", ROOT / "data" / "twiggy_genie_v1"))
SAMPLE_DATA_DIR = ROOT / "data" / "sample"
_vercel_host = os.getenv("VERCEL_PROJECT_PRODUCTION_URL") or os.getenv("VERCEL_URL")
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or (f"https://{_vercel_host}" if _vercel_host else "http://localhost:8000")).rstrip("/")

# Guardrail thresholds
HIGH_VALUE_THRESHOLD = int(os.getenv("HIGH_VALUE_THRESHOLD", "2000"))
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "300"))

# Delivery ETA model: travel minutes = distance_km / speed * 60 + pickup buffer
RIDER_SPEED_KMPH = float(os.getenv("RIDER_SPEED_KMPH", "20"))
PICKUP_BUFFER_MIN = int(os.getenv("PICKUP_BUFFER_MIN", "5"))

# Order simulator: seconds spent in each status before moving on.
# Kept short so a demo goes PLACED -> DELIVERED in about 2 minutes.
SIM_STAGE_SECONDS = {
    "PLACED": int(os.getenv("SIM_PLACED_S", "10")),
    "ACCEPTED": int(os.getenv("SIM_ACCEPTED_S", "20")),
    "PREPARING": int(os.getenv("SIM_PREPARING_S", "40")),
    "OUT_FOR_DELIVERY": int(os.getenv("SIM_OUT_S", "60")),
}

# LLM for the Genie agent. Any OpenAI-compatible endpoint works.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq")
_DEFAULTS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-2.5-flash", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "openai/gpt-4o-mini", "OPENROUTER_API_KEY"),
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini", "OPENAI_API_KEY"),
}
_base, _model, _keyvar = _DEFAULTS.get(LLM_PROVIDER, _DEFAULTS["groq"])
LLM_BASE_URL = os.getenv("LLM_BASE_URL", _base)
LLM_MODEL_PINNED = bool(os.getenv("LLM_MODEL"))
LLM_MODEL = os.getenv("LLM_MODEL", _model)
# If the default model is not on the account, Genie picks the first of these that the key can use.
LLM_MODEL_PREFERENCES = {
    "groq": ["openai/gpt-oss-120b", "moonshotai/kimi-k2-instruct-0905", "moonshotai/kimi-k2-instruct",
             "llama-3.3-70b-versatile", "meta-llama/llama-4-maverick-17b-128e-instruct",
             "meta-llama/llama-4-scout-17b-16e-instruct", "qwen/qwen3-32b", "openai/gpt-oss-20b",
             "llama-3.1-8b-instant"],
}.get(LLM_PROVIDER, [])
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv(_keyvar, "")
# USD per 1M tokens, used only to estimate cost in evals. Override per model.
_PRICES = {"groq": (0.59, 0.79), "gemini": (0.30, 2.50), "openrouter": (0.15, 0.60), "openai": (0.15, 0.60)}
_pin, _pout = _PRICES.get(LLM_PROVIDER, (0.59, 0.79))
LLM_PRICE_IN = float(os.getenv("LLM_PRICE_IN_PER_M", _pin))
LLM_PRICE_OUT = float(os.getenv("LLM_PRICE_OUT_PER_M", _pout))
