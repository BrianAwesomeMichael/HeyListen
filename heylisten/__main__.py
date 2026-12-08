"""Entry point.

    python -m heylisten              run in the background (tray): calendar reminders, start listening from there
    python -m heylisten --listen     open the captions window and listen now
    python -m heylisten --console    captions in the terminal
    python -m heylisten --calendar   show the meetings HeyListen sees
"""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
import time
from pathlib import Path

from .config import load_config


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="heylisten", description="Live meeting captions, on this computer only.")
    p.add_argument("--config", type=Path, help="path to config.toml")
    p.add_argument("--listen", action="store_true", help="open the captions window and listen now")
    p.add_argument("--background", action="store_true", help="start in the tray without opening the home window")
    p.add_argument("--settings", action="store_true", help="open the settings window")
    p.add_argument("--console", action="store_true", help="print captions in the terminal instead of a window")
    p.add_argument("--calendar", action="store_true", help="list the meetings HeyListen sees, with clients, and exit")
    p.add_argument("--ics", help="use this iCal file or URL as the calendar (overrides config)")
    p.add_argument("--connect-google", action="store_true", help="sign in to Google Calendar (OAuth) and exit")
    p.add_argument("--install-startup", action="store_true", help="start HeyListen in the tray (menu bar) when you sign in")
    p.add_argument("--uninstall-startup", action="store_true", help="stop starting HeyListen when you sign in")
    p.add_argument("--sources", help="audio to listen to: mic, system, or mic,system (default from config)")
    p.add_argument("--file", help="replay a 16-bit WAV as if it were the mic (testing)")
    p.add_argument("--system-file", help="replay a 16-bit WAV as if it were meeting audio (testing)")
    p.add_argument("--title", help="meeting title for the notes file")
    p.add_argument("--no-notes", action="store_true", help="do not save notes for this run")
    p.add_argument("--list-devices", action="store_true", help="list microphones and speakers and exit")
    p.add_argument("--model", help="override stt.model")
    p.add_argument("--device", choices=["auto", "cuda", "cpu", "mlx"], help="override stt.device")
    p.add_argument("--no-live", action="store_true", help="only show a line once it is finished")
    p.add_argument("--no-split", action="store_true", help="only start a new line after a pause")
    p.add_argument("--suggest-after", type=float, metavar="SECONDS",
                   help="console: ask for a suggested reply this many seconds in (like the hotkey)")
    p.add_argument("--duration", type=float, metavar="SECONDS", help="console: stop after this many seconds")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler()] if sys.stderr else [])
    if not args.verbose:
        for noisy in ("httpx", "httpx2", "huggingface_hub", "faster_whisper", "anthropic"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.list_devices:
        from .core.audio import list_devices, list_speakers
        print(list_devices())
        print()
        print(list_speakers())
        return 0

    cfg = load_config(args.config)
    try:   # always keep a small log file (the tray app has no console)
        from logging.handlers import RotatingFileHandler
        cfg.data_path.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(cfg.data_path / "heylisten.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(fh)
    except OSError:
        pass
    if args.model:
        cfg.stt.model = args.model
    if args.device:
        cfg.stt.device = args.device
    if args.no_live:
        cfg.segmenter.live_partials = False
    if args.no_split:
        cfg.segmenter.split_sentences = False
    if args.no_notes:
        cfg.notes.enabled = False
    if args.sources:
        cfg.audio.sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    if args.ics:
        cfg.calendar.ics_url, cfg.calendar.google_credentials = args.ics, ""

    if args.install_startup or args.uninstall_startup:
        from .startup import install, uninstall
        print(install() if args.install_startup else uninstall())
        return 0
    if args.connect_google:
        from .core.calendar import CalendarService, GoogleCalendar
        svc = CalendarService(cfg)
        if not isinstance(svc.source, GoogleCalendar):
            print("Set [calendar] google_credentials in config.local.toml first (path to the OAuth client JSON).")
            return 1
        svc.source.connect()
        print("Connected. Upcoming:", *[f"  {m.start:%a %H:%M} {m.title}" for m in svc.refresh()], sep="\n")
        return 0
    if args.calendar:
        return print_calendar(cfg)

    from .core.audio import FileSource
    from .core.engine import Engine, build_sources

    test_audio = bool(args.file or args.system_file)
    if not (args.console or test_audio):
        # The normal app: one copy only. A second launch hands its request to the first.
        from .single import SingleInstance

        start = "listen" if args.listen else "settings" if args.settings else \
            "background" if args.background else "show"
        single = SingleInstance()
        if not single.acquire():
            if start == "background":
                return 0
            from PySide6.QtCore import QCoreApplication
            _app = QCoreApplication.instance() or QCoreApplication([])  # noqa: F841
            if single.send(start):
                logging.getLogger(__name__).info("HeyListen is already running; asked it to %s", start)
                return 0
            print("HeyListen is already running but did not answer. Quit it from the tray icon and try again.")
            return 1
        from .ui.tray import run_tray
        return run_tray(cfg, args.config, start, single)

    if test_audio:
        sources = []
        if args.file:
            sources.append(FileSource(args.file, name="mic"))
        if args.system_file:
            sources.append(FileSource(args.system_file, name="system"))
    else:
        sources = build_sources(cfg)
    meeting = None
    if cfg.calendar.ics_url or cfg.calendar.google_credentials:
        from .core.calendar import CalendarService
        svc = CalendarService(cfg)
        svc.refresh()
        meeting = svc.current_or_next()
        if meeting:
            print(f"Meeting: {meeting.title} ({meeting.client}, {meeting.when()})")
    engine = Engine(cfg, sources, notes_title=args.title or "", meeting=meeting)

    if args.console:
        return run_console(engine, sources, args.suggest_after, args.duration)
    from .ui.main_window import run_gui
    return run_gui(cfg, engine)


def print_calendar(cfg) -> int:
    from .core.calendar import CalendarService

    svc = CalendarService(cfg)
    if not svc.configured:
        print("No calendar set up. Add [calendar] ics_url (or google_credentials) to config.local.toml.")
        return 1
    meetings = svc.refresh()
    print(svc.status)
    for m in meetings:
        print(f"\n{m.start:%a %d %b %H:%M}-{m.end:%H:%M}  {m.title}   [client: {m.client}]")
        for p in m.external:
            print(f"    {p.name} <{p.email}>")
        if m.internal:
            print(f"    us: {', '.join(p.name for p in m.internal)}")
        for a in m.agenda:
            print(f"    - {a}")
        if m.join_url:
            print(f"    join: {m.join_url}")
    return 0


def run_console(engine, sources, suggest_after: float | None = None, duration: float | None = None) -> int:
    from .core.events import Caption, Notice, SpeakerUpdate, Status, Suggestion, Term

    latencies: list[float] = []
    failed = False
    names: dict[int, str] = {}

    def out(line: str) -> None:
        print(f"\r\x1b[K{line}", flush=True)

    def on_event(ev):
        nonlocal failed
        if isinstance(ev, Status):
            out(f"[{ev.state}] {ev.message} {ev.model} {ev.device}".rstrip())
            failed = failed or ev.state == "error"
        elif isinstance(ev, Notice):
            out(f"[{ev.kind}] {ev.message}")
        elif isinstance(ev, SpeakerUpdate):
            names[ev.speaker_id] = ev.display
            if ev.status != "unknown":
                out(f"    >> {ev.label} is now {ev.display} ({ev.source})")
        elif isinstance(ev, Term):
            if not ev.known and ev.status != "looking":
                out(f"    ?? {ev.term}: {ev.definition or '(no definition found)'}  [{ev.source or ev.status}]")
        elif isinstance(ev, Suggestion):
            msg = ev.text or ev.error
            out(f"    => Suggestion ({ev.status}, {ev.reason}): {msg}")
        elif isinstance(ev, Caption):
            if ev.final:
                if ev.text:
                    latencies.append(ev.latency_ms or 0)
                    who = names.get(ev.speaker_id, ev.source) if ev.speaker_id is not None else ev.source
                    marks = f"  {{{', '.join(s for s, _ in ev.terms)}}}" if ev.terms else ""
                    out(f"[{ev.start_s:6.1f}s {who:>10}] {ev.text}{marks}   ({ev.latency_ms:.0f} ms)")
            else:
                print(f"\r\x1b[K  … {ev.text[-110:]}", end="", flush=True)

    engine.subscribe(on_event)
    engine.start()
    started = time.monotonic()
    asked = False
    try:
        while not failed:
            if suggest_after is not None and not asked and time.monotonic() - started >= suggest_after:
                asked = True
                engine.suggest("reply", "--suggest-after")
            if duration is not None and time.monotonic() - started >= duration:
                break
            finished = [getattr(s, "finished", None) for s in sources]
            if finished and all(f is not None and f.is_set() for f in finished):
                time.sleep(2.5)  # let the last utterance and lookups finish
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    engine.stop()
    if latencies:
        print(f"\n{len(latencies)} captions, latency median {statistics.median(latencies):.0f} ms, "
              f"max {max(latencies):.0f} ms")
    if engine.notes is not None and engine.notes.path.exists():
        print(f"Notes: {engine.notes.path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
