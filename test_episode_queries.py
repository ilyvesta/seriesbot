import unittest
from episode_queries import parse_selection,expand,digest_suffix
class Queries(unittest.TestCase):
    def test_range(self):self.assertEqual(parse_selection("Star Trek S07E03-E07"),("Star Trek",7,(3,4,5,6,7),None))
    def test_sparse(self):self.assertEqual(parse_selection("The Institute (2025) S02E03,E05,E07"),("The Institute",2,(3,5,7),2025))
    def test_mixed(self):self.assertEqual(expand("E03–E04,E07-E08"),(3,4,7,8))
    def test_single_unchanged(self):self.assertIsNone(parse_selection("The Institute S02E05"))
    def test_bad(self):
        for q in ("X S01E07-E03","X S01E01-E9999","X S01E03,garbage"):
            with self.assertRaises(ValueError):parse_selection(q)
    def test_digest(self):
        self.assertEqual(digest_suffix("S07: E03–E07"),"S07E03-E07")
        self.assertEqual(digest_suffix("S02: E03, E05, E07"),"S02E03,E05,E07")
        self.assertEqual(digest_suffix("S02: E03–E04, E07–E08"),"S02E03-E04,E07-E08")
        self.assertEqual(digest_suffix("S02: E03–E07 · S02 Pack"),"S02")
