"""Command line for `python -m divelog.dives`: build the tables, print a report, optionally export a CSV."""

import argparse
import csv
import random
import sqlite3
import sys
from pathlib import Path

from .. import DEFAULT_DB, db, natural_key, parse_folders, top_folder
from .pipeline import DIVE_COLUMNS, build, scope_clause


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
