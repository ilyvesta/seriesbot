"""Offline checks for the frozen manifest and metadata identity rekey."""
import unittest,json,tempfile,hashlib
from pathlib import Path
from bson import json_util
from tools.apply_year_consolidation import load_manifest,after_doc
from tools.reconcile_year_metadata import reconcile
from identity175 import sid
from series_catalog import SeriesFile,duplicate_key
from dataclasses import replace
class ManifestTests(unittest.TestCase):
    def group(self):
        title="Example Series";a=sid(title,None);b=sid(title,2021)
        before=SeriesFile("test",a,title,None,"episode",1,(1,),False,"",-1001,123,100,"Example.Series.S01E01.mkv",ext="mkv").as_doc()
        after={"sid":b,"show":title,"year":2021,"dupe_key":duplicate_key(replace(SeriesFile.from_doc(before),sid=b,year=2021))}
        return {"source":a,"target":b,"tmdb":12,"tvmaze":34,"source_show":[0,{"_id":a,"title":title,"year":None,"count":1}],"target_show":[1,{"_id":b,"title":title,"year":2021,"count":1}],"moves":[{"cluster":0,"before":before,"after":after}],"target_proof":[{"cluster":1,"uid":"existing","sha256":"a"*64}]}
    def write(self,p,g):
        raw=json_util.dumps({"schema":1,"audit_run":48641919457,"groups":[g]},json_options=json_util.CANONICAL_JSON_OPTIONS).encode()
        (p/"manifest.json").write_bytes(raw)
        (p/"summary.json").write_text(json.dumps({"manifest_sha256":hashlib.sha256(raw).hexdigest(),"database_writes":0,"eligible":1,"files":1}))
    def test_manifest_integrity_and_no_technical_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);g=self.group();self.write(p,g)
            fp,groups=load_manifest(p)
            row=groups[0]["moves"][0]
            self.assertEqual(set(k for k in after_doc(row) if after_doc(row)[k]!=row["before"].get(k)),{"sid","year","dupe_key"})
            g["moves"][0]["after"]["resolution"]="1080p";self.write(p,g)
            with self.assertRaises(AssertionError):load_manifest(p)
    def test_manifest_rejects_changed_file_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);g=self.group();self.write(p,g)
            (p/"manifest.json").write_bytes((p/"manifest.json").read_bytes()+b" ")
            with self.assertRaises(AssertionError):load_manifest(p)
    def test_metadata_rekey_after_completion_only(self):
        g=self.group();a,b=g["source"],g["target"]
        seed={a:{"title":"Example Series","year":None,"premiere_year":2021,"tmdb":12,"poster":"/p.jpg"}}
        art={a:{"tmdb":12,"backdrop":"/b.jpg"}}
        rows,images,changes=reconcile(seed,art,[g],set())
        self.assertEqual(rows,seed);self.assertEqual(changes,[])
        rows,images,changes=reconcile(seed,art,[g],{a})
        self.assertEqual(rows[b]["year"],2021);self.assertEqual(images[b],art[a]);self.assertNotIn(a,rows)
        self.assertEqual(len(changes),1);self.assertIn(a,seed)
        seed[a]["tmdb"]=99
        with self.assertRaises(ValueError):reconcile(seed,art,[g],{a})
