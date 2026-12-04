"""When you're asked something: pop up early, say what they asked, use the fast model."""

import time
from types import SimpleNamespace

from heylisten.config import SuggestConfig
from heylisten.core.suggest import Suggester, is_question_for_me, says_name, split_reply


def test_who_is_being_asked():
    me = "Alex"
    assert is_question_for_me("Alex, can you check the renders for shot 4.", False, me, "addressed")   # no "?"
    assert is_question_for_me("What do you think, Alex?", False, me, "addressed")
    assert not is_question_for_me("I talked to Alex about it yesterday.", False, me, "addressed")
    assert not is_question_for_me("Can you send it?", True, me, "addressed")                    # my own line
    # No name, but right after I was talking and it's aimed at "you".
    assert is_question_for_me("Wait, so do you want the bevel on all of them?", False, me, "addressed",
                              i_just_spoke=True)
    assert not is_question_for_me("Wait, so do you want the bevel on all of them?", False, me, "addressed")
    assert says_name("so Alex what's the status", "Alex Kim")


def test_split_reply():
    assert split_reply("ASK: The ETA on the renders\nSAY: Friday, after the client review.") == \
        ("The ETA on the renders", "Friday, after the client review.")
    assert split_reply("ASK: Nothing asked\nSAY: Sounds good.") == ("", "Sounds good.")
    assert split_reply("Just a reply.") == ("", "Just a reply.")


class FastClaude:
    def __init__(self):
        self.cfg = SimpleNamespace(fast_model="claude-haiku-5-5")
        self.models = []

    def available(self):
        return True, "fake"

    def complete(self, system, user, max_tokens=0, effort=None, timeout=None, model=None):
        self.models.append(model)
        return "ASK: Whether the bevel goes on every shot\nSAY: Yes, all of them, I'll send the file today."


def wait_for(events, status, n=40):
    for _ in range(n):
        if any(e.status == status for e in events):
            return next(e for e in events if e.status == status)
        time.sleep(0.05)
    raise AssertionError(f"no {status}: {events}")


def test_name_heard_live_pops_up_then_answers_fast():
    events = []
    claude = FastClaude()
    s = Suggester(SuggestConfig(my_name="Alex", min_gap_s=0), claude, events.append)
    s.on_partial(7, "Jordan Lee", "Alex, quick one, do you", False)
    early = events[-1]
    assert early.status == "listening" and early.reason == "Jordan Lee said your name"
    s.on_partial(7, "Jordan Lee", "Alex, quick one, do you want the bevel", False)   # once per line
    assert len(events) == 1
    s.on_final("Jordan Lee", "Alex, quick one, do you want the bevel on every shot?", False, caption_id=7)
    ready = wait_for(events, "ready")
    assert ready.id == early.id                              # the same card fills in
    assert ready.ask == "Whether the bevel goes on every shot"
    assert ready.text.startswith("Yes, all of them")
    assert claude.models == ["claude-haiku-5-5"]


def test_hotkey_uses_the_main_model():
    events = []
    claude = FastClaude()
    s = Suggester(SuggestConfig(my_name="Alex"), claude, events.append)
    s.add_line("Jordan Lee", "Renders look good.", False)
    s.request("reply", "Asked by you")
    wait_for(events, "ready")
    assert claude.models == [None]


class SlowClaude(FastClaude):
    def __init__(self, fail=False):
        super().__init__()
        self.fail = fail

    def complete(self, *a, **kw):
        time.sleep(0.3)
        if self.fail:
            raise RuntimeError("network down")
        return super().complete(*a, **kw)


class QuickLocal:
    model, usable = "qwen-test", True

    def draft(self, system, prompt):
        return "ASK: The bevel on every shot\nSAY: Yes, on all of them."


def test_quick_local_answer_then_claude_replaces_it():
    events = []
    s = Suggester(SuggestConfig(my_name="Alex"), SlowClaude(), events.append)
    s.local = QuickLocal()
    s.add_line("Jordan Lee", "Alex, bevel on every shot?", False)
    s.request("reply", "You were asked", fast=True)
    for _ in range(40):
        if any(e.source == "claude" for e in events):
            break
        time.sleep(0.05)
    ready = [e for e in events if e.status == "ready"]
    assert [e.source for e in ready] == ["local", "claude"]      # quick one first, Claude's replaces it
    assert ready[0].ask == "The bevel on every shot" and ready[0].id == ready[1].id


def test_quick_answer_stays_if_claude_fails():
    events = []
    s = Suggester(SuggestConfig(my_name="Alex"), SlowClaude(fail=True), events.append)
    s.local = QuickLocal()
    s.add_line("Jordan Lee", "Alex, bevel on every shot?", False)
    s.request("reply", "You were asked", fast=True)
    for _ in range(40):
        if not s._busy and len(events) >= 3:
            break
        time.sleep(0.05)
    last = events[-1]
    assert last.status == "ready" and last.source == "local" and "network down" in last.reason
