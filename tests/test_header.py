"""Header parsing, on a fixture modelled on real OCR output of a typed dive-computer printout.

When a heuristic in divelog/dives is tuned for a new page, add that page's tricky text here.
"""

import unittest
from datetime import date

from divelog.dives import dates, header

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
        self.d = header.parse_header(HEADER, "2004/Scans_3.pdf", 56)

    def test_is_header(self):
        self.assertTrue(header.is_header(HEADER))
        self.assertFalse(header.is_header("DC Dive no. 1\nInformation from dive computer"))

    def test_numbers_and_times(self):
        d = self.d
        self.assertEqual(d.dive_no, 603)
        self.assertEqual(d.dive_no_ocr, 603)
        self.assertEqual(d.max_depth_m, 21.6)
        self.assertEqual(d.dive_time, "48:00")
        self.assertEqual(dates.fmt_minutes(d.start_min), "11:25")
        self.assertEqual(dates.fmt_minutes(d.end_min), "12:13")
        self.assertEqual((d.air_temp_c, d.water_temp_c), (21.0, 19.0))
        self.assertEqual(d.reasons, [])

    def test_dates(self):
        self.assertEqual(self.d.date_a, date(2004, 4, 23))
        self.assertEqual(self.d.date_b, date(2004, 4, 23))
        self.assertEqual(header.resolve_date(self.d), (date(2004, 4, 23), "header", []))

    def test_place_and_text_fields(self):
        d = self.d
        self.assertEqual((d.location, d.site), ("Jervis Bay", "Docks"))
        self.assertEqual(d.visibility, "12-15mt")  # right-hand column cut off
        self.assertEqual(d.boat, "Test Boat pal")

    def test_dive_number_that_is_really_a_date(self):
        d = header.parse_header(HEADER.replace("Dive No. 603 23/04/2004", "Dive No. 26/09/2004"),
                               "2004/x.pdf", 1)
        self.assertIsNone(d.dive_no)

    def test_continuation_fills_gaps_only(self):
        cont = header.Dive("f", 2, dive_no=603, partner="Someone", max_depth_m=21.6)
        self.assertTrue(header.merge_continuation(self.d, cont))
        self.assertEqual(self.d.partner, "Someone")
        conflict = header.Dive("f", 3, dive_no=603, max_depth_m=9.9)
        self.assertFalse(header.merge_continuation(self.d, conflict))


if __name__ == "__main__":
    unittest.main()
