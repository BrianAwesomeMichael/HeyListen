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

- **Local first.** Audio never leaves the machine. Only redacted text goes to Claude: a short snippet on a hotkey or detected question, and the whole meeting's transcript for the end-of-meeting review (Settings > "Rate my performance after meetings" > Never turns that off).
- **Privacy.** Medical content may be sensitive. Make a redaction step (names, dates of birth, IDs) before any text goes to a cloud API, and make it easy to turn the cloud off entirely.
- **Consent.** Do not save raw audio by default. Show an indicator while transcribing. Transcript saving may need participants' consent depending on location and workplace rules.
- **Start in Python, keep it portable.** Keep the core engine separate from the UI so it can be wrapped as a standalone app later (Tauri or Electron).

## Hardware

- Main PC: RTX 4080 (16 GB), 128 GB RAM. Test PC: RTX 5080 (16 GB), 64 GB RAM.
- Mac: Apple Silicon (MLX Whisper large-v3-turbo on the GPU, Ollama works well), macOS 14.2+. See "On a Mac" below.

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

- **Audio capture:** two sources, each with its own VAD and caption stream, sharing one Whisper model. (1) Microphone, for in-room speech. (2) System loopback, for call audio: WASAPI loopback via `soundcard` on Windows; on macOS a Core Audio process tap (the `heylisten-syscap` helper), or a virtual device such as BlackHole. When both are on and the call plays through speakers, the mic's copy of a line that also arrived as call audio is dropped (text similarity within 8 s).
- **Speech to text:** `faster-whisper` with large-v3-turbo on the desktop, a smaller model on the laptop. Use voice activity detection (Silero VAD) and stream in short chunks.
- **Speaker identification:** a voice embedding (WeSpeaker ResNet34, ONNX via `sherpa-onnx`, CPU, ~50 ms per line) for each finished line; lines are grouped into session speakers by cosine similarity. Saved voiceprints of named people (`voices.json` in the local data folder, outside Dropbox) are matched so people are recognized in later meetings. Unknown voices show "Speaker N"; clicking assigns a name. Names are also guessed from speech: "I'm Jaymi" names the voice; after "Hey Jaymi…", the next different voice to answer is shown as "Jaymi?" until it happens again or is confirmed. Known names are passed to Whisper so it spells them consistently. Limit: one speaker per line; overlapping speech inside a line is not split (pyannote could add that later).
- **Translation:** detect language per segment. Translate with a local model through Ollama (a 14B-class model fits in 16 GB VRAM). Show English by default, with an Original toggle.
- **Term detector:** a built-in glossary of ~185 clinical terms and acronyms with plain-English definitions (`heylisten/data/medical_glossary.json`), plus your own `glossary.json` in the data folder (lookups, "I know this" marks, terms you add). Matches word forms ("titrating" → titrate) and only matches all-caps acronyms in capitals ("PE", not "pe"). Words not in the glossary are flagged when they are acronym-like or rare (word-frequency list), and defined by, in order: a local LLM via Ollama if configured, Claude if signed in, then Wikipedia's first sentence (labelled). Only the single word is sent for a lookup. Terms are underlined in the captions; clicking one jumps to its card. Select text in a caption and right-click to look it up, or type in the "Look up a word" box. "I know this" hides a term everywhere; it can be shown again.
- **Suggestions:** on hotkey (Ctrl+Shift+Space, global, works while the meeting app has focus), the "Suggest a reply" button, or when a question names me (`[suggestions] my_name`), send the last 60 seconds of redacted transcript to Claude (Opus 5.5, low effort). Redaction: speaker names become Person A/B (put back locally in the reply), other likely names become [NAME], dates, IDs, phone numbers, emails and addresses are removed. Returns one short suggested reply, with Shorter and Ask a question instead options. Always a draft; I decide what to say. Agenda context comes with step 8.
- **Home window:** opens when you start HeyListen (and when you click the tray icon): what is left to set up, today's meetings with the selected one's agenda and attendees, your goals from the last review, your latest score and trend, and recent notes. Closing it keeps HeyListen running in the tray. Only one copy runs: starting it again brings up the running one (`--listen` and `--settings` are handed over too).
- **Settings window:** calendar address (with a Test button), reminder minutes, auto-listen, your name, Claude API key, after-meeting review, notes folder, start with Windows. Saved to `config.local.toml` and applied without a restart.
- **Calls through speakers:** when the call plays through your speakers, the mic hears it too. Mic lines (and live mic text) that mostly repeat what the call audio said in the last 25 seconds are dropped, even when split or worded differently. Voices on the mic and voices in the call audio are told apart separately and never matched with each other, so a conference room or someone walking in works; with a headset, Settings > "everything on my mic is me" skips voice matching for the mic (`[speakers] mic_is_me`). Click your own name on a caption once and your voice is known from then on. Call voices are compared, with a stricter match (`call_match_threshold`), and a voice only learns from clear matches so it cannot drift into "everyone". English only by default (`[stt] language`), which stops made-up Spanish from background noise; attendee names are no longer given to Whisper as hints (it printed them during silences) and are spelled right afterwards instead. Name guesses must be someone in the meeting or someone you've met.
- **Captions window:** End meeting button; View: full, captions only, or a compact strip of the last lines; ⋯ menu: take a screenshot, save screenshots you copy (Win+Shift+S), don't save this meeting, record audio for testing (saved to `recordings/` in the data folder, replay with `--file mic.wav --system-file system.wav`).
- **Terms, your way:** a studio glossary (`heylisten/data/studio_glossary.json`: AE = After Effects, PO, SOW, VO, VFX, MLR, IFU…) wins over medical meanings. Lookups are told what the company does (`[company] about`) and get the line the word was heard in (redacted). Everyday words are skipped when Claude says they are common. ✕ hides a term for today; "Wrong?" gives the next meaning, lets you type the right one, hides it for a week, or marks it "not a term".
- **Wrap-up after each meeting:** tabs for Summary, To-dos, How you did and Suggestions. To-dos are split into yours and each other person's (change whose it is with the name box); each is due the next working day (`[todos] default_days`) unless a deadline was said in the meeting ("by Friday" → that date, marked ★). Pick the job (from ClickUp, guessed from a job code like ACM101 in the title or the summary): the client follows from the job and the notes move to `Meeting Notes/<Client>/<Job>/`. Your to-dos can be added to the job's ClickUp list, assigned to you, with the due date. "Informal meeting: don't count it" works before or after the review. Rate each suggestion (good, misheard, wrong, not my style, this sucks, what I'd have said), which later suggestions learn from; or delete the meeting.
- **Tasks:** a task manager (home ▸ Tasks): your to-dos grouped Overdue / Today / Tomorrow / This week / Later, and what you're waiting on from others, per person. Click a date to change it; ⋯ to edit, choose the job, make it someone else's, read the meeting's notes, or send it to ClickUp. Kept in `todos.json` in the data folder.
- **ClickUp:** Settings ▸ ClickUp: paste a personal API token (ClickUp ▸ Settings ▸ Apps), kept in Windows Credential Manager. HeyListen reads the jobs (one list per job, "ACM101 - Lobby Video Wall", inside a client folder in the PROJECTS space, `[clickup] space`) every hour and caches them in `clickup_jobs.json`, and creates tasks for to-dos you send: yours go to your personal list (`[clickup] my_list`), under client ▸ job like the projects; other people's go to the job's list. Transcripts never go to ClickUp.
- **Notes inside the app:** home ▸ Notes (or the Notes tab) lists every meeting's notes with search and a client filter, and shows them formatted with the summary and to-dos first and screenshots in place. The agenda tab shows "Last time with them": the summary of the last meetings with the same people, client or job.
- **Home window:** today's meetings; tabs for the agenda and recent notes; a side panel (collapse with ⟩) with your to-dos and how you're doing; the "Get set up" list on top until it's done or closed (✕; bring it back from the link under the panel or Settings ▸ Home window).
- **You were asked something:** the card pops up while they're still talking, as soon as your name is heard, then shows "Asked: …" (what they want, in a few words) above a suggested reply from Claude (Opus answered faster than Haiku in tests; `[cloud] fast_model` to change). A question aimed at "you" right after you spoke counts even without your name. Optional: a local Ollama model (`[suggestions] local_model`, e.g. qwen3.5:9b) answers first on this PC ("QUICK ANSWER · ON THIS PC") and Claude's answer replaces it when it arrives; it also decides unclear questions.
- **You could say:** a card that helps you take part, not just answer: small talk at the start of a meeting (the day, season, people), and when you've been quiet a while, a question to ask and something to add from what's being discussed. Buttons: Give me an idea, Small talk. Runs on the local model.
- **👍 / 👎:** on the answer card, on each "You could say" line and under the wrap-up summary. 👎 asks what was wrong (or what you'd have said; for a summary, what should be different). Your ratings go into the next prompts as examples, for the local model and Claude alike, so both learn your style. Kept in `suggestion_feedback.json` in the private data folder; the wrap-up's Suggestions tab shows what you already rated.
- **Local only** (Settings, or `[cloud] local_only = true`): everything that would go to Claude (replies, wrap-up, review, definitions) runs on the local model instead. Free and private; a little less accurate (in a test wrap-up it took 8 s and added a few guesses).
- **Terms you like:** 👍 Helpful keeps a term showing and tells the lookup which words you want explained; "I know this" and the wrong-meaning options are under More ▾.
- **Who said this line:** click a speaker label ▸ "This line is someone else…" when two people on a call got one label: that line and the ones that sound like it move to the right person, and their voice is saved. Renaming a voice to a different person no longer moves the old person's saved voice (only spelling fixes do), and saved voices need a clearer match on call audio.
- **Voices:** a 1–2 second line makes an unreliable voiceprint, so only lines of 2.5 s or more can start a new voice; shorter ones go to the closest voice. Two voices that turn out to be the same person (or that you give the same name) are merged, and their earlier lines are relabelled.
- **Meeting types:** from the title (Discovery, Kickoff, Review, Planning, Huddle, else Client meeting / Internal; `[meeting_types]` to change). Reference documents in `_Reference/<Type>/` are only used for that type of meeting.
- **Rate my performance:** when a meeting window closes, HeyListen reviews how you did. It works out which voice is you (your name, or on a call the voice on your mic; otherwise it asks), measures talk share, pace, questions asked, longest stretch, filler and hedging words and talking over people, and sends the redacted transcript with those numbers to Claude (Opus 5.5, medium effort) with instructions to be blunt. You get a score out of 10, what hurt you (with quotes), three things to do next meeting, and a rewrite of your weakest moment. The next review checks whether you did those three things. Reviews are kept in `coaching.json` in the private data folder. Without Claude you still get the numbers and a rule-based verdict.
- **Background app (tray):** `python -m heylisten` runs in the tray, checks the calendar every 5 minutes, and shows a reminder card 10, 5 and 1 minutes before each meeting (`[calendar] remind_minutes`) with time, client, attendees, agenda, Start listening and Join call. Opening the app late fires only the closest reminder. `--install-startup` starts it with Windows. The captions window for a calendar meeting adds the mockup's left column: agenda (click an item to mark it done), the client's people, our people.
- **Clients and notes folders:** notes are saved in `Dropbox/Meeting Notes/<Client>/` (and `<Client>/<Job>/` once a job is picked). The client comes from attendee email domains: our own domains (`[company] domains`, gomeditech.com) never count; configured `[[clients]]` (Boston Scientific: bsci.com, Abbott: abbott.com; use the same names as the ClickUp client folders) win; any other work domain becomes a folder (acme-health.com → "Acme Health"); only us → "Internal". Later: ClickUp / our server as the source of truth.
- **People:** every attendee is remembered in `people.json` (data folder): name, email, client, meetings, with our people marked as us. Attendee names are Whisper spelling hints, are offered first when naming a voice, and turn a heard first name into the full name ("I'm Jaymi" or a saved voice "Jamie" → "Jaymi Lopez", sound-alike match against today's attendees). Saved voices are renamed to the attendee's full name.
- **Reference documents:** .pdf .docx .md .txt files in `Meeting Notes/_Reference/` (all meetings) or `Meeting Notes/<Client>/_Reference/` (tray menu: "Add reference documents…"). Split into passages and searched (BM25) with the last minute of transcript plus the agenda; the best matches (up to 3,000 characters) go to Claude with each suggestion, and the card says which files were used. Nothing is trained or uploaded in bulk.
- **Integrations:**
  - Google Calendar (read only): the calendar's secret iCal address (`ics_url`), or the Calendar API with OAuth (`google_credentials` + `--connect-google`). Gives title, time, attendees with emails, agenda from the description, join link; declined and all-day events are skipped.
  - ClickUp API (personal token): the job list, and to-dos as tasks in the job's list. Later: past notes for the same recurring meeting, the summary as a doc.
  - Email: optional, via the user's own mail client or SMTP.
- **Notes writer:** saves `Documents/Meeting Notes/YYYY-MM-DD <title>.md` a second after every finished line (atomic rewrite), so nothing is lost if the app crashes and speaker names fixed later are fixed in earlier lines too. Includes speakers, the terms to know with definitions, and the transcript with times. No file is made if nothing was said. Still to do (step 9): generate Decisions, Action items and Follow-ups at the end.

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

Status: steps 1-5, 7 and the Calendar half of 8 work: tray app with calendar reminders and agenda ->
mic + system audio -> faster-whisper -> speaker names -> terms to know -> notes per client in Dropbox;
Claude suggestions (with agenda and reference documents) once signed in; wrap-up with summary, to-dos with
due dates and the job; tasks; ClickUp jobs and tasks; notes reader. Next: 6 (translation), 10 (packaging).

```powershell
# Keep the virtual environment OUTSIDE Dropbox: the CUDA libraries are several GB.
py -3.12 -m venv $HOME\venvs\heylisten
$HOME\venvs\heylisten\Scripts\Activate.ps1
pip install -e ".[dev]"

HeyListen.bat                               # or double-click it: same as below, no console window
HeyListen.bat --listen                      # any option below works with the batch file too
python -m heylisten                         # home window + tray: reminders, start listening from there
python -m heylisten --settings              # the settings window
python -m heylisten --background            # tray only (what starting with Windows uses)
python -m heylisten --install-startup       # start it with Windows (--uninstall-startup to undo)
python -m heylisten --calendar              # check what it sees: meetings, clients, agenda
python -m heylisten --listen                # open the captions window and listen now
python -m heylisten --listen --title "Care Team Sync"  # name the notes file
python -m heylisten --sources system        # call audio only (e.g. headphones)
python -m heylisten --list-devices          # mics and speakers; set them in config.toml
python -m heylisten --console               # captions in the terminal, with per-line latency
python -m heylisten --console --system-file call.wav   # replay a 16-bit WAV as call audio
pytest
```

### On a Mac

Needs macOS 14.2 or newer (for system audio without extra software) and the Xcode command line
tools (`xcode-select --install`). Apple Silicon runs Whisper on its GPU through MLX; Intel Macs use the
CPU with a smaller model. About 4 GB of disk: 3 GB of packages, ~350 MB of models on first run.

```bash
./mac/setup.sh          # Python env in ~/venvs/heylisten, the system-audio helper, ~/Applications/HeyListen.app
```

Then open **HeyListen** from Applications or Spotlight. It lives in the menu bar (the H icon) and shows
in the Dock only while one of its windows is open. Everything in the list above works with
`~/venvs/heylisten/bin/python -m heylisten …` too. What is different on a Mac:

- **Permissions:** the first time it listens, macOS asks for the Microphone and for System Audio Recording
  (the other side of a call). If you said no: System Settings ▸ Privacy & Security ▸ Microphone /
  Screen & System Audio Recording ▸ HeyListen.
- **System audio:** captured by `heylisten-syscap`, a small Swift helper using a Core Audio process tap
  (`mac/syscap/`). Nothing is installed in the system and nothing is written to disk. To use BlackHole
  or another virtual device instead, set `[audio] system_device = "BlackHole"`.
- **Speed (M1 Pro):** two Whisper models share the GPU. The words shown while someone talks come from
  base.en, updated every 0.25 s and ~0.1 s behind the speaker; each finished line is written by
  small.en (4-bit), ~0.9 s after the speaker pauses. For more accurate lines (rare terms, accents) at
  about twice the delay, set `[stt] mlx_model = "mlx-community/whisper-large-v3-turbo-q4"`.
- **Messages and reminders:** reminder cards and short messages appear at the screen's corner even while
  another app is in front (macOS doesn't show notifications from a Python process, so HeyListen draws its own).
- **Hotkey:** ⌃⇧Space (Control-Shift-Space) asks Claude about the last minute, from any app.
- **Screenshots:** ⌘⇧4 / ⌘⇧5 files from your screenshot folder (Desktop unless you moved it), and
  ⌃⌘⇧4 copies, are kept with the meeting's notes.
- **Start at login:** Settings ▸ Start at login (or `--install-startup`) adds a LaunchAgent,
  `~/Library/LaunchAgents/com.heylisten.app.plist`.
- **Keys:** the Claude key and ClickUp token are kept in your login Keychain. Private data is in
  `~/Library/Application Support/HeyListen`; notes go to Dropbox if it is installed, else `~/Documents/Meeting Notes`.
- **Captions window:** floats over full-screen Zoom / Teams / Meet and follows you to every Space.
- **Updating:** `git pull` is enough (the app runs this folder's code). Run `mac/build_app.sh` again after
  moving the folder; macOS then asks for the permissions again, because the app is signed on this Mac.

Connect Google Calendar: home window > Settings (or tray icon > Settings…). Paste the calendar's secret
address (Google Calendar > Settings > your calendar > Integrate calendar > "Secret address in iCal format"),
press Test, then Save. It is stored in `config.local.toml` (private, not in git). If your Workspace admin has turned that off, use OAuth instead: create a
Google Cloud project, enable the Google Calendar API, create an OAuth client of type "Desktop app", download
its JSON, set `google_credentials` to its path, and run `python -m heylisten --connect-google` once.

Suggested replies and performance reviews need Claude: Settings > Sign in to Claude opens the Claude
Console, you create a key and paste it, and it is checked and kept in Windows Credential Manager (not in a
file). `ant auth login` or `ANTHROPIC_API_KEY` also work. Errors on screen are one short sentence; the full
details go to `heylisten.log` in the data folder (rotated, at most about 3 MB). Set your name in Settings too, so questions that name you trigger a suggestion
and reviews know which voice is you. Everything else works without Claude.

The first run downloads the Whisper model (about 1.6 GB) to the Hugging Face cache and the voice model
(26 MB) to the data folder (`%LOCALAPPDATA%\HeyListen` by default). Delete `voices.json` there to forget all
voices, or `glossary.json` to reset your terms. Settings are in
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
