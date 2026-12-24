import copy,unittest
from series_parse import parse_series,cdl_episode
from series_catalog import _parse_series_text,alias_title_is_safe,SeriesFile,show_id
from series_group_evidence import check_file
from tools.cdl_recovery import CDL,archive_valid,archived_move,restore_fields,digest

class ParserTests(unittest.TestCase):
    def test_title_after_marker(self):
        for title in ('My Dear Lady','Chef Hua','Season of Love','90\'s Beijing Fantasy','The Heaven Sword And Dragon Saber'):
            for p in (parse_series('CDL-E01 '+title+'.mp4'),_parse_series_text('CDL-E01 '+title+'.mp4',['CDL'])):
                self.assertEqual((p.kind,p.show,p.season,p.episodes),('episode',title,0,(1,)))
    def test_explicit_season_and_separator_variants(self):
        for name,title,season,e in [('CDL-S2E01 Well Intended Love.mp4','Well Intended Love',2,1),('CDL-E02 Men with Sword S1.mp4','Men with Sword',1,2),('CDL‐E14 All The Way To The Sun 2023.mp4','All The Way To The Sun',0,14),('CDL- E07 The Priceless.mp4','The Priceless',0,7),('CDL E08 The Priceless.mp4','The Priceless',0,8),('CDL-E49(END)Autumn Cicada.mp4','Autumn Cicada',0,49)]:
            p=parse_series(name);self.assertEqual((p.show,p.season,p.episodes),(title,season,(e,)))
        self.assertEqual(parse_series('CDL-S2E01 Show S1.mp4').kind,'none')
        self.assertEqual(parse_series('CDL‐E14 All The Way To The Sun 2023.mp4').year,2023)
    def test_does_not_guess(self):
        for n in ('CDL-E01.mp4','CDL-E01 E02 Other.mp4','CDL-E01 Show Special.mp4','CDL S01E01.mp4','CDL-E00 Show.mp4','CDL-E01 Show 720p.mp4'):
            self.assertNotEqual(parse_series(n).kind,'episode',n)
        self.assertEqual(parse_series('FBI S01E01.mp4').show,'FBI')
        self.assertFalse(alias_title_is_safe('CDL'))
        self.assertEqual(check_file({}, {}, {'title':'CDL'}, {}),'unsafe_uploader_destination')

def fixture():
    s={'_id':show_id('Chef Hua'),'title':'Chef Hua','year':None,'count':1}
    b=SeriesFile('file',s['_id'],s['title'],None,'episode',0,(1,),False,'',1,1,100,'CDL-E01 Chef Hua.mp4',ext='MP4',tg_file_id='original').as_doc()
    a=restore_fields(b,{'_id':CDL,'title':'CDL','year':None})
    row={'before':b,'before_sha256':digest(b),'after_fields':a}
    j={'_id':'fragment176:journal:example:'+s['_id'],'status':'complete','source_show':s,'group':{'source_sid':s['_id'],'rows':[row]}}
    return j,row,{**b,**a}

class JournalTests(unittest.TestCase):
    def test_restore_identity_only(self):
        j,r,live=fixture()
        live.update(tg_file_id='new',message_id=42,channel=12)
        m,why=archived_move(j,r,live)
        self.assertIsNone(why)
        restored={**live,**m['after']}
        self.assertEqual(restored['show'],'Chef Hua')
        self.assertEqual(restored['episodes'],[1])
        self.assertEqual(restored['tg_file_id'],'new')
        self.assertEqual(restored['message_id'],42)
        self.assertEqual(restored['channel'],12)
        self.assertEqual(archived_move(j,r,restored)[1],'already_restored')
    def test_snapshot_disagreement(self):
        for change in ({'episodes':[2]},{'name':'CDL-E01 Other.mp4'},{'manual_title':True},{'caption':'Other'}):
            j,r,live=fixture();live.update(change)
            self.assertEqual(archived_move(j,r,live)[1],'file_evidence_changed')
        j,r,live=fixture();live['sid']='not-cdl'
        self.assertEqual(archived_move(j,r,live)[1],'file_identity_changed')
    def test_wrong_archive_no_move(self):
        j,r,live=fixture();r['before_sha256']='wrong'
        self.assertFalse(archive_valid(j,r))
        self.assertEqual(archived_move(j,r,live)[1],'invalid_archive')
