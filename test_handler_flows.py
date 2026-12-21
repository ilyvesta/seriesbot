import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,patch
from series_handlers import _missing_series
from series_metadata import decorate
class HandlerFlows(unittest.IsolatedAsyncioTestCase):
    async def test_series_miss_is_bound_to_message_and_owner(self):
        counts={}
        def add(k,n=1):counts[k]=counts.get(k,0)+n
        ctx=N(stats=N(add=add),settings=AsyncMock(return_value={"group_miss_mode":"smart"}),store=N(add_miss=AsyncMock()),series_sessions={},watch=lambda *a:None)
        show=AsyncMock(return_value=N(chat=N(id=-1),id=2,photo=None))
        with patch("series_handlers._result_ttl",AsyncMock(return_value=7)):
            await _missing_series(ctx,show,1,"thank you","thank you",True)
            show.assert_not_awaited()
            await _missing_series(ctx,show,1,"Example S01E07","Example S01E07",True)
            show.assert_awaited_once()
        self.assertEqual(ctx.series_sessions[(-1,2)]["request"],"Example S01E07")
        self.assertEqual(ctx.series_sessions[(-1,2)]["owner"],1)
        self.assertEqual(counts["group_ignored_miss"],1)
    async def test_group_images_do_not_change_private_cards(self):
        settings={"group_metadata_enabled":True,"group_images_enabled":False,"private_image_style":"banner"}
        ctx=N(settings=AsyncMock(return_value=settings),series_catalog=N(get_show=AsyncMock(return_value={}),user_stats_col=N(find_one=AsyncMock(return_value={}))))
        row={"title":"Example","year":2025,"premiere_year":2025,"poster":"/p.jpg","tmdb":7,"overview":"Plot"}
        with patch("series_metadata.match",return_value=row),patch("artwork.registry",return_value={"id":{"tmdb":7,"backdrop":"/b.jpg"}}):
            private,_=await decorate(ctx,"id",1,"Example",[],False)
            group,_=await decorate(ctx,"id",1,"Example",[],True)
            self.assertTrue(private.poster.endswith("/w780/b.jpg"))
            self.assertIsNone(group.poster)
            self.assertIn("Plot",group)
            settings["group_metadata_enabled"]=False
            group,_=await decorate(ctx,"id",1,"Example",[],True)
            self.assertEqual(group,"Example")

    async def test_quality_navigation_keeps_same_photo_and_message(self):
        from handlers import edit_of
        from series_handlers import _card_edit_intent
        from series_metadata import SeriesCard
        state={"series_card":True,"card_sid":"same","card_photo":"https://example.test/banner.jpg"}
        msg=N(photo=N(file_id="cached"),chat=N(id=-1,type=None),id=12,
              edit_caption=AsyncMock(),edit_media=AsyncMock(),delete=AsyncMock(),reply_text=AsyncMock())
        msg.edit_caption.return_value=msg
        for head,arg,text in (
            ("res","same:1:720p","Choose an episode"),
            ("respage","same:1:720p:20","More episodes"),
            ("season","same:1",SeriesCard("Choose a resolution",state["card_photo"],"same")),
        ):
            keep=_card_edit_intent(state,head,arg,text,msg.photo)
            self.assertTrue(keep)
            sent=await edit_of(msg,keep_photo=keep)(text,[])
            self.assertEqual(sent.id,12)
        self.assertEqual(msg.edit_caption.await_count,3)
        msg.edit_media.assert_not_awaited()
        msg.delete.assert_not_awaited()
        msg.reply_text.assert_not_awaited()
        self.assertFalse(_card_edit_intent(state,"backresults","","Results",msg.photo))
        self.assertFalse(_card_edit_intent(state,"res","other:1:720p","Different title",msg.photo))
        self.assertFalse(_card_edit_intent(state,"season","same:1",SeriesCard("Text only",None,"same"),msg.photo))
        self.assertFalse(_card_edit_intent(state,"show","other",SeriesCard("Different",state["card_photo"],"other"),msg.photo))

    async def test_banner_round_trip_uses_real_callbacks_in_group_and_private(self):
        from series_handlers import callback
        from series_metadata import SeriesCard
        from handlers import _supporter_show
        for group in (False,True):
            sid="same"; photo="https://example.test/banner.jpg"
            cid=-1 if group else 1
            state={"series_card":True,"card_sid":sid,"card_photo":photo,"origin":"direct","owner":1,"group":group}
            msg=N(chat=N(id=cid,type="supergroup" if group else "private"),id=12,photo=N(file_id="cached"),caption="Title",edit_caption=AsyncMock(),edit_media=AsyncMock(),delete=AsyncMock(),reply_text=AsyncMock())
            msg.edit_caption.return_value=msg
            ctx=N(series_sessions={(cid,12):state},expiry={},watch=lambda *a:None,is_admin=lambda uid:False,settings=AsyncMock(return_value={}))
            cb=N(message=msg,from_user=N(id=1),answer=AsyncMock())
            client=N()
            with patch("series_handlers._result_ttl",AsyncMock(return_value=7)),patch("series_handlers.resolution_screen",AsyncMock(return_value=("Episode files",[]))),patch("series_handlers.season_screen",AsyncMock(return_value=(SeriesCard("Quality selection",photo,sid),[]))),patch("series_handlers.episode_screen",AsyncMock(return_value=("Episode versions",[]))):
                for head,arg in (("res","same:1:720p"),("respage","same:1:720p:20"),("ep","same:1:2"),("season","same:1"),("res","same:1:1080p"),("season","same:1")):
                    self.assertTrue(await callback(ctx,client,cb,head,arg))
                    self.assertEqual(list(ctx.series_sessions),[(cid,12)])
                    self.assertEqual(state["card_sid"],sid)
                self.assertEqual(msg.edit_caption.await_count,6)
                msg.edit_media.assert_not_awaited()
                msg.delete.assert_not_awaited()
                msg.reply_text.assert_not_awaited()
            show=AsyncMock(return_value=msg)
            await _supporter_show(show,"Supporter")(SeriesCard("A show",photo,sid),[])
            text=show.await_args.args[0]
            self.assertEqual(text.sid,sid)
            self.assertEqual(text.poster,photo)

    async def test_optional_search_reactions(self):
        from search_experience import result,_recent
        _recent.clear()
        counts={}
        def add(k,n=1):counts[k]=counts.get(k,0)+n
        settings={"group_reactions":True,"private_reactions":True}
        ctx=N(stats=N(add=add),settings=AsyncMock(return_value=settings))
        for group,found,expected in ((True,True,"👍"),(True,False,"👀"),(False,True,"👍"),(False,False,None)):
            message=N(chat=N(id=-5 if group else 5),id=len(_recent)+1,react=AsyncMock(return_value=True))
            show=N(source_message=message,movie_message=message)
            sent=N(photo=None)
            await result(ctx,show,sent,group,found)
            if expected:
                message.react.assert_awaited_once_with(expected)
                await result(ctx,show,sent,group,found)
                self.assertEqual(message.react.await_count,1)
            else:message.react.assert_not_awaited()
        settings["group_reactions"]=False
        msg=N(chat=N(id=-9),id=90,react=AsyncMock())
        await result(ctx,N(source_message=msg),N(photo=None),True,True)
        msg.react.assert_not_awaited()
        self.assertEqual(counts["reaction_sent"],3)
        _recent.clear()

    async def test_retired_progress_features_do_not_read_or_write_progress(self):
        from series_handlers import show_screen,season_screen,deliver_file,callback
        from ui import home_screen
        _,home=home_screen({},"User",2)
        self.assertNotIn("ss:discover:activity",[b.data for row in home for b in row])
        self.assertIn("ml",[b.data for row in home for b in row])
        fs=[N(show="Example",year=2024,season=1,kind="episode",episodes=[1],ext="mkv",resolution=q,special=False) for q in ("720p","1080p")]
        other=N(show="Example",year=2024,season=2,kind="episode",episodes=[1],ext="mkv",resolution="720p",special=False)
        cat=N(show_movies=AsyncMock(return_value=[]),watchlist=AsyncMock(return_value=[]),get_progress=AsyncMock(side_effect=AssertionError("Progress read")),save_progress=AsyncMock(side_effect=AssertionError("Progress write")),bump_hit=AsyncMock(),bump_user_stat=AsyncMock())
        ctx=N(series_catalog=cat,is_admin=lambda u:False,settings=AsyncMock(return_value={}),stats=N(add=lambda *a:None),series_sessions={},expiry={},watch=lambda *a:None)
        with patch("series_handlers._show_files",AsyncMock(side_effect=lambda c,sid,season=None:fs if season is not None else fs+[other])),patch("series_handlers._show_seasons",AsyncMock(return_value=[1,2])),patch("series_metadata.decorate",AsyncMock(side_effect=lambda c,sid,uid,t,r,g=False:(t,r))):
            for _,rows in (await show_screen(ctx,"example",uid=1),await season_screen(ctx,"example",1,uid=1)):
                self.assertFalse(any((b.data or "").startswith("ss:continue:") for row in rows for b in row))
                self.assertIn("ss:save:example",[b.data for row in rows for b in row])
            with patch("series_handlers._show_files",AsyncMock(return_value=fs[:1])),patch("series_handlers.resolution_screen",AsyncMock(return_value=("Episodes",[]))):
                _,rows=await season_screen(ctx,"example",1,uid=1)
                self.assertIn("ss:save:example",[b.data for row in rows for b in row])
        f=N(name="Example S01E01.mkv",caption="",show="Example",sid="example",uid="file",channel=-1001,message_id=1,episodes=[1],season=1,resolution="720p",tags=[],languages=[])
        cat.remember_media_id=AsyncMock()
        client=N(copy_message=AsyncMock(return_value=N(id=12)),get_messages=AsyncMock(return_value=N(document=N(file_unique_id="file",file_id="reusable"))))
        self.assertTrue(await deliver_file(ctx,client,1,f))
        cat.remember_media_id.assert_awaited_once_with("file","reusable")
        cat.get_progress.assert_not_awaited()
        cat.save_progress.assert_not_awaited()
        cat.bump_user_stat.assert_awaited_once_with(1,"downloads")
        cb=N(message=N(chat=N(id=1,type="private"),id=20,photo=None),from_user=N(id=1),answer=AsyncMock())
        self.assertTrue(await callback(ctx,client,cb,"continue","example"))
        self.assertTrue(await callback(ctx,client,cb,"discover","activity"))
        self.assertEqual(cb.answer.await_count,2)

    async def test_quality_navigation_recovers_evicted_banner_context(self):
        from series_handlers import callback
        from series_metadata import SeriesCard
        from pyrogram.enums import ChatType
        from ui import Btn
        sid="0123456789ab"; photo="https://example.test/banner.jpg"
        for group in (False,True):
            cid=-1 if group else 1
            msg=N(chat=N(id=cid,type=ChatType.SUPERGROUP if group else ChatType.PRIVATE),
                  id=12,photo=N(file_id="cached"),caption="⭐ Supporter · Example\n\nTitle",
                  reply_markup=N(inline_keyboard=[[N(callback_data=f"ss:res:{sid}:1:720p")]]),
                  edit_caption=AsyncMock(),edit_media=AsyncMock(),delete=AsyncMock(),reply_text=AsyncMock())
            msg.edit_caption.return_value=msg
            ctx=N(series_sessions={},expiry={},watch=lambda *a:None,is_admin=lambda uid:False,
                  settings=AsyncMock(return_value={}))
            cb=N(message=msg,from_user=N(id=1),answer=AsyncMock())
            rows=[[Btn("Episode", "ss:file:example"),Btn("Back",f"ss:season:{sid}:1")]]
            with patch("series_handlers._result_ttl",AsyncMock(return_value=7)),patch("series_handlers.resolution_screen",AsyncMock(return_value=("Episode files",rows))),patch("series_handlers.season_screen",AsyncMock(return_value=(SeriesCard("Quality selection",photo,sid),rows))):
                self.assertTrue(await callback(ctx,N(),cb,"res",f"{sid}:1:720p"))
                state=ctx.series_sessions[(cid,12)]
                self.assertEqual(state["card_sid"],sid)
                self.assertEqual(state["owner"],None if group else 1)
                self.assertTrue(await callback(ctx,N(),cb,"season",f"{sid}:1"))
            self.assertEqual(msg.edit_caption.await_count,2)
            msg.edit_media.assert_not_awaited()
            msg.delete.assert_not_awaited()
            msg.reply_text.assert_not_awaited()

    async def test_caption_only_navigation_never_replaces_oversized_photo(self):
        from handlers import edit_of,_plain
        from series_metadata import SeriesCard
        from pyrogram.enums import ChatType
        from ui import Btn
        msg=N(photo=N(file_id="cached"),chat=N(id=-1,type=ChatType.SUPERGROUP),id=12,
              caption="⭐ Supporter · Example\n\nTitle",edit_caption=AsyncMock(),
              edit_media=AsyncMock(),delete=AsyncMock(),reply_text=AsyncMock())
        msg.edit_caption.return_value=msg
        rows=[[Btn("Episode","ss:file:example")],[Btn("Back","ss:season:0123456789ab:1")]]
        text=SeriesCard("<b>Episode files</b> "+"🎬 &amp; "*200,"https://example.test/banner.jpg","0123456789ab")
        self.assertIs(await edit_of(msg,keep_photo=True)(text,rows),msg)
        args=msg.edit_caption.await_args
        self.assertLessEqual(len(_plain(args.args[0]).encode("utf-16-le"))//2,950)
        self.assertIn("Supporter",_plain(args.args[0]))
        self.assertEqual(len(args.kwargs["reply_markup"].inline_keyboard),2)
        msg.edit_media.assert_not_awaited()
        msg.delete.assert_not_awaited()
        msg.reply_text.assert_not_awaited()

    async def test_keyboard_recovery_does_not_inherit_unrelated_artwork(self):
        from series_handlers import _recover_card_state,_card_edit_intent
        from series_metadata import SeriesCard
        sid="0123456789ab"; other="abcdef012345"
        msg=N(photo=N(file_id="cached"),reply_markup=N(inline_keyboard=[[N(callback_data=f"ss:show:{sid}"),N(callback_data=f"ss:show:{other}")]]))
        self.assertIsNone(_recover_card_state(None,msg,"show",sid))
        msg.reply_markup=N(inline_keyboard=[[N(callback_data=f"ss:res:{sid}:1:720p"),N(callback_data=f"ss:res:{other}:1:720p")]])
        self.assertIsNone(_recover_card_state(None,msg,"res",f"{sid}:1:720p"))
        state={"series_card":True,"card_sid":sid,"card_photo":"cached"}
        self.assertFalse(_card_edit_intent(state,"season",f"{sid}:1",SeriesCard("Hidden",None,sid),msg.photo))
        self.assertFalse(_card_edit_intent(state,"show",other,SeriesCard("Other","image",other),msg.photo))

class DigestAliasTests(unittest.IsolatedAsyncioTestCase):
    async def test_digest_and_seriesdigest_share_admin_panel(self):
        from handlers import ADMIN_CMDS,on_admin_cmd
        self.assertIn('digest',ADMIN_CMDS)
        self.assertIn('seriesdigest',ADMIN_CMDS)
        for cmd in ('digest','seriesdigest'):
            ctx=N(is_admin=lambda uid:uid==1,settings=AsyncMock(return_value={}))
            msg=N(command=[cmd],from_user=N(id=1),reply_text=AsyncMock())
            with patch('ui.series_digest_settings_screen',return_value=('Digest control panel',[])):
                await on_admin_cmd(ctx,None,msg)
                msg.reply_text.assert_awaited_once()
                self.assertEqual(msg.reply_text.await_args.args[0],'Digest control panel')
        ctx=N(is_admin=lambda uid:False,settings=AsyncMock())
        msg=N(command=['digest'],from_user=N(id=2),reply_text=AsyncMock())
        await on_admin_cmd(ctx,None,msg)
        msg.reply_text.assert_not_awaited()
        ctx.settings.assert_not_awaited()
