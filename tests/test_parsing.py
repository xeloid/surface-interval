"""Run with:  .venv/bin/python -m unittest discover tests

Fixtures are modelled on real OCR output of the typed dive-computer printouts, OCR noise included.
When a heuristic in dives.py is tuned for a new page, add that page's tricky text here.
"""

import sqlite3
import unittest
from datetime import date

from seadragon import db, dives, ocr, search

HEADER = """\
| Dive No. 603 23/04/2004 |
i}
| Jervis Bay |
Docks |
Information from dive computer
4 Max Depth 21.6m
8 Dive Time 48:00
Date of Dive 23/04/2004
Start Time 11:25 AM
End Time 12:13 PM
DC Dive no. 1
Surface Interval 64:10
Other Information
Pa rtner ee Solo a a 4 Oo Dive manually ackied
Dive Master C 3 Dive modified
Dive Boat Test Boat pal Tissue pressures invalid
Weather Cylinder Size 88.0 cu ft
Visibility 12-15mt Working Pressure 224 bar
Air Temp. 21°C Start 222 bar
Water Temp., Max Depth 19°C End of dive 20°C End 94 bar
"""


class ParseHeader(unittest.TestCase):
    def setUp(self):
        self.d = dives.parse_header(HEADER, "2004/Scans_3.pdf", 56)

    def test_is_header(self):
        self.assertTrue(dives.is_header(HEADER))
        self.assertFalse(dives.is_header("DC Dive no. 1\nInformation from dive computer"))

    def test_numbers_and_times(self):
        d = self.d
        self.assertEqual(d.dive_no, 603)
        self.assertEqual(d.dive_no_ocr, 603)
        self.assertEqual(d.max_depth_m, 21.6)
        self.assertEqual(d.dive_time, "48:00")
        self.assertEqual(dives.fmt_minutes(d.start_min), "11:25")
        self.assertEqual(dives.fmt_minutes(d.end_min), "12:13")
        self.assertEqual((d.air_temp_c, d.water_temp_c), (21.0, 19.0))
        self.assertEqual(d.reasons, [])

    def test_dates(self):
        self.assertEqual(self.d.date_a, date(2004, 4, 23))
        self.assertEqual(self.d.date_b, date(2004, 4, 23))
        self.assertEqual(dives.resolve_date(self.d), (date(2004, 4, 23), "header", []))

    def test_place_and_text_fields(self):
        d = self.d
        self.assertEqual((d.location, d.site), ("Jervis Bay", "Docks"))
        self.assertEqual(d.visibility, "12-15mt")  # right-hand column cut off
        self.assertEqual(d.boat, "Test Boat pal")

    def test_dive_number_that_is_really_a_date(self):
        d = dives.parse_header(HEADER.replace("Dive No. 603 23/04/2004", "Dive No. 26/09/2004"),
                               "2004/x.pdf", 1)
        self.assertIsNone(d.dive_no)

    def test_continuation_fills_gaps_only(self):
        cont = dives.Dive("f", 2, dive_no=603, partner="Someone", max_depth_m=21.6)
        self.assertTrue(dives.merge_continuation(self.d, cont))
        self.assertEqual(self.d.partner, "Someone")
        conflict = dives.Dive("f", 3, dive_no=603, max_depth_m=9.9)
        self.assertFalse(dives.merge_continuation(self.d, conflict))


class DateRepair(unittest.TestCase):
    def test_misread_separators(self):
        self.assertEqual(dives.repair_date_token("7102/2005", 2004, 2006), date(2005, 2, 7))
        self.assertEqual(dives.repair_date_token("1111212004", 2003, 2005), date(2004, 12, 11))

    def test_ambiguous_or_invalid(self):
        self.assertIsNone(dives.repair_date_token("12345", 2003, 2005))
        self.assertEqual(dives.repair_date_token("3113/2004", 2003, 2005), date(2004, 3, 31))  # only reading
        self.assertIsNone(dives.repair_date_token("1111/2004", 2003, 2005))  # 1 Nov or 11 Jan: ambiguous


class FieldCleanup(unittest.TestCase):
    def test_strip_right_column(self):
        self.assertEqual(dives.strip_right_column("Calm seas Cylinder Size 88.0").strip(), "Calm seas")
        self.assertEqual(dives.strip_right_column("Solo Dive manuaty added").strip(), "Solo")

    def test_clean_text_field(self):
        self.assertEqual(dives.clean_text_field("Boat"), "")
        self.assertEqual(dives.clean_text_field("x"), "")
        self.assertEqual(dives.clean_text_field(" Calm "), "Calm")


class DiveNumberRepairs(unittest.TestCase):
    @staticmethod
    def run_repair(repair, numbers):
        ds = [dives.Dive("f", i, dive_no=n) for i, n in enumerate(numbers)]
        repair(ds, list(range(len(ds))))
        return [d.dive_no for d in ds]

    def test_slip_between_neighbours(self):
        self.assertEqual(self.run_repair(dives.repair_slips, [600, 7031, 602]), [600, 601, 602])

    def test_lost_digit(self):
        self.assertEqual(self.run_repair(dives.repair_lost_digit, [679, 680, 68, 682]), [679, 680, 681, 682])

    def test_infer_missing(self):
        self.assertEqual(self.run_repair(dives.infer_missing, [600, None, 602]), [600, 601, 602])
        self.assertEqual(self.run_repair(dives.infer_missing, [602, 601, None]), [602, 601, 600])
        self.assertEqual(self.run_repair(dives.infer_missing, [None, 5]), [None, 5])


class Ocr(unittest.TestCase):
    def test_parse_tsv(self):
        tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
               "5\t1\t1\t1\t1\t1\t0\t0\t1\t1\t90\tWeedy\n"
               "5\t1\t1\t1\t1\t2\t0\t0\t1\t1\t70\tseadragon\n"
               "5\t1\t2\t1\t1\t1\t0\t0\t1\t1\t-1\t\n"
               "5\t1\t2\t1\t1\t2\t0\t0\t1\t1\t80\tDocks\n")
        r = ocr.parse_tsv(tsv)
        self.assertEqual(r.text, "Weedy seadragon\n\nDocks")
        self.assertEqual((r.word_count, r.mean_conf), (3, 80.0))


class Search(unittest.TestCase):
    def test_best_match(self):
        self.assertEqual(search.best_match("seadragon", "a weedy seadragon here", 80)[:2], (100.0, 8))
        score, start, end = search.best_match("nudibranch", "saw a nudibrnch today", 80)
        self.assertGreaterEqual(score, 80)
        self.assertIsNone(search.best_match("whale", "nothing to see", 90))

    def test_format_pages(self):
        self.assertEqual(search.format_pages([4, 5, 6, 9]), "p4-6, p9")


class Migration(unittest.TestCase):
    def test_old_schema_is_migrated(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE pages (file TEXT NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL, "
                        "ocr_method TEXT NOT NULL, mean_conf REAL, word_count INTEGER, rotation INTEGER DEFAULT 0, "
                        "mirrored INTEGER DEFAULT 0, raw_text TEXT, processed_at TEXT NOT NULL, "
                        "PRIMARY KEY (file, page))")
            old.execute("INSERT INTO pages VALUES ('a.pdf', 1, '', 'skipped-handwritten', 30, 12, 0, 0, "
                        "'scrawl', 'now')")
            old.commit()
            old.close()
            conn = db.connect(path)
            cols = [r[1] for r in conn.execute("PRAGMA table_info(pages)")]
            self.assertNotIn("raw_text", cols)
            self.assertNotIn("ocr_method", cols)
            self.assertEqual(conn.execute("SELECT text FROM pages").fetchone()[0], "scrawl")
            self.assertEqual(search.search(conn, ["scrawl"], 80, False, min_conf=40), [])
            self.assertEqual(len(search.search(conn, ["scrawl"], 80, False, min_conf=20)), 1)
            conn.close()


if __name__ == "__main__":
    unittest.main()
