"""Settings. Everything comes from .env (see .env.example)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DB_PATH = os.getenv("DB_PATH", str(ROOT / "data" / "recovery.db"))
OUTBOX_PATH = os.getenv("OUTBOX_PATH", str(ROOT / "data" / "outbox.log"))
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "anthropic").strip().lower()
_model = os.getenv("LLM_MODEL", "").strip()
if LLM_PROVIDER == "gemini":
    LLM_MODEL = _model if _model.startswith("gemini") else "gemini-3.5-flash-lite"
else:
    LLM_MODEL = _model or "claude-sonnet-5-5"
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
PRICE_IN = float(os.getenv("PRICE_IN_USD_PER_MTOK", "3"))
PRICE_OUT = float(os.getenv("PRICE_OUT_USD_PER_MTOK", "15"))
MAX_STEPS_PER_RUN = int(os.getenv("MAX_STEPS_PER_RUN", "8"))
MAX_STEPS_PER_CASE = int(os.getenv("MAX_STEPS_PER_CASE", "80"))
MAX_COST_USD_PER_CASE = float(os.getenv("MAX_COST_USD_PER_CASE", "0.50"))
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "mock").lower()
DEFAULT_CREDIT_DAYS = 30  # used only when an invoice has no terms and no MSMED rule applies
