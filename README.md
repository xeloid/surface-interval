# SeadragonSearch

OCR scanned dive-log PDFs once into SQLite, link every page to its dive, then fuzzy-search the
saved text and export matches (with dive details) to CSV.

```
ingest  ->  dives  ->  search --csv
(OCR)      (dive no./date/site/depth per page)   (hits.csv + hits_by_dive.csv)
```

## Setup

```bash
brew install tesseract                       # system dependency (English language pack)
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt    # pymupdf, rapidfuzz
```

## 1. OCR (run once; safe to re-run)

```bash
.venv/bin/python -m seadragon.ingest --exclude test      # whole library (test/ is a copy of 2005/Scans_1-7)
.venv/bin/python -m seadragon.ingest "/Volumes/T7/Scans/Dive Logs/2005"   # a folder or single PDF
```

- `--exclude NAME` skips any folder/file with that name (repeatable). **The library's `test/`
  folder is an identical copy of `2005/Scans_1-7.pdf`**; without `--exclude test` every hit in
  those files is reported twice.
- Output: `seadragon.db` (SQLite), `seadragon.log`. Use `--db other.db` for experiments.
- **Resumable:** every page is committed as soon as it is done; pages already in the DB are
  skipped. Re-run after adding files or after a crash/Ctrl-C.
- **Bad PDFs:** encrypted/corrupt files (and individual failing pages) are logged, recorded in
  the `failures` table and skipped; the run continues. They are retried on the next run.
- File paths are stored relative to `/Volumes/T7/Scans/Dive Logs` (`--library` to change).

### Printed, handwritten or blank

Every page's full Tesseract output is stored in `pages.text`, with its mean word confidence
(`mean_conf`) and `word_count`. Nothing is decided at OCR time:

- `word_count = 0`: blank (blank backs, photos). Never searchable.
- `mean_conf < --min-conf` (default 40): treated as handwriting, which Tesseract reads as noise.
  Skipped by `search` and `dives`.
- otherwise: printed, searchable.

To change the cutoff, pass `--min-conf` to `search` / `dives`. No re-OCR is needed.

Pages that read badly are retried before being given up on: at 300 DPI, rotated
90/180/270, and mirrored (some scans are upside-down, sideways or mirror images). The
retry threshold (`ingest --retry-conf`, default 60) is separate from the handwriting cutoff.

Databases made by older versions (with `ocr_method` and `raw_text` columns) are converted
automatically the first time any command opens them.

Inspect a single page: `.venv/bin/python -m seadragon.sample FILE.pdf PAGE`

## 2. Dive details (derived from the OCR text, no re-OCR; re-run any time)

```bash
.venv/bin/python -m seadragon.dives --db seadragon.db --csv dives.csv   # rebuild tables + export one row per dive
.venv/bin/python -m seadragon.dives --db seadragon.db --show 123        # dive 123 next to its raw OCR text
.venv/bin/python -m seadragon.dives --db seadragon.db --only 2006,2007,2008 --csv dives_06-08.csv
                                                                        # add/replace just those folders; every
                                                                        # other dive and its dive_id stays untouched
```

Builds two derived tables (dropped and rebuilt on every run):

- `dives`: one row per dive: dive no., date, start/end time, dive time, max depth, location,
  site, partner, dive master, boat, weather, visibility, air/water temp.
- `page_dive`: every page -> its dive. A dive's printout page is followed by its photo-info
  pages, a blank back and any notes, so a page belongs to the most recent header above it in
  the same file. Photo file names containing a dive number are used as a cross-check
  (`link_check`) and can re-link a page to a neighbouring dive.

**Coverage today: 2004-2005 (312 dives) and 2006-2008 (348 dives).** These years have a typed
dive-computer printout per dive. 1999 to early 2004, and a good part of 2006, use a pre-printed
form with *handwritten* values, which Tesseract cannot read, so those pages are not linked to a
dive (`link_method = 'none'`). 2007-2008 also contain fish-survey sheets and weather-forecast
printouts, which are attached to the dive printed above them.

**2006-2008 are noisier than 2004-2005:** the dive number often OCRs badly (an unreadable number
is left empty and flagged `no-dive-no`; a missing number is inferred from its neighbours and
flagged `dive-no-inferred`), and ~96% of those dives carry some review flag. Date, depth and
times are still read for 92-100% of dives, so `needs_review` is less selective there:
check the specific `review_reasons`.

**Review flags.** Anything shaky sets `needs_review = 1` and lists the reasons in
`review_reasons`: `duplicate-dive-no`, `dive-no-outlier`, `dive-no-repaired`, `date-repaired`,
`date-from-photo`, `date-vs-photo`, `date-copies-differ`, `no-times`, `no-depth`,
`depth-implausible`, `water-temp-implausible`, `no-location`, `location-uncertain`,
`text-field-noisy`, `time-mismatch`. The original dive number as read is kept in `dive_no_ocr`.
Repaired values come from neighbouring dives or photo timestamps (e.g. `7102/2005` -> 7 Feb 2005).
Always spot-check a few flagged and unflagged rows against the raw page (`--show`).

## 3. Search

```bash
.venv/bin/python Search.py whale shark                        # pages matching ANY keyword (default)
.venv/bin/python Search.py "port stephens" nudibranch --all   # pages matching ALL keywords
.venv/bin/python Search.py "sea dragon" seadragon --threshold 90 --csv hits.csv
.venv/bin/python Search.py --list-unsearchable                # pages the search cannot see
.venv/bin/python Search.py weedy seadragon --threshold 85 --only 2006,2007,2008 --csv 06-08-hits.csv
                                                              # restrict to some folders; writes 06-08-hits.csv
                                                              # and 06-08-hits_by_dive.csv
```

- Case-insensitive; uses rapidfuzz `partial_ratio` (0-100) against each page.
- `--min-conf` (default 40): pages below this OCR confidence count as handwriting and are skipped.
- `--threshold` (default 80). **Short words need a higher threshold:** one wrong letter in a
  5-letter word scores 80, so `whale` also matches `whole`/`while` at 80. Use 90 for short
  words, and lower it (70-75) for long names with messy OCR. Matching is by substring, so
  `sea` matches inside "season"; search for phrases like `"sea dragon"` instead.
- Terminal output is grouped by file with page, score, the dive it belongs to
  (`dive #599, 2004-04-18, Jervis Bay / Aztec Wall, 16.5m [review: ...]`) and a highlighted snippet.
  For each file with hits, skipped handwritten pages are listed as *not searchable*.

### CSV output (`--csv hits.csv` writes two files)

- **`hits.csv`**: one row per matching page. Columns: file, page, dive columns (dive_id, dive_no,
  date, start_time, end_time, dive_time, max_depth_m, location, site, partner, boat, visibility,
  water_temp_c), **matched_keywords**, **matched_text** (the exact OCR text that matched, for
  checking each hit), scores, ocr_conf, snippet, dive_link, needs_review, review_reasons, source,
  unsearchable_handwritten_pages_in_file.
- **`hits_by_dive.csv`**: one row per dive (use this to count dives): the same dive columns plus
  matching_pages, match_page_count, matched_keywords, matched_phrases, best_score, snippet,
  needs_review, review_reasons. A matching page that isn't linked to any dive gets its own row
  with `page-not-linked-to-a-dive`.

Use `dive_id` to dedupe/pivot `hits.csv`; counting rows there overcounts dives with several
matching pages.

## Known limits

- Handwriting is **not** read. Tesseract output on handwriting is noise, so those pages are
  skipped, and handwritten entries on printed forms are not searchable (only the printed
  labels). A hit list is therefore a lower bound, not proof that something is absent.
- Dive details exist only for years with typed printouts (2004-2008). The handwritten-form
  years would need a handwriting-capable OCR engine.
- Dive numbers repeat in places (e.g. `Scans_3` vs `Scans_3_v2`); they are flagged, not merged.
- Printed survey sheets and species lists (HarbourKeepers/CoastKeepers sheets, 2007-2008) list
  "Weedy Sea Dragon" as a row label whether or not one was seen (the tick or count is
  handwritten), and `Weedy Valley` is a dive site, so keyword hits on those pages are not
  sightings. Check `snippet` / `matched_text`.
- Pages with no detectable text (`blank`) may include faint handwriting.

## Tests

```bash
.venv/bin/python -m unittest discover tests
```

`tests/test_parsing.py` covers the header parser, date repair, dive-number repairs, OCR TSV
parsing, fuzzy matching and the database migration. When you tune a heuristic for a new page,
add that page's tricky text as a test case.
