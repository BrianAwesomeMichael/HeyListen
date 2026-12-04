"""Entry point: `python -m heylisten [--console] [--file x.wav] [--list-devices]`."""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
import time
from pathlib import Path

from .config import load_config


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="heylisten", description="Live meeting captions, on this PC only.")
    p.add_argument("--config", type=Path, help="path to config.toml")
    p.add_argument("--console", action="store_true", help="print captions in the terminal instead of a window")
    p.add_argument("--file", help="feed a 16-bit WAV file instead of the mic (testing, latency)")
    p.add_argument("--list-devices", action="store_true", help="list microphones and exit")
    p.add_argument("--model", help="override stt.model")
    p.add_argument("--device", choices=["auto", "cuda", "cpu"], help="override stt.device")
    p.add_argument("--no-live", action="store_true", help="only show a line once it is finished")
    p.add_argument("--no-split", action="store_true", help="only start a new line after a pause")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.verbose:
        for noisy in ("httpx", "httpx2", "huggingface_hub", "faster_whisper"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.list_devices:
        from .core.audio import list_devices
        print(list_devices())
        return 0

    cfg = load_config(args.config)
    if args.model:
        cfg.stt.model = args.model
    if args.device:
        cfg.stt.device = args.device
    if args.no_live:
        cfg.segmenter.live_partials = False
    if args.no_split:
        cfg.segmenter.split_sentences = False

    from .core.audio import FileSource, MicSource
    from .core.engine import Engine

    source = FileSource(args.file) if args.file else MicSource(cfg.audio.mic_device)
    engine = Engine(cfg, source)

    if args.console:
        return run_console(engine, source)
    from .ui.main_window import run_gui
    return run_gui(cfg, engine)


def run_console(engine, source) -> int:
    from .core.events import Caption, SpeakerUpdate, Status

    latencies: list[float] = []
    failed = False
    names: dict[int, str] = {}

    def on_event(ev):
        nonlocal failed
        if isinstance(ev, Status):
            print(f"[{ev.state}] {ev.message} {ev.model} {ev.device}".rstrip(), flush=True)
            failed = failed or ev.state == "error"
        elif isinstance(ev, SpeakerUpdate):
            names[ev.speaker_id] = ev.display
            if ev.status != "unknown":
                print(f"\r\x1b[K    >> {ev.label} is now {ev.display} ({ev.source})", flush=True)
        elif isinstance(ev, Caption):
            if ev.final:
                if ev.text:
                    latencies.append(ev.latency_ms or 0)
                    who = names.get(ev.speaker_id, "?") if ev.speaker_id is not None else "?"
                    print(f"\r\x1b[K[{ev.start_s:6.1f}s {who:>10}] {ev.text}"
                          f"   ({ev.latency_ms:.0f} ms, whisper {ev.compute_ms:.0f} ms)", flush=True)
            else:
                print(f"\r\x1b[K  … {ev.text[-110:]}", end="", flush=True)

    engine.subscribe(on_event)
    engine.start()
    try:
        while not failed:
            if getattr(source, "finished", None) is not None and source.finished.is_set():
                time.sleep(1.5)  # let the last utterance finalize
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    engine.stop()
    if latencies:
        print(f"\n{len(latencies)} captions, latency median {statistics.median(latencies):.0f} ms, "
              f"max {max(latencies):.0f} ms")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
