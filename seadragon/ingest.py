"""OCR PDFs page by page into SQLite.

Usage:
    python -m seadragon.ingest "/Volumes/T7/Scans/Dive Logs/test"
    python -m seadragon.ingest                      # whole library
    python -m seadragon.ingest --workers 4

Safe to re-run: pages already in the database are skipped, and each page is
committed as soon as it is processed.
"""

import argparse
import logging
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from pathlib import Path

import pymupdf

from . import DEFAULT_DB, DEFAULT_LIBRARY, db, ocr

log = logging.getLogger("seadragon.ingest")


def is_excluded(pdf: Path, library: Path, patterns: list[str]) -> bool:
    """True if any folder/file name in the PDF's library-relative path matches a pattern."""
    try:
        parts = pdf.resolve().relative_to(library.resolve()).parts
    except ValueError:
        parts = pdf.resolve().parts
    return any(fnmatch(part, pat) for part in parts for pat in patterns)


def iter_pdfs(paths: list[Path], library: Path, excludes: list[str]):
    seen = set()
    for p in paths:
        if p.is_dir():
            candidates = sorted(
                f for f in p.rglob("*") if f.suffix.lower() == ".pdf" and not f.name.startswith("._")
            )
        elif p.is_file():
            candidates = [p]
        else:
            log.error("Path does not exist: %s", p)
            continue
        for f in candidates:
            if excludes and is_excluded(f, library, excludes):
                log.info("Excluded: %s", f)
                continue
            if f.resolve() not in seen:
                seen.add(f.resolve())
                yield f


def relative_key(pdf: Path, library: Path) -> str:
    try:
        return str(pdf.resolve().relative_to(library.resolve()))
    except ValueError:
        return str(pdf.resolve())


def process_pdf(conn, pdf: Path, key: str, args, executor) -> Counter:
    # --- open: corrupt / encrypted files are logged and skipped ---
    try:
        doc = pymupdf.open(pdf)
    except Exception as e:  # corrupt, truncated, not a PDF...
        log.error("SKIP %s: cannot open (%s)", key, e)
        db.save_failure(conn, key, 0, f"cannot open: {e}")
        return Counter(files_failed=1)
    try:
        if doc.needs_pass:
            log.error("SKIP %s: encrypted (password required)", key)
            db.save_failure(conn, key, 0, "encrypted: password required")
            return Counter(files_failed=1)
        try:
            n_pages = doc.page_count
        except Exception as e:
            log.error("SKIP %s: cannot read page count (%s)", key, e)
            db.save_failure(conn, key, 0, f"unreadable: {e}")
            return Counter(files_failed=1)

        db.clear_file_failure(conn, key)
        stats = Counter()
        done = db.done_pages(conn, key)
        todo = [p for p in range(1, n_pages + 1) if p not in done]
        stats["skipped_existing"] = n_pages - len(todo)
        if not todo:
            log.info("%s: all %d pages already processed", key, n_pages)
            return stats
        log.info("%s: %d pages (%d to do)", key, n_pages, len(todo))

        render_lock = threading.Lock()  # PyMuPDF is not thread-safe; Tesseract runs unlocked

        def work(pno: int):
            def render(rotate: int, mirror: bool, dpi: int) -> bytes:
                with render_lock:
                    return ocr.render_page_png(doc[pno - 1], dpi=dpi, rotate=rotate, mirror=mirror)

            return ocr.ocr_page(render, retry_conf=args.retry_conf, dpi=args.dpi)

        batch_size = max(1, args.workers * 2)
        for i in range(0, len(todo), batch_size):
            futures = [(pno, executor.submit(work, pno)) for pno in todo[i : i + batch_size]]

            for pno, fut in futures:
                try:
                    res, rotation, mirrored = fut.result()
                except Exception as e:
                    log.error("%s p%d: failed (%s)", key, pno, e)
                    db.save_failure(conn, key, pno, f"page failed: {e}")
                    stats["page_errors"] += 1
                    continue
                db.save_page(conn, key, pno, res.text, round(res.mean_conf, 1), res.word_count,
                             rotation, mirrored)
                stats["done"] += 1
                if res.word_count == 0:
                    stats["blank"] += 1
                elif res.mean_conf < db.DEFAULT_MIN_CONF:
                    stats["low_conf"] += 1
                log.info(
                    "%s p%d/%d: conf=%5.1f words=%d%s%s",
                    key, pno, n_pages, res.mean_conf, res.word_count,
                    f" rotated={rotation}" if rotation else "",
                    " mirrored" if mirrored else "",
                )
        return stats
    finally:
        doc.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="OCR scanned PDFs into a SQLite database.")
    ap.add_argument("paths", nargs="*", type=Path, help="PDF files or folders (default: whole library)")
    ap.add_argument("--library", type=Path, default=Path(DEFAULT_LIBRARY),
                    help="library root; file paths are stored relative to this")
    ap.add_argument("--db", default=DEFAULT_DB, help="SQLite database path")
    ap.add_argument("--workers", type=int, default=4, help="parallel Tesseract processes")
    ap.add_argument("--dpi", type=int, default=ocr.DEFAULT_DPI)
    ap.add_argument("--retry-conf", type=float, default=ocr.RETRY_CONF,
                    help="reads scoring below this are retried at other DPI/rotation/mirror")
    ap.add_argument("--exclude", action="append", default=[], metavar="NAME",
                    help="skip any folder/file whose name matches (glob, repeatable), e.g. --exclude test")
    ap.add_argument("--log-file", default="seadragon.log")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(args.log_file)],
    )

    try:
        ocr.find_tesseract()
    except RuntimeError as e:
        log.error("%s", e)
        return 2

    paths = args.paths or [args.library]
    conn = db.connect(args.db)
    totals = Counter()
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            for pdf in iter_pdfs(paths, args.library, args.exclude):
                key = relative_key(pdf, args.library)
                totals += process_pdf(conn, pdf, key, args, executor)
                totals["files"] += 1
    except KeyboardInterrupt:
        log.warning("Interrupted - progress so far is saved; re-run to continue.")
        return 130
    finally:
        conn.close()

    log.info(
        "Finished: %(files)d files (%(files_failed)d failed), %(done)d pages OCR'd "
        "(%(low_conf)d below the handwriting cutoff, %(blank)d blank), "
        "%(skipped_existing)d already done, %(page_errors)d page errors",
        {k: totals[k] for k in ("files", "files_failed", "done", "low_conf", "blank",
                                "skipped_existing", "page_errors")},
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
