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


import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from episode_queries import bounded_summary,compact
from series_handlers import selection_screen,selection_search,digest_summary,format_digest_post
from ui import home_screen
def file(uid,season,eps,kind="episode",special=False,ext="mkv",resolution="720p"):
    return SimpleNamespace(uid=uid,season=season,episodes=tuple(eps),kind=kind,special=special,ext=ext,show="Example",year=2025,indexed_at=1,message_id=1,ep_title="",size=1024,resolution=resolution,codec="x264",source=None,group=None,tags=(),languages=())
class SelectionIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_direct_versions_no_quality_gate(self):
        data=[file("e3",2,[3]),file("e5",2,[5]),file("e4a",2,[4]),file("e4b",2,[4],resolution="1080p"),file("e6",2,[6]),file("pack",2,[3,4,5],kind="pack"),file("sub",2,[3],ext="srt"),file("special",2,[3],special=True)]
        cat=SimpleNamespace(show_files=AsyncMock(return_value=data),get_show=AsyncMock(return_value={"title":"Example"}))
        ctx=SimpleNamespace(series_catalog=cat)
        text,rows=await selection_screen(ctx,"a"*12,2,(3,4,5,7))
        self.assertIn("Not indexed: E07",text)
        self.assertIn("3/4 episodes",text)
        actions=[b.data for row in rows for b in row]
        actual=[a for a in actions if a and a.startswith("ss:file:")]
        self.assertEqual(actual[0],"ss:file:e3")
        self.assertEqual(set(actual[1:3]),{"ss:file:e4a","ss:file:e4b"})
        self.assertEqual(actual[-1],"ss:file:e5")
        self.assertFalse(any(a and a.startswith("ss:res:") for a in actions))
    async def test_pagination(self):
        data=[file(str(i),2,[3]) for i in range(28)]
        ctx=SimpleNamespace(series_catalog=SimpleNamespace(show_files=AsyncMock(return_value=data),get_show=AsyncMock(return_value={"title":"Example"})))
        text,rows=await selection_screen(ctx,"a"*12,2,(3,4),page=1)
        self.assertIn("Page 2/3",text)
        self.assertEqual(sum(b.data.startswith("ss:file:") for row in rows for b in row),12)
        self.assertIn("ss:selpage:2",[b.data for row in rows for b in row])
    async def test_direct_search_stores_selection(self):
        cat=SimpleNamespace(search_shows=AsyncMock(return_value=[{"_id":"a"*12,"title":"Example","year":2025,"count":3}]),show_files=AsyncMock(return_value=[file("a",2,[3]),file("b",2,[4])]),get_show=AsyncMock(return_value={"title":"Example"}),bump_user_stat=AsyncMock())
        ctx=SimpleNamespace(series_catalog=cat,stats=SimpleNamespace(add=lambda _:None),series_sessions={},watch=lambda *a:None,settings=AsyncMock(return_value={}))
        send=AsyncMock(return_value=SimpleNamespace(chat=SimpleNamespace(id=1),id=9))
        await selection_search(ctx,send,1,("Example",2,(3,4),2025))
        self.assertEqual(ctx.series_sessions[(1,9)]["episodes"],[3,4])
        self.assertEqual(ctx.series_sessions[(1,9)]["sid"],"a"*12)
        self.assertIn("2/2 episodes",send.await_args.args[0])
    def test_digest_counts_versions_once(self):
        data=[file("a",2,[3]),file("b",2,[3]),file("c",2,[5]),file("d",2,[7]),file("old",1,[9])]
        summary=digest_summary(data,2,2)
        self.assertEqual(digest_suffix(summary),"S02E03,E05,E07")
        self.assertIn("<code>Example S02E03,E05,E07</code>",format_digest_post([{"sid":"a"*12,"title":"Example","summary":summary}],"TestBot","Search","https://t.me/TestGroup"))
    def test_bounded_digest_no_wrong_episode(self):
        bit="S02: "+", ".join("E"+str(x) for x in range(1,300,2))
        self.assertEqual(digest_suffix(bounded_summary([bit])),"S02")
    def test_welcome_links(self):
        text,rows=home_screen({},"User",26948,846373,"SeriesBot")
        self.assertIn("26,948 series",text)
        self.assertIn("846,373 indexed files",text)
        self.assertIn("https://t.me/SeriesBot?startgroup=true",[b.url for row in rows for b in row])
        self.assertIn("ss:prefs:menu",[b.data for row in rows for b in row])
