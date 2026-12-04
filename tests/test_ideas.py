"""'You could say': small talk at the start, a way in when you've been quiet."""

import time
from datetime import datetime

from heylisten.config import SuggestConfig
from heylisten.core.ideas import IdeaCoach, parse_ideas, season_hint


class Local:
    model, usable = "qwen-test", True

    def __init__(self):
        self.prompts = []

    def draft(self, system, prompt, timeout=15):
        self.prompts.append(prompt)
        return "CHAT: Happy Friday! Any weekend plans?\nASK: Where did we land on the narrator?\n- ADD: I can brighten frame six."


def wait(events, n=1):
    for _ in range(50):
        if len(events) >= n:
            return
        time.sleep(0.02)


def test_parse_and_season():
    assert parse_ideas("ASK: What's the deadline?\nnoise\n**ADD**: I can do the renders.\nCHAT - Nice weekend?") == [
        ("Ask", "What's the deadline?"), ("Add", "I can do the renders."), ("Small talk", "Nice weekend?")]
    assert "Friday" in season_hint(datetime(2026, 12, 4)) and "holidays" in season_hint(datetime(2026, 12, 4))


def test_small_talk_at_the_start_then_a_way_in_when_quiet():
    events, local = [], Local()
    c = IdeaCoach(SuggestConfig(my_name="Alex", quiet_s=0.05, ideas_every_s=0), events.append, local)
    c.on_line("Jordan Lee", "Hey, can you hear me?", False)
    assert not events
    c.on_line("Sam Rivera", "Yep. Happy Friday.", False)
    wait(events)
    assert events[0].reason.startswith("Meeting's starting") and events[0].items[0][0] == "Small talk"
    assert "just starting" in local.prompts[0]
    for line in ("Frame six is too dark.", "The narrator sounded robotic.", "Maybe a warmer voice."):
        c.on_line("Sam Rivera", line, False)
        time.sleep(0.06)
    wait(events, 2)
    assert len(events) >= 2 and "quiet" in local.prompts[-1]
    n = len(events)
    c.on_line("Alex", "I can try a warmer voice.", True)      # you spoke: no nudge right away
    c.cfg.quiet_s = 999
    c.on_line("Sam Rivera", "Great.", False)
    time.sleep(0.1)
    assert len(events) == n


def test_without_a_local_model_cloud_is_off_by_default():
    events = []
    c = IdeaCoach(SuggestConfig(), events.append, None, None)
    c.request("join in")
    assert events and events[0].error
