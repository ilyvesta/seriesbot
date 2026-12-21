import asyncio,unittest
from types import SimpleNamespace
from unittest.mock import patch,AsyncMock
from mst3k_repair import build_group,evidence,TARGET,TITLE,fingerprint
from fragment_repair import preview,apply,STATE,after_doc
from series_catalog import show_id,SeriesFile
from test_fragment_repair import FakeCat

def fixture():
    source={'_id':show_id(TITLE,1978),'title':TITLE,'year':1978,'count':1}
    target={'_id':TARGET,'title':TITLE,'year':None,'count':2}
    row=SeriesFile('file1',source['_id'],TITLE,1978,'episode',7,(6,),False,'Laserblast (1978)',1,1,100,'MST3K S07E06 Laserblast (1978).mp4',ext='MP4',tg_file_id='reusable').as_doc()
    return source,target,row

class Evidence(unittest.TestCase):
    def test_exact_feature_year(self):
        source,target,row=fixture()
        g,why=build_group(source,target,[row],{})
        self.assertIsNone(why)
        self.assertEqual(g['rows'][0]['after_fields']['sid'],TARGET)
        after=after_doc(g['rows'][0])
        self.assertEqual(after['tg_file_id'],'reusable')
        self.assertEqual(after['episodes'],[6])
        self.assertIsNone(after['year'])
    def test_foreign_disagreement(self):
        source,target,row=fixture()
        for fields in ({'name':'MST3K The Return S07E06 Laserblast (1978).mp4'},{'episodes':[7]},{'year':1988},{'caption':'MST3K S07E07 Laserblast (1978).mp4'},{'adopted':True},{'ext':'srt'}):
            self.assertIsNotNone(evidence(dict(row,**fields),{}),fields)
        self.assertIsNotNone(build_group(dict(source,count=2),target,[row],{})[1])

class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        source,target,row=fixture()
        self.g,_=build_group(source,target,[row],{})
        self.cat=FakeCat(self.g)
        for i in ('existing1','existing2'):self.cat.files.docs[i].update({'ext':'MP4','kind':'episode'})
        self.ctx=SimpleNamespace(series_catalog=self.cat,settings=AsyncMock(return_value={}),maintenance_stop=asyncio.Event())
        self.p1=patch('fragment_repair.snapshot',new=AsyncMock(return_value=([],{},{},{},set())))
        self.p1.start();self.addCleanup(self.p1.stop)
    async def test_preview_then_resume(self):
        p=await preview(self.ctx,kind='mst3k')
        self.assertEqual(p['planned'],1)
        self.assertEqual(p['registry'],fingerprint([self.g]))
        self.assertEqual(self.cat.files.docs['file1'],self.g['rows'][0]['before'])
        with self.assertRaises(ValueError):await apply(self.ctx,'bad',kind='mst3k')
        self.cat.fail_recount=True
        with self.assertRaises(RuntimeError):await apply(self.ctx,p['token'],kind='mst3k')
        self.assertTrue(self.cat.maintenance_state.docs[STATE]['pending'])
        p=await apply(self.ctx,resume=True,kind='mst3k')
        self.assertEqual((p['applied'],p['held'],p['status']),(1,0,'complete'))
        self.assertEqual(self.cat.files.docs['file1']['tg_file_id'],'reusable')
    async def test_changed_caption_held(self):
        p=await preview(self.ctx,kind='mst3k')
        self.cat.files.docs['file1']['caption']='MST3K S05E01 Other (1978).mp4'
        p=await apply(self.ctx,p['token'],kind='mst3k')
        self.assertEqual((p['applied'],p['held']),(0,1))
