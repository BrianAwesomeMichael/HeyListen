"""After a real meeting: voices on a call lumped into one, a slow local model holding up captions,
and the ideas card staying empty."""

import time

import numpy as np

from heylisten.config import SpeakersConfig, SuggestConfig
from heylisten.core.ideas import IdeaCoach
from heylisten.core.local_llm import LocalModel
from heylisten.core.speakers import SpeakerTracker, VoiceBook, sort_voices
from heylisten.core.suggest import Suggester

SR = 16_000
rng = np.random.default_rng(7)
BASE = rng.normal(size=64)
# Four people who sound alike on a compressed call: each one close to everyone else.
PEOPLE = [BASE + rng.normal(scale=0.45, size=64) for _ in range(4)]


def voice(p, noise=0.2):
    v = PEOPLE[p] + rng.normal(scale=noise, size=64)
    return v / np.linalg.norm(v)


def test_sort_voices_tells_people_apart_and_keeps_one_person_whole():
    who = [i % 4 for i in range(40)]
    groups = sort_voices(np.stack([voice(p) for p in who]))
    assert len(groups) == 4
    assert all(len({who[i] for i in g}) == 1 for g in groups)
    one = sort_voices(np.stack([voice(0) for _ in range(20)]))
    assert len(one) == 1


class Emb:
    def __init__(self):
        self.q = []

    def embed(self, audio):
        return self.q.pop(0)


def test_one_voice_that_swallowed_everyone_gets_re_sorted(tmp_path):
    emb = Emb()
    t = SpeakerTracker(SpeakersConfig(call_match_threshold=0.5), emb, VoiceBook(tmp_path / "v.json"), lambda u: None)
    who = [int(p) for p in rng.integers(0, 3, 30)]
    for i, p in enumerate(who):
        emb.q.append(voice(p))
        t.identify(np.zeros(3 * SR, np.float32), True, "system", line_id=i)
    moves = t.take_moves()
    assert moves and t.take_moves() == []          # handed over once
    owner = [t.root(t.lines[i][2]).id for i in range(len(who))]
    assert len(set(owner)) == 3
    for p in range(3):
        assert len({owner[i] for i in range(len(who)) if who[i] == p}) == 1


def test_a_slow_local_model_never_holds_up_captions():
    class Slow:
        model, usable = "slow", True

        def is_for_me(self, lines):
            time.sleep(1.0)
            return True

    events = []

    class Claude:
        cfg = None

        def available(self):
            return True, ""

        def complete(self, *a, **k):
            return "ASK: The ETA\nSAY: Friday."

    s = Suggester(SuggestConfig(my_name="Alex", min_gap_s=0), Claude(), events.append)
    s.local = Slow()
    t0 = time.perf_counter()
    s.on_final("Jordan Lee", "Do you have the renders?", False)
    assert time.perf_counter() - t0 < 0.3            # the caption went on straight away
    for _ in range(60):
        if any(e.status == "ready" for e in events):
            break
        time.sleep(0.05)
    assert any(e.status == "ready" for e in events)  # ...and the answer still came


def test_a_timeout_does_not_switch_the_local_model_off():
    m = LocalModel("qwen-test", "http://127.0.0.1:9")
    import urllib.request

    def slow(*a, **k):
        raise urllib.error.URLError(TimeoutError("timed out"))

    orig = urllib.request.urlopen
    urllib.request.urlopen = slow
    try:
        try:
            m.draft("", "hi", timeout=0.1)
        except Exception:
            pass
        assert m.usable                              # slow, not gone
    finally:
        urllib.request.urlopen = orig


def test_ideas_say_why_instead_of_showing_nothing():
    class Slow:
        model, usable = "slow", True

        def draft(self, *a, **k):
            raise TimeoutError("timed out")

    events = []
    c = IdeaCoach(SuggestConfig(), events.append, Slow())
    c.request("join in", "Asked by you")
    for _ in range(40):
        if events:
            break
        time.sleep(0.05)
    assert events and "slow" in events[0].error and not events[0].items
