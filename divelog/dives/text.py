"""Clean OCR noise out of free-text fields (partner, boat, weather, ...) and the location block."""

import re

from rapidfuzz import fuzz

from .patterns import DATE_JUNK, KEEP_SHORT, NOISE_LEAD, RIGHT_COLUMN, RIGHT_PHRASES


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
