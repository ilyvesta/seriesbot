import unittest
from types import SimpleNamespace as N
from media_audit import observe
from media_reference import selectable,configure_channel_range

class MediaAuditTests(unittest.TestCase):
    def test_exact_identity_and_missing_are_distinct_from_unknown(self):
        row={"_id":"uid","c":-1001,"m":12}
        self.assertIsNone(observe(row,None,"c","m"))
        self.assertIsNone(observe(row,N(id=13,empty=True),"c","m"))
        self.assertEqual(observe(row,N(id=12,empty=True),"c","m"),{"source_state":"missing"})
        m=N(id=12,chat=N(id=-1001),document=N(file_unique_id="uid",file_id="cached"))
        self.assertEqual(observe(row,m,"c","m"),{"source_state":"verified","tg_file_id":"cached"})
        m.has_protected_content=True
        self.assertEqual(observe(row,m,"c","m"),{"source_state":"verified"})
        m.document.file_unique_id="other"
        self.assertEqual(observe(row,m,"c","m"),{"source_state":"mismatch"})
        m.chat.id=-1002
        self.assertIsNone(observe(row,m,"c","m"))
    def test_no_reference_is_not_the_same_as_missing(self):
        self.assertTrue(selectable(N()))
        self.assertFalse(selectable(N(source_state="missing",tg_file_id=None)))
        self.assertTrue(selectable(N(source_state="missing",tg_file_id="cached")))
    def test_modern_configured_channel_range(self):
        from pyrogram import utils
        old=getattr(utils,"MIN_CHANNEL_ID",None)
        try:
            configure_channel_range([-1005637590725])
            self.assertEqual(utils.get_peer_type(-1005637590725),"channel")
        finally:
            if old is not None:utils.MIN_CHANNEL_ID=old

class SeriesQueueTests(unittest.TestCase):
    def test_live_payload_keeps_only_eligible_reference(self):
        from handlers import _payload_of
        m=N(chat=N(id=-1002),id=20,caption="",document=N(file_name="Example.S01E01.mkv",file_size=123,file_unique_id="uid",file_id="cached"),video=None,audio=None)
        self.assertEqual(_payload_of(m)["file_id"],"cached")
        m.has_protected_content=True
        self.assertIsNone(_payload_of(m)["file_id"])
