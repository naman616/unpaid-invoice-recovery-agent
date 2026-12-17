"""Turn the debtor's words into dates and amounts. Deterministic Python, never the LLM."""
from __future__ import annotations

import re
from datetime import date, timedelta

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WD = r"(mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?"
PATTERNS = [
    r"\d{4}-\d{2}-\d{2}",
    r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}",
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\b(?:,?\s+\d{{4}})?",
    rf"{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}})?",
    r"in\s+\d+\s+(?:days?|weeks?)",
    r"within\s+\d+\s+(?:days?|weeks?)",
    r"tomorrow", r"next\s+week", r"end\s+of\s+(?:this\s+|the\s+)?month",
    rf"(?:next|this|by|on)\s+{_WD}\b",
]


def extract_date_text(text: str) -> str | None:
    t = text.lower()
    for p in PATTERNS:
        m = re.search(p, t)
        if m:
            return m.group(0)
    return None


def parse_date_text(text, today: date) -> date | None:
    if not text:
        return None
    t = str(text).lower().strip()
    if m := re.search(r"(\d{4})-(\d{2})-(\d{2})", t):
        return _safe(int(m[1]), int(m[2]), int(m[3]))
    if m := re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", t):
        y = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
        return _safe(y, int(m[2]), int(m[1]))
    if m := re.search(rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\b(?:,?\s+(\d{{4}}))?", t):
        return _roll(int(m[1]), MONTHS[m[2][:3]], m[3], today)
    if m := re.search(rf"{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", t):
        return _roll(int(m[2]), MONTHS[m[1][:3]], m[3], today)
    if m := re.search(r"(\d+)\s+(day|week)", t):
        return today + timedelta(days=int(m[1]) * (7 if m[2] == "week" else 1))
    if "tomorrow" in t:
        return today + timedelta(days=1)
    if "next week" in t:
        return today + timedelta(days=7)
    if "end of" in t and "month" in t:
        nxt = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        return nxt - timedelta(days=1)
    if m := re.search(_WD, t):
        target = DAYS.index(m[1][:3])
        delta = (target - today.weekday()) % 7 or 7
        return today + timedelta(days=delta)
    return None


def _safe(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _roll(d, m, year, today):
    if year:
        return _safe(int(year), m, d)
    r = _safe(today.year, m, d)
    if r and r < today:
        r = _safe(today.year + 1, m, d)
    return r


def extract_amount(text: str) -> float | None:
    """Rupees mentioned in the text, e.g. 'Rs 1.5 lakh' -> 150000. First match wins."""
    t = text.lower().replace(",", "")
    mult = {"k": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7}
    if m := re.search(r"(?:₹|rs\.?|inr)\s*(\d+(?:\.\d+)?)\s*(lakhs?|lacs?|crores?|k)?\b", t):
        return float(m[1]) * mult.get(m[2], 1)
    if m := re.search(r"(\d+(?:\.\d+)?)\s*(lakhs?|lacs?|crores?|k)\b", t):
        return float(m[1]) * mult[m[2]]
    for m in re.finditer(r"\b(\d{4,})(?:\.\d+)?\b", t):
        if not (2000 <= int(m[1]) <= 2100):
            return float(m[0])
    return None
