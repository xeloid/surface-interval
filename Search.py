"""Convenience entry point:  python Search.py whale shark --threshold 75 --csv hits.csv

Equivalent to:  python -m seadragon.search ...
OCR step:       python -m seadragon.ingest [folder-or-pdf ...]
"""

import sys

from seadragon.search import main

if __name__ == "__main__":
    sys.exit(main())
