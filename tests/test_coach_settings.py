import tomllib

from heylisten.config import dump_toml, load_config, save_local_settings
from heylisten.core.coach import (
    CoachHistory, TLine, build_prompt, compute_stats, parse_goals, parse_score, quick_verdict, review_meeting,
)
from heylisten.core.redact import Redactor
from heylisten.config import CoachConfig


def meeting_lines():
    return [
        TLine(0, 5, "Jaymi Lopez", "Brian, can you walk us through the pump rollout?", False, "system"),
        TLine(5.2, 40, "Brian", "Um, so basically I think we're sort of on track, you know, maybe two weeks late, "
                                "sorry, I just think the training is probably the issue.", True, "mic"),
        TLine(41, 70, "Brian", "And basically the nurses at the Boston site, um, they kind of need more time.", True, "mic"),
        TLine(69, 75, "Speaker 3", "What do you need from us?", False, "system"),
        TLine(74.5, 80, "Brian", "I guess just more time.", True, "mic"),
    ]


def test_stats():
    s = compute_stats(meeting_lines())
    assert s.speakers == 3
    assert 0.8 < s.share < 0.95
    assert s.fillers["basically"] == 2 and s.fillers["um"] == 2
    assert s.hedges["i think"] == 1 and s.hedges["just"] == 2 and "sorry" in s.hedges
    assert s.questions == 0
    assert s.longest_s > 60          # two lines a second apart count as one stretch
    assert s.cut_ins == 1            # started at 74.5 while Speaker 3 talked until 75


def test_quick_verdict_is_blunt():
    v = " ".join(quick_verdict(compute_stats(meeting_lines())))
    assert "airtime" in v
    assert "hedge" in v


def test_parse_review():
    text = ("Score: 4/10 - You buried the one number that mattered.\n\n## What hurt you\n- x\n\n"
            "## Do this next meeting\n- Lead with the date.\n- Ask one question.\n1. Stop saying sorry.\n\n"
            "## Say it better\nblah")
    assert parse_score(text) == (4.0, "You buried the one number that mattered.")
    assert parse_goals(text) == ["Lead with the date.", "Ask one question.", "Stop saying sorry."]


def test_prompt_redacts_and_holds_to_goals(tmp_path):
    hist = CoachHistory(tmp_path / "coaching.json")
    from heylisten.core.coach import Review
    hist.add(Review(when="2026-12-01T10:00", title="x", goals=["Stop saying sorry."]))
    lines = meeting_lines()
    prompt, restore = build_prompt(lines, compute_stats(lines), None, hist, 3, Redactor(),
                                   {"Jaymi Lopez", "Jaymi"}, "Brian")
    assert "Jaymi" not in prompt
    assert "Person A:" in prompt and "] Me:" in prompt
    assert "Stop saying sorry." in prompt
    assert restore.restore("Person A asked you") == "Jaymi asked you"


class FakeClaude:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def available(self):
        return True, "fake"

    def complete(self, system, user, **kw):
        self.calls.append((system, user, kw))
        return self.text


def test_review_saved_and_reloaded(tmp_path):
    claude = FakeClaude("Score: 3/10 - Waffle.\n\n## Do this next meeting\n- Give the date first.\n")
    hist = CoachHistory(tmp_path / "coaching.json")
    r = review_meeting(meeting_lines(), None, claude, hist, CoachConfig(), Redactor(), {"Jaymi Lopez"}, "Brian",
                       title="Pump rollout")
    assert r.score == 3 and r.goals == ["Give the date first."]
    assert "do not be kind" in claude.calls[0][0]
    again = CoachHistory(tmp_path / "coaching.json")
    assert again.latest().headline == "Waffle."


def test_review_without_claude_still_saves(tmp_path):
    class Off:
        def available(self):
            return False, "Not signed in"

    hist = CoachHistory(tmp_path / "c.json")
    r = review_meeting(meeting_lines(), None, Off(), hist, CoachConfig(), Redactor(), set(), "Brian")
    assert r.error == "Not signed in" and r.quick and r.goals
    assert len(CoachHistory(tmp_path / "c.json").reviews) == 1


def test_settings_roundtrip(tmp_path):
    main = tmp_path / "config.toml"
    main.write_text('[calendar]\npoll_minutes = 5.0\n[[clients]]\nname = "Boston"\ndomains = ["bsci.com"]\n',
                    encoding="utf-8")
    (tmp_path / "config.local.toml").write_text('[terms]\nollama_model = "qwen"\n', encoding="utf-8")
    save_local_settings({"calendar": {"ics_url": 'https://x/"q".ics', "remind_minutes": [10, 2]},
                         "suggestions": {"my_name": "Brian"}, "coach": {"after_meeting": "ask"}}, main)
    data = tomllib.loads((tmp_path / "config.local.toml").read_text(encoding="utf-8"))
    assert data["terms"]["ollama_model"] == "qwen"     # kept
    cfg = load_config(main)
    assert cfg.calendar.ics_url == 'https://x/"q".ics'
    assert cfg.calendar.remind_minutes == [10, 2]
    assert cfg.suggestions.my_name == "Brian" and cfg.coach.after_meeting == "ask"
    assert cfg.clients[0].name == "Boston"


def test_dump_toml_arrays_of_tables():
    text = dump_toml({"data_dir": "", "clients": [{"name": "A", "domains": ["a.com"]}], "ui": {"width": 3}})
    assert tomllib.loads(text) == {"data_dir": "", "clients": [{"name": "A", "domains": ["a.com"]}], "ui": {"width": 3}}
