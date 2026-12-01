"""Per-page OCR using the Tesseract CLI."""

import os
import shutil
import subprocess
from dataclasses import dataclass
from functools import cache

import pymupdf

DEFAULT_DPI = 200      # primary render DPI: reads as well or better than 300 and is faster
FALLBACK_DPI = 300     # Tesseract's layout step sometimes returns nothing at one DPI but
                       # reads the same page fine at the other, so we try both
# Below RETRY_CONF a read looks suspicious, so other DPI/rotation/mirror reads are tried.
# Upside-down pages score ~40 at the wrong orientation, so this must stay well above 40.
# (Separate from db.DEFAULT_MIN_CONF, the search-time handwriting cutoff.)
RETRY_CONF = 60.0
GOOD_ENOUGH_CONF = 80.0      # stop trying further rotations once one reads this well
MIN_WORDS_FOR_ROTATION = 15  # a rotated read must find real text, not a few lucky words
# (rotate, mirror) variants tried, in order, when the normal read looks like garbage
TRANSFORMS_TO_TRY = [(r, False) for r in (180, 90, 270)] + [(r, True) for r in (0, 90, 180, 270)]


@dataclass
class OcrResult:
    text: str
    mean_conf: float  # 0-100, averaged over words
    word_count: int


@cache
def find_tesseract() -> str:
    path = shutil.which("tesseract")
    if not path:
        raise RuntimeError("tesseract not found on PATH. Install it with: brew install tesseract")
    return path


def render_page_png(page: "pymupdf.Page", dpi: int = DEFAULT_DPI, rotate: int = 0,
                    mirror: bool = False) -> bytes:
    """Render a PDF page to grayscale PNG bytes (grayscale keeps the data small).

    `rotate` (0/90/180/270, clockwise) is applied on top of the page as scanned,
    which lets us recover pages that were scanned upside-down or sideways.
    `mirror` flips the page left-to-right first; some scans are mirror images.
    """
    scale = dpi / 72
    matrix = pymupdf.Matrix(-scale if mirror else scale, scale).prerotate(rotate)
    pix = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csGRAY)
    return pix.tobytes("png")


def ocr_png(png: bytes, timeout: int = 600) -> OcrResult:
    """Run Tesseract on PNG bytes (via stdin) and parse its TSV output.

    TSV gives per-word confidences and line structure in a single pass, so we get
    both the text and the data needed to guess whether the page is handwritten.
    """
    env = dict(os.environ)
    env["OMP_THREAD_LIMIT"] = "1"  # we parallelise across pages, not within a page
    proc = subprocess.run(
        [find_tesseract(), "stdin", "stdout", "-l", "eng", "--psm", "3", "tsv"],
        input=png,
        capture_output=True,
        timeout=timeout,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract exit {proc.returncode}: {proc.stderr.decode(errors='replace')[:300]}")
    return parse_tsv(proc.stdout.decode("utf-8", errors="replace"))


def parse_tsv(tsv: str) -> OcrResult:
    lines_out: list[str] = []
    current: list[str] = []
    current_key = None
    prev_para = None
    conf_sum = 0.0
    words = 0

    def flush():
        if current:
            lines_out.append(" ".join(current))
            current.clear()

    for row in tsv.splitlines()[1:]:  # skip header
        cols = row.split("\t", 11)
        if len(cols) < 12 or cols[0] != "5":  # level 5 == word
            continue
        word = cols[11].strip()
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        if not word or conf < 0:
            continue
        block, par, line = cols[2], cols[3], cols[4]
        key = (block, par, line)
        if key != current_key:
            flush()
            if prev_para is not None and (block, par) != prev_para:
                lines_out.append("")  # blank line between paragraphs
            current_key = key
            prev_para = (block, par)
        current.append(word)
        conf_sum += conf
        words += 1
    flush()

    return OcrResult(
        text="\n".join(lines_out).strip(),
        mean_conf=(conf_sum / words) if words else 0.0,
        word_count=words,
    )


def ocr_page(render, retry_conf: float = RETRY_CONF, dpi: int = DEFAULT_DPI,
             fallback_dpi: int = FALLBACK_DPI):
    """OCR a page, retrying other DPI / rotated / mirrored reads if the first looks bad.

    `render(rotate, mirror, dpi)` must return PNG bytes for the page.

    1. Read at `dpi`. Good (confident, some words)? Done - the common, cheap path.
    2. Read again at `fallback_dpi`. Good? Done. If *both* reads found zero words the
       page is genuinely blank.
    3. Otherwise (words found but low confidence) try rotated and mirrored reads at
       `dpi`. Pages scanned upside-down, sideways or mirrored give junk at the normal
       orientation and would otherwise be mistaken for handwriting. Genuine handwriting
       stays low in every orientation, so it falls through and keeps the first read.

    Returns (result, rotation_used, mirrored).
    """
    first = ocr_png(render(0, False, dpi))
    if first.word_count > 0 and first.mean_conf >= retry_conf:
        return first, 0, False

    second = ocr_png(render(0, False, fallback_dpi))
    if second.word_count > 0 and second.mean_conf >= retry_conf:
        return second, 0, False
    if first.word_count == 0 and second.word_count == 0:
        return first, 0, False  # blank

    # Keep whichever same-orientation read found more words as the fallback answer.
    fallback = first if first.word_count >= second.word_count else second
    best_rot, best_mirror, best, best_score = 0, False, fallback, -1.0
    for rot, mirror in TRANSFORMS_TO_TRY:
        res = ocr_png(render(rot, mirror, dpi))
        if res.mean_conf >= retry_conf and res.word_count >= MIN_WORDS_FOR_ROTATION:
            score = res.mean_conf * res.word_count
            if score > best_score:
                best_rot, best_mirror, best, best_score = rot, mirror, res, score
            if res.mean_conf >= GOOD_ENOUGH_CONF:
                break
    return best, best_rot, best_mirror
