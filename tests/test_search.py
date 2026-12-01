import unittest

from divelog import search


class Search(unittest.TestCase):
    def test_best_match(self):
        self.assertEqual(search.best_match("seadragon", "a weedy seadragon here", 80)[:2], (100.0, 8))
        score, start, end = search.best_match("nudibranch", "saw a nudibrnch today", 80)
        self.assertGreaterEqual(score, 80)
        self.assertIsNone(search.best_match("whale", "nothing to see", 90))

    def test_format_pages(self):
        self.assertEqual(search.format_pages([4, 5, 6, 9]), "p4-6, p9")


if __name__ == "__main__":
    unittest.main()
