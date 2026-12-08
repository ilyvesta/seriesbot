import unittest,json,tempfile
from pathlib import Path
from fragment_repair import load_registry,after_doc,digest
class RegistryTests(unittest.TestCase):
    def test_frozen_registry(self):
        groups,fp=load_registry()
        self.assertEqual(len(groups),719)
        self.assertEqual(sum(len(g["rows"]) for g in groups),720)
        for g in groups:
            for r in g["rows"]:
                b=r["before"];a=after_doc(r)
                self.assertEqual(digest(b),r["before_sha256"])
                self.assertEqual({k:v for k,v in b.items() if k not in r["after_fields"]},{k:v for k,v in a.items() if k not in r["after_fields"]})
    def test_tamper_rejected(self):
        obj=json.loads(Path("fragment-repairs.json").read_text())
        obj["groups"][0]["rows"][0]["before"]["name"]="tampered"
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"r.json";p.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):load_registry(p)
    def test_numbering_change_rejected(self):
        obj=json.loads(Path("fragment-repairs.json").read_text())
        obj["groups"][0]["rows"][0]["after_fields"]["season"]=99
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"r.json";p.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):load_registry(p)
