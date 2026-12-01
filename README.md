# Surface Interval

Turning years of scanned dive logs into searchable data.

This first part OCRs the scanned PDFs with Tesseract, stores the text in SQLite, works out which
dive each page belongs to, and lets you search everything by keyword ("which dives did I see a
weedy seadragon on?").

## Setup

```bash
brew install tesseract
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

**1. OCR the scans** (slow; run once, safe to re-run)

```bash
.venv/bin/python -m seadragon.ingest --exclude test
```

Reads every PDF under `/Volumes/T7/Scans/Dive Logs` (change with `--library`) into
`seadragon.db`. Pages already done are skipped, so you can stop and restart it. Use
`--exclude test`: that folder is a copy of `2005/Scans_1-7.pdf`.

**2. Extract dive details**

```bash
.venv/bin/python -m seadragon.dives --csv dives.csv
```

Reads the dive number, date, times, depth, site, buddy and so on from each dive-computer
printout, and links every page to its dive. Anything doubtful is flagged in `needs_review` /
`review_reasons`. Check a dive against its page with `--show DIVE_ID`.

**3. Search**

```bash
.venv/bin/python Search.py "sea dragon" seadragon --threshold 85 --csv hits.csv
```

Fuzzy matching, so OCR typos still match. Writes `hits.csv` (one row per page) and
`hits_by_dive.csv` (one row per dive). Use `--all` to require every keyword, `--only 2006,2007`
to limit to some folders, and `--list-unsearchable` to see which pages can't be searched.

Tip: short words need a higher `--threshold` (90), or `whale` will also match `while`.

## Limits

- **Handwriting isn't read.** Pages below an OCR confidence of 40 (`--min-conf`) are skipped,
  so results undercount. 1999 to early 2004 and parts of 2006 are handwritten forms.
- Dive details only exist for years with typed printouts (2004 to 2008).
- Some hits aren't sightings: survey sheets print "Weedy Sea Dragon" as a row label, and Weedy
  Valley is a dive site. Check the snippet.

## Tests

```bash
.venv/bin/python -m unittest discover tests
```
