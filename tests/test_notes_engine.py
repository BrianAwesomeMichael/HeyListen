from datetime import datetime

from heylisten.config import Config
from heylisten.core.engine import Engine
from heylisten.core.events import Caption, SpeakerUpdate, Term
from heylisten.core.notes import NotesWriter


def cap(id, text, start, speaker=None, source="system", final=True):
    return Caption(id=id, text=text, final=final, source=source, start_s=start, end_s=start + 1, speaker_id=speaker)


def test_notes_render_and_rename(tmp_path):
    w = NotesWriter(tmp_path, "Care Team Sync", datetime(2026, 12, 3, 10, 0, 0), delay_s=60)
    w(SpeakerUpdate(1, "Speaker 1", None, "unknown"))
    w(cap(1, "Her eGFR dropped", 5, 1))
    w(cap(2, "so hold the metformin.", 7, 1))
    w(cap(3, "Agreed.", 12, 2))
    w(cap(4, "partial", 13, 2, final=False))
    w(Term("egfr", "eGFR", "Kidney filtering score.", "glossary", False, "found"))
    w(Term("prn", "PRN", "As needed.", "glossary", True, "found"))           # known: not listed
    w(SpeakerUpdate(1, "Speaker 1", "Jaymi", "named", "intro"))
    w.close()
    text = w.path.read_text(encoding="utf-8")
    assert w.path.name == "2026-12-03 Care Team Sync.md"
    assert "**10:00:05 Jaymi:** Her eGFR dropped. so hold the metformin." in text
    assert "**eGFR**: Kidney filtering score." in text
    assert "PRN" not in text and "partial" not in text
    assert "Speakers: Jaymi" in text


def test_retracted_line_removed(tmp_path):
    w = NotesWriter(tmp_path, "T", datetime(2026, 1, 1, 9), delay_s=60)
    w(cap(1, "echo of the call", 1, source="mic"))
    w(cap(1, "", 0, source="mic"))
    w(cap(2, "real line", 2))
    w.close()
    text = w.path.read_text(encoding="utf-8")
    assert "echo" not in text and "real line" in text


def test_no_file_for_empty_meeting(tmp_path):
    w = NotesWriter(tmp_path, "Empty")
    w.close()
    assert not w.path.exists()


def test_unique_filename(tmp_path):
    started = datetime(2026, 1, 1, 9)
    a = NotesWriter(tmp_path, "Sync", started)
    a(cap(1, "x", 0)); a.close()
    b = NotesWriter(tmp_path, "Sync", started)
    assert b.path.name == "2026-01-01 Sync (2).md"


def test_mic_echo_of_meeting_audio_is_dropped():
    cfg = Config()
    engine = Engine(cfg, sources=[])
    engine.active_sources = ["mic", "system"]
    events = []
    engine.subscribe(events.append)
    assert not engine._is_echo(cap(10, "Any objection to a repeat A1C before the follow-up?", 0, source="system"))
    assert engine._is_echo(cap(11, "any objection to a repeat a1c before the follow up", 0, source="mic"))
    assert not engine._is_echo(cap(12, "I have no objection.", 0, source="mic"))


def test_mic_line_retracted_when_meeting_copy_arrives_later():
    engine = Engine(Config(), sources=[])
    engine.active_sources = ["mic", "system"]
    events = []
    engine.subscribe(events.append)
    assert not engine._is_echo(cap(20, "Her potassium is up too.", 0, source="mic"))
    assert not engine._is_echo(cap(21, "Her potassium is up too.", 0, source="system"))
    assert events and events[-1].id == 20 and events[-1].text == ""
