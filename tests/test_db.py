import os
import sqlite3
import tempfile
import unittest

from divelog import db, search


class Migration(unittest.TestCase):
    def test_old_schema_is_migrated(self):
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
