import unittest
from types import SimpleNamespace as N
from anime_details import (details, render_caption, plain_caption, auto_allowed,
                           update_allowed, forward_channel, AUTO_DELAY)


class AnnouncementDetails(unittest.TestCase):
    def file(self,resolution, name="", tags=(), languages=()):
        return N(resolution=resolution,name=name,tags=tags,languages=languages)

    def test_union_and_bold_compact_design(self):
        files=[self.file("1080p","Example.Japanese.Audio.English.Sub.mkv",["ESub"]),
               self.file("480p"), self.file("720p"), self.file("720p")]
        q,a=details(files)
        self.assertEqual(q,"480p · 720p · 1080p")
        self.assertEqual(a,"English sub · Japanese audio")
        cap=render_caption("Dragon Ball Super: Beerus",1,11,{}, {},files)
        self.assertTrue(cap.startswith("<b>Dragon Ball Super: Beerus</b>"))
        self.assertIn("Episode 11",cap)
        self.assertIn("▣ Quality · 480p · 720p · 1080p",cap)
        self.assertNotIn("now available",cap)
        self.assertNotIn("Arc",cap)
    def test_unknowns_and_release_source_not_qualities(self):
        cap=render_caption("Show",0,11,{}, {},[self.file("HDRip",languages=("Japanese",))])
        self.assertNotIn("Quality",cap)
        self.assertNotIn("Audio",cap)
        self.assertNotIn("Japanese",cap)
    def test_explicit_dub_and_sub_and_unicode_escape(self):
        files=[self.file("720p","Example.English.Dub",("Dubbed",)),
               self.file("1080p","Example.English.Sub")]
        cap=render_caption("A & B <C>",2,1,{"arc":"A & B","cour":"2"}, {},files)
        self.assertIn("English dub · English sub",cap)
        self.assertIn("Season 2 · Episode 01",cap)
        self.assertIn("A &amp; B &lt;C&gt;",cap)
        self.assertIn("A & B <C>",plain_caption(cap))
        self.assertIn("◇ Cour · 2",cap)
    def test_custom_and_manual(self):
        self.assertEqual(render_caption("X",1,2,{"template":"{title} | {quality}"},{},[self.file("4K")]),"<b>X</b> | 2160p")
        self.assertEqual(render_caption("X",1,2,{},{"caption_override":"<b>Manual</b>"}),"&lt;b&gt;Manual&lt;/b&gt;")
        with self.assertRaises(ValueError): render_caption("X",1,2,{"template":"{title.__class__}"},{})
        with self.assertRaises(ValueError): render_caption("X",1,2,{},{"caption_override":"✨"*1025})
    def test_auto_only_opted_in_fresh_live_exact_channel_due(self):
        cfg={"enabled":True,"channel":-100,"auto_publish":True,"auto_since":100}
        d={"status":"pending","channel":-100,"created":101,"auto_due":101+AUTO_DELAY}
        self.assertFalse(auto_allowed(d,cfg,100+AUTO_DELAY))
        self.assertTrue(auto_allowed(d,cfg,101+AUTO_DELAY))
        for key,value in (("manual",True),("attempted",123),("channel",-200),("created",99),("status","review")):
            self.assertFalse(auto_allowed({**d,key:value},cfg,5000))
        self.assertFalse(auto_allowed(d,{**cfg,"auto_publish":False},5000))
        self.assertFalse(auto_allowed(d,{**cfg,"auto_since":102},5000))
    def test_edit_only_recorded_post(self):
        cfg={"enabled":True,"channel":-100,"auto_update":True}
        d={"status":"sent","channel":-100,"message_id":21,"published_kind":"photo",
           "published_plain":"old","refresh_due":100}
        self.assertTrue(update_allowed(d,cfg,100))
        for key,value in (("message_id",None),("published_kind",None),("status","pending"),
                          ("caption_override","manual"),("refresh_due",101),("channel",-200)):
            self.assertFalse(update_allowed({**d,key:value},cfg,100))
    def test_forward_only_actual_channel(self):
        self.assertEqual(forward_channel(N(forward_from_chat=N(type=N(value="channel"),id=-100))),-100)
        self.assertEqual(forward_channel(N(forward_origin=N(chat=N(type="channel",id=-200)))),-200)
        self.assertIsNone(forward_channel(N(forward_from_chat=N(type="group",id=-100))))
        self.assertIsNone(forward_channel(N(text="-100123")))

if __name__=="__main__": unittest.main()
