import asyncio,copy,unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from fragment_repair import preview,apply,STATE,after_doc
from group_repair import build_group,split_batches,MAX_BATCH_FILES,MAX_BATCH_GROUPS,fingerprint
from series_group_evidence import entry,manifest,validate_manifest,digest
from series_catalog import SeriesFile,show_id
from test_fragment_repair import FakeCat

def fixture():
    title='The Example Show';wrong='Misparsed Episode Title'
    source={'_id':show_id(wrong),'title':wrong,'year':None,'count':1}
    target={'_id':show_id(title),'title':title,'year':None,'count':2}
    row=SeriesFile('file1',source['_id'],wrong,None,'episode',1,(2,),False,'',1,1,100,'The.Example.Show.S01E02.720p.WEB-DL.mkv',ext='MKV',tg_file_id='reusable').as_doc()
    return source,target,row,entry(source,target,[row])

class Evidence(unittest.TestCase):
    def test_manifest_validation(self):
        s,t,d,item=fixture();obj=manifest([item])
        self.assertEqual(validate_manifest(obj),[item])
        for bad in [dict(item,count=51),dict(item,target=item['source']),dict(item,evidence='bad'),dict(item,filename='private')]:
            with self.assertRaises(ValueError):validate_manifest(manifest([bad]))
        with self.assertRaises(ValueError):validate_manifest(manifest([item,item]))
    def test_exact_mapping_and_evidence_changes(self):
        s,t,d,e=fixture()
        g,why=build_group(e,s,t,[d],{})
        self.assertIsNone(why);a=after_doc(g['rows'][0]);self.assertEqual(a['tg_file_id'],'reusable')
        self.assertEqual(a['episodes'],[2]);self.assertEqual(a['season'],1)
        self.assertEqual(set(k for k in a if a[k]!=d.get(k)),{'sid','show','dupe_key'})
        for change in [{'name':'Other S01E02.mkv'},{'episodes':[3]},{'caption':'Other S01E02.mkv'},{'special':True}]:
            changed=dict(d,**change)
            self.assertIsNotNone(build_group(e,s,t,[changed],{})[1])
            self.assertIsNotNone(build_group(entry(s,t,[changed]),s,t,[changed],{})[1])
        self.assertIsNotNone(build_group(e,dict(s,count=2),t,[d],{})[1])
    def test_batches_no_chains_or_dropped_groups(self):
        entries=[{'source':f'{i:012x}','count':i%50+1} for i in range(576)]
        batches=split_batches(entries)
        self.assertEqual([r for b in batches for r in b],entries)
        self.assertTrue(all(sum(r['count'] for r in b)<=MAX_BATCH_FILES and len(b)<=MAX_BATCH_GROUPS for b in batches))

class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        s,t,d,self.e=fixture();self.g,_=build_group(self.e,s,t,[d],{})
        self.cat=FakeCat(self.g)
        for i,num in [('existing1',4),('existing2',5)]:
            self.cat.files.docs[i]=SeriesFile(i,t['_id'],t['title'],None,'episode',1,(num,),False,'',1,num,100,f'The.Example.Show.S01E{num:02d}.mkv',ext='MKV').as_doc()
        self.ctx=SimpleNamespace(series_catalog=self.cat,settings=AsyncMock(return_value={}),maintenance_stop=asyncio.Event())
        self.mhash=digest(manifest([self.e]))
        self.p1=patch('group_repair.load_manifest',return_value=([self.e],self.mhash));self.p1.start();self.addCleanup(self.p1.stop)
        self.p2=patch('fragment_repair.snapshot',new=AsyncMock(return_value=([],{},{},{},set())));self.p2.start();self.addCleanup(self.p2.stop)
    async def test_exact_preview_and_apply(self):
        p=await preview(self.ctx,kind='groups')
        self.assertEqual((p['planned'],p['batch'],p['batches']),(1,1,1))
        self.assertEqual(p['registry'],fingerprint([self.g],1,self.mhash))
        self.assertEqual(self.cat.files.docs['file1'],self.g['rows'][0]['before'])
        with self.assertRaises(ValueError):await apply(self.ctx,'wrong',kind='groups')
        p=await apply(self.ctx,p['token'],kind='groups')
        self.assertEqual((p['applied'],p['held'],p['status']),(1,0,'complete'))
        self.assertEqual(self.cat.files.docs['file1']['tg_file_id'],'reusable')
        p=await preview(self.ctx,kind='groups')
        self.assertEqual(p['planned'],0)
        self.assertEqual(p['preview_held'],{'source no longer present':1})
    async def test_resume_after_recount_interruption(self):
        p=await preview(self.ctx,kind='groups');self.cat.fail_recount=True
        with self.assertRaises(RuntimeError):await apply(self.ctx,p['token'],kind='groups')
        self.assertTrue(self.cat.maintenance_state.docs[STATE]['pending'])
        p=await apply(self.ctx,resume=True,kind='groups')
        self.assertEqual((p['applied'],p['held'],p['status']),(1,0,'complete'))
    async def test_changed_caption_after_preview(self):
        p=await preview(self.ctx,kind='groups')
        self.cat.files.docs['file1']['caption']='Other S01E02.mkv'
        p=await apply(self.ctx,p['token'],kind='groups')
        self.assertEqual((p['applied'],p['held']),(0,1))
    async def test_changed_caption_before_preview(self):
        self.cat.files.docs['file1']['caption']='Unreviewed caption'
        p=await preview(self.ctx,kind='groups')
        self.assertEqual(p['planned'],0);self.assertEqual(p['preview_held'],{'audit evidence changed':1})
    async def test_unsafe_destination(self):
        self.cat.files.docs['existing2']['name']='Other S01E05.mkv'
        p=await preview(self.ctx,kind='groups')
        self.assertEqual(p['planned'],0);self.assertEqual(p['preview_held'],{'existing destination video evidence':1})
    async def test_user_reference(self):
        self.cat.watch.docs['u']={'_id':'u','sids':[self.e['source']]}
        p=await preview(self.ctx,kind='groups')
        self.assertEqual(p['planned'],0);self.assertEqual(p['preview_held'],{'user reference':1})
    async def test_registry_changed_after_preview(self):
        p=await preview(self.ctx,kind='groups')
        self.cat.maintenance_state.docs[STATE]['frozen_groups'][0]['evidence']['count']=2
        with self.assertRaises(ValueError):await apply(self.ctx,p['token'],kind='groups')
    async def test_pending_plan_blocks_new_preview(self):
        p=await preview(self.ctx,kind='groups')
        with self.assertRaises(ValueError):await preview(self.ctx,kind='groups')
        self.assertEqual(self.cat.maintenance_state.docs[STATE]['token'],p['token'])
