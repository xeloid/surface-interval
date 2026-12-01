"""SQLite storage for OCR results."""

import sqlite3
from datetime import datetime, timezone

# Pages whose mean word confidence is below this are treated as handwriting and not searched.
# Printed forms with handwritten entries score ~40-60, so this keeps their printed labels.
DEFAULT_MIN_CONF = 40.0

# SQL condition for "this page has printed text"; bind min_conf to the placeholder.
PRINTED = "(word_count > 0 AND mean_conf >= ?)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    file         TEXT    NOT NULL,   -- path relative to the library root
    page         INTEGER NOT NULL,   -- 1-based page number
    text         TEXT    NOT NULL,   -- everything Tesseract returned, handwriting noise included
    mean_conf    REAL,               -- mean Tesseract word confidence (0-100)
    word_count   INTEGER,            -- 0 = blank page
    rotation     INTEGER DEFAULT 0,  -- degrees clockwise the page was rotated to read it
    mirrored     INTEGER DEFAULT 0,  -- 1 if the page had to be flipped left-right to read it
    processed_at TEXT    NOT NULL,
    PRIMARY KEY (file, page)
);

CREATE TABLE IF NOT EXISTS failures (
    file      TEXT    NOT NULL,
    page      INTEGER NOT NULL,      -- 0 = whole file failed
    reason    TEXT    NOT NULL,
    failed_at TEXT    NOT NULL,
    PRIMARY KEY (file, page)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    """Older databases also stored a filtered copy of the text and an ocr_method tag.

    Both can be derived from raw_text / mean_conf / word_count, so drop them and keep raw_text as `text`.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(pages)")}
    if "raw_text" in cols:
        conn.execute("ALTER TABLE pages DROP COLUMN text")
        conn.execute("ALTER TABLE pages DROP COLUMN ocr_method")
        conn.execute("ALTER TABLE pages RENAME COLUMN raw_text TO text")
        conn.commit()


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def done_pages(conn: sqlite3.Connection, file: str) -> set[int]:
    rows = conn.execute("SELECT page FROM pages WHERE file = ?", (file,))
    return {r[0] for r in rows}


def save_page(conn, file, page, text, mean_conf, word_count, rotation=0, mirrored=False) -> None:
    """Insert one page and commit immediately so a crash loses at most one page."""
    conn.execute(
        "INSERT OR REPLACE INTO pages "
        "(file, page, text, mean_conf, word_count, rotation, mirrored, processed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (file, page, text, mean_conf, word_count, rotation, int(mirrored), _now()),
    )
    conn.execute("DELETE FROM failures WHERE file = ? AND page = ?", (file, page))
    conn.commit()


def save_failure(conn, file: str, page: int, reason: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO failures (file, page, reason, failed_at) VALUES (?, ?, ?, ?)",
        (file, page, reason, _now()),
    )
    conn.commit()


def clear_file_failure(conn, file: str) -> None:
    conn.execute("DELETE FROM failures WHERE file = ? AND page = 0", (file,))
    conn.commit()
