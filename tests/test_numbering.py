import unittest

from divelog.dives import numbering
from divelog.dives.header import Dive


class DiveNumberRepairs(unittest.TestCase):
    @staticmethod
    def run_repair(repair, numbers):
        ds = [Dive("f", i, dive_no=n) for i, n in enumerate(numbers)]
        repair(ds, list(range(len(ds))))
        return [d.dive_no for d in ds]

    def test_slip_between_neighbours(self):
        self.assertEqual(self.run_repair(numbering.repair_slips, [600, 7031, 602]), [600, 601, 602])

    def test_lost_digit(self):
        self.assertEqual(self.run_repair(numbering.repair_lost_digit, [679, 680, 68, 682]), [679, 680, 681, 682])

    def test_infer_missing(self):
        self.assertEqual(self.run_repair(numbering.infer_missing, [600, None, 602]), [600, 601, 602])
        self.assertEqual(self.run_repair(numbering.infer_missing, [602, 601, None]), [602, 601, 600])
        self.assertEqual(self.run_repair(numbering.infer_missing, [None, 5]), [None, 5])


if __name__ == "__main__":
    unittest.main()
