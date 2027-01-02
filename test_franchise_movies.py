import copy
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as N

from franchise_movies import PARENTS, reviewed_names, read_movie, link_payload, movie_key, movie_to_file
from series_catalog import _resolve_parsed
from series_classify import classify_name


class MovieParser(unittest.TestCase):
    def test_all_reviewed_names(self):
        names=reviewed_names()
        self.assertEqual(len(names),71)
        self.assertEqual(sum(bool(read_movie(n)) for n in names),71)
        for name in names:
            with self.subTest(name=name):
                p,_=_resolve_parsed(name,"Example S01E02")
                self.assertEqual((p.kind,p.hint),("none","franchise_movie"))
                self.assertEqual(classify_name(name).code,"franchise_movie")
        self.assertEqual(read_movie("Blue Lock - Episode Nagi [1080p] [Dual].mkv"),("Blue Lock",None))
        self.assertEqual(read_movie("One Piece - Movie 15 [720p] [Dual] @Anime_Gallery.mkv"),("One Piece",15))
        self.assertNotIn("ReZero",PARENTS)
    def test_no_false_positive(self):
        for n in ("Blue Lock S01E12.mkv","One Piece - 1101.mkv",
                  "Naruto Movie 01 Trailer.mkv","Naruto Movie 01 S01E01.mkv",
                  "Naruto Movie 01.srt","Naruto Movie 01 @Unknown.mkv",
                  "Other Show Movie 01.mkv","Blue Lock Episode Nagi S01E02.mkv"):
            self.assertIsNone(read_movie(n),n)
        self.assertEqual(_resolve_parsed("Blue Lock S01E12.mkv","")[0].episodes,(12,))


def matches(d,q):
    for k,v in q.items():
        if isinstance(v,dict):
            if "$ne" in v and d.get(k)==v["$ne"]: return False
            if "$exists" in v and (k in d)!=v["$exists"]: return False
        elif d.get(k)!=v:return False
    return True


class Cursor:
    def __init__(self,items):self.items=items
    def limit(self,n):self.items=self.items[:n];return self
    async def to_list(self,n):return copy.deepcopy(self.items[:n])


class Collection:
    def __init__(self,*docs):self.docs={d["_id"]:copy.deepcopy(d) for d in docs}
    def find(self,q):return Cursor([d for d in self.docs.values() if matches(d,q)])
    async def find_one(self,q):return next((copy.deepcopy(d) for d in self.docs.values() if matches(d,q)),None)
    async def update_one(self,q,update,upsert=False):
        d=next((d for d in self.docs.values() if matches(d,q)),None)
        if d is None and upsert:
            d={"_id":q["_id"],**copy.deepcopy(update.get("$setOnInsert",{}))}
            self.docs[d["_id"]]=d
        if d is not None:d.update(copy.deepcopy(update.get("$set",{})))
        return N(matched_count=int(d is not None))
    async def delete_one(self,q):
        key=next((k for k,d in self.docs.items() if matches(d,q)),None)
        if key is not None:del self.docs[key]
        return N(deleted_count=int(key is not None))
    async def delete_many(self,q):
        keys=[k for k,d in self.docs.items() if matches(d,q)]
        for k in keys:del self.docs[k]
        return N(deleted_count=len(keys))
    async def count_documents(self,q):return sum(matches(d,q) for d in self.docs.values())


class Catalog:
    def __init__(self,title,old=None,skip=None):
        self.shows=Collection({"_id":PARENTS[title],"title":title,"count":int(old is not None)})
        self.files=Collection(*([old] if old else []))
        self.movies=Collection()
        self.skips=Collection(*([skip] if skip else []))
    @asynccontextmanager
    async def _catalogue_write(self,label):yield
    async def resolve_alias(self,sid):return sid
    def clear_cache(self):pass


def payload(name):
    return dict(file_name=name,file_unique_id="unique",file_id="cached_id",file_size=100,
                chat_id=-100123,message_id=12,media_kind="document",caption="")


class MovieMigration(unittest.IsolatedAsyncioTestCase):
    async def test_blue_lock_new_and_idempotent(self):
        p=payload("Blue Lock - Episode Nagi [480p] [Dual].mkv")
        skip={"_id":"-100123:12","name":p["file_name"],"category":"unrecognised_series"}
        cat=Catalog("Blue Lock",skip=skip)
        self.assertEqual(await link_payload(cat,p,migrate=True),"linked")
        self.assertEqual(await link_payload(cat,p,migrate=True),"known")
        self.assertFalse(cat.skips.docs)
        movie=cat.movies.docs[movie_key(-100123,12)]
        rec=movie_to_file(movie)
        self.assertEqual((rec.sid,rec.uid,rec.kind,rec.episodes,rec.tg_file_id),(PARENTS["Blue Lock"],"unique","movie",(),"cached_id"))
        self.assertEqual(len(cat.movies.docs),1)

    async def test_archive_before_remove_and_keep_legacy_file(self):
        p=payload("Naruto - Movie 01 [720p] [Dual] @Anime_Gallery.mkv")
        old=dict(_id="unique",sid=PARENTS["Naruto"],show="Naruto",name=p["file_name"],kind="episode",season=0,episodes=[1],
                 special=True,special_label="Movie 01",channel=-100123,message_id=12,size=100)
        skip={"_id":"-100123:12","name":p["file_name"],"category":"film"}
        cat=Catalog("Naruto",old,skip)
        self.assertEqual(await link_payload(cat,p),"existing_episode_review")
        self.assertEqual(await link_payload(cat,p,migrate=True),"moved")
        self.assertFalse(cat.files.docs)
        movie=cat.movies.docs[movie_key(-100123,12)]
        self.assertEqual(movie["original_file"],old)
        self.assertEqual(movie_to_file(movie).uid,old["_id"])
        self.assertEqual(cat.shows.docs[PARENTS["Naruto"]]["count"],0)
        self.assertEqual(await link_payload(cat,p,migrate=True),"known")
        self.assertEqual(cat.movies.docs[movie_key(-100123,12)]["original_file"],old)
        self.assertFalse(cat.skips.docs)

    async def test_conflicts_dont_write(self):
        p=payload("Naruto - Movie 01 [720p] [Dual] @Anime_Gallery.mkv")
        old=dict(_id="unique",sid=PARENTS["Naruto"],show="Naruto",name=p["file_name"],kind="episode",season=0,episodes=[2],
                 special=True,special_label="Movie 01",channel=-100123,message_id=12,size=100)
        cat=Catalog("Naruto",old)
        self.assertEqual(await link_payload(cat,p,migrate=True),"file_conflict")
        self.assertEqual(len(cat.files.docs),1)
        self.assertFalse(cat.movies.docs)
        self.assertEqual(await link_payload(cat,{**p,"caption":"Naruto S01E01"},migrate=True),"caption_review")
        self.assertEqual(await link_payload(cat,{**p,"file_id":None},migrate=True),"media_review")
        self.assertFalse(cat.movies.docs)
