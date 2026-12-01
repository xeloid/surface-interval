import unittest

from divelog import ocr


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


if __name__ == "__main__":
    unittest.main()
