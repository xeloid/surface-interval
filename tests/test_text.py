import unittest

from divelog.dives import text


class FieldCleanup(unittest.TestCase):
    def test_strip_right_column(self):
        self.assertEqual(text.strip_right_column("Calm seas Cylinder Size 88.0").strip(), "Calm seas")
        self.assertEqual(text.strip_right_column("Solo Dive manuaty added").strip(), "Solo")

    def test_clean_text_field(self):
        self.assertEqual(text.clean_text_field("Boat"), "")
        self.assertEqual(text.clean_text_field("x"), "")
        self.assertEqual(text.clean_text_field(" Calm "), "Calm")


if __name__ == "__main__":
    unittest.main()
