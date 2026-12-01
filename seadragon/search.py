"""Fuzzy keyword search over the OCR text stored by seadragon.ingest.

Usage:
    python -m seadragon.search whale shark                  # pages matching ANY keyword
    python -m seadragon.search "port stephens" nudibranch --all   # pages matching ALL
    python -m seadragon.search "sea dragon" seadragon --threshold 90 --csv hits.csv
    python -m seadragon.search --list-unsearchable          # pages the search cannot see

Matching is case-insensitive. A keyword matches a page if rapidfuzz's partial_ratio
(best-matching substring, 0-100) is >= --threshold, so OCR slips like "whaIe" or
"nudibrnch" still hit. Pages whose OCR confidence is below --min-conf (handwriting) or
that had no readable text are never searched; they are reported per file so you know
what is invisible.

Every hit is annotated with the dive it belongs to (dive no., date, site, depth, ...) when
`python -m seadragon.dives` has been run. --csv hits.csv writes one row per matching page and
hits_by_dive.csv (same stem + "_by_dive") with one row per dive. matched_text is the exact
OCR text that matched, so each hit can be checked against the page.
"""

import argparse
import csv
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

from rapidfuzz import fuzz

from . import DEFAULT_DB, db, in_folders, natural_key, parse_folders

DEFAULT_THRESHOLD = 80.0

DIVE_FIELDS = ["dive_id", "dive_no", "date", "start_time", "end_time", "dive_time", "max_depth_m",
               "location", "site", "partner", "boat", "visibility", "water_temp_c"]
REVIEW_FIELDS = ["needs_review", "review_reasons", "source"]


@dataclass
class Hit:
    keyword: str
    score: float
    start: int  # location of the best match inside the normalised page text
    end: int
    text: str = ""  # the exact page text that matched


@dataclass
class PageResult:
    file: str
    page: int
    conf: float
    text: str  # whitespace-normalised page text
    hits: list[Hit]
    dive: dict = field(default_factory=dict)  # dive columns + link info ({} if no dive tables / unlinked)

    @property
    def best(self) -> Hit:
        return max(self.hits, key=lambda h: h.score)


@dataclass
class Unsearchable:
    handwritten: list[int] = field(default_factory=list)
    blank: list[int] = field(default_factory=list)


def normalise(text: str) -> str:
    return " ".join(text.split())


def best_match(keyword: str, text: str, threshold: float):
    """Return (score, start, end) of the best fuzzy match of keyword in text, or None.

    Both arguments must already be normalised and lower-cased.
    """
    idx = text.find(keyword)
    if idx != -1:  # exact hit: skip the slower fuzzy search
        return 100.0, idx, idx + len(keyword)
    if len(text) < len(keyword):  # partial_ratio would align the other way round
        score = fuzz.ratio(keyword, text, score_cutoff=threshold)
        return (score, 0, len(text)) if score else None
    al = fuzz.partial_ratio_alignment(keyword, text, score_cutoff=threshold)
    if al is None:
        return None
    return al.score, al.dest_start, al.dest_end


def load_dives(conn: sqlite3.Connection) -> dict:
    """(file, page) -> dive columns + dive_link. Empty if `seadragon.dives` has not been run."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"dives", "page_dive"} <= have:
        return {}
    cur = conn.execute(
        "SELECT pd.file AS pd_file, pd.page AS pd_page, pd.link_method, pd.link_check, d.* "
        "FROM page_dive pd LEFT JOIN dives d ON d.dive_id = pd.dive_id")
    names = [c[0] for c in cur.description]
    out = {}
    for row in cur:
        r = dict(zip(names, row))
        r["dive_link"] = r["link_method"] + (("/" + r["link_check"]) if r["link_check"] else "")
        if r.get("dive_id") is None:
            r["needs_review"] = 1
            r["review_reasons"] = "page-not-linked-to-a-dive"
        out[(r["pd_file"], r["pd_page"])] = r
    return out


def search(conn: sqlite3.Connection, keywords: list[str], threshold: float, match_all: bool,
           min_conf: float = db.DEFAULT_MIN_CONF, dives: dict | None = None, only=None) -> list[PageResult]:
    kws = [(k, normalise(k).lower()) for k in keywords]
    dives = dives or {}
    rows = conn.execute(f"SELECT file, page, text, mean_conf FROM pages WHERE {db.PRINTED}", (min_conf,))
    results = []
    for file, page, text, conf in rows:
        if not in_folders(file, only):
            continue
        norm = normalise(text)
        low = norm.lower()
        if len(low) != len(norm):  # rare unicode case-folding length change: keep offsets valid
            norm = low
        hits = []
        for original, kw in kws:
            m = best_match(kw, low, threshold)
            if m:
                hits.append(Hit(original, m[0], m[1], m[2], norm[m[1]:m[2]].strip()))
        if hits and (not match_all or len(hits) == len(kws)):
            results.append(PageResult(file, page, conf or 0.0, norm, hits, dives.get((file, page), {})))
    results.sort(key=lambda r: (natural_key(r.file), r.page))
    return results


def unsearchable_pages(conn: sqlite3.Connection, min_conf: float, only=None) -> dict[str, Unsearchable]:
    """file -> pages the search cannot see (below the handwriting cutoff, or blank)."""
    out: dict[str, Unsearchable] = {}
    rows = conn.execute(
        f"SELECT file, page, word_count FROM pages WHERE NOT {db.PRINTED} ORDER BY file, page", (min_conf,))
    for file, page, words in rows:
        if in_folders(file, only):
            u = out.setdefault(file, Unsearchable())
            (u.blank if words == 0 else u.handwritten).append(page)
    return out


def format_pages(pages: list[int]) -> str:
    """[4, 5, 6, 9] -> 'p4-6, p9'"""
    parts, i = [], 0
    while i < len(pages):
        j = i
        while j + 1 < len(pages) and pages[j + 1] == pages[j] + 1:
            j += 1
        parts.append(f"p{pages[i]}" if i == j else f"p{pages[i]}-{pages[j]}")
        i = j + 1
    return ", ".join(parts)


def snippet(text: str, hit: Hit, context: int, mark: tuple[str, str] = ("", "")) -> str:
    a = max(0, hit.start - context)
    b = min(len(text), hit.end + context)
    return (
        ("..." if a > 0 else "")
        + text[a : hit.start] + mark[0] + text[hit.start : hit.end] + mark[1] + text[hit.end : b]
        + ("..." if b < len(text) else "")
    )


def dive_summary(dive: dict) -> str:
    """One compact line describing the dive a page belongs to."""
    if not dive:
        return ""
    if dive.get("dive_id") is None:
        return "dive: (page not linked to a dive)"
    bits = [f"dive #{dive['dive_no']}" if dive.get("dive_no") is not None else "dive # unreadable"]
    if dive.get("date"):
        bits.append(dive["date"])
    place = " / ".join(x for x in (dive.get("location"), dive.get("site")) if x)
    if place:
        bits.append(place)
    if dive.get("max_depth_m") is not None:
        bits.append(f"{dive['max_depth_m']:g}m")
    line = ", ".join(bits)
    if dive.get("needs_review"):
        line += f"  [review: {dive.get('review_reasons') or 'yes'}]"
    return line


def print_unsearchable(unsearch: dict[str, Unsearchable], files=None) -> None:
    for file in sorted(files if files is not None else unsearch, key=natural_key):
        u = unsearch.get(file)
        if not u:
            continue
        bits = []
        if u.handwritten:
            bits.append(f"handwritten, skipped: {format_pages(u.handwritten)}")
        if u.blank:
            bits.append(f"no readable text: {format_pages(u.blank)}")
        print(f"  {file}  [not searchable - {'; '.join(bits)}]")


def _dedupe(items):
    seen, out = set(), []
    for it in items:
        k = it.lower()
        if it and k not in seen:
            seen.add(k)
            out.append(it)
    return out


def _cells(d: dict, fields: list[str]) -> list:
    return ["" if d.get(c) is None else d[c] for c in fields]


def write_page_csv(path: Path, results: list[PageResult], unsearch: dict[str, Unsearchable],
                   context: int) -> None:
    cols = (["file", "page"] + DIVE_FIELDS
            + ["matched_keywords", "matched_text", "scores", "ocr_conf", "snippet", "dive_link"]
            + REVIEW_FIELDS + ["unsearchable_handwritten_pages_in_file"])
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in results:
            hits = sorted(r.hits, key=lambda h: -h.score)
            skipped = format_pages(unsearch.get(r.file, Unsearchable()).handwritten)
            w.writerow(
                [r.file, r.page] + _cells(r.dive, DIVE_FIELDS)
                + ["; ".join(h.keyword for h in hits), "; ".join(_dedupe(h.text for h in hits)),
                   "; ".join(f"{h.score:.0f}" for h in hits), f"{r.conf:.0f}",
                   snippet(r.text, hits[0], context), r.dive.get("dive_link", "")]
                + _cells(r.dive, REVIEW_FIELDS) + [skipped]
            )


def write_dive_csv(path: Path, results: list[PageResult], context: int) -> int:
    """One row per dive (matching pages grouped); unlinked pages keep a row of their own."""
    groups: dict = {}
    for r in results:
        groups.setdefault(r.dive.get("dive_id") or ("page", r.file, r.page), []).append(r)
    groups = sorted((sorted(rs, key=lambda r: r.page) for rs in groups.values()),
                    key=lambda rs: (natural_key(rs[0].file), rs[0].page))
    cols = (["file"] + DIVE_FIELDS
            + ["matching_pages", "match_page_count", "matched_keywords", "matched_phrases", "best_score", "snippet"]
            + REVIEW_FIELDS)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for rs in groups:
            d = rs[0].dive
            hits = [h for r in rs for h in r.hits]
            best_r = max(rs, key=lambda r: r.best.score)
            w.writerow(
                [rs[0].file] + _cells(d, DIVE_FIELDS)
                + [format_pages([r.page for r in rs]), len(rs),
                   "; ".join(_dedupe(h.keyword for h in sorted(hits, key=lambda h: -h.score))),
                   "; ".join(_dedupe(h.text for h in hits)),
                   f"{best_r.best.score:.0f}", snippet(best_r.text, best_r.best, context)]
                + _cells(d, REVIEW_FIELDS))
    return len(groups)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fuzzy-search OCR'd dive-log text.")
    ap.add_argument("keywords", nargs="*", help="one or more keywords or phrases")
    ap.add_argument("--db", default=DEFAULT_DB, help="SQLite database written by seadragon.ingest")
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                    help="minimum similarity 0-100 (default %(default)s); lower = more tolerant, more noise")
    ap.add_argument("--all", action="store_true", help="page must match ALL keywords (default: ANY)")
    ap.add_argument("--min-conf", type=float, default=db.DEFAULT_MIN_CONF,
                    help="skip pages whose mean OCR confidence is below this, i.e. handwriting "
                         "(default %(default)s)")
    ap.add_argument("--csv", type=Path,
                    help="write one row per matching page to this CSV, plus <name>_by_dive.csv with one row per dive")
    ap.add_argument("--only", metavar="FOLDERS",
                    help="comma-separated top-level folders to search, e.g. 2006,2007,2008 (default: all)")
    ap.add_argument("--context", type=int, default=50, help="characters of context around each match")
    ap.add_argument("--list-unsearchable", action="store_true",
                    help="list every page the search cannot see (handwritten-skipped / no text) and exit")
    args = ap.parse_args(argv)

    if not args.keywords and not args.list_unsearchable:
        ap.error("give at least one keyword (or --list-unsearchable)")
    if not 0 <= args.threshold <= 100:
        ap.error("--threshold must be between 0 and 100")
    if not Path(args.db).is_file():
        print(f"Database not found: {args.db}  (run seadragon.ingest first)", file=sys.stderr)
        return 2

    only = parse_folders(args.only)
    conn = db.connect(args.db)
    unsearch = unsearchable_pages(conn, args.min_conf, only)
    n_hw = sum(len(u.handwritten) for u in unsearch.values())
    failed = [r for r in conn.execute("SELECT file, page, reason FROM failures ORDER BY file, page")
              if in_folders(r[0], only)]

    if args.list_unsearchable:
        n_blank = sum(len(u.blank) for u in unsearch.values())
        print(f"Pages the search cannot see: {n_hw} handwritten-skipped, {n_blank} with no readable text")
        print_unsearchable(unsearch)
        if failed:
            print(f"\n{len(failed)} failure(s) recorded during OCR (not searchable until fixed):")
            for file, page, reason in failed:
                print(f"  {file}{'' if page == 0 else f' p{page}'}: {reason}")
        return 0

    dives = load_dives(conn)
    results = search(conn, args.keywords, args.threshold, args.all, args.min_conf, dives, only)
    mark = ("\033[1m", "\033[0m") if sys.stdout.isatty() else ("[[", "]]")

    by_file: dict = {}
    for r in results:
        by_file.setdefault(r.file, []).append(r)

    for file, pages in by_file.items():
        print(file)
        for r in pages:
            hit_str = ", ".join(f'"{h.keyword}" {h.score:.0f}' for h in r.hits)
            print(f"  p{r.page:<4d} (ocr conf {r.conf:.0f})  {hit_str}")
            summary = dive_summary(r.dive)
            if summary:
                print(f"        {summary}")
            print(f"        {snippet(r.text, r.best, args.context, mark)}")
        print_unsearchable(unsearch, files=[file])
        print()

    mode = "ALL" if args.all else "ANY"
    if results:
        print(f"{len(results)} matching page(s) in {len(by_file)} file(s) "
              f"[{mode} of: {', '.join(args.keywords)}; threshold {args.threshold:g}"
              f"{'; folders ' + ','.join(only) if only else ''}]")
        if dives:
            linked = {r.dive["dive_id"] for r in results if r.dive.get("dive_id")}
            unlinked = sum(1 for r in results if not r.dive.get("dive_id"))
            print(f"  = {len(linked)} dive(s)" + (f" + {unlinked} page(s) not linked to a dive" if unlinked else ""))
        else:
            print("  (dive details unavailable: run `python -m seadragon.dives` to add them)")
    else:
        print(f"No matches [{mode} of: {', '.join(args.keywords)}; threshold {args.threshold:g}]. "
              f"Try a lower --threshold.")
    if n_hw:
        print(f"Note: {n_hw} handwritten page(s) in {sum(1 for u in unsearch.values() if u.handwritten)} "
              f"file(s) were skipped and cannot match (see --list-unsearchable).")
    if failed:
        print(f"Note: {len(failed)} OCR failure(s) recorded (see --list-unsearchable).")

    if args.csv:
        write_page_csv(args.csv, results, unsearch, args.context)
        by_dive = args.csv.with_name(args.csv.stem + "_by_dive" + (args.csv.suffix or ".csv"))
        n = write_dive_csv(by_dive, results, args.context)
        print(f"Wrote {args.csv} ({len(results)} pages) and {by_dive} ({n} dives)")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
