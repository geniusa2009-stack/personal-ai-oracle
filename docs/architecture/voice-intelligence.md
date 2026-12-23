# Phase 4: Voice Intelligence

Status: **built and measured on synthetic speech; not yet tried with the owner's voice or microphone.**
whisper.cpp 1.9.6 and large-v3-turbo q5_0 are installed. The real microphone has never been opened.

## Measured on this Mac (M3, 8 GB), 2026-12-23

`python bench_speech.py` with macOS voices. These voices are clean and none has an Egyptian accent, so treat the error
rates as an upper bound on quality. "Egyptian" and "mixed" are Egyptian wording read by the Modern Standard voice.

| Language setting | English WER/CER | Arabic | Egyptian wording | Mixed | Median latency |
|---|---|---|---|---|---|
| Automatic, with Oracle's routing | 7 / 2% | 7 / 3% | 38 / 7% | 31 / 18% | 3.3-3.7 s |
| Arabic fixed | unusable (100%) | 7 / 3% | 38 / 7% | 22 / 20% | 1.3-1.8 s |
| Whisper's own automatic (before routing) | 3 / 1% | 7 / 3% | 38 / 7% | 78 / 48% | 2.4 s |

Model load 0.6-0.7 s. Peak process memory 773-826 MB. The small model is not downloaded and has not been measured.

- Whisper's own language detection labels a mixed sentence "English" and drops the Arabic. Oracle runs a short
  detection pass and picks Arabic on any real sign of it (probability 0.03 or more). The threshold comes from these
  synthetic clips and needs checking on real speech.
- Much of the Egyptian WER is spelling (النهار ده / النهارده, الظهر / الضهر). Word errors can still defeat a command,
  so status matching accepts how the question was actually heard.
- With fixed Arabic, replies arrive about twice as fast. It suits someone who rarely speaks English-only sentences.

To measure real accuracy: record clips named `egyptian-1.wav` with `egyptian-1.txt`, then
`python bench_speech.py --clips folder/`.

## Models, integrity and memory

- Each model is pinned by size, SHA-256 and repository revision, and its license must be on the accepted list; a file
  that differs is refused. Oracle never downloads models.
- Automatic selection takes turbo-q5 if free memory allows (~1.1 GB with headroom), otherwise the small model if it
  has been downloaded. A chosen model can fall back to small when "Use the small model when memory is short" is on.
- One large model at a time. The model loads on first use, is freed after the idle time, and is dropped early when
  macOS reports critical memory pressure or almost nothing is free.

## Third-party MCP tools

Oracle could declare MCP tools but had no client for third-party servers. `mcp_tools.py` adds one. The owner lists
servers and tools in `~/.personal_ai_oracle/mcp_servers.json` (not editable from the web page; the file format is in the
module). Calls go through the capability gateway, so writing, destructive and undeclared effects need approval. They are
reachable by voice ("use <name> ...", "استخدم <name> ...") and by the agents' planner. Servers get no API keys. Tested
with a stand-in server only; no real third-party server is configured.

## The test that hung

One full run stalled for 14 minutes. It did not reproduce (15 runs of that test, several of the suite). The stuck child
was a script the test had just written and executed directly, and launching it is the only step there with no time
limit. That is the likely cause, not a proven one. Tests now run stand-ins as `python script.py`, start-up failures
have bounded-time tests, and `pytest.ini` prints every stack after 120 s.

## How it fits

    browser (Control Center, Voice)  --16 kHz PCM, loopback + owner token-->  speech_api
    speech_engine: endpointing, whisper.cpp or MLX Whisper, macOS `say`
    speech_commands --> oracle_contracts (status) | capability_gateway (memory, apps) | agent_orchestrator | ai_core

No second assistant and no new intelligence engine. `voice_engine.py` (writing style) is unchanged, and spoken words are
never added to it as writing samples.

## Safety rules

- Microphone, wake word and outside AI services are off by default.
- The microphone opens only on a press (or an explicit "start listening"), and is released on release, on leaving the
  Voice screen and on closing the page.
- Recorded audio and conversations are held in memory only (Voice Studio samples are the exception; see
  [voice-identity.md](voice-identity.md)).
- Voice never approves or sends. Opening an app or running agents is a proposal confirmed on screen (once, within two
  minutes), and then passes the gateway and its approval as usual.
- A local Ollama model is called directly with no fallback. An outside service needs the owner's opt-in and receives
  the spoken conversation, not stored memories.
- Wake word: speech is transcribed locally and dropped unless it starts with the wake phrase. It is a transcript match,
  not a dedicated detector, so the model runs for every utterance while it is on.

## Commands (Arabic, English, mixed)

status ("what's pending", "ايه اللي مستنيني") · remember ("remember…", "افتكر ان…") · recall ("what do you remember
about…", "فاكر ايه عن…") · open an app ("open…", "افتح…") · agents ("start a task to…", "اعمل تاسك…") · stop
("stop", "اسكت") · anything else is conversation and needs a model (local, or outside with consent).

## Recognition options

| Option | Download | RAM | License | Verdict |
|---|---|---|---|---|
| whisper.cpp large-v3-turbo q5_0 | 574 MB | 0.8 GB measured | MIT | **In use** |
| whisper.cpp small q8_0 | 264 MB | ~0.6 GB est. | MIT | Supported fallback, not downloaded |
| MLX Whisper turbo q4 | 464 MB | ~1.4 GB est. | conversion repo states none | Dropped: its files have no pinned checksum or license |
| IbrahimAmin code-switched Egyptian Whisper small | 969 MB | ~1.5 GB est. | Apache-2.0 | Candidate if real-speech accuracy is poor; needs conversion |
| Pipecat 1.19 | package | - | BSD-2-Clause | Not used |

## Speech output options

| Option | Download | RAM | License | Verdict |
|---|---|---|---|---|
| macOS `say` (Samantha, Majed) | none | negligible | part of macOS | **Default.** Majed is Modern Standard Arabic, not Egyptian |
| VoiceTut-TTS GGUF q8_0 (audio.cpp) | 1.35 GB | ~2.5 GB peak (their GPU figure) | Apache-2.0; its audio tokenizer is under Boson's Higgs Audio 2 community license (extra terms above 100,000 annual users) | Best Egyptian candidate. Published speed is 1.3–2.8× slower than real time on a GTX 16xx; unknown on M3. Not integrated |
| NAMAA Egyptian TTS | ~5.4 GB repository | not stated | MIT | Too large for 8 GB beside recognition |
| Piper ar_JO | 63 MB | small | MIT repository; check each voice's card | Jordanian, not Egyptian |

`ORACLE_TTS_COMMAND` (a JSON argument list with `{text_file}` and `{out}`) plugs in another local synthesizer without
code changes. It is read from the environment only, so the web page cannot set it.

## Using it

`brew install whisper.cpp`, the verified model in `~/.personal_ai_oracle/models/`, then allow the microphone in Voice
settings. Run `python control_center.py`.

## Not done

- No recognition of a real person's speech yet.
- Endpoint thresholds are untuned for a real room; steady loud noise would read as speech.
- Echo cancellation and barge-in are untested with real speakers.
- Listening stops when you leave the Voice screen; there is no background or menu-bar listening.
- Identity: there is no identity engine yet (Phase 8); voice uses the owner scope and Oracle's persona.
- Device selection needs a browser that lists devices; speaker selection needs `setSinkId`.

## Open Phase 3 (notifications) gaps

| Gap | Needs |
|---|---|
| Mobile push | A service and credentials the owner chooses |
| Commitments and deadlines in incoming messages | Detection over received messages; only the owner's sent replies are scanned |
| Click a notification to open the Control Center | A notification helper; `osascript` cannot do it |
| Confirm notifications actually appear | The owner's check of the test notification |
| Better commitment detection than phrase matching | A model, with an evaluation set |
| APScheduler and ntfy from the directive | Not used; decide whether either is still wanted |

## Egyptian tuning, measured 2026-12-23
24 clips (12 Egyptian sentences, two computer voices: macOS Majed and the local VoiceTut). Character error 5-7%, word
error 25-29%, mostly spelling variants and dropped short words. An Egyptian initial prompt, beam size 5 and both
together changed nothing measurable, so none was adopted. What was fixed: misheard forms of "what's waiting for me"
now reach the status command. A real gain probably needs an Egyptian fine-tuned model (a new download) and recordings
of a person; computer voices cannot show accent accuracy.
