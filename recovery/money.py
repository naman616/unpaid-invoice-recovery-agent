"""Money is stored as integer paise. Display uses Indian grouping: ₹4,20,000."""
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def inr(paise) -> str:
    paise = int(paise)
    sign = "-" if paise < 0 else ""
    rupees, p = divmod(abs(paise), 100)
    s = str(rupees)
    if len(s) > 3:
        s = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", s[:-3]) + "," + s[-3:]
    return f"{sign}₹{s}" + (f".{p:02d}" if p else "")


def to_paise(value) -> int:
    """'₹4,20,000', 'Rs. 1500.50', 250000 -> paise. Raises ValueError if not a number."""
    clean = re.sub(r"(₹|,|\s|rs\.?|inr)", "", str(value), flags=re.I)
    try:
        return int((Decimal(clean) * 100).quantize(Decimal(1), ROUND_HALF_UP))
    except InvalidOperation:
        raise ValueError(f"not an amount: {value!r}")


def fmt_date(d) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d.day} {d.strftime('%b %Y')}"
