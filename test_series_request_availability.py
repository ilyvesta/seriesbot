import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,Mock,patch
from normalize import normalize,core_key
from series_catalog import show_id,MongoSeriesCatalog
from series_request_availability import assess,parse_request,links,request_text
from store import MemoryStore

class Catalogue:
    """Read-only fake combining both physical clusters' evidence."""
    def __init__(self):self.shows={};self.rows=[];self.aliases={}
    def add(self,title,year=None):
        sid=show_id(title,year)
        self.shows[sid]={"_id":sid,"title":title,"year":year,"key":core_key(normalize(title))}
        return sid
    def file(self,sid,season=1,episodes=(1,),**kw):
        r=dict(sid=sid,season=season,episodes=list(episodes),kind="episode",name="Show.S01E01.mkv",
               ext="mkv",resolution="720p",codec="x264",languages=["English"],tags=[],source_state="verified")
        r.update(kw);self.rows.append(r);return r
    async def request_exact_shows(self,key,year):
        return [d for d in self.shows.values() if d["key"]==key and (year is None or year==d["year"])]
    async def request_show(self,sid):return self.shows.get(sid)
    async def resolve_alias(self,sid):return self.aliases.get(sid,sid)
    async def request_seasons(self,sid):return {r["season"] for r in self.rows if r["sid"]==sid}
    async def request_has_loose(self,sid):return any(r["sid"]==sid and r["season"]==0 and r["kind"]=="episode" and r["episodes"] for r in self.rows)
    async def request_evidence(self,sid,season,episodes):
        return [r for r in self.rows if r["sid"]==sid and (season is None or r["season"]==season)
                and (not episodes or r["kind"]=="episode" and set(r["episodes"])&set(episodes))
                and r.get("source_state") not in ("missing","mismatch")
                and (r.get("source_state")=="verified" or r.get("cached"))]

class Fixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cat=Catalogue()
        self.ctx=N(series_catalog=self.cat,store=MemoryStore(),ready=True,bot_username="SeriesBot",
                   stats=N(add=Mock()),is_supporter=AsyncMock(return_value=False))
    async def check(self,q,state,*,sid=None,season=None):
        d=await assess(self.ctx,q,sid)
        self.assertEqual(d.state,state,(q,d))
        if season is not None:self.assertEqual(d.season,season)
        return d

class ScopeTests(Fixture):
    async def test_title_and_exact_release_year(self):
        a=self.cat.add("The Example",2020);self.cat.file(a)
        await self.check("Example","available")
        await self.check("Example (2021)","allow")
        await self.check("Example — please","available")
        await self.check("Example — file won't download","allow")
        await self.check("Exampel","allow")
        b=self.cat.add("Example",2010);self.cat.file(b)
        await self.check("Example","choose")
        await self.check("Example (2020)","available")
        await self.check("Example S01E01","choose")
        await self.check("Example S01E01", "available",sid=a,season=1)
        await self.check("Example (2010) S01E01", "allow",sid=a)
        self.cat.aliases["old"]=a
        await self.check("Example S01E01", "available",sid="old",season=1)

    async def test_literal_title_before_scope_and_canonical_range(self):
        a=self.cat.add("The English",2022);self.cat.file(a,languages=["Hindi"],episodes=(1,2,3))
        await self.check("The English (2022) S01E01","available",sid=a)
        await self.check("The English S01E01","available")
        await self.check("The English S01E01 English","allow")
        await self.check("The English — different quality","allow")
        b=self.cat.add("Friends",1994);self.cat.file(b)
        await self.check("Friends 1994","available")
        self.assertEqual(parse_request(request_text(self.cat.shows[a],None,(1,2,3))).episodes,(1,2,3))
        self.assertEqual(parse_request("Friends Season 2026").season,2026)

    async def test_season_partial_and_verified_pack(self):
        a=self.cat.add("Example");self.cat.file(a,1,(1,2,3))
        await self.check("Example season 1","partial")
        await self.check("Example season 2","allow")
        self.cat.file(a,1,(),kind="pack",name="Example.S01.Batch.mkv")
        await self.check("Example S01","partial")
        self.cat.file(a,1,(),kind="pack",name="Example.S01.Complete.1080p.mkv",resolution="1080p")
        await self.check("Example S01","available",season=1)
        await self.check("Example S01 1080p","available",season=1)
        await self.check("Example S01 2160p","allow")
        await self.check("Example S01E04","allow")

    async def test_episode_range_requires_all_in_requested_version(self):
        a=self.cat.add("Example",2020)
        self.cat.file(a,1,(3,4),resolution="1080p")
        self.cat.file(a,1,(5,),resolution="720p")
        self.cat.file(a,2,(5,),resolution="1080p")
        await self.check("Example (2020) S01E03-E05","available",season=1)
        await self.check("Example (2020) S01E03-E05 1080p","partial")
        self.cat.file(a,1,(5,),resolution="1080p")
        d=await self.check("Example S01E03-E05 1080p","available",season=1)
        self.assertTrue(links(d,"SeriesBot")[0][0].url.endswith("_1_all"))
        d=await self.check("Example 1x05 1080p","available",season=1)
        self.assertTrue(links(d,"SeriesBot")[0][0].url.endswith("_1_e5"))
        await self.check("Example episode 5","allow") # multiple seasons
        self.assertTrue(parse_request("Example S01E01-E9999").manual)

    async def test_subtitle_sample_special_part_and_missing_source(self):
        a=self.cat.add("Example")
        for fields in (dict(ext="srt",name="Example.srt",languages=["English"]),
                       dict(name="Example.Sample.mkv"),
                       dict(special=True),dict(part=1),dict(source_state="missing",cached=True),
                       dict(source_state="mismatch",cached=True),dict(source_state="unknown"),
                       dict(ep_title="2026-12-26")):
            self.cat.file(a,1,(7,),**fields)
        await self.check("Example S01E07","allow")
        await self.check("Example S01E07 English subtitles","available",season=1)
        await self.check("Example S01E07 Hindi subtitles","allow")
        self.cat.file(a,1,(7,),source_state="unknown",cached=True,languages=["Hindi"],resolution="1080p")
        await self.check("Example S01E07 Hindi 1080p","available",season=1)
        await self.check("Example S01E07 English 1080p","allow")
        await self.check("Example S01E07 English dub","allow")

    async def test_absolute_anime_and_numeric_titles(self):
        a=self.cat.add("One Piece");self.cat.file(a,0,(1117,))
        await self.check("One Piece 1117","available",season=1)
        await self.check("One Piece Season 1 Episode 1117","available",season=1)
        await self.check("One Piece S02E1117","allow")
        b=self.cat.add("The 100",2014);self.cat.file(b)
        await self.check("The 100","available")
        await self.check("The 100 (2014) S01E01","available",season=1)
        c=self.cat.add("1923",2022);self.cat.file(c)
        await self.check("1923 (2022)","available")
        d=self.cat.add("Year Show");self.cat.file(d,2026,(2,))
        await self.check("Year Show Season 2026 Episode 2","available",season=2026)
        await self.check("Year Show Season 2026","partial")
        p=self.cat.add("Pack Show");self.cat.file(p,0,(),kind="pack",name="Pack Show complete series.mkv")
        await self.check("Pack Show Season 1","allow")

    async def test_scan_pages_past_legacy_ceiling(self):
        st=self.ctx.store
        for n in range(503):await st.add_request(f"{n:04d}","Example",1)
        self.assertEqual([r["key"] for r in await st.scan_open_requests("0499",100)],["0500","0501","0502"])
        self.assertEqual(len(await st.scan_open_requests(None,100)),100)

    async def test_all_live_subscribers_acknowledged(self):
        st=self.ctx.store
        await st.add_request("a","Example",1,sid="s1")
        await st.add_request("a","Example",2,sid="s1")
        req=(await st.open_requests())[0]
        await st.record_request_notice(req,1)
        self.assertFalse(await st.close_notified_request(req))
        await st.record_request_notice(req,2)
        await st.add_request("a","Example",3,sid="s1")
        self.assertFalse(await st.close_notified_request(req))
        await st.record_request_notice(req,3)
        self.assertTrue(await st.close_notified_request(req))
        await st.add_request("a","Example",1,sid="s1")
        self.assertFalse(await st.record_request_notice(req,1))

class HandlerTests(Fixture):
    def test_search_bare_year_is_not_episode(self):
        from series_handlers import _parse_search_target
        for text,expected in [
            ("Harry Potter 2026",("Harry Potter",None,None,2026)),
            ("Harry Potter (2026)",("Harry Potter",None,None,2026)),
            ("Doctor Who (2005) S01E04",("Doctor Who",1,4,2005)),
            ("The Body S01 2026",("The Body",1,None,2026)),
            ("One Piece E2026",("One Piece",None,2026,None)),
            ("One Piece 1102",("One Piece",None,1102,None)),
            ("1923",("1923",None,None,None)),
            ("The 100 (2014)",("The 100",None,None,2014)),
        ]:
            self.assertEqual(_parse_search_target(text),expected,text)


    async def test_yearless_exact_show_is_offered_without_false_missing_episode(self):
        from series_handlers import search
        a=self.cat.add("Harry Potter")
        self.cat.search_shows=AsyncMock(return_value=[])
        self.cat.bump_user_stat=AsyncMock()
        self.ctx.settings=AsyncMock(return_value={})
        self.ctx.series_sessions={}
        self.ctx.watch=Mock()
        self.ctx.store.add_miss=AsyncMock()
        self.ctx.bot_username="SeriesBot"
        show=AsyncMock(return_value=None)
        with patch("search_experience.query_attributes"),patch("search_experience.result",AsyncMock()):
            await search(self.ctx,N(),show,1,"Harry Potter 2026")
        self.cat.search_shows.assert_awaited_once_with("Harry Potter",10,0,year=2026)
        self.ctx.store.add_miss.assert_not_awaited()
        self.assertTrue(any(b.data==f"ss:show:{a}" for row in show.await_args.args[1] for b in row))

    async def test_submission_and_reconciliation(self):
        from series_handlers import submit_series_request,reconcile_requests_once
        a=self.cat.add("Example",2020);self.cat.file(a,1,(1,))
        client=N(send_message=AsyncMock())
        with patch("series_handlers.notify_inbox",AsyncMock(return_value=True)) as inbox:
            d,added,_=await submit_series_request(self.ctx,client,1,"Example S01E01")
            self.assertEqual(d.state,"available");self.assertFalse(added)
            self.assertEqual(await self.ctx.store.open_requests(),[])
            inbox.assert_not_awaited()
            d,added,_=await submit_series_request(self.ctx,client,1,"Example S01E02",sid=a)
            self.assertTrue(added)
            inbox.assert_awaited_once()
            d,added,_=await submit_series_request(self.ctx,client,2,"Example (2020) Season 1 Episode 2")
            self.assertTrue(added)
            self.assertEqual(len(await self.ctx.store.open_requests()),1)
        self.cat.file(a,1,(2,))
        async def send(uid,*args,**kwargs):
            if uid==2:raise RuntimeError("blocked")
        client.send_message=AsyncMock(side_effect=send)
        self.assertEqual(await reconcile_requests_once(self.ctx,client),1)
        self.assertEqual(await self.ctx.store.open_requests(),[])
        req=(await self.ctx.store.pending_request_notices())[0]
        self.assertEqual(req["notified"],[1])
        client.send_message=AsyncMock()
        self.ctx._request_notice_backoff={}
        self.assertEqual(await reconcile_requests_once(self.ctx,client),0)
        self.assertEqual(client.send_message.await_count,1)
        self.assertEqual(client.send_message.await_args.args[0],2)
        self.assertEqual(await self.ctx.store.open_requests(),[])

    async def test_no_upload_substring_request_closure(self):
        from series_handlers import notify_followers
        self.ctx.series_catalog.followers=AsyncMock(return_value=[])
        await self.ctx.store.add_request("one","The Office S01E02",1)
        client=N(send_message=AsyncMock())
        f=N(sid="x",show="Office",uid="x")
        await notify_followers(self.ctx,client,f)
        self.assertEqual(len(await self.ctx.store.open_requests()),1)
        client.send_message.assert_not_awaited()

    async def test_fresh_projection_and_safe_filter(self):
        class Cursor:
            def limit(self,n):return self
            async def __aiter__(self):
                if False:yield None
        cat=object.__new__(MongoSeriesCatalog)
        cat.files=N(find=Mock(return_value=Cursor()))
        self.assertEqual(await cat.request_evidence("sid",2,(3,4)),[])
        filt,projection=cat.files.find.call_args.args
        self.assertEqual(filt["sid"],"sid")
        self.assertEqual(filt["episodes"],{"$in":[3,4]})
        self.assertEqual(filt["source_state"],{"$nin":["missing","mismatch"]})
        self.assertNotIn("tg_file_id",projection)
        self.assertNotIn("caption",projection)

    async def test_wrong_bot_and_invalid_cleanup_preserves_missing(self):
        from series_handlers import reconcile_requests_once,submit_series_request
        self.ctx.settings=AsyncMock(return_value={"film_bot":"FilmBot"})
        for key,text in [("a","The Straight Story"),("b","Dune: part 2"),("c","!!!"),("d","Missing Show S02E03")]:
            await self.ctx.store.add_request(key,text,1)
        client=N(send_message=AsyncMock())
        self.assertEqual(await reconcile_requests_once(self.ctx,client),3)
        self.assertEqual([r["key"] for r in await self.ctx.store.open_requests()],["d"])
        self.assertEqual(client.send_message.await_count,2)
        d,added,_=await submit_series_request(self.ctx,client,1,"Avengers Doomsday")
        self.assertEqual(d.state,"film")
        self.assertFalse(added)

    async def test_notification_cap_does_not_hold_queue(self):
        from series_handlers import reconcile_requests_once
        a=self.cat.add("Example",2020);self.cat.file(a,1,(1,))
        for uid in (1,2,3):await self.ctx.store.add_request("a","Example S01E01",uid,sid=a)
        client=N(send_message=AsyncMock())
        self.assertEqual(await reconcile_requests_once(self.ctx,client,notice_cap=0),1)
        self.assertEqual(await self.ctx.store.open_requests(),[])
        self.assertEqual(client.send_message.await_count,0)
        await reconcile_requests_once(self.ctx,client)
        self.assertEqual(client.send_message.await_count,3)


class AdminRequestLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_title_exact_and_opaque_key(self):
        from request_resolution import find_admin_request
        st = MemoryStore()
        await st.add_request("michael", "Michael", 1)
        await st.add_request("michael jackson", "Michael Jackson", 2)
        await st.add_request("rq-opaque", "A Very Long Title", 3)
        self.assertEqual([r["key"] for r in await find_admin_request(st, "michael jackson")], ["michael jackson"])
        self.assertEqual([r["key"] for r in await find_admin_request(st, "MICHAEL JACKSON")], ["michael jackson"])
        self.assertEqual([r["key"] for r in await find_admin_request(st, "A Very Long Title")], ["rq-opaque"])
        self.assertEqual([r["key"] for r in await find_admin_request(st, "rq-opaque")], ["rq-opaque"])
        self.assertEqual(await find_admin_request(st, "jackson"), [])
        self.assertTrue((await st.get_request("michael"))["open"])

    async def test_ambiguous_titles_are_not_guessed(self):
        from request_resolution import find_admin_request
        st = MemoryStore()
        await st.add_request("first-id", "Same Title", 1)
        await st.add_request("second-id", "Same Title", 2)
        self.assertEqual({r["key"] for r in await find_admin_request(st, "Same Title")}, {"first-id", "second-id"})
