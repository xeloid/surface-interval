"""Times and dates as read from OCR text, including dates whose '/' separators were misread."""

import re
from datetime import date

from .patterns import DATE_STRICT


def to_24h(h: str, m: str, ap: str):
    h, m = int(h), int(m)
    if not (1 <= h <= 12 and 0 <= m <= 59):
        return None
    if ap.lower() == "p" and h != 12:
        h += 12
    if ap.lower() == "a" and h == 12:
        h = 0
    return h * 60 + m


def fmt_minutes(mins):
    return None if mins is None else f"{mins // 60:02d}:{mins % 60:02d}"


def valid_date(d: int, m: int, y: int, lo: int, hi: int):
    if 1 <= m <= 12 and 1 <= d <= 31 and lo <= y <= hi:
        try:
            return date(y, m, d)
        except ValueError:
            return None
    return None


def year_range(file: str):
    years = [int(y) for y in re.findall(r"\d{4}", file.split("/")[0])]
    return (min(years) - 1, max(years) + 1) if years else (1995, 2010)


def repair_date_token(token: str, lo: int, hi: int):
    """Repair dates whose '/' separators were misread as digits.

    '7102/2005'  -> 7 Feb 2005   (first slash read as '1')
    '1111212004' -> 11 Dec 2004  (both slashes read as '1')
    Returns None unless exactly one reading is a valid date.
    """
    token = token.replace(" ", "")
    m = re.match(r"^(\d{3,5})/(\d{4})$", token)
    if m:
        body, y, tail_sep = m.group(1), int(m.group(2)), False
    else:
        m = re.match(r"^(\d{4,6})(\d{4})$", token)
        if not m:
            return None
        body, y, tail_sep = m.group(1), int(m.group(2)), True
    cands = set()
    for i in range(1, len(body)):
        d = body[:i]
        mo = body[i + 1:-1] if tail_sep else body[i + 1:]
        if 1 <= len(d) <= 2 and 1 <= len(mo) <= 2 and d.isdigit() and mo.isdigit():
            dt = valid_date(int(d), int(mo), y, lo, hi)
            if dt:
                cands.add(dt)
    return cands.pop() if len(cands) == 1 else None


def find_dates(text: str, lo: int, hi: int):
    """-> (strict valid dates, repaired dates) found in a chunk of text."""
    strict = [dt for d, m, y in DATE_STRICT.findall(text) if (dt := valid_date(int(d), int(m), int(y), lo, hi))]
    repaired = []
    tokens = re.findall(r"\S*\d{3,5}/\d{4}\S*", text) + re.findall(r"\b\d{8,10}\b", text)
    for tok in tokens:
        tok = re.sub(r"^\D+|\D+$", "", tok)
        if DATE_STRICT.fullmatch(tok):
            continue
        dt = repair_date_token(tok, lo, hi)
        if dt:
            repaired.append(dt)
    return strict, repaired
