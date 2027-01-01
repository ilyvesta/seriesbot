import unittest
from datetime import datetime
from types import SimpleNamespace as N
from unittest.mock import AsyncMock
from release_schedule import briefing_rows,discover,LAGOS
from schedule_identity import yearless_candidate,yearless_episode_evidence,exact_provider,binding_matches
from series_catalog import show_id,MongoSeriesCatalog

NOW=datetime(2026,12,26,10,tzinfo=LAGOS)
SHOW={"tmdb":224377,"title":"Harry Potter","first_air_date":"2026-12-25","popularity":71.9,"trending":{"day":1},"episodes":[{"tmdb":224377,"season":1,"episode":1,"air_date":"2026-12-25"}]}
DOC={"_id":show_id("Harry Potter"),"title":"Harry Potter","year":None,"count":6}

class Premieres(unittest.IsolatedAsyncioTestCase):
    async def test_yearless_identity_requires_unique_title_confirming_video_and_provider(self):
        self.assertEqual(yearless_candidate(SHOW,[DOC],{}),DOC)
        self.assertIsNone(yearless_candidate(SHOW,[DOC,{**DOC,"year":2010}],{}))
        self.assertIsNone(yearless_candidate(SHOW,[{**DOC,"_id":"wrong"}],{}))
        f=N(kind="episode",special=False,ext="mkv",name="Harry.Potter.S01E01.720p.WEBRip.mkv",episodes=(1,),indexed_at=NOW.timestamp())
        cat=N(show_files=AsyncMock(return_value=[f]),indexed_at_sec=MongoSeriesCatalog.indexed_at_sec)
        self.assertTrue(await yearless_episode_evidence(cat,DOC,SHOW))
        f.name="Unrelated.S01E01.mkv"
        self.assertFalse(await yearless_episode_evidence(cat,DOC,SHOW))
        f.name="Harry.Potter.S01E01.mkv";f.indexed_at=datetime(2020,1,1,tzinfo=LAGOS).timestamp()
        self.assertFalse(await yearless_episode_evidence(cat,DOC,SHOW))
        f.indexed_at=NOW.timestamp();f.ext="srt"
        self.assertFalse(await yearless_episode_evidence(cat,DOC,SHOW))
        result={"id":224377,"name":"Harry Potter","first_air_date":"2026-12-25"}
        api=N(get=AsyncMock(return_value={"results":[result],"total_pages":1}))
        self.assertTrue(await exact_provider(api,SHOW,all_years=True))
        self.assertNotIn("first_air_date_year",api.get.await_args.args[1])
        api.get.return_value={"results":[result,{**result,"id":1,"first_air_date":"2010-01-01"}],"total_pages":1}
        self.assertFalse(await exact_provider(api,SHOW,all_years=True))
        b={"sid":DOC["_id"],"title":DOC["title"],"year":None,"tmdb":224377,"method":"unique_yearless_episode","first_air_date":"2026-12-25"}
        self.assertTrue(binding_matches(DOC,b,224377))
        self.assertFalse(binding_matches(DOC,{**b,"method":"unique_dated_exact"},224377))

    def test_popular_premiere_ranked_before_existing_and_high_volume_excluded(self):
        p={**SHOW,"trending":{}}
        rows=[{**p["episodes"][0],"title":p["title"],"popularity":p["popularity"],"status":"identity_review","sid":None},
              {"tmdb":2,"title":"Returning","popularity":1000,"status":"available","sid":"local","season":3,"episode":5,"air_date":"2026-12-25"},
              {"tmdb":3,"title":"Running Man","popularity":2000,"status":"identity_review","sid":None,"season":1,"episode":900,"air_date":"2026-12-25"}]
        data={"shows":[p,{"tmdb":2,"title":"Returning","trending":{"day":2}},{"tmdb":3,"title":"Running Man","trending":{"day":1}}]}
        out=briefing_rows(data,rows,NOW)
        self.assertEqual([r["tmdb"] for r in out],[224377,2])
        self.assertTrue(out[0]["premiere"])

    async def test_separate_premiere_discovery_fills_pending_season_listing(self):
        class API:
            calls=0
            async def get(self,path,params=None):
                self.calls+=1
                if path.startswith("trending/") or path=="search/tv":return {"results":[]}
                if path=="discover/tv":return {"results":[{"id":224377,"popularity":72}] if "first_air_date.gte" in params else [],"total_pages":1}
                if path=="tv/224377":return {"id":224377,"name":"Harry Potter","first_air_date":"2026-12-25","popularity":72,"last_episode_to_air":{"season_number":1,"episode_number":1,"air_date":"2026-12-25"}}
                if path=="tv/224377/season/1":return {"episodes":[]}
                raise AssertionError(path)
        data=await discover(API(),NOW)
        self.assertEqual(data["shows"][0]["episodes"],SHOW["episodes"])

class DigestPreviewOrder(unittest.TestCase):
    def test_manual_order_is_valid_and_diagnostic_counts_survive(self):
        from tools.digest_preview import preview_digest
        high={"sid":"high","title":"High","year":2026,"summary":"S01 E02","popularity":100}
        low={"sid":"low","title":"Low","year":2026,"summary":"S01 E01","popularity":1}
        draft={"order":["low","high"],"cap":2,"entries":{"high":high,"low":low},"manual_order":True,"selection_diagnostics":{"indexed_shows":8,"selected":2}}
        render=lambda entries: "\n".join(e["title"] for e in entries)
        result=preview_digest(draft,render)
        self.assertEqual(result["titles"],["Low","High"])
        self.assertEqual(result["selection"],{"indexed_shows":8,"selected":2})
        self.assertTrue(result["manual_order"])
        with self.assertRaisesRegex(RuntimeError,"ranking"):
            preview_digest({**draft,"manual_order":False},render)
        self.assertEqual(preview_digest({**draft,"order":["high","low"],"manual_order":False},render)["selected"],2)
        with self.assertRaisesRegex(RuntimeError,"invalid"):
            preview_digest({**draft,"order":["low","low"]},render)


class CurrentReality(unittest.IsolatedAsyncioTestCase):
    async def test_beast_games_and_trending_reality_discovery(self):
        from release_schedule import relevant
        reality={"id":249522,"name":"Beast Games","genre_ids":[10764]}
        self.assertTrue(relevant(reality))
        self.assertFalse(relevant({**reality,"id":111}))
        self.assertTrue(relevant({**reality,"id":111,"trending":{"week":3}}))
        self.assertFalse(relevant({**reality,"id":111,"genre_ids":[10764,10767],"trending":{"week":3}}))
        class API:
            calls=0
            async def get(self,path,params=None):
                if path.startswith("trending/") or path=="discover/tv":return {"results":[],"total_pages":1}
                if path=="search/tv":return {"results":[reality] if params["query"]=="Beast Games" else []}
                if path=="tv/249522":return {**reality,"genres":[{"id":10764}],"last_episode_to_air":{"season_number":3,"episode_number":7,"air_date":"2026-12-25"}}
                if path=="tv/249522/season/3":return {"episodes":[]}
                raise AssertionError(path)
        data=await discover(API(),NOW)
        self.assertEqual([r["tmdb"] for r in data["shows"]],[249522])
        show=data["shows"][0]
        rows=[{**show["episodes"][0],"status":"available","sid":"53bd3c6f1ef3","popularity":50}]
        self.assertEqual(len(briefing_rows(data,rows,NOW)),1)
        rows[0]["episode"]=801
        self.assertEqual(briefing_rows(data,rows,NOW),[])
