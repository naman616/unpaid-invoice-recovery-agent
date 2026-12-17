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


# ---- automation (all optional; see .env.example) ----
def _list(name, default=""):
    return [x.strip().lower() for x in os.getenv(name, default).split(",") if x.strip()]


CONNECTORS = _list("CONNECTORS")                       # folder, tally, zoho
INBOX_DIR = os.getenv("INBOX_DIR", str(ROOT / "data" / "inbox"))
TALLY_URL = os.getenv("TALLY_URL", "http://localhost:9000")
TALLY_COMPANY = os.getenv("TALLY_COMPANY", "")
TALLY_SALES_TYPES = _list("TALLY_SALES_TYPES", "sales")
TALLY_RECEIPT_TYPES = _list("TALLY_RECEIPT_TYPES", "receipt")
TALLY_CREDIT_NOTE_TYPES = _list("TALLY_CREDIT_NOTE_TYPES", "credit note")
ZOHO_DC = os.getenv("ZOHO_DC", "in")
ZOHO_ORG_ID = os.getenv("ZOHO_ORG_ID", "")
ZOHO_CLIENT_ID = os.getenv("ZOHO_CLIENT_ID", "")
ZOHO_CLIENT_SECRET = os.getenv("ZOHO_CLIENT_SECRET", "")
ZOHO_REFRESH_TOKEN = os.getenv("ZOHO_REFRESH_TOKEN", "")
OUTBOUND_CHANNELS = _list("OUTBOUND_CHANNELS", "email")  # email, whatsapp
WHATSAPP_BACKEND = os.getenv("WHATSAPP_BACKEND", "mock").lower()   # mock | cloud
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
WHATSAPP_APP_SECRET = os.getenv("WHATSAPP_APP_SECRET", "")
WHATSAPP_TEMPLATE = os.getenv("WHATSAPP_TEMPLATE", "")
WHATSAPP_PORT = int(os.getenv("WHATSAPP_PORT", "8502"))
IMAP_HOST = os.getenv("IMAP_HOST", "")
IMAP_USER = os.getenv("IMAP_USER", "")
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD", "")
PAYMENT_ALERT_DOMAINS = _list("PAYMENT_ALERT_DOMAINS")   # e.g. hdfcbank.net,icicibank.com,phonepe.com : mail from these is read as payment alerts
ALERT_WEBHOOK_TOKEN = os.getenv("ALERT_WEBHOOK_TOKEN", "")     # secret for the phone SMS/notification forwarder
WEBHOOK_HOST = os.getenv("WEBHOOK_HOST", "127.0.0.1")
IMAP_FOLDER = os.getenv("IMAP_FOLDER", "INBOX")
IMAP_AUTHSERV_ID = _list("IMAP_AUTHSERV_ID")  # your mail server's id in Authentication-Results, e.g. mx.google.com
AUTO_APPLY_PAYMENTS = os.getenv("AUTO_APPLY_PAYMENTS", "1") == "1"
WORKER_INTERVAL_MIN = float(os.getenv("WORKER_INTERVAL_MIN", "15"))
NOTIFY_OWNER = os.getenv("NOTIFY_OWNER", "1") == "1"
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "http://127.0.0.1:8501")
