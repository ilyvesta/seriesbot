import asyncio
import time
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, patch

import anime
from anime_details import plain_caption

SID="123456abcdef"
KEY="123456abcdef123456abcdef"
URL="https://t.me/testbot?start=episode"
CFG={"enabled":True,"channel":-100123,"auto_publish":True,"auto_update":True,"auto_since":1}

def context():
    records=N(update_one=AsyncMock(return_value=N(matched_count=1,upserted_id="x")))
    @asynccontextmanager
    async def reserve(): yield
    return N(anime_lock=asyncio.Lock(),anime_sending=set(),
             series_catalog=N(maintenance_state=records,_catalogue_write=reserve),
             settings=AsyncMock(return_value={"anime_announcements":{SID:CFG}}),bot_username="testbot"),records

def pending():
    return {"_id":"anime:"+KEY,"sid":SID,"season":1,"episode":11,"channel":CFG["channel"],
            "status":"pending","revision":0,"created":2,"auto_due":3}

def published(kind="photo"):
    return {**pending(),"status":"sent","message_id":99,"published_kind":kind,
            "published_plain":"Old caption","published_url":URL,"refresh_due":1}

class AnnouncementAutomation(unittest.IsolatedAsyncioTestCase):
    async def test_queue_due_only_for_new_live_candidate(self):
        ctx,coll=context()
        with patch("anime.get_candidate",AsyncMock(return_value=None)),patch("anime.time.time",return_value=100):
            await anime._queue(ctx,SID,1,11,CFG,["480p"])
            data=coll.update_one.await_args.args[1]["$setOnInsert"]
            self.assertEqual(data["auto_due"],1900)
            await anime._queue(ctx,SID,1,12,CFG,["480p"],manual=True)
            self.assertNotIn("auto_due",coll.update_one.await_args.args[1]["$setOnInsert"])
            await anime._queue(ctx,SID,1,12,{**CFG,"auto_publish":False},["480p"])
            self.assertNotIn("auto_due",coll.update_one.await_args.args[1]["$setOnInsert"])
    async def test_late_variant_schedules_edit_not_new_send(self):
        ctx,coll=context()
        with patch("anime.get_candidate",AsyncMock(return_value=published())),patch("anime.time.time",return_value=100):
            key,created=await anime._queue(ctx,SID,1,11,CFG,["1080p"])
        self.assertFalse(created)
        self.assertEqual(coll.update_one.await_args.args[0]["status"],"sent")
        self.assertEqual(coll.update_one.await_args.args[1]["$set"],{"refresh_due":160})
    async def test_publish_claim_then_send_text_and_record_id(self):
        ctx,coll=context()
        client=N(send_message=AsyncMock(return_value=N(id=123)),send_photo=AsyncMock())
        cap="<b>Title</b>\nEpisode 11"
        with patch("anime.proposal",AsyncMock(return_value=(pending(),CFG,cap,URL,None,True,"token"))),patch("anime.validate_destination",AsyncMock()),patch("anime.verified_release",AsyncMock(return_value=True)):
            self.assertEqual(await anime.publish(ctx,client,KEY,"token",automatic=True),123)
        self.assertEqual(coll.update_one.await_args_list[0].args[1]["$set"]["status"],"review")
        self.assertEqual(coll.update_one.await_args_list[1].args[1]["$set"]["status"],"sent")
        self.assertEqual(coll.update_one.await_args_list[1].args[1]["$set"]["message_id"],123)
        self.assertEqual(coll.update_one.await_args_list[1].args[1]["$set"]["published_plain"],plain_caption(cap))
        client.send_message.assert_awaited_once()
        client.send_photo.assert_not_awaited()
    async def test_auto_hold_when_schedule_cannot_verify(self):
        ctx,coll=context()
        client=N(send_message=AsyncMock(),send_photo=AsyncMock())
        with patch("anime.proposal",AsyncMock(return_value=(pending(),CFG,"Title",URL,None,True,"token"))),patch("anime.validate_destination",AsyncMock()),patch("anime.verified_release",AsyncMock(return_value=False)):
            with self.assertRaises(ValueError): await anime.publish(ctx,client,KEY,"token",automatic=True)
        coll.update_one.assert_not_awaited()
        client.send_message.assert_not_awaited()
    async def test_late_quality_updates_original_photo_or_text(self):
        for kind in ("photo","text"):
            d=published(kind)
            ctx,coll=context()
            markup=N(inline_keyboard=[[N(url=URL)]])
            msg=N(caption="Old caption",text="Old caption",reply_markup=markup)
            client=N(get_messages=AsyncMock(return_value=msg),edit_message_caption=AsyncMock(),
                     edit_message_text=AsyncMock(),send_photo=AsyncMock(),send_message=AsyncMock())
            with patch("anime.get_candidate",AsyncMock(return_value=d)),patch("anime.proposal",AsyncMock(return_value=(d,CFG,"<b>Title</b>\n1080p",URL,None,True,"token"))),patch("anime.validate_destination",AsyncMock()):
                await anime.refresh_publication(ctx,client,KEY)
            edit=client.edit_message_caption if kind=="photo" else client.edit_message_text
            edit.assert_awaited_once()
            self.assertEqual(edit.await_args.args[:2],(CFG["channel"],99))
            client.send_photo.assert_not_awaited()
            client.send_message.assert_not_awaited()
            self.assertEqual(coll.update_one.await_args_list[0].args[1]["$set"]["published_plain"],"Title\n1080p")
    async def test_no_overwrite_of_human_edit(self):
        d=published()
        ctx,coll=context()
        client=N(get_messages=AsyncMock(return_value=N(caption="Human caption")),edit_message_caption=AsyncMock())
        with patch("anime.get_candidate",AsyncMock(return_value=d)),patch("anime.proposal",AsyncMock(return_value=(d,CFG,"New caption",URL,None,True,"token"))),patch("anime.validate_destination",AsyncMock()):
            await anime.refresh_publication(ctx,client,KEY)
        client.edit_message_caption.assert_not_awaited()
        self.assertIn("refresh_error",coll.update_one.await_args.args[1]["$set"])
    async def test_scheduler_does_not_run_while_in_maintenance(self):
        ctx,coll=context()
        ctx.ready=True; ctx.write_ok=True; ctx.maintenance="repair"
        with patch("anime.configs",AsyncMock()) as configs:
            await anime.automation_once(ctx,N())
            configs.assert_not_awaited()

if __name__=="__main__": unittest.main()
