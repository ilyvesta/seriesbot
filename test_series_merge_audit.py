import unittest
from fragment_repair import digest
from tools.series_merge_audit import baseline,classify,contains

class MergeAuditTest(unittest.TestCase):
    def test_episode_title(self):
        b={'show':'Homer The Father','name':'S22E12.Homer The Father.avi','season':22,'episodes':[12],'kind':'episode','ext':'AVI'}
        self.assertEqual(classify(b,{'show':'The Simpsons','year':None},{}),('episode_metadata_needed','Homer The Father'))
    def test_resolution_not_title(self):
        b={'show':'END MoonShine 2021 540','name':'@Adrama_Lovers-EP16.END.MoonShine.2021.540.x264.HDTV.mkv','season':0,'episodes':[16],'kind':'episode','ext':'MKV'}
        self.assertEqual(classify(b,{'show':'MoonShine 2021 540','year':None},{}),('suspicious_destination_title',None))
    def test_literal_not_substring(self):
        self.assertFalse(contains('Sandman S01E01','And'))
    def test_cdl_restoration(self):
        b={'_id':'test','sid':'original','show':'Original','year':None,'name':'CDL-S1E2 Original.mkv','season':1,'episodes':[2],'kind':'episode','ext':'MKV'}
        a={'sid':'cdl','show':'CDL','year':None,'dupe_key':'key'}
        j={'status':'complete','group':{'source_sid':'original'},'source_show':{'_id':'original','title':'Original'}}
        r={'before':b,'after_fields':a,'before_sha256':digest(b)}
        self.assertEqual(baseline(j,r,[b]),'cdl_restored')
        compacted={**b,'caption':'','special':False,'absolute':False}
        self.assertEqual(baseline(j,r,[compacted]),'cdl_restored')
        self.assertEqual(baseline(j,r,[{**b,'episodes':[3]}]),'number_changed')
        self.assertEqual(baseline(j,r,[]),'missing_or_duplicate_physical_file')
