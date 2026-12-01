"""Convenience entry point:  python search.py whale shark --threshold 75 --csv hits.csv

Equivalent to:  python -m divelog.search ...
OCR step:       python -m divelog.ingest [folder-or-pdf ...]
"""

import sys

from divelog.search import main

if __name__ == "__main__":
    sys.exit(main())
