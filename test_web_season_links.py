import unittest
from types import SimpleNamespace as N
from unittest.mock import AsyncMock,patch
import series_handlers as sh
from handlers import cmd_start,_joined

SID='abcdef123456'
TARGET='123456abcdef'

class WebSeasonLinks(unittest.IsolatedAsyncioTestCase):
    def test_wire_protocol(self):
        for choice,season,selection in [('720p',2,{'resolution':'720p'}),('4K',1,{'resolution':'4K'}),('unknown',0,{'resolution':'unknown'}),('all',2,{}),('e12',3,{'episode':12}),('e1225',0,{'episode':1225}),('all',2026,{})]:
            self.assertEqual(sh.parse_web_selection(f'ws_{SID}_{season}_{choice}'),(SID,{'season':season,**selection}))
        for invalid in ('ws_bad_1_all',f'ws_{SID}_-1_all',f'ws_{SID}_10000_all',f'ws_{SID}_1_e100000',f'ws_{SID}_1_720p_extra',f'ws_{SID}_1_x'):
            self.assertIsNone(sh.parse_web_selection(invalid))

    async def test_dispatch_season_quality_episode_and_alias(self):
        catalog=N(resolve_alias=AsyncMock(return_value=TARGET),get_show=AsyncMock(return_value={'title':'Example'}))
        ctx=N(ready=True,series_catalog=catalog)
        show=AsyncMock(return_value=None)
        with patch.object(sh,'_show_files',AsyncMock(return_value=[object()])) as files,patch.object(sh,'season_screen',AsyncMock(return_value=('Season',[]))) as season,patch.object(sh,'resolution_screen',AsyncMock(return_value=('Quality',[]))) as quality,patch.object(sh,'episode_screen',AsyncMock(return_value=('Episode',[]))) as episode:
            await sh.open_show_by_id(ctx,show,1,SID,season=2)
            season.assert_awaited_once_with(ctx,TARGET,2,uid=1)
            await sh.open_show_by_id(ctx,show,1,SID,season=2,resolution='720p')
            quality.assert_awaited_once_with(ctx,TARGET,2,'720p')
            await sh.open_show_by_id(ctx,show,1,SID,season=0,episode=12)
            episode.assert_awaited_once_with(ctx,TARGET,0,12,strict_season=True)
            self.assertEqual(files.await_args.args,(ctx,TARGET,0))
        catalog.resolve_alias.assert_awaited()

    async def test_stale_link_does_not_open_another_season(self):
        ctx=N(ready=True,series_catalog=N(resolve_alias=AsyncMock(return_value=TARGET),get_show=AsyncMock(return_value={'title':'Example'})))
        show=AsyncMock(return_value=None)
        with patch.object(sh,'_show_files',AsyncMock(return_value=[])),patch.object(sh,'season_screen',AsyncMock()) as season,patch.object(sh,'episode_screen',AsyncMock()) as episode:
            await sh.open_show_by_id(ctx,show,1,SID,season=8,episode=2)
            season.assert_not_awaited();episode.assert_not_awaited()
            self.assertIn('no longer indexed',show.await_args.args[0])
            self.assertEqual(show.await_args.args[1][0][0].data,f'ss:show:{TARGET}')

    async def test_absolute_alias_and_mixed_season(self):
        for numbered,loose,expected in [([],True,0),([1,2],True,1)]:
            cat=N(season_info=AsyncMock(return_value=(numbered,loose)),show_files=AsyncMock(return_value=[]))
            ctx=N(series_catalog=cat)
            await sh._show_files(ctx,SID,1)
            cat.show_files.assert_awaited_once_with(SID,expected)
        cat=N(show_files=AsyncMock(return_value=[]))
        await sh._show_files(N(series_catalog=cat),SID,0)
        cat.show_files.assert_awaited_once_with(SID,0)

    async def test_start_preserves_selection_through_join(self):
        ctx=N(banned=set(),track_user=AsyncMock(),series_catalog=N())
        msg=N(from_user=N(id=1),command=['start',f'ws_{SID}_2_e12'],reply_text=AsyncMock())
        show=AsyncMock()
        action={'type':'series_show','sid':SID,'web_selection':{'season':2,'episode':12}}
        with patch('handlers.reply_to',return_value=show),patch('handlers.require_join',AsyncMock(return_value=True)) as gate,patch.object(sh,'open_show_by_id',AsyncMock()) as opened:
            await cmd_start(ctx,N(),msg)
            self.assertEqual(gate.await_args.args[-1],action)
            opened.assert_not_awaited()
            gate.return_value=False
            await cmd_start(ctx,N(),msg)
            opened.assert_awaited_once_with(ctx,show,1,SID,season=2,episode=12)
        ctx.pending={1:dict(action,missing=set())};ctx.get_pending=lambda uid:ctx.pending.get(uid)
        cb=N(from_user=N(id=1),message=msg,answer=AsyncMock())
        with patch('handlers.missing_channels',AsyncMock(return_value=[])),patch('handlers.edit_of',return_value=show),patch.object(sh,'open_show_by_id',AsyncMock()) as opened:
            await _joined(ctx,N(),cb)
            opened.assert_awaited_once_with(ctx,show,1,SID,season=2,episode=12)
            self.assertNotIn(1,ctx.pending)

if __name__=='__main__':unittest.main()
