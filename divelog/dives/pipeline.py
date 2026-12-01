"""Build the `dives` and `page_dive` tables: parse headers, repair dive numbers, link pages, check."""

import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field, fields
from datetime import date

from rapidfuzz import fuzz, process

from .. import db, in_folders, natural_key
from .dates import find_dates, fmt_minutes, to_24h, valid_date, year_range
from .patterns import (AIR_TEMP, COMPUTED, DATE_OF_DIVE, DIVE_LABEL, DIVE_NO, DIVE_TIME, END_TIME, FIELD_LABELS,
                       INFO, MAX_DEPTH, PHOTO_NAME_NO, PHOTO_STAMP, START_TIME, V_DEPTH, V_DIVE_TIME, V_TIME,
                       WATER_TEMP)
from .text import TEXT_FIELDS, clean_block_lines, clean_text_field, field_value, looks_noisy


SOURCE_TYPED = "typed-header"
# Notes that are recorded in review_reasons but do not on their own set needs_review
# (start/end times by position are cross-checked against the printed dive time).
MINOR_REASONS = {"times-by-position"}
RELINK_MAX_PAGES = 6  # a photo page may be re-linked to a dive whose header is this close


def is_header(text: str) -> bool:
    return bool(DIVE_LABEL.search(text) and (INFO.search(text) or DATE_OF_DIVE.search(text)))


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
