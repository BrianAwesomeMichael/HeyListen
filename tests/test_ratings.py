"""👍 / 👎 on replies, ideas and summaries, the prompts learning from them, and local only."""

import time
from types import SimpleNamespace

from heylisten.config import SuggestConfig
from heylisten.core.feedback import SuggestionFeedback
from heylisten.core.ideas import IdeaCoach
from heylisten.core.local_llm import LocalAsClaude, LocalModel
from heylisten.core.redact import Redactor
from heylisten.core.suggest import Suggester
from heylisten.core.wrapup import TLine, make_wrapup


def test_ratings_replace_take_back_and_count(tmp_path):
    fb = SuggestionFeedback(tmp_path / "fb.json")
    fb.add("Yes, Friday works.", "good", kind="reply", source="local")
    fb.add("Yes, Friday works.", "style", better="Friday's good.", kind="reply")     # changed my mind
    assert len(fb.items) == 1 and fb.items[0]["source"] == "local" and fb.items[0]["better"] == "Friday's good."
    fb.add("I shall endeavour to send it.", "bad", kind="reply", source="claude")
    fb.add("Ask: Who signs off on the storyboard?", "good", kind="idea", source="local")
    assert fb.counts() == {"local": {"up": 1, "down": 1}, "claude": {"up": 0, "down": 1}}
    fb.remove("I shall endeavour to send it.")
    again = SuggestionFeedback(tmp_path / "fb.json")
    assert len(again.items) == 2 and again.verdict_of("Yes, Friday works.")["verdict"] == "style"


def test_prompts_get_liked_and_disliked_examples(tmp_path):
    fb = SuggestionFeedback(tmp_path / "fb.json")
    fb.add("Yep, sending it today.", "good")
    fb.add("Per our discussion, I shall endeavour to send it.", "style", better="Will do.")
    fb.add("Ask: Who signs off on the storyboard?", "good", kind="idea")
    fb.add("Small talk: How about that local sports team?", "bad", kind="idea")
    fb.add("## Summary\n- long", "bad", note="Too long: five bullets at most", kind="summary")
    block = fb.prompt_block()
    assert "Replies Me liked" in block and "Yep, sending it today." in block and "Will do." in block
    assert "storyboard" not in block                                   # ideas stay out of replies
    ideas = fb.ideas_block()
    assert "more like these" in ideas and "storyboard" in ideas and "sports team" in ideas.split("avoid")[1]
    assert "five bullets at most" in fb.summary_block()


def test_ideas_and_wrapup_prompts_use_the_ratings(tmp_path):
    fb = SuggestionFeedback(tmp_path / "fb.json")
    fb.add("Ask: Who signs off on the storyboard?", "good", kind="idea")
    coach = IdeaCoach(SuggestConfig(), lambda e: None)
    coach.feedback = fb
    assert "Who signs off on the storyboard?" in coach.prompt("join in")

    seen = {}

    class FakeClaude:
        def available(self):
            return True, ""

        def complete(self, system, user, **kw):
            seen["user"] = user
            return "## Summary\n- ok\n## Action items\n- None\n## Job\nUnknown"

    lines = [TLine(0, 2, "Jordan Lee", "Can you send the deck?", False), TLine(3, 5, "Alex", "Sure", True)]
    make_wrapup(lines, None, FakeClaude(), Redactor(), {"Jordan Lee"}, "Alex", guidance="Me's notes: keep it short")
    assert "keep it short" in seen["user"] and seen["user"].rstrip().endswith("Write the wrap-up.")


def test_local_only_stands_in_for_claude():
    local = LocalModel("qwen-test")
    calls = []

    def chat(system, user, max_tokens, timeout, num_ctx=0):
        calls.append((max_tokens, num_ctx))
        return "ASK: The ETA\nSAY: Friday."

    local._chat = chat
    c = LocalAsClaude(local)
    assert c.available()[0] and c.is_local
    c.complete("sys", "short", max_tokens=200)
    c.complete("sys", "x" * 60000, max_tokens=6000)        # a whole meeting: a bigger window, capped
    assert calls[0] == (200, 0) and calls[1] == (4000, 32768)
    assert not LocalAsClaude(None).available()[0]

    events = []
    s = Suggester(SuggestConfig(my_name="Alex", min_gap_s=0), c, events.append)
    s.local = local                                        # same model: no race against itself
    s.add_line("Jordan Lee", "Alex, when can we see it?", False)
    s.request("reply", "You were asked")
    for _ in range(40):
        if any(e.status == "ready" for e in events):
            break
        time.sleep(0.05)
    ready = [e for e in events if e.status == "ready"]
    assert len(ready) == 1 and ready[0].source == "local" and ready[0].text == "Friday."
    assert s.history[-1]["source"] == "local" and len(calls) == 3


def test_engine_rate(tmp_path):
    from heylisten.core.engine import Engine
    fb = SuggestionFeedback(tmp_path / "fb.json")
    e = SimpleNamespace(suggester=SimpleNamespace(feedback=fb), meeting=SimpleNamespace(title="Storyboard review"))
    Engine.rate(e, "idea", "Ask: Who signs off?", "good", "local")
    assert fb.items[0]["meeting"] == "Storyboard review" and fb.items[0]["kind"] == "idea"
    Engine.rate(e, "idea", "Ask: Who signs off?", "", "local")
    assert fb.items == []
