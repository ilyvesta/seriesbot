import unittest
from tools.apply_protected_years import plan_refs,replace_watchlist
class ProtectedReferences(unittest.TestCase):
    def test_watchlist_dedup_preserves_order(self):
        self.assertEqual(replace_watchlist(["x","a","y","b","z"],"a","b"),["x","b","y","z"])
    def test_progress_move_is_sid_only(self):
        d={"_id":"progress1","uid":7,"sid":"a","season":2,"episode":3,"updated":123}
        p=plan_refs([("series_progress",1,d)],[],"a","b")
        self.assertEqual(p[0]["after"],{"sid":"b"})
        self.assertEqual(p[0]["before"],d)
        self.assertEqual(d["sid"],"a")
    def test_progress_collision_blocks(self):
        a={"_id":"a","uid":7,"sid":"a"}
        b={"_id":"b","uid":7,"sid":"b"}
        with self.assertRaises(ValueError):plan_refs([("series_progress",0,a)],[("series_progress",1,b)],"a","b")
    def test_watchlist_same_doc_target_is_safe(self):
        d={"_id":"w","uid":8,"sids":["x","a","b"]}
        p=plan_refs([("series_watchlists",0,d)],[("series_watchlists",0,d)],"a","b")
        self.assertEqual(p[0]["after"],{"sids":["x","b"]})
    def test_different_physical_watchlist_holds(self):
        d={"_id":"w","uid":8,"sids":["a"]}
        e={"_id":"v","uid":8,"sids":["b"]}
        with self.assertRaises(ValueError):plan_refs([("series_watchlists",0,d)],[("series_watchlists",1,e)],"a","b")
    def test_unreviewed_reference_holds(self):
        with self.assertRaises(ValueError):plan_refs([("requests",0,{"_id":"x","sid":"a"})],[],"a","b")
