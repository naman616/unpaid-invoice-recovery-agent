"""One command:  python run.py   (installs missing packages, then opens the dashboard)."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
os.chdir(root)
if not Path(".env").exists() and Path(".env.example").exists():
    Path(".env").write_text(Path(".env.example").read_text(), encoding="utf-8")
if any(importlib.util.find_spec(m) is None for m in ("streamlit", "pandas", "openpyxl", "dotenv", "dateutil", "anthropic")):
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"])
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
worker = subprocess.Popen([sys.executable, "worker.py"]) if "--worker" in sys.argv else None  # dashboard + background worker together
try:
    code = subprocess.call([sys.executable, "-m", "streamlit", "run", "app.py", "--browser.gatherUsageStats=false", "--server.address=127.0.0.1"])
finally:
    if worker:
        worker.terminate()
sys.exit(code)
