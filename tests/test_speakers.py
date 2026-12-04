"""SpeakerTracker with a fake embedder: each test 'voice' is a fixed direction."""

import numpy as np

from heylisten.config import SpeakersConfig
from heylisten.core.speakers import SpeakerTracker, VoiceBook

SR = 16_000
rng = np.random.default_rng(0)
VOICES = {v: rng.normal(size=64) for v in ("a", "b", "c")}


class FakeEmbedder:
    """Audio is a marker array: its first value picks the voice."""

    def embed(self, audio):
        v = VOICES["abc"[int(audio[0])]] + rng.normal(scale=0.3, size=64)
        return v / np.linalg.norm(v)


def clip(voice, seconds=3.0):
    a = np.zeros(int(seconds * SR), np.float32)
    a[0] = "abc".index(voice)
    return a


def make(tmp_path, **kw):
    updates = []
    book = VoiceBook(tmp_path / "voices.json")
    t = SpeakerTracker(SpeakersConfig(**kw), FakeEmbedder(), book, updates.append)
    return t, book, updates


def test_same_voice_same_speaker_different_voice_new_speaker(tmp_path):
    t, _, _ = make(tmp_path)
    a1 = t.identify(clip("a"), commit=True)
    b1 = t.identify(clip("b"), commit=True)
    a2 = t.identify(clip("a"), commit=True)
    assert a1 == a2 != b1


def test_short_clip_never_creates_speaker(tmp_path):
    t, _, _ = make(tmp_path)
    assert t.identify(clip("a", 0.5), commit=True) is None
    assert t.identify(clip("a", 1.0), commit=True) is None  # below min_new_speaker_s
    assert not t.speakers


def test_partial_only_peeks(tmp_path):
    t, _, _ = make(tmp_path)
    assert t.identify(clip("a"), commit=False) is None
    assert not t.speakers


def test_guess_then_confirm(tmp_path):
    t, book, updates = make(tmp_path)
    sid = t.identify(clip("a"), commit=True)
    t.apply_guess(sid, "Jaymi", confirmed=False)
    assert t.speakers[sid].status == "tentative"
    assert "Jaymi" not in book.people  # guesses are not remembered
    t.apply_guess(sid, "Jaymi", confirmed=False)
    assert t.speakers[sid].status == "named"
    assert "Jaymi" in book.people
    assert updates[-1].display == "Jaymi"


def test_user_name_beats_later_guess(tmp_path):
    t, _, _ = make(tmp_path)
    sid = t.identify(clip("a"), commit=True)
    t.set_name(sid, "Sam")
    t.apply_guess(sid, "Jaymi", confirmed=True)
    assert t.speakers[sid].name == "Sam"


def test_saved_voice_is_recognized_next_meeting(tmp_path):
    t, _, _ = make(tmp_path)
    sid = t.identify(clip("a"), commit=True)
    t.set_name(sid, "Jaymi")

    t2, _, updates = make(tmp_path)  # new meeting, same voices.json
    sid2 = t2.identify(clip("a"), commit=True)
    assert t2.speakers[sid2].name == "Jaymi"
    assert t2.speakers[sid2].source == "voice"
    other = t2.identify(clip("b"), commit=True)
    assert t2.speakers[other].name is None


def test_fixing_spelling_moves_voiceprint(tmp_path):
    t, book, _ = make(tmp_path)
    sid = t.identify(clip("a"), commit=True)
    t.apply_guess(sid, "Jamie", confirmed=True)   # "I'm Jamie" as Whisper heard it
    t.set_name(sid, "Jaymi")                      # user fixes the spelling
    assert book.names() == ["Jaymi"]
    assert t.known_names() == ["Jaymi"]


def test_remember_off_saves_nothing(tmp_path):
    t, book, _ = make(tmp_path, remember_voices=False)
    sid = t.identify(clip("a"), commit=True)
    t.set_name(sid, "Jaymi")
    t.finish_session()
    assert not (tmp_path / "voices.json").exists()


def test_short_line_goes_to_closest_voice_not_a_new_one(tmp_path):
    """A 1.5 s line rarely matches cleanly; it used to start a new 'person' each time."""
    t, _, _ = make(tmp_path)
    a = t.identify(clip("a"), commit=True)
    t.speakers[a].sum = t.speakers[a].sum + VOICES["b"] / np.linalg.norm(VOICES["b"]) * 0.6  # a blurry voice
    sid = t.identify(clip("a", 1.5), commit=True)
    assert sid == a
    assert len(t.speakers) == 1


def test_same_name_twice_merges_the_voices(tmp_path):
    t, _, updates = make(tmp_path)
    a = t.identify(clip("a"), commit=True)
    b = t.identify(clip("b"), commit=True)
    t.set_name(a, "Jordan Lee")
    t.set_name(b, "Jordan Lee")
    assert t.root(b) is t.root(a)
    assert [u.display for u in updates if u.speaker_id == b][-1] == "Jordan Lee"


def test_similar_voices_merge_once_settled(tmp_path):
    t, _, _ = make(tmp_path, match_threshold=0.6)
    a = t.identify(clip("a"), commit=True)
    # A second session voice for the same person (made while the first was still settling).
    from heylisten.core.speakers import SessionSpeaker
    dup = SessionSpeaker(id=2, sum=t.embedder.embed(clip("a")) * 3, count=3, channel="")
    t.speakers[2] = dup
    t.speakers[a].count = 2
    for _ in range(3):
        t.identify(clip("a"), commit=True)
    assert t.root(2).id == a or t.root(a).id == 2
    assert len([s for s in t.speakers.values() if s.merged_into is None]) == 1


def test_mic_and_call_voices_never_merge(tmp_path):
    t, _, _ = make(tmp_path)
    m = t.identify(clip("a"), commit=True, source="mic")
    s = t.identify(clip("a"), commit=True, source="system")
    t.set_name(m, "Brian")
    t.set_name(s, "Brian")
    assert m != s and t.speakers[s].merged_into is None
