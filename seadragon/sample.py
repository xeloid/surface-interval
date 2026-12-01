"""Show what Tesseract produces for one page (does not touch the database).

Usage:
    python -m seadragon.sample "/Volumes/T7/Scans/Dive Logs/test/Scans_1.pdf" 5
    python -m seadragon.sample FILE PAGE --save-image /tmp/page.png   # to compare by eye
"""

import argparse
import sys
from pathlib import Path

import pymupdf

from . import db, ocr


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run Tesseract on a single PDF page and print the result.")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("page", type=int, help="1-based page number")
    ap.add_argument("--dpi", type=int, default=ocr.DEFAULT_DPI)
    ap.add_argument("--min-conf", type=float, default=db.DEFAULT_MIN_CONF,
                    help="below this the page is classed as handwriting")
    ap.add_argument("--retry-conf", type=float, default=ocr.RETRY_CONF,
                    help="below this the page is retried rotated/mirrored/at another DPI")
    ap.add_argument("--save-image", type=Path, help="also write the rendered page to this PNG path")
    args = ap.parse_args(argv)

    doc = pymupdf.open(args.pdf)
    if doc.needs_pass:
        print("PDF is encrypted", file=sys.stderr)
        return 1
    if not 1 <= args.page <= doc.page_count:
        print(f"Page out of range (1-{doc.page_count})", file=sys.stderr)
        return 1

    page = doc[args.page - 1]
    if args.save_image:
        args.save_image.write_bytes(ocr.render_page_png(page, dpi=args.dpi))
    res, rotation, mirrored = ocr.ocr_page(
        lambda rot, mir, dpi: ocr.render_page_png(page, dpi=dpi, rotate=rot, mirror=mir),
        retry_conf=args.retry_conf, dpi=args.dpi,
    )
    if res.word_count == 0:
        kind = "blank"
    elif res.mean_conf < args.min_conf:
        kind = "handwriting (not searched)"
    else:
        kind = "printed"

    print(f"{args.pdf.name} page {args.page}/{doc.page_count}")
    print(f"mean confidence: {res.mean_conf:.1f}   words: {res.word_count}   "
          f"rotation: {rotation}{' (mirrored)' if mirrored else ''}   "
          f"looks like: {kind} (min-conf {args.min_conf})")
    print("-" * 60)
    print(res.text or "(no text)")
    print("-" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
