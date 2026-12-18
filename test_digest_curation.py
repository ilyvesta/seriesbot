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

    def test_briefing_current_relevance_and_date_rollover(self):
        from release_schedule import briefing_rows,LAGOS
        from datetime import datetime
        def show(tid,title,**kw):return dict(tmdb=tid,title=title,**kw)
        def ep(tid,title,**kw):
            return dict(dict(tmdb=tid,title=title,season=1,episode=1,air_date="2026-12-17",status="expected_today",sid=None,popularity=10),**kw)
        shows=[show(1,"New Drama",trending={"week":5}),show(2,"Running Man",trending={"day":1}),show(3,"Old Daily"),show(4,"Tracked",pinned=True),show(5,"Active"),show(6,"Huge",trending={"day":3})]
        rows=[ep(1,"New Drama"),ep(2,"Running Man",episode=831),ep(3,"Old Daily"),ep(4,"Tracked"),ep(5,"Active",sid="local",status="available"),ep(6,"Huge",episode=801)]
        out=briefing_rows({"shows":shows},rows,datetime(2026,12,18,8,tzinfo=LAGOS))
        self.assertEqual({r["tmdb"] for r in out},{1,4,5})
        self.assertEqual(next(r for r in out if r["tmdb"]==1)["status"],"identity_review")
        self.assertEqual(next(r for r in out if r["tmdb"]==5)["status"],"available")
