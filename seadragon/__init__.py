"""SeadragonSearch: OCR scanned dive-log PDFs into SQLite and fuzzy-search them."""

import re

DEFAULT_LIBRARY = "/Volumes/T7/Scans/Dive Logs"
DEFAULT_DB = "seadragon.db"


def natural_key(s: str):
    """Sort 'Scans_2.pdf' before 'Scans_10.pdf'."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def top_folder(file: str) -> str:
    """'2006/Scans_3.pdf' -> '2006' (files are stored relative to the library root)."""
    return file.split("/")[0]


def parse_folders(arg: str | None) -> list[str] | None:
    """--only '2006, 2007/' -> ['2006', '2007']; None means every folder."""
    return [f.strip().strip("/") for f in arg.split(",") if f.strip()] if arg else None


def in_folders(file: str, only: list[str] | None) -> bool:
    return only is None or top_folder(file) in only
