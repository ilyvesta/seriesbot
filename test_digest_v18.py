import unittest
from datetime import datetime,date
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,patch
from pymongo.errors import DuplicateKeyError
from release_schedule import LAGOS,due_cutoff,schedule_status,extract_episodes,rank_sids,discover
from digest_v18 import publish,deadline_tick,remember_selection,saved_selection

def now(h,m=0,day=12):return datetime(2026,12,day,h,m,tzinfo=LAGOS)

class MemoryCollection:
    def __init__(self):self.docs={}
    async def find_one(self,q):return self.docs.get(q["_id"])
    async def insert_one(self,d):
        if d["_id"] in self.docs:raise DuplicateKeyError("duplicate")
        self.docs[d["_id"]]=dict(d)
    async def update_one(self,q,u,upsert=False):
        self.docs.setdefault(q["_id"],{"_id":q["_id"]}).update(u["$set"])

class ScheduleTests(unittest.TestCase):
    def test_deadline_and_grace(self):
        self.assertIsNone(due_cutoff(now(12,59)))
        self.assertEqual(due_cutoff(now(13)),now(13).timestamp())
        self.assertEqual(due_cutoff(now(20)),now(13).timestamp())
        self.assertEqual(schedule_status("2026-12-12",False,now(13)),"expected_today")
        self.assertEqual(schedule_status("2026-12-11",False,now(13)),"awaiting")
        self.assertEqual(schedule_status("2026-12-10",False,now(13)),"missing")
        self.assertEqual(schedule_status("2026-12-10",True,now(13)),"available")
        self.assertEqual(schedule_status("2026-12-13",False,now(13)),"upcoming")
    def test_batch_weekly_and_daily_dates_not_inferred(self):
        seasons=[{"episodes":[{"air_date":"2026-12-12","season_number":2,"episode_number":n} for n in range(1,9)]+[
            {"air_date":"2026-12-13","season_number":2,"episode_number":9},
            {"air_date":None,"season_number":2,"episode_number":10},
            {"air_date":"2026-12-12","season_number":0,"episode_number":1}]}]
        rows=extract_episodes(42,seasons,date(2026,12,12),date(2026,12,13))
        self.assertEqual([r["episode"] for r in rows],list(range(1,10)))
    def test_popularity_order(self):
        entries={"a":{"title":"A","popularity":1},"b":{"title":"B","popularity":100},"c":{"title":"C","popularity":25},"d":{"title":"D"}}
        self.assertEqual(rank_sids(entries,["a","d","b","c","b"]),["b","c","a","d"])

class AsyncTests(unittest.IsolatedAsyncioTestCase):
    def context(self,settings=None,col=None):
        settings=settings or {"series_digest_enabled":True,"series_digest_channel":-100,"series_digest_last_cutoff":1}
        col=col or MemoryCollection()
        return N(store=N(db={"series_digest_control":col},settings=AsyncMock(return_value=settings)),settings=AsyncMock(return_value=settings)),col
    async def test_duplicate_publication_restart_and_early_manual(self):
        ctx,col=self.context(); send=AsyncMock(return_value=(True,"ok"))
        draft={"mode":"new","since":1,"until":2,"order":["a"]}
        self.assertTrue((await publish(ctx,None,draft,send,now(11)))[0])
        restarted,_=self.context(col=col)
        self.assertFalse((await publish(restarted,None,draft,send,now(13)))[0])
        send.assert_awaited_once()
        self.assertEqual(col.docs["publish:2026-12-12"]["status"],"sent")
    async def test_uncertain_send_is_held(self):
        ctx,col=self.context(); send=AsyncMock(return_value=(False,"unknown delivery"))
        draft={"mode":"new","since":1,"until":2,"order":["a"]}
        self.assertFalse((await publish(ctx,None,draft,send,now(13)))[0])
        self.assertEqual(col.docs["publish:2026-12-12"]["status"],"review")
        self.assertFalse((await publish(ctx,None,draft,send,now(14)))[0])
        send.assert_awaited_once()
    async def test_stale_preview_not_published(self):
        ctx,col=self.context(); send=AsyncMock(return_value=(True,"ok"))
        self.assertFalse((await publish(ctx,None,{"mode":"new","since":0,"until":2,"order":["a"]},send,now(13)))[0])
        send.assert_not_awaited()
    async def test_deadline_revalidates_and_ranks_manual_overrides(self):
        ctx,col=self.context()
        col.docs["draft"]={"_id":"draft","since":1.0,"day":"2026-12-12","included":["a"],"excluded":["b"]}
        draft={"mode":"new","since":1,"until":now(13).timestamp(),"cap":2,"entries":{
            "a":{"title":"A","popularity":1},"b":{"title":"B","popularity":100},"c":{"title":"C","popularity":25}},"order":["b","c"]}
        with patch("series_handlers.build_digest_draft",AsyncMock(return_value=draft)) as build,patch("series_handlers.digest_publish",AsyncMock(return_value=(True,"ok"))) as send:
            await deadline_tick(ctx,None,now(12,59));build.assert_not_awaited()
            await deadline_tick(ctx,None,now(13))
            self.assertEqual(send.await_args.args[2]["order"],["c","a"])
            self.assertEqual(build.await_args.args[2],now(13).timestamp())
    async def test_older_or_unverified_production_not_assumed(self):
        from release_schedule import catalogue_status
        from datetime import timedelta
        d=(now(13).date()-timedelta(days=3)).isoformat()
        data={"shows":[{"tmdb":99,"title":"Unmapped","popularity":10,"episodes":[{"tmdb":99,"season":1,"episode":1,"air_date":d}]}]}
        ctx=N(series_catalog=N(get_show=AsyncMock(),show_files=AsyncMock()))
        with patch("series_metadata.registry",return_value={}):
            rows=await catalogue_status(ctx,data,now(13))
        self.assertEqual(rows[0]["status"],"identity_review")
        ctx.series_catalog.show_files.assert_not_awaited()
    async def test_discovery_provider_batches(self):
        class API:
            calls=0
            async def get(self,path,params=None):
                self.calls+=1
                if path.startswith("trending/"):return {"results":[{"id":42}]}
                if path=="search/tv":return {"results":[]}
                if path=="discover/tv":return {"results":[{"id":42,"popularity":12}],"total_pages":1}
                if path=="tv/42":return {"id":42,"name":"Example","popularity":12,"last_episode_to_air":{"season_number":2},"next_episode_to_air":{"season_number":2}}
                if path=="tv/42/season/2":return {"episodes":[{"air_date":"2026-12-12","season_number":2,"episode_number":n} for n in range(1,6)]}
                raise AssertionError(path)
        data=await discover(API(),now(13))
        self.assertEqual(len(data["shows"]),1)
        self.assertEqual(len(data["shows"][0]["episodes"]),5)
        self.assertEqual(data["shows"][0]["trending"],{"day":1,"week":1})

    async def test_digest_state_uses_one_physical_database(self):
        from multidb import FederatedDB
        from digest_v18 import collection
        primary={"series_digest_control":object()}
        secondary={"series_digest_control":object()}
        db=FederatedDB(primary,secondary)
        ctx=N(store=N(db=db))
        self.assertIs(collection(ctx),secondary["series_digest_control"])
        db.active="secondary"
        self.assertIs(collection(ctx),secondary["series_digest_control"])

    async def test_relevance_preserves_scripted_and_animation(self):
        from release_schedule import relevant
        self.assertFalse(relevant({"genre_ids":[10767]}))
        self.assertFalse(relevant({"genres":[{"id":10766}]}))
        self.assertTrue(relevant({"genre_ids":[16,18]}))
        self.assertFalse(relevant({"genre_ids":[18,10766]}))
        self.assertTrue(relevant({"genre_ids":[]}))

    async def test_local_and_external_claims_compete_on_same_collection(self):
        import asyncio
        ctx,col=self.context()
        external,_=self.context(col=col)
        started=asyncio.Event();finish=asyncio.Event()
        async def sender(*args):
            started.set()
            await finish.wait()
            return True,"ok"
        send=AsyncMock(side_effect=sender)
        draft={"mode":"new","since":1,"until":2,"order":["a"]}
        first=asyncio.create_task(publish(ctx,None,draft,send,now(13)))
        await started.wait()
        try:
            self.assertFalse((await publish(external,None,draft,send,now(13)))[0])
        finally:
            finish.set()
        self.assertTrue((await first)[0])
        send.assert_awaited_once()

    async def test_exception_after_claim_cannot_retry(self):
        ctx,col=self.context()
        send=AsyncMock(side_effect=RuntimeError("uncertain"))
        draft={"mode":"new","since":1,"until":2,"order":["a"]}
        self.assertFalse((await publish(ctx,None,draft,send,now(13)))[0])
        self.assertEqual(col.docs["publish:2026-12-12"]["status"],"review")
        self.assertFalse((await publish(ctx,None,draft,send,now(14)))[0])
        send.assert_awaited_once()

    async def test_external_token_must_match_deployed_bot(self):
        from tools.v18_digest_fallback import TelegramAPI
        client=TelegramAPI(None,"test-only")
        client.request=AsyncMock(return_value={"id":12,"is_bot":True,"username":"ExampleBot"})
        with self.assertRaises(RuntimeError):
            await client.verify({"bot_id":13})
        self.assertIsNone(client.me)
        await client.verify({"bot_id":12})
        self.assertEqual(client.me.username,"ExampleBot")
        client.request.assert_awaited_with("getMe",{})

    async def test_external_sender_uses_confirmed_receipt_and_no_retry(self):
        from tools.v18_digest_fallback import TelegramAPI
        client=TelegramAPI(None,"test-only")
        client.request=AsyncMock(return_value={"message_id":23})
        msg=await client.send_message(-100,"<b>Example</b>")
        self.assertEqual(msg.id,23)
        client.request.assert_awaited_once_with("sendMessage",{"chat_id":-100,"text":"<b>Example</b>","parse_mode":"HTML","link_preview_options":{"is_disabled":True}})
        client.request=AsyncMock(side_effect=RuntimeError("uncertain"))
        with self.assertRaises(RuntimeError):
            await client.send_message(-100,"Example")
        client.request.assert_awaited_once()

    async def test_schedule_binding_requires_unique_dated_catalogue_and_provider(self):
        from schedule_identity import candidate,exact_provider,binding_matches
        from series_catalog import show_id
        show={"title":"Example","tmdb":42,"first_air_date":"2020-01-01"}
        sid=show_id("Example",2020)
        doc={"_id":sid,"title":"Example","year":2020,"count":4}
        self.assertEqual(candidate(show,[doc],{}),doc)
        self.assertIsNone(candidate(show,[doc,dict(doc,year=None)],{}))
        self.assertIsNone(candidate(show,[dict(doc,year=None)],{}))
        self.assertIsNone(candidate(show,[doc],{sid:{"tmdb":43}}))
        b={"sid":sid,"title":"Example","year":2020,"tmdb":42}
        self.assertTrue(binding_matches(doc,b,42))
        self.assertFalse(binding_matches(dict(doc,year=2021),b,42))
        result={"id":42,"name":"Example","first_air_date":"2020-01-01"}
        api=N(get=AsyncMock(return_value={"results":[result],"total_pages":1}))
        self.assertTrue(await exact_provider(api,show))
        api.get.return_value={"results":[result,dict(result,id=43)],"total_pages":1}
        self.assertFalse(await exact_provider(api,show))
        api.get.return_value={"results":[result],"total_pages":4}
        self.assertFalse(await exact_provider(api,show))

    async def test_late_scheduled_episode_is_newsworthy_without_reannouncing_versions(self):
        from series_handlers import scheduled_digest_summary
        async def cursor(rows):
            for r in rows:yield r
        cat=N(files=N(find=lambda *a,**k:cursor([{"episodes":[6],"name":"Example S01E06.mkv","ext":"mkv"},{"episodes":[5],"name":"Example S01E05.srt","ext":"srt"}])))
        records=[N(season=1,kind="episode",special=False,episodes=[5,6,7]),N(season=2,kind="episode",special=False,episodes=[1])]
        summary=await scheduled_digest_summary(cat,"example",records,{(1,5),(1,6),(2,1)},1)
        self.assertIn("S01",summary)
        self.assertIn("05",summary)
        self.assertIn("S02",summary)
        self.assertNotIn("06",summary)
        self.assertNotIn("07",summary)
