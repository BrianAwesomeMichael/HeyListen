"""Telling call voices apart by correcting one line; renames that don't move someone else's voice;
👍 on terms."""

import numpy as np

from heylisten.config import SpeakersConfig, TermsConfig
from heylisten.core.speakers import SpeakerTracker, VoiceBook, same_person
from heylisten.core.terms import DefinitionLookup, Glossary, TermsService

SR = 16_000
rng = np.random.default_rng(1)
BASE = rng.normal(size=64)
# Two people who sound alike through the call: close, but not the same.
MIKE = BASE + rng.normal(scale=0.5, size=64)
NOLAN = BASE + rng.normal(scale=0.5, size=64)


class Emb:
    def embed(self, audio):
        v = (MIKE if audio[0] == 0 else NOLAN) + rng.normal(scale=0.15, size=64)
        return v / np.linalg.norm(v)


def clip(who):
    a = np.zeros(3 * SR, np.float32)
    a[0] = 0 if who == "mike" else 1
    return a


def test_one_corrected_line_splits_the_voices(tmp_path):
    ups = []
    t = SpeakerTracker(SpeakersConfig(call_match_threshold=0.5), Emb(), VoiceBook(tmp_path / "v.json"), ups.append)
    who = ["mike", "nolan", "mike", "nolan", "nolan", "mike", "mike", "nolan"]
    sids = [t.identify(clip(w), True, "system", line_id=i) for i, w in enumerate(who)]
    t.set_name(t.lines[0][2], "Mike Doyle")         # the voice line 0 has now (re-sorting may move lines)
    t.split_line(1, "Nolan Price")                   # "this line is Nolan"
    nolan = t.root(t.lines[1][2]).id
    assert t.speakers[nolan].name == "Nolan Price"
    # Every line ends up with the right person (re-sorting may already have done most of it).
    owner = {i: t.root(t.lines[i][2]).id for i in range(len(who))}
    assert {i for i, o in owner.items() if o == nolan} == {i for i, w in enumerate(who) if w == "nolan"}
    assert t.root(t.lines[0][2]).name == "Mike Doyle"
    # From now on new lines go to the right person.
    assert t.identify(clip("nolan"), True, "system", line_id=99) == nolan
    assert t.identify(clip("mike"), True, "system", line_id=100) == t.root(t.lines[0][2]).id
    assert "Nolan Price" in t.voicebook.people


def test_renaming_to_someone_else_keeps_their_saved_voice(tmp_path):
    book = VoiceBook(tmp_path / "v.json")
    book.add("Jordan Lee", MIKE / np.linalg.norm(MIKE))       # saved in an earlier meeting
    t = SpeakerTracker(SpeakersConfig(), Emb(), book, lambda u: None)
    sid = t.identify(clip("nolan"), True, "mic")
    t.set_name(sid, "Nolan Price")
    t.set_name(sid, "Mike Doyle")                    # oops, it was Mike: a different person
    assert "Jordan Lee" in book.people and len(book.people["Jordan Lee"]) == 1
    assert "Nolan Price" not in book.people          # only what this meeting saved is taken back
    assert "Mike Doyle" in book.people
    assert same_person("Jamie", "Jaymi Lopez") and not same_person("Nolan Price", "Mike Doyle")


class NoLookup(DefinitionLookup):
    def __init__(self):
        super().__init__(TermsConfig(), type("C", (), {"enabled": False})())
        self.prompts = []

    def providers(self):
        return []

    def llm_providers(self):
        return ["fake"]


def test_thumbs_up_keeps_it_and_teaches_the_lookup(tmp_path):
    g = Glossary(tmp_path / "g.json", seed_path=[])
    events = []
    look = NoLookup()
    svc = TermsService(TermsConfig(), g, look, events.append)
    svc.scan("We need the alembic caches.")
    svc.like("alembic")
    assert events[-1].liked and not events[-1].known
    svc.set_known("caches", True)
    liked, skipped = svc.taste()
    assert liked == ["alembic"] and skipped == ["caches"]
    p = look.prompt("voxel", "", [], *look.taste())
    assert "found these helpful: alembic" in p and "didn't need: caches" in p
    assert Glossary(tmp_path / "g.json", seed_path=[]).get("alembic").liked     # saved
