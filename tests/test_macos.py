"""The macOS port: system audio from the tap helper, MLX Whisper's output shape, the login
item, and the Mac-only glue. Tests that need a Mac are skipped elsewhere."""

import plistlib
import stat
import sys
import types

import numpy as np
import pytest

from heylisten.core import audio
from heylisten.core.transcriber import MlxWhisper, WhisperRunner
from heylisten.config import SttConfig

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")


def fake_helper(tmp_path, body: str):
    exe = tmp_path / "heylisten-syscap"
    exe.write_text(f"#!{sys.executable}\n{body}")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


@mac_only
def test_system_audio_reads_the_tap_helper(tmp_path, monkeypatch):
    # 48 kHz mono float32 after a header line, like heylisten-syscap: 0.5 s of a 0.25 tone.
    exe = fake_helper(tmp_path, (
        "import sys, struct, time\n"
        "sys.stdout.buffer.write(b'HLCAP 48000\\n')\n"
        "sys.stdout.buffer.write(struct.pack('<24000f', *([0.25] * 24000)))\n"
        "sys.stdout.flush()\n"
        "sys.stdin.read()\n"))
    monkeypatch.setenv("HEYLISTEN_SYSCAP", str(exe))
    src = audio.LoopbackSource("")
    assert isinstance(src, audio.MacTapSource) and src.name == "system"
    got = []
    src.start(got.append)
    for _ in range(100):
        if sum(len(b) for b in got) >= 8000:
            break
        import time
        time.sleep(0.02)
    src.stop()
    samples = np.concatenate(got)
    assert len(samples) == 8000                       # 0.5 s at 16 kHz
    assert np.allclose(samples, 0.25, atol=1e-4)


@mac_only
def test_system_audio_says_why_the_helper_failed(tmp_path, monkeypatch):
    exe = fake_helper(tmp_path, "import sys\nsys.stderr.write('needs macOS 14.2 or newer')\nsys.exit(1)\n")
    monkeypatch.setenv("HEYLISTEN_SYSCAP", str(exe))
    with pytest.raises(RuntimeError, match="14.2"):
        audio.MacTapSource().start(lambda b: None)


@mac_only
def test_a_named_device_such_as_blackhole_is_recorded_like_a_mic():
    src = audio.LoopbackSource("BlackHole 2ch")
    assert isinstance(src, audio.MicSource) and src.name == "system"


def test_mlx_results_look_like_faster_whisper(monkeypatch):
    calls = {}

    def transcribe(audio_, **kw):
        calls.update(kw)
        return {"language": "en", "segments": [
            {"text": " Hello there.", "no_speech_prob": 0.1,
             "words": [{"word": " Hello", "start": 0.0, "end": 0.4}, {"word": " there.", "start": 0.4, "end": 0.8}]},
            {"text": " (noise)", "no_speech_prob": 0.95, "words": []},
        ]}

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=transcribe))
    runner = WhisperRunner(SttConfig(language="en"))
    runner.model = MlxWhisper("mlx-community/whisper-large-v3-turbo")
    runner.hotwords = "Jaymi"
    text, lang, _ms, words = runner.transcribe(np.zeros(16000, np.float32), with_words=True)
    assert text == "Hello there." and lang == "en"
    assert [w.text for w in words] == ["Hello", "there."] and words[1].end == 0.8
    assert calls["word_timestamps"] is True and calls["initial_prompt"] == "Jaymi"
    assert calls["condition_on_previous_text"] is False


@mac_only
def test_login_item_is_a_launch_agent(tmp_path, monkeypatch):
    from heylisten import macos, startup

    monkeypatch.setattr(macos.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(macos, "app_bundle", lambda: None)
    assert not startup.is_installed()
    msg = startup.install()
    assert "log in" in msg and startup.is_installed()
    plist = plistlib.loads(macos.launch_agent_path().read_bytes())
    assert plist["RunAtLoad"] is True
    assert plist["ProgramArguments"][-3:] == ["-m", "heylisten", "--background"]

    app = tmp_path / "Applications" / "HeyListen.app"
    app.mkdir(parents=True)
    monkeypatch.setattr(macos, "app_bundle", lambda: app)
    startup.install()
    plist = plistlib.loads(macos.launch_agent_path().read_bytes())
    assert plist["ProgramArguments"] == ["/usr/bin/open", "-g", "-a", str(app), "--args", "--background"]
    startup.uninstall()
    assert not startup.is_installed()


@mac_only
def test_mac_wording():
    from heylisten import osnames

    assert osnames.THIS_COMPUTER == "this Mac"
    assert "Keychain" in osnames.PASSWORD_STORE
    assert osnames.HOTKEY_LABEL == "⌃⇧Space"


@mac_only
def test_mac_screenshots_folder_is_searched(tmp_path, monkeypatch):
    from heylisten import macos
    from heylisten.core.screenshots import screenshot_folders

    monkeypatch.setattr(macos, "screenshot_folder", lambda: tmp_path)   # never touch the real Desktop
    assert any(f.resolve() == tmp_path.resolve() for f in screenshot_folders())

def test_live_words_use_the_small_model_and_finished_lines_the_main_one(monkeypatch):
    used = []

    def transcribe(audio_, **kw):
        used.append(kw["path_or_hf_repo"])
        return {"language": "en", "segments": [{"text": " Hi.", "no_speech_prob": 0.0, "words": []}]}

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=transcribe))
    runner = WhisperRunner(SttConfig(language="en"))
    runner.model = MlxWhisper("main")
    runner.live_model = MlxWhisper("live")
    audio_ = np.zeros(16000, np.float32)
    runner.transcribe(audio_, with_words=True, live=True)
    runner.transcribe(audio_)
    runner.live_model = None                      # no live model: everything on the main one
    runner.transcribe(audio_, live=True)
    assert used == ["live", "main", "main"]


def test_idea_buttons_use_claude_without_local_model():
    """No local model: the buttons ask Claude; automatic ideas stay off unless ideas_cloud."""
    import time
    from heylisten.config import SuggestConfig
    from heylisten.core.ideas import IdeaCoach

    class FakeClaude:
        def available(self):
            return True, "Claude"

        def complete(self, system, user, **kw):
            return "ASK: How's the week going?\nCHAT: Any holiday plans?"

    got = []
    coach = IdeaCoach(SuggestConfig(), got.append, None, FakeClaude())
    assert not coach.available                       # automatic: local model only by default
    coach.request("small talk", "Small talk", asked=True)
    deadline = time.time() + 5
    while (coach._busy or not got) and time.time() < deadline:
        time.sleep(0.01)
    assert got and got[-1].items == [("Ask", "How's the week going?"), ("Small talk", "Any holiday plans?")]
    assert got[-1].source == "claude"
