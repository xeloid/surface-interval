"""Parse one typed dive-computer printout page into a Dive."""

from collections import Counter
from dataclasses import dataclass, field, fields
from datetime import date

from .dates import find_dates, to_24h, year_range
from .patterns import (AIR_TEMP, COMPUTED, DATE_OF_DIVE, DIVE_LABEL, DIVE_NO, DIVE_TIME, END_TIME, FIELD_LABELS,
                       INFO, MAX_DEPTH, START_TIME, V_DEPTH, V_DIVE_TIME, V_TIME, WATER_TEMP)
from .text import clean_block_lines, field_value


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
