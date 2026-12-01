import unittest
from datetime import date

from divelog.dives import dates


class DateRepair(unittest.TestCase):
    def test_misread_separators(self):
        self.assertEqual(dates.repair_date_token("7102/2005", 2004, 2006), date(2005, 2, 7))
        self.assertEqual(dates.repair_date_token("1111212004", 2003, 2005), date(2004, 12, 11))

    def test_ambiguous_or_invalid(self):
        self.assertIsNone(dates.repair_date_token("12345", 2003, 2005))
        self.assertEqual(dates.repair_date_token("3113/2004", 2003, 2005), date(2004, 3, 31))  # only reading
        self.assertIsNone(dates.repair_date_token("1111/2004", 2003, 2005))  # 1 Nov or 11 Jan: ambiguous


if __name__ == "__main__":
    unittest.main()
