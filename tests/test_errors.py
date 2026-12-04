import logging
import urllib.error
from datetime import datetime

import pytest

from heylisten.core.calendar import IcsCalendar
from heylisten.core.errors import friendly, report
from heylisten.core.notes import NotesWriter


def test_calendar_errors_are_plain():
    e404 = urllib.error.HTTPError("https://x", 404, "Not Found", {}, None)
    assert "doesn't exist" in friendly(e404, "calendar")
    assert "internet" in friendly(urllib.error.URLError("getaddrinfo failed"), "calendar")


def test_web_page_instead_of_calendar(tmp_path):
    page = tmp_path / "embed.html"
    page.write_text("<!DOCTYPE html><html>" + "x" * 50_000 + "</html>", encoding="utf-8")
    with pytest.raises(ValueError) as info:
        IcsCalendar(str(page)).fetch(datetime.now(), datetime.now())
    msg = friendly(info.value, "calendar")
    assert ".ics" in msg and len(msg) < 200


def test_long_errors_are_cut_and_logged(caplog):
    exc = RuntimeError("boom " * 500 + "\nsecond line")
    with caplog.at_level(logging.WARNING):
        msg = report(logging.getLogger("t"), exc, context="Thing")
    assert len(msg) <= 140 and "second line" not in msg
    assert "second line" in caplog.text   # the whole thing is in the log


def test_notes_survive_a_locked_file(tmp_path, monkeypatch):
    from heylisten.core.events import Caption
    w = NotesWriter(tmp_path, "Locked", delay_s=60)
    w(Caption(id=1, text="Hello there.", final=True, source="mic", start_s=0, end_s=1))
    calls = {"n": 0}
    real = type(w.path).replace

    def flaky(self, target):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("locked by Dropbox")
        return real(self, target)

    monkeypatch.setattr(type(w.path), "replace", flaky)
    w.write()
    assert "Hello there." in w.path.read_text(encoding="utf-8")
