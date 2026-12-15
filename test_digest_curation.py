import unittest
from digest_v18 import restore_order
from release_schedule import relevant, rank_sids

class DigestCurationTests(unittest.TestCase):
    def test_manual_order_survives_refresh(self):
        self.assertEqual(restore_order(["a","b","c"],["b","a","gone"],3),["b","a","c"])
        self.assertEqual(restore_order(["a","b"],["b","b","a"],1),["b"])
    def test_default_popularity(self):
        self.assertEqual(rank_sids({"a":{"popularity":2},"b":{"popularity":9}},["a","b"]),["b","a"])
    def test_exclusions_even_mixed_genres(self):
        for genres in ([10767,35],[10766,18],[10767],[10766]):
            self.assertFalse(relevant({"name":"Excluded","genre_ids":genres}))
        self.assertTrue(relevant({"name":"The Graham Norton Show","genre_ids":[10767]}))
        self.assertTrue(relevant({"name":"Saturday Night Live","genre_ids":[10767,35]}))
        self.assertTrue(relevant({"name":"Scripted comedy","genre_ids":[35]}))
        self.assertFalse(relevant({"title":"The Daily Show"}))
        self.assertFalse(relevant({"name":"Another soap","type":"Soap Opera"}))
