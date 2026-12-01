"""Extract per-dive details from typed dive-computer printouts and link every page to its dive.

Usage:
    python -m divelog.dives --db divelog.db                 # (re)build tables + print a report
    python -m divelog.dives --db divelog.db --csv dives.csv # also export one row per dive
    python -m divelog.dives --db divelog.db --show 123      # spot-check dive 123 against its raw text
    python -m divelog.dives --db divelog.db --only 2006,2007,2008   # redo just those folders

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

from .dates import fmt_minutes, repair_date_token
from .header import Dive, is_header, merge_continuation, parse_header, resolve_date
from .numbering import infer_missing, repair_lost_digit, repair_slips
from .pipeline import build
from .text import clean_text_field, strip_right_column
from .cli import main

__all__ = [
    "build", "clean_text_field", "Dive", "fmt_minutes", "infer_missing", "is_header", "main",
    "merge_continuation", "parse_header", "repair_date_token", "repair_lost_digit", "repair_slips",
    "resolve_date", "strip_right_column",
]
