import unittest
from ui import home_screen,help_screen,about_screen,credits_screen,donate_method_screen,stars_screen,survey_screen
from unittest.mock import AsyncMock,patch
from types import SimpleNamespace as N

class PublicCopy(unittest.TestCase):
    def test_home_and_credits(self):
        text,rows=home_screen({},'Sam',120,240,'SeriesBot')
        self.assertIn('120 series',text)
        self.assertIn('240 files',text)
        self.assertNotIn('indexed',text)
        self.assertEqual(rows[-1][0].data,'nav:credits')
        self.assertIn('themoviedb.org',credits_screen()[0])
    def test_help_correct_and_no_expiry_when_disabled(self):
        self.assertNotIn('profile',help_screen({})[0])
        self.assertNotIn('minutes',help_screen({})[0])
        self.assertIn('after 10 minutes',help_screen({'autodelete_min':10})[0])
        self.assertNotIn('database',about_screen({'autodelete_min':0},100)[0])
    def test_receipt_and_survey_controls(self):
        text,rows=donate_method_screen({'title':'Crypto','type':'crypto','details':'Network: BEP20'},0,123456)
        self.assertNotIn('123456',text)
        self.assertIn('permanent loss',text)
        self.assertEqual(rows[0][0].data,'dn:claimidx:0')
        self.assertNotIn('123456',stars_screen(123456)[0])
        for step in range(4):
            self.assertIn('Skip survey',[b.text for row in survey_screen(step)[1] for b in row])

class SeriesNavigation(unittest.IsolatedAsyncioTestCase):
    async def test_quality_gap_is_not_missing_episode(self):
        import series_handlers as sh
        f=N(uid='x',show='Example',episodes=(3,),resolution='720p',size=1073741824,message_id=1,indexed_at=1)
        with patch.object(sh,'_resolution_items',AsyncMock(return_value=([f],[],[3,4],{3:[f]}))):
            text,rows=await sh.missing_screen(N(),'abc',1,'1080p')
        self.assertIn('2 episodes not in this quality',text)
        self.assertIn('ss:file:x',[b.data for row in rows for b in row])
        self.assertIn('ss:reqep:abc:1:4',[b.data for row in rows for b in row])
        self.assertNotIn('ss:reqep:abc:1:3',[b.data for row in rows for b in row])
