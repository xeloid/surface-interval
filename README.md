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
.venv/bin/python -m divelog.ingest --exclude test
```

Reads every PDF under `/Volumes/T7/Scans/Dive Logs` (change with `--library`) into
`divelog.db`. Pages already done are skipped, so you can stop and restart it. Use
`--exclude test`: that folder is a copy of `2005/Scans_1-7.pdf`.

**2. Extract dive details**

```bash
.venv/bin/python -m divelog.dives --csv dives.csv
```

Reads the dive number, date, times, depth, site, buddy and so on from each dive-computer
printout, and links every page to its dive. Anything doubtful is flagged in `needs_review` /
`review_reasons`. Check a dive against its page with `--show DIVE_ID`.

**3. Search**

```bash
.venv/bin/python search.py "sea dragon" seadragon --threshold 85 --csv hits.csv
```

Fuzzy matching, so OCR typos still match. Writes `hits.csv` (one row per page) and
`hits_by_dive.csv` (one row per dive). Use `--all` to require every keyword, `--only 2006,2007`
to limit to some folders, and `--list-unsearchable` to see which pages can't be searched.

Tip: short words need a higher `--threshold` (90), or `whale` will also match `while`.

## Example

Searching about 10 years of logs for weedy seadragons:

```text
$ python search.py "sea dragon" seadragon --threshold 85

2004/Scans_3.pdf
  p66   (ocr conf 89)  "sea dragon" 90, "seadragon" 100
        dive #597, 2004-04-12, Jervis Bay / Not quite Warren's reef, 18m
        ...2004:04:12 12:24:56 1/125 5.6 -1 7/10 On Weedy [[Seadragon]]597 j 640x480 a. ia DSC-P10...

2004/Scans_6.pdf
  p63   (ocr conf 86)  "sea dragon" 100, "seadragon" 89
        dive #639, 2004-06-22, Jervis Bay / Nursery Steps - Bowen Island, 15.2m
        ...we had to fight our way through a sea of Weedy [[Sea Dragon]]s, but here, were sharks galore...
  2004/Scans_6.pdf  [not searchable - handwritten, skipped: ...]

...

96 matching page(s) in 24 file(s) [ANY of: sea dragon, seadragon; threshold 85]
  = 72 dive(s) + 7 page(s) not linked to a dive
Note: 401 handwritten page(s) in 62 file(s) were skipped and cannot match (see --list-unsearchable).
```

Each hit shows the OCR confidence, the match score per keyword, the dive the page belongs to,
and the matched text in context (OCR noise included) so it can be checked against the scan.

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

CI (`.github/workflows/ci.yml`) runs the tests on Python 3.12 and 3.13 for every pull request.
