import unittest
from datetime import datetime
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,patch
from payload import encode_anime_range,decode_anime_range
from anime_details import render_caption
from release_schedule import is_anime,LAGOS,discover
import anime

SID="123456abcdef"
class AnimeDiscovery(unittest.IsolatedAsyncioTestCase):
    def test_range_payload_strict(self):
        val=encode_anime_range(SID,1,24,68)
        self.assertEqual(decode_anime_range(val),(SID,1,24,68))
        for v in ("ar_"+SID+"_1_6_1","ar_"+SID+"_1_1_501","ar_"+SID+"_01_1_2","ar_"+SID+"_1_0_2"):
            self.assertIsNone(decode_anime_range(v))
    def test_catchup_caption_does_not_claim_uniform_quality(self):
        result=render_caption("Example",1,24,{},{"range_end":68},[N(resolution="1080p",name="",tags=())])
        self.assertIn("Season 1 · Episodes 24–68",result)
        self.assertNotIn("1080p",result)
    def test_rank_unknown_anime_and_ignore_nonanime(self):
        shows=[dict(tmdb=i,title=t,popularity=p,genre_ids=g,origin_country=["JP"],episodes=[dict(season=1,episode=2,air_date="2026-12-24")]) for i,t,p,g in [(1,"Low",1,[16]),(2,"Popular new",99,[16]),(3,"Live action",100,[18])]]
        data={"shows":shows,"availability":[dict(tmdb=1,season=1,episode=2,sid=SID,status="available")]}
        result=anime.discovery_briefing(data,datetime(2026,12,24,tzinfo=LAGOS))
        self.assertLess(result.index("Popular new"),result.index("Low"))
        self.assertIn("identity review",result)
        self.assertIn("indexed",result)
        self.assertNotIn("Live action",result)
    async def test_anime_discovery_queries_own_popularity_pool(self):
        row=dict(id=5,name="Anime",origin_country=["JP"],genre_ids=[16],popularity=10)
        async def get(path,params=None):
            if path.startswith("trending/"):return {"results":[]}
            if path=="discover/tv":
                self.assertEqual(params["with_genres"],"16")
                self.assertEqual(params["with_origin_country"],"JP")
                return {"results":[row],"total_pages":1}
            if path=="tv/5":return {**row,"genres":[{"id":16}],"last_episode_to_air":{"season_number":1}}
            if path=="tv/5/season/1":return {"episodes":[{"season_number":1,"episode_number":2,"air_date":"2026-12-24"}]}
            self.fail(path)
        result=await discover(N(get=get,calls=4),datetime(2026,12,24,tzinfo=LAGOS),anime_only=True)
        self.assertEqual(result["shows"][0]["tmdb"],5)
        self.assertTrue(is_anime(result["shows"][0]))
    async def test_range_coverage_excludes_subtitles_and_parts(self):
        def f(n,ext="mkv",part=None):return N(kind="episode",special=False,part=part,season=1,episodes=(n,),ext=ext,resolution="720p")
        ctx=N(series_catalog=N(show_files=AsyncMock(return_value=[f(24),f(25,"srt"),f(26,part=1),f(27)])))
        _,present=await anime.range_files(ctx,SID,1,24,27)
        self.assertEqual(present,{24,27})

if __name__=="__main__":unittest.main()
