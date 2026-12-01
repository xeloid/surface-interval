"""Build the `dives` and `page_dive` tables: parse headers, repair dive numbers, link pages, check."""

import sqlite3
from collections import Counter, defaultdict

from rapidfuzz import fuzz, process

from .. import db, in_folders
from .dates import fmt_minutes, year_range
from .header import Dive, resolve_date
from .linking import find_headers, link_pages
from .numbering import DIVE_NO_REPAIRS, neighbour_nos
from .text import TEXT_FIELDS, clean_text_field, looks_noisy


SOURCE_TYPED = "typed-header"
# Notes that are recorded in review_reasons but do not on their own set needs_review
# (start/end times by position are cross-checked against the printed dive time).
MINOR_REASONS = {"times-by-position"}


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
            d, nbs = dives[i], neighbour_nos(dives, idxs, k)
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
