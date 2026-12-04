# Meeting Focus Assistant

A local-first meeting companion that helps me stay on track in meetings. It shows live captions with speaker names, translates other languages, explains complex medical terms, suggests replies, and saves notes.

Design mockups: https://claude.ai/artifact/GLCorv9CQqjHr43ofko695 (live view and after-meeting summary). Match these layouts.

## Goals

1. Live captions of meeting audio and my laptop mic, shown in a small always-on-top window.
2. Speaker names from voice recognition, with a "Name?" prompt for unknown voices.
3. Auto-translation of non-English speech into English.
4. "Terms to know" panel: detects complex medical terms and acronyms, shows a short definition, and lets me check "I know this" so a term stops appearing.
5. Agenda from Google Calendar and past notes/actions from ClickUp.
6. Suggested replies from Claude, via hotkey or when I am asked a question.
7. Notes are ALWAYS saved locally as Markdown. Sending to ClickUp or email is optional.

## Principles

- **Local first.** Audio never leaves the machine. Only short text snippets go to Claude, and only on a hotkey or detected question.
- **Privacy.** Medical content may be sensitive. Make a redaction step (names, dates of birth, IDs) before any text goes to a cloud API, and make it easy to turn the cloud off entirely.
- **Consent.** Do not save raw audio by default. Show an indicator while transcribing. Transcript saving may need participants' consent depending on location and workplace rules.
- **Start in Python, keep it portable.** Keep the core engine separate from the UI so it can be wrapped as a standalone app later (Tauri or Electron).

## Hardware

- Main PC: RTX 4080 (16 GB), 128 GB RAM. Test PC: RTX 5080 (16 GB), 64 GB RAM.
- Later: laptop or Mac. Use smaller models there. Apple Silicon runs Whisper and Ollama well.

## Architecture

```
audio capture -> VAD -> Whisper (faster-whisper) -> transcript stream
                                        |
          diarization (pyannote) -> speaker names (voice embeddings)
                                        |
        term detector (glossary + local LLM) -> Terms panel
        language detect -> translation (local LLM or Whisper translate)
        hotkey / question detected -> redact -> Claude API -> suggestion
                                        |
                                 notes writer (Markdown, always)
                                        |
                       optional: ClickUp, email
UI: always-on-top overlay window subscribed to the transcript stream
```

### Components

- **Audio capture:** two sources mixed or tagged separately. (1) Microphone, for in-room speech. (2) System loopback, for call audio. On Windows use WASAPI loopback (`soundcard` or `pyaudiowpatch`). On macOS use a virtual device such as BlackHole.
- **Speech to text:** `faster-whisper` with large-v3-turbo on the desktop, a smaller model on the laptop. Use voice activity detection (Silero VAD) and stream in short chunks.
- **Speaker identification:** a voice embedding (WeSpeaker ResNet34, ONNX via `sherpa-onnx`, CPU, ~50 ms per line) for each finished line; lines are grouped into session speakers by cosine similarity. Saved voiceprints of named people (`voices.json` in the local data folder, outside Dropbox) are matched so people are recognized in later meetings. Unknown voices show "Speaker N"; clicking assigns a name. Names are also guessed from speech: "I'm Jaymi" names the voice; after "Hey Jaymi…", the next different voice to answer is shown as "Jaymi?" until it happens again or is confirmed. Known names are passed to Whisper so it spells them consistently. Limit: one speaker per line; overlapping speech inside a line is not split (pyannote could add that later).
- **Translation:** detect language per segment. Translate with a local model through Ollama (a 14B-class model fits in 16 GB VRAM). Show English by default, with an Original toggle.
- **Term detector:** a local glossary file `glossary.json` (term, definition, known flag). Match terms in the live transcript. For unknown terms, ask the local LLM for a one-line definition and append it to the glossary. Checking "I know this" sets `known: true`; known terms are hidden but can be shown again.
- **Suggestions:** on hotkey (Ctrl+Shift+Space) or when a question to me is detected, send the last 60 seconds of redacted transcript plus the agenda to the Anthropic API. Return one short suggested reply, with Shorter and Ask a question instead options. Always a draft; I decide what to say.
- **Integrations:**
  - Google Calendar API (read only): today's meeting title, time, attendees, agenda from the description.
  - ClickUp API: read past notes/actions for the same recurring meeting; write the summary and action items as a task or doc.
  - Email: optional, via the user's own mail client or SMTP.
- **Notes writer:** appends to `Documents/Meeting Notes/YYYY-MM-DD <title>.md` continuously, so nothing is lost if the app crashes. At the end, generate Decisions, Action items and Follow-ups.

## Suggested stack

- Python 3.11+, `faster-whisper`, `pyannote.audio`, `silero-vad`, `soundcard`
- Ollama for local LLMs
- `anthropic` SDK for suggestions and summaries (API key in an environment variable, never committed)
- UI for v1: PySide6 (Qt), frameless always-on-top window
- Config in `config.toml`; local data in a `data/` folder that is gitignored

## Build order

1. **Captions only:** capture mic audio, transcribe with faster-whisper, show in a simple window. Measure latency.
2. **System audio:** add loopback capture and test with a real call.
3. **Notes writer:** continuous Markdown save. Make "always save" the default.
4. **Terms panel:** glossary matching, definitions, "I know this" persistence.
5. **Speakers:** diarization, voice embeddings, name prompt.
6. **Translation:** language detection and Original/English toggle.
7. **Claude suggestions:** hotkey, redaction step, suggestion card.
8. **Calendar and ClickUp:** read agenda and past notes; write summary and actions.
9. **After-meeting summary screen** and optional send options.
10. **Packaging:** standalone app, installer, settings screen, laptop profile with smaller models.

## Getting started

Status: step 1 (captions) and step 5 (speakers) work: mic -> Silero VAD -> faster-whisper -> speaker
embedding -> captions window with names. Live words and sentence splitting can be toggled in the footer.

```powershell
# Keep the virtual environment OUTSIDE Dropbox: the CUDA libraries are several GB.
py -3.12 -m venv $HOME\venvs\heylisten
$HOME\venvs\heylisten\Scripts\Activate.ps1
pip install -e ".[dev]"

python -m heylisten                    # captions window, default mic
python -m heylisten --list-devices     # pick a mic, then set [audio] mic_device in config.toml
python -m heylisten --console          # captions in the terminal, with per-line latency
python -m heylisten --console --file test.wav   # replay a 16-bit WAV; prints median latency
pytest
```

The first run downloads the Whisper model (about 1.6 GB) to the Hugging Face cache and the voice model
(26 MB) to the data folder (`%LOCALAPPDATA%\HeyListen` by default). Delete `voices.json` there to forget all voices. Settings are in
`config.toml`; per-machine overrides go in `config.local.toml` (gitignored).

Code layout: `heylisten/core/` is the engine and never imports the UI; `heylisten/ui/` is the PySide6 window.

## Open questions

- Which meeting platforms do I use most (Teams, Zoom, Meet)?
- What is my workplace policy on AI tools that process meeting audio?
- Should suggestions run automatically on questions, or only on hotkey?
- Where should the voice embeddings be stored, and should they be encrypted?

## Not in scope for v1

- Recording or saving raw audio
- Joining calls as a bot
- Sending anything to participants
