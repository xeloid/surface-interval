"""Extract per-dive details from typed dive-computer printouts and link every page to its dive.

Usage:
    python -m seadragon.dives --db seadragon.db                 # (re)build tables + print a report
    python -m seadragon.dives --db seadragon.db --csv dives.csv # also export one row per dive
    python -m seadragon.dives --db seadragon.db --show 123      # spot-check dive 123 against its raw text
    python -m seadragon.dives --db seadragon.db --only 2006,2007,2008   # redo just those folders

Works purely from the OCR text already in the database (no re-OCR). It builds two derived
tables. Without --only they are dropped and rebuilt from every page; with
--only 2006,2007,2008 just those folders are replaced and all other dives are left untouched:

  dives     one row per dive (dive no., date, times, depth, place, partner, ...)
  page_dive every page -> the dive it belongs to, and how it was linked

How pages are linked: a dive's printout page is followed by its photo-info pages, a blank
back and any continuation notes, so a page belongs to the most recent header above it in the
same file. Photo file names containing a dive number override that when they clearly point at
a neighbouring dive. A repeated header with the same dive number is a continuation page of
the same dive and is merged into it.

Anything shaky is flagged: dives.needs_review = 1 and dives.review_reasons says why.
"""

import argparse
import csv
import random
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field, fields
from datetime import date
from pathlib import Path

from rapidfuzz import fuzz, process

from . import DEFAULT_DB, db, in_folders, natural_key, parse_folders, top_folder

SOURCE_TYPED = "typed-header"
# Notes that are recorded in review_reasons but do not on their own set needs_review
# (start/end times by position are cross-checked against the printed dive time).
MINOR_REASONS = {"times-by-position"}
RELINK_MAX_PAGES = 6  # a photo page may be re-linked to a dive whose header is this close

# "Dive No. 581" - but NOT "DC Dive no. 1", which is the dive computer's own counter.
DIVE_LABEL = re.compile(r"(?<![A-Za-z])(?<!DC )Dive\s*No[.,:]?", re.I)
# The number after the label, unless it is really the start of the date: "Dive No. 26/09/2008" means
# the dive number was unreadable and 26 is the day of the month.
DIVE_NO = re.compile(DIVE_LABEL.pattern + r"\s*[#:]?\s*(\d{1,4})\b(?!\s*/\s*\d)", re.I)
INFO = re.compile(r"Information\s+from\s+dive\s+computer", re.I)
COMPUTED = re.compile(r"Information\s+Computed", re.I)
DATE_OF_DIVE = re.compile(r"Date\s*of\s*Dive", re.I)

DATE_STRICT = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
DATE_JUNK = re.compile(r"\S*\d{1,2}/\d{4}\b\S*|\b\d{8,10}\b|\b\d{1,2}/\d{1,2}/\d{4}\b")
PHOTO_STAMP = re.compile(r"\b((?:19|20)\d{2}):(\d{2}):(\d{2})\s+\d{2}:\d{2}:\d{2}\b")
PHOTO_NAME_NO = re.compile(r"(\d{3,4})\s*\.?\s*jpe?g", re.I)

TIME_12H = r"(\d{1,2}):(\d{2})\s*([AaPp])\.?\s*[Mm]"
START_TIME = re.compile(r"Start\s*Time\s*" + TIME_12H)
END_TIME = re.compile(r"End\s*Time\s*" + TIME_12H)
DIVE_TIME = re.compile(r"Dive\s*Time\s*(\d{1,3}):(\d{2})")
MAX_DEPTH = re.compile(r"Max\s*Depth\s*(\d{1,3}(?:\.\d)?)\s*m\b", re.I)
WATER_TEMP = re.compile(r"Water\s*Temp[.,\s]*Max\s*Depth\s*(-?\d{1,2}(?:\.\d)?)\s*[°º˚o]?\s*C\b", re.I)
AIR_TEMP = re.compile(r"Air\s*Temp\.?\s*(-?\d{1,2}(?:\.\d)?)\s*[°º˚o]?\s*C\b", re.I)

# Standalone value lines, used when OCR lists all labels first and the values afterwards.
V_DEPTH = re.compile(r"(?m)^\W{0,2}(\d{1,3}\.\d)\s*m\b")
V_DIVE_TIME = re.compile(r"(?m)^\W{0,2}(\d{1,3}):(\d{2})\W*$")
V_TIME = re.compile(r"(?m)^\W{0,2}" + TIME_12H)

# Text from the printout's right-hand column that bleeds into a field's line (OCR may garble it).
RIGHT_PHRASES = ["dive manually added", "dive modified", "tissue pressures invalid", "cylinder size",
                 "working pressure", "cylinder pressure", "information computed", "average depth"]
RIGHT_COLUMN = re.compile(r"Cylinder|Working Pressure|Information Computed|Average Depth|Surface Air|"
                          r"Air Used|Standard Volume|Pressure per|\bStart \d|\bEnd \d|End of dive|Max Depth", re.I)

NOISE_LEAD = re.compile(r"^[\s\[\]|\d+\-_.:~=<>()©®£$&*‘’“”'\"]+(?=[A-Za-z])")  # depth-chart bleed-through

FIELD_LABELS = {
    "partner": r"Partner",
    "dive_master": r"Dive\s*Master",
    "boat": r"Dive\s*Boat",
    "weather": r"Weather",
    "visibility": r"Visibility",
}
KEEP_SHORT = {"ss", "mv", "hmas", "st", "mt", "pt", "pj", "pjs", "ok", "mr", "dr", "ms"}


# --------------------------------------------------------------------------- parsing helpers

def is_header(text: str) -> bool:
    return bool(DIVE_LABEL.search(text) and (INFO.search(text) or DATE_OF_DIVE.search(text)))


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


def strip_leading_junk(s: str) -> str:
    s = NOISE_LEAD.sub("", s).strip()
    while True:
        parts = s.split(None, 1)
        if len(parts) < 2:
            return s
        tok = parts[0]
        junky = len(tok) == 1 and tok.islower() or (len(tok) <= 2 and not tok.isalpha())
        if junky and tok.lower() not in KEEP_SHORT:
            s = parts[1].strip()
        else:
            return s


def strip_trailing_junk(s: str) -> str:
    s = re.sub(r"[\s|_\]\[~=]+$", "", s)
    while True:
        # drop short trailing tokens that are punctuation, digits or a lone lowercase letter
        new = re.sub(r"\s+(?:[^\w\s]\S?|\S?[^\w\s]|\d{1,2}|[a-z])$", "", s)
        if new == s:
            return s
        s = new


RIGHT_WORDS = ("manually", "tissue", "modified", "pressures", "invalid", "cylinder")
RIGHT_WORD_CUTOFF = 75


def strip_right_column(value: str) -> str:
    """Cut a field value where the next column's text (possibly garbled by OCR) begins."""
    cut = RIGHT_COLUMN.search(value)
    if cut:
        value = value[: cut.start()]
    # token-level fuzzy cut for garbled column text ("manuaty", "manwally", "Tissue peog ...")
    for tk in re.finditer(r"\S+", value):
        w = re.sub(r"\W", "", tk.group()).lower()
        if len(w) >= 4 and any(fuzz.ratio(w, rw) >= RIGHT_WORD_CUTOFF for rw in RIGHT_WORDS):
            value = re.sub(r"(?:\s+(?:Dive|[A-Za-z]{1,2}|\W+))*\s*$", "", value[: tk.start()])
            break
    low = value.lower()
    best = len(value)
    for phrase in RIGHT_PHRASES:
        if len(value) < len(phrase) * 0.6:
            continue
        al = fuzz.partial_ratio_alignment(phrase, low, score_cutoff=78)
        if al is not None and (al.dest_end - al.dest_start) >= len(phrase) * 0.6:
            best = min(best, al.dest_start)
    return value[:best]


TEXT_FIELDS = ("partner", "dive_master", "boat", "weather", "visibility")
LABEL_LEAKS = {"dive", "boat", "master", "weather", "visibility", "pro", "professional", "research", "type"}
STOP_SHORT = {"and", "the", "for", "with", "who", "our", "his", "her", "of", "to", "in", "on", "at", "by", "no",
              "ok", "a", "i", "w", "mt", "m", "km", "am", "pm", "air", "sun", "wet", "dry", "big", "red", "dep"}


def clean_text_field(v: str) -> str:
    """Blank values that are just a neighbouring label or a lone glyph leaking into the field."""
    v = (v or "").strip()
    if len(v) <= 2 or v.lower() in LABEL_LEAKS:
        return ""
    return v


def looks_noisy(v: str) -> bool:
    """True if a text value still seems to contain OCR junk (so a human should glance at it)."""
    if not v:
        return False
    if len(v) > 45:
        return True
    toks = v.split()[1:]
    bad = sum(1 for t in toks if (re.fullmatch(r"[A-Za-z]{1,3}", t) and t.lower() not in STOP_SHORT
                                  and not t[0].isupper()) or re.search(r"[—¬|_~°]", t))
    bad += sum(1 for t in toks if t.isupper() and 2 <= len(t) <= 3 and t.lower() not in STOP_SHORT)
    return bad >= 2


def clean_block_lines(block: str):
    """Lines between 'Dive No.' and 'Information from dive computer': location, then site."""
    out = []
    for ln in block.splitlines():
        s = DATE_JUNK.sub("", ln).strip()
        s = strip_trailing_junk(strip_leading_junk(s))
        letters = sum(c.isalpha() for c in s)
        if letters >= 3 and letters / max(1, len(s)) >= 0.6:
            out.append(s)
    return out


def field_value(text: str, label: str):
    for m in re.finditer(r"^[^A-Za-z\n]{0,3}(?:%s)\b[ \t:\-]*(.*)$" % label, text, re.I | re.M):
        value = strip_right_column(m.group(1))
        value = strip_trailing_junk(value.strip(" \t|_-:;,."))
        if value:
            return value
    return ""


@dataclass
class Dive:
    """One dive, as read from its typed dive-computer printout page."""
    file: str
    header_page: int
    dive_no: int | None = None
    dive_no_ocr: int | None = None   # as read from the page (dive_no may be repaired later)
    date_a: date | None = None       # date next to the "Date of Dive" label
    date_a_rep: date | None = None   # ... repaired from a token whose '/' was misread
    date_b: date | None = None       # date in the header block next to "Dive No."
    date_b_rep: date | None = None
    location: str = ""
    site: str = ""
    start_min: int | None = None     # minutes after midnight
    end_min: int | None = None
    dive_time: str | None = None     # m:ss as printed
    dive_time_min: float | None = None
    max_depth_m: float | None = None
    partner: str = ""
    dive_master: str = ""
    boat: str = ""
    weather: str = ""
    visibility: str = ""
    air_temp_c: float | None = None
    water_temp_c: float | None = None
    reasons: list[str] = field(default_factory=list)
    # filled in while linking pages
    pages: list[int] = field(default_factory=list)
    cont_pages: set[int] = field(default_factory=set)
    photo_dates: list[date] = field(default_factory=list)
    outlier: bool = False


# Values read from a header page; a continuation header may fill the gaps in these.
PARSED_FIELDS = [f.name for f in fields(Dive)
                 if f.name not in ("file", "header_page", "reasons", "pages", "cont_pages", "photo_dates", "outlier")]


def parse_header(text: str, file: str, page: int) -> Dive:
    """Parse one typed dive-computer printout page (dates are resolved later)."""
    lo, hi = year_range(file)
    lab = DIVE_LABEL.search(text)
    m = DIVE_NO.search(text)
    num_follows = m is not None and m.start() == lab.start()
    start = m.end() if num_follows else lab.end()
    info = INFO.search(text, start)
    block = text[start: info.start() if info else min(len(text), start + 250)]

    d = Dive(file, page)
    d.dive_no = d.dive_no_ocr = int(m.group(1)) if num_follows else None

    # Dates: the "Date of Dive" field, and the copy in the header block next to "Dive No."
    dod = DATE_OF_DIVE.search(text)
    dod_chunk = text[dod.end(): dod.end() + 24] if dod else ""
    a_strict, a_rep = find_dates(dod_chunk, lo, hi)
    b_strict, b_rep = find_dates(block, lo, hi)
    d.date_a, d.date_a_rep = (a_strict[0] if a_strict else None), (a_rep[0] if a_rep else None)
    d.date_b, d.date_b_rep = (b_strict[0] if b_strict else None), (b_rep[0] if b_rep else None)

    lines = clean_block_lines(block)
    d.location = lines[0] if lines else ""
    d.site = lines[1] if len(lines) > 1 else ""

    # Region holding the dive-computer values (labels may come first and values after).
    region_start = info.start() if info else start
    computed = COMPUTED.search(text, region_start)
    region = text[region_start: computed.start() if computed else len(text)]

    s = START_TIME.search(text)
    e = END_TIME.search(text)
    d.start_min = to_24h(*s.groups()) if s else None
    d.end_min = to_24h(*e.groups()) if e else None
    if d.start_min is None or d.end_min is None:  # positional fallback
        times = [t for t in (to_24h(*g) for g in V_TIME.findall(region)) if t is not None]
        if len(times) >= 2:
            d.start_min, d.end_min = times[0], times[1]
            d.reasons.append("times-by-position")
    dt = DIVE_TIME.search(text) or V_DIVE_TIME.search(region)
    if dt:
        d.dive_time = f"{int(dt.group(1))}:{dt.group(2)}"
        d.dive_time_min = round(int(dt.group(1)) + int(dt.group(2)) / 60, 1)
    md = MAX_DEPTH.search(text)
    if md:
        d.max_depth_m = float(md.group(1))
    elif v := V_DEPTH.search(region):
        d.max_depth_m = float(v.group(1))
        d.reasons.append("depth-by-position")
    if d.date_a is None and d.date_a_rep is None:  # date value listed away from its label
        pos_strict, pos_rep = find_dates(region, lo, hi)
        if pos_strict:
            d.date_a = pos_strict[0]
        elif pos_rep:
            d.date_a_rep = pos_rep[0]

    for name, label in FIELD_LABELS.items():
        setattr(d, name, field_value(text, label))
    wt, at = WATER_TEMP.search(text), AIR_TEMP.search(text)
    d.water_temp_c = float(wt.group(1)) if wt else None
    d.air_temp_c = float(at.group(1)) if at else None
    return d


def merge_continuation(prev: Dive, new: Dive) -> bool:
    """Merge a repeated header (same dive number) into the previous one if they don't conflict."""
    for k in ("start_min", "max_depth_m"):
        a, b = getattr(prev, k), getattr(new, k)
        if a is not None and b is not None and a != b:
            return False
    for k in PARSED_FIELDS:
        if getattr(prev, k) in (None, "") and getattr(new, k) not in (None, ""):
            setattr(prev, k, getattr(new, k))
    return True


def resolve_date(d: Dive):
    """Pick the dive date from the header's two date copies, falling back to photo stamps."""
    a, b = d.date_a, d.date_b
    photo = Counter(d.photo_dates).most_common(1)[0][0] if d.photo_dates else None
    reasons = []
    if a and b and a == b:
        chosen, src = a, "header"
    elif a:
        chosen, src = a, "date-of-dive"
        if b:
            reasons.append("date-copies-differ")
    elif b:
        chosen, src = b, "header-block"
    elif d.date_a_rep or d.date_b_rep:
        chosen, src = d.date_a_rep or d.date_b_rep, "repaired"
        reasons.append("date-repaired")
    elif photo:
        chosen, src = photo, "photo-stamp"
        reasons.append("date-from-photo")
    else:
        return None, "", ["no-date"]
    if photo and src != "photo-stamp" and abs((chosen - photo).days) > 2:
        reasons.append("date-vs-photo")
    return chosen, src, reasons


# --------------------------------------------------------------------------- build

SCHEMA = """
CREATE TABLE IF NOT EXISTS dives (
    dive_id        INTEGER PRIMARY KEY,
    file           TEXT NOT NULL,
    header_page    INTEGER NOT NULL,
    first_page     INTEGER,
    last_page      INTEGER,
    dive_no        INTEGER,
    dive_no_ocr    INTEGER,     -- as read from the page (differs from dive_no only if repaired)
    date           TEXT,        -- ISO yyyy-mm-dd
    date_source    TEXT,
    start_time     TEXT,        -- 24h HH:MM
    end_time       TEXT,
    dive_time      TEXT,        -- mm:ss as printed
    max_depth_m    REAL,
    location       TEXT,
    site           TEXT,
    partner        TEXT,
    dive_master    TEXT,
    boat           TEXT,
    weather        TEXT,
    visibility     TEXT,
    air_temp_c     REAL,
    water_temp_c   REAL,
    source         TEXT NOT NULL,
    needs_review   INTEGER NOT NULL,
    review_reasons TEXT
);
CREATE TABLE IF NOT EXISTS page_dive (
    file        TEXT NOT NULL,
    page        INTEGER NOT NULL,
    dive_id     INTEGER,        -- NULL when the page precedes the first header in its file
    link_method TEXT NOT NULL,  -- 'header' | 'header-cont' | 'sequence' | 'photo-name' | 'none'
    link_check  TEXT,           -- 'photo-name-ok' | 'photo-name-conflict' | ''
    PRIMARY KEY (file, page)
);
CREATE INDEX IF NOT EXISTS idx_page_dive_dive ON page_dive(dive_id);
"""

DIVE_COLUMNS = ["dive_id", "file", "header_page", "first_page", "last_page", "dive_no", "dive_no_ocr", "date",
                "date_source", "start_time", "end_time", "dive_time", "max_depth_m", "location", "site", "partner",
                "dive_master", "boat", "weather", "visibility", "air_temp_c", "water_temp_c", "source",
                "needs_review", "review_reasons"]


def scope_clause(only, col: str = "file"):
    """SQL fragment + params restricting a query to the given top-level folders (None = everything)."""
    if only is None:
        return "1=1", []
    return "(" + " OR ".join(f"{col} LIKE ?" for _ in only) + ")", [f + "/%" for f in only]


def load_pages(conn: sqlite3.Connection, only, min_conf: float) -> dict:
    """file -> [(page, is_printed, text)] sorted by page."""
    by_file = defaultdict(list)
    for f, p, printed, t in conn.execute(f"SELECT file, page, {db.PRINTED}, text FROM pages", (min_conf,)):
        if in_folders(f, only):
            by_file[f].append((p, bool(printed), t or ""))
    for pages in by_file.values():
        pages.sort()
    return by_file


def load_kept_dives(conn: sqlite3.Connection, only):
    """With --only: the highest dive_id outside those folders, and the locations/sites/dive numbers
    of those kept dives, so the cross-dive checks still see them."""
    base_id = 0
    locs, sites, nos = Counter(), Counter(), Counter()
    if only is None:
        return base_id, locs, sites, nos
    conn.executescript(SCHEMA)  # tables may not exist yet
    for did, f, loc, site, no in conn.execute("SELECT dive_id, file, location, site, dive_no FROM dives"):
        if in_folders(f, only):
            continue
        base_id = max(base_id, did)
        if loc:
            locs[loc] += 1
        if site:
            sites[site] += 1
        if no is not None:
            nos[no] += 1
    return base_id, locs, sites, nos


def find_headers(by_file: dict):
    """Parse every header page; a repeated header with the same dive number is merged into its dive.

    Returns (dives, header_dive) where header_dive maps (file, page) -> index into dives.
    """
    dives: list[Dive] = []
    header_dive = {}
    for f in sorted(by_file, key=natural_key):
        prev = None
        for p, printed, t in by_file[f]:
            if not (printed and is_header(t)):
                continue
            d = parse_header(t, f, p)
            if (prev is not None and d.dive_no is not None and d.dive_no == dives[prev].dive_no
                    and merge_continuation(dives[prev], d)):
                header_dive[(f, p)] = prev
                dives[prev].pages.append(p)
                dives[prev].cont_pages.add(p)
                continue
            d.pages.append(p)
            dives.append(d)
            prev = len(dives) - 1
            header_dive[(f, p)] = prev
    return dives, header_dive


# ---- dive-number repairs. Each walks the dives of one file in page order and edits them in place,
# so later dives in the same pass see the earlier repairs.

def _no_at(dives: list[Dive], idxs: list[int], k: int):
    """Dive number of the k-th dive in a file, or None if there is no such dive or it is unreadable."""
    return dives[idxs[k]].dive_no if 0 <= k < len(idxs) else None


def _neighbour_nos(dives, idxs, k) -> list[int]:
    return [n for n in (_no_at(dives, idxs, k - 1), _no_at(dives, idxs, k + 1)) if n is not None]


def repair_slips(dives, idxs) -> None:
    """A wild number between neighbours n-1 and n+1 becomes n."""
    for k in range(1, len(idxs) - 1):
        d, a, b = dives[idxs[k]].dive_no, _no_at(dives, idxs, k - 1), _no_at(dives, idxs, k + 1)
        if None in (d, a, b) or abs(a - b) != 2:
            continue
        mid = (a + b) // 2
        if abs(d - mid) > 3 and abs(d - a) > 3 and abs(d - b) > 3:
            dives[idxs[k]].dive_no = mid
            dives[idxs[k]].reasons.append("dive-no-repaired")


def repair_lost_digit(dives, idxs) -> None:
    """A number that lost a digit to a stray glyph ("68¢" for 681): try adding one digit."""
    for k, i in enumerate(idxs):
        d = dives[i]
        if d.dive_no is None:
            continue
        nbs = _neighbour_nos(dives, idxs, k)
        if not nbs or any(abs(d.dive_no - n) <= 3 for n in nbs):
            continue
        cands = {int(f"{d.dive_no}{x}") for x in range(10)} | {int(f"{x}{d.dive_no}") for x in range(1, 10)}
        good = [c for c in cands if any(abs(c - n) <= 3 for n in nbs)]
        a, b = _no_at(dives, idxs, k - 2), _no_at(dives, idxs, k - 1)
        if k >= 2 and None not in (a, b) and abs(a - b) == 1 and (b + (b - a)) in cands:
            good = [b + (b - a)]  # a run stepping by exactly 1 predicts the next number
        if len(good) == 1:
            d.dive_no = good[0]
            d.reasons.append("dive-no-repaired")


def infer_missing(dives, idxs) -> None:
    """An unreadable number inside a +/-1 run, or in a gap of 2, is inferred from its neighbours."""
    for k, i in enumerate(idxs):
        d = dives[i]
        if d.dive_no is not None:
            continue
        prv, nxt, prv2 = _no_at(dives, idxs, k - 1), _no_at(dives, idxs, k + 1), _no_at(dives, idxs, k - 2)
        guess = None
        if prv is not None and nxt is not None and abs(prv - nxt) == 2:
            guess = (prv + nxt) // 2
        elif prv is not None and prv2 is not None and abs(prv - prv2) == 1:
            guess = prv + (prv - prv2)
            if nxt is not None and abs(nxt - guess) > 1:
                guess = None
        if guess is not None and guess > 0:
            d.dive_no = guess
            d.reasons.append("dive-no-inferred")


DIVE_NO_REPAIRS = [repair_slips, repair_lost_digit, infer_missing]


def link_pages(by_file: dict, dives: list[Dive], by_file_idx: dict, header_dive: dict) -> list:
    """Link every page to the most recent header above it (or a nearby dive its photo names point at).

    Returns [file, page, dive index or None, link_method, link_check] rows; also fills each
    dive's pages and photo_dates.
    """
    links = []
    for f in sorted(by_file, key=natural_key):
        idxs = by_file_idx.get(f, [])
        current = None
        for p, printed, t in by_file[f]:
            if (f, p) in header_dive:
                current = header_dive[(f, p)]
                is_cont = p in dives[current].cont_pages
                links.append([f, p, current, "header-cont" if is_cont else "header", ""])
                continue
            if current is None:
                links.append([f, p, None, "none", ""])
                continue
            target, method, check = current, "sequence", ""
            if printed:
                nums = {int(n) for n in PHOTO_NAME_NO.findall(t)}
                if nums:
                    if dives[current].dive_no in nums:
                        check = "photo-name-ok"
                    else:
                        near = [i for i in idxs if dives[i].dive_no in nums
                                and abs(dives[i].header_page - p) <= RELINK_MAX_PAGES]
                        if near:
                            target = min(near, key=lambda i: abs(dives[i].header_page - p))
                            method, check = "photo-name", "photo-name-ok"
                        elif dives[current].dive_no is not None and \
                                any(0 < abs(n - dives[current].dive_no) <= 5 for n in nums):
                            check = "photo-name-conflict"
            dives[target].pages.append(p)
            if printed:
                for y, mo, da in PHOTO_STAMP.findall(t):
                    if dt := valid_date(int(da), int(mo), int(y), 1990, 2030):
                        dives[target].photo_dates.append(dt)
            links.append([f, p, target, method, check])
    return links


def finalise(d: Dive, known_locs: list, known_sites: list, dive_no_count: Counter) -> dict:
    """Clean a dive's fields, run the plausibility checks, and return its `dives` row (without dive_id)."""
    reasons = list(d.reasons)
    for name in TEXT_FIELDS:
        setattr(d, name, clean_text_field(getattr(d, name)))
    if any(looks_noisy(getattr(d, name)) for name in TEXT_FIELDS):
        reasons.append("text-field-noisy")
    # a temperature outside a plausible range is an OCR digit error: blank it and say so
    if d.water_temp_c is not None and not 5 <= d.water_temp_c <= 35:
        reasons.append("water-temp-implausible")
        d.water_temp_c = None
    if d.air_temp_c is not None and not -5 <= d.air_temp_c <= 45:
        reasons.append("air-temp-implausible")
        d.air_temp_c = None
    # drop junk glued to the front of a known site name ("Cs Nursery - Bowen Island")
    site = d.site
    if site and site not in known_sites:
        tails = [k for k in known_sites if site.lower().endswith(k.lower())]
        if tails:
            site = max(tails, key=len)
    dt, date_src, date_reasons = resolve_date(d)
    reasons += date_reasons
    lo, hi = year_range(d.file)
    if dt and not (lo <= dt.year <= hi):
        reasons.append("date-out-of-range")

    loc = d.location
    if not loc:
        reasons.append("no-location")
    elif known_locs and loc not in known_locs:
        match = process.extractOne(loc, known_locs, scorer=fuzz.ratio, score_cutoff=85)
        if match:
            loc = match[0]
        else:
            reasons.append("location-uncertain")

    s, e = d.start_min, d.end_min
    if s is None or e is None:
        reasons.append("no-times")
    elif d.dive_time_min is not None:
        span = (e - s) % (24 * 60)
        if abs(span - d.dive_time_min) > 2:
            reasons.append("time-mismatch")
    if d.max_depth_m is None:
        reasons.append("no-depth")
    elif not 0 < d.max_depth_m <= 100:
        reasons.append("depth-implausible")
    if d.outlier:
        reasons.append("dive-no-outlier")
    if d.dive_no is None:
        reasons.append("no-dive-no")
    elif dive_no_count[d.dive_no] > 1:
        reasons.append("duplicate-dive-no")

    pgs = sorted(set(d.pages))
    return {
        "file": d.file, "header_page": d.header_page, "first_page": pgs[0], "last_page": pgs[-1],
        "dive_no": d.dive_no, "dive_no_ocr": d.dive_no_ocr,
        "date": dt.isoformat() if dt else None, "date_source": date_src,
        "start_time": fmt_minutes(s), "end_time": fmt_minutes(e), "dive_time": d.dive_time,
        "max_depth_m": d.max_depth_m, "location": loc, "site": site,
        "partner": d.partner, "dive_master": d.dive_master, "boat": d.boat, "weather": d.weather,
        "visibility": d.visibility, "air_temp_c": d.air_temp_c, "water_temp_c": d.water_temp_c,
        "source": SOURCE_TYPED,
        "needs_review": int(any(r not in MINOR_REASONS for r in reasons)),
        "review_reasons": ";".join(reasons),
    }


def build(conn: sqlite3.Connection, only=None, min_conf: float = db.DEFAULT_MIN_CONF) -> dict:
    """Extract dives and link pages.

    only=None rebuilds both tables from every page. only=[folders] touches just those folders:
    their old dives/links are replaced, every other dive keeps its row and dive_id, and the
    cross-dive checks (known locations/sites, duplicate dive numbers) also consider the existing dives.
    """
    by_file = load_pages(conn, only, min_conf)
    base_id, kept_locs, kept_sites, kept_nos = load_kept_dives(conn, only)

    dives, header_dive = find_headers(by_file)
    by_file_idx = defaultdict(list)
    for i, d in enumerate(dives):
        by_file_idx[d.file].append(i)
    for repair in DIVE_NO_REPAIRS:
        for idxs in by_file_idx.values():
            repair(dives, idxs)

    links = link_pages(by_file, dives, by_file_idx, header_dive)

    # cross-dive checks
    loc_counts = Counter(d.location for d in dives if d.location) + kept_locs
    known_locs = [loc for loc, n in loc_counts.items() if n >= 5]
    site_counts = Counter(d.site for d in dives if d.site) + kept_sites
    known_sites = [s for s, n in site_counts.items() if n >= 3]
    dive_no_count = Counter(d.dive_no for d in dives if d.dive_no is not None) + kept_nos
    for idxs in by_file_idx.values():
        for k, i in enumerate(idxs):
            d, nbs = dives[i], _neighbour_nos(dives, idxs, k)
            d.outlier = d.dive_no is not None and bool(nbs) and all(abs(d.dive_no - n) > 3 for n in nbs)

    rows = [finalise(d, known_locs, known_sites, dive_no_count) for d in dives]
    for i, row in enumerate(rows):
        row["dive_id"] = base_id + i + 1

    if only is None:
        conn.executescript("DROP TABLE IF EXISTS dives; DROP TABLE IF EXISTS page_dive;" + SCHEMA)
    else:
        for fo in only:  # replace just these folders; everything else is left exactly as it was
            conn.execute("DELETE FROM page_dive WHERE file LIKE ?", (fo + "/%",))
            conn.execute("DELETE FROM dives WHERE file LIKE ?", (fo + "/%",))
    conn.executemany(f"INSERT INTO dives ({','.join(DIVE_COLUMNS)}) VALUES ({','.join('?' * len(DIVE_COLUMNS))})",
                     [[row[c] for c in DIVE_COLUMNS] for row in rows])
    conn.executemany(
        "INSERT INTO page_dive VALUES (?, ?, ?, ?, ?)",
        [(f, p, None if idx is None else base_id + idx + 1, meth, chk) for f, p, idx, meth, chk in links],
    )
    conn.commit()
    reason_counts = Counter(r for row in rows for r in row["review_reasons"].split(";") if r)
    return {"dives": len(rows), "reasons": reason_counts, "locations": loc_counts}


# --------------------------------------------------------------------------- report / CLI

def report(conn: sqlite3.Connection, stats: dict, samples: int, only=None) -> None:
    def q(sql, *params):
        return conn.execute(sql, params).fetchall()

    scope, scope_params = scope_clause(only)  # restrict every query to the folders just processed
    total = stats["dives"]
    print(f"\nDives found: {total}" + (f"  (folders: {', '.join(only)})" if only else ""))
    fill_cols = {"date": "date", "start": "start_time", "end": "end_time", "depth": "max_depth_m",
                 "location": "location", "site": "site", "partner": "partner", "boat": "boat",
                 "vis": "visibility", "air": "air_temp_c", "water": "water_temp_c"}
    print(f"\n{'folder':10s} {'dives':>5s}  " + "  ".join(f"{c:>8s}" for c in [*fill_cols, "flagged"]))
    for folder in sorted({top_folder(r[0]) for r in q(f"SELECT file FROM dives WHERE {scope}", *scope_params)}):
        rows = q(f"SELECT {','.join(fill_cols.values())}, needs_review FROM dives WHERE file LIKE ?", folder + "/%")
        n = len(rows)
        filled = [sum(1 for r in rows if r[k] not in (None, "")) for k in range(len(fill_cols))]
        filled.append(sum(r[-1] for r in rows))
        print(f"{folder:10s} {n:5d}  " + "  ".join(f"{100 * x / n:7.0f}%" for x in filled))

    print("\nReview reasons (a dive can have several):")
    for reason, n in stats["reasons"].most_common():
        print(f"  {reason:22s} {n:4d}")
    flagged = q(f"SELECT sum(needs_review) FROM dives WHERE {scope}", *scope_params)[0][0]
    print(f"  dives flagged for review: {flagged} of {total}")

    print("\nPage linking:")
    for meth, n in q(f"SELECT link_method, count(*) FROM page_dive WHERE {scope} GROUP BY 1 ORDER BY 2 DESC",
                     *scope_params):
        print(f"  {meth:12s} {n:5d} pages")
    for chk, n in q(f"SELECT link_check, count(*) FROM page_dive WHERE link_check != '' AND {scope} GROUP BY 1",
                    *scope_params):
        print(f"  {chk:22s} {n:4d} pages")
    unl = q(f"SELECT file, count(*) FROM page_dive WHERE link_method='none' AND {scope} "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 6", *scope_params)
    if unl:
        print("  pages before a file's first header (not linked): " + ", ".join(f"{f} ({n})" for f, n in unl))

    dups = q("SELECT dive_no, group_concat(file || ' p' || header_page, ' | ') FROM dives WHERE dive_no IS NOT NULL "
             f"GROUP BY dive_no HAVING count(*) > 1 AND sum(CASE WHEN {scope} THEN 1 ELSE 0 END) > 0 "
             "ORDER BY dive_no", *scope_params)
    if dups:
        print(f"\nDive numbers appearing on more than one dive: {len(dups)}")
        for no, where in dups[:10]:
            print(f"  #{no}: {where}")

    print("\nTop locations: " + ", ".join(f"{k} ({v})" for k, v in stats["locations"].most_common(8)))

    ids = [r[0] for r in q(f"SELECT dive_id FROM dives WHERE {scope}", *scope_params)]
    print(f"\n{min(samples, len(ids))} random dives:")
    for did in random.Random(7).sample(ids, min(samples, len(ids))):
        r = q("SELECT file, header_page, dive_no, date, start_time, end_time, dive_time, max_depth_m, location, "
              "site, partner, boat, visibility, air_temp_c, water_temp_c, review_reasons FROM dives WHERE dive_id=?",
              did)[0]
        print(f"  [{did}] {r[0]} p{r[1]}: #{r[2]} {r[3]} {r[4]}-{r[5]} ({r[6]}) {r[7]}m | {r[8]} / {r[9]} | "
              f"partner={r[10]!r} boat={r[11]!r} vis={r[12]!r} air={r[13]} water={r[14]} | review: {r[15] or '-'}")


def show(conn: sqlite3.Connection, dive_id: int) -> None:
    row = conn.execute(f"SELECT {','.join(DIVE_COLUMNS)} FROM dives WHERE dive_id=?", (dive_id,)).fetchone()
    if not row:
        print(f"No dive with id {dive_id}")
        return
    print("EXTRACTED")
    for c, v in zip(DIVE_COLUMNS, row):
        print(f"  {c:15s} {v}")
    f, hp = row[1], row[2]
    t = conn.execute("SELECT text FROM pages WHERE file=? AND page=?", (f, hp)).fetchone()[0]
    print(f"\nRAW OCR TEXT of {f} page {hp}:\n" + "-" * 60 + "\n" + t[:2500])
    pgs = conn.execute("SELECT page, link_method, link_check FROM page_dive WHERE dive_id=? ORDER BY page",
                       (dive_id,)).fetchall()
    print("-" * 60 + "\nLINKED PAGES: " + ", ".join(f"p{p}({m}{'/' + c if c else ''})" for p, m, c in pgs))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Extract dive details and link pages to dives.")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--csv", type=Path, help="also export one row per dive")
    ap.add_argument("--samples", type=int, default=10, help="random dives to print in the report")
    ap.add_argument("--show", type=int, metavar="DIVE_ID", help="print one dive next to its raw text and exit")
    ap.add_argument("--min-conf", type=float, default=db.DEFAULT_MIN_CONF,
                    help="pages below this OCR confidence are treated as handwriting (default %(default)s)")
    ap.add_argument("--only", metavar="FOLDERS",
                    help="comma-separated top-level folders, e.g. 2006,2007,2008. Only those folders are "
                         "(re)processed; every other dive and its dive_id is left untouched. "
                         "Without --only, both tables are rebuilt from scratch.")
    args = ap.parse_args(argv)
    only = parse_folders(args.only)
    if not Path(args.db).is_file():
        print(f"Database not found: {args.db}", file=sys.stderr)
        return 2
    conn = db.connect(args.db)
    if args.show is not None:
        show(conn, args.show)
        return 0
    stats = build(conn, only, args.min_conf)
    report(conn, stats, args.samples, only)
    if args.csv:
        scope, scope_params = scope_clause(only)
        rows = conn.execute(f"SELECT {','.join(DIVE_COLUMNS)} FROM dives WHERE {scope} ORDER BY dive_id",
                            scope_params).fetchall()
        rows.sort(key=lambda r: (natural_key(r[1]), r[2]))
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(DIVE_COLUMNS)
            writer.writerows(rows)
        print(f"\nWrote {args.csv} ({len(rows)} dives)")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
