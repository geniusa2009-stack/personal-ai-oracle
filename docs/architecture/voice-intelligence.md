# Phase 4: Voice Intelligence

Status: **partial**. Built and tested with synthetic audio and a stand-in recognizer. No recognition model has been
downloaded, the real microphone has never been opened, and accuracy, latency and memory use on this Mac are unmeasured.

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
- Recorded audio and conversations are held in memory only.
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

Sizes and licenses read from Hugging Face and PyPI on 2026-12-23. RAM figures are estimates, not measurements.
None of these has been compared on the owner's speech yet.

| Option | Download | RAM est. | License | Verdict |
|---|---|---|---|---|
| whisper.cpp large-v3-turbo q5_0 | 574 MB | ~1.3 GB | MIT | **Recommended first** |
| whisper.cpp small q8_0 | 264 MB | ~0.6 GB | MIT | Fallback when memory is tight; expect weaker Egyptian Arabic |
| whisper.cpp large-v3-turbo q8_0 | 874 MB | ~1.7 GB | MIT | If q5 accuracy is not enough |
| MLX Whisper turbo q4 (`mlx-community`) | 464 MB | ~1.4 GB | upstream Whisper MIT; the conversion repo states none | Adapter written, never run; also needs `mlx-whisper` (MIT) |
| IbrahimAmin code-switched Egyptian Whisper small | 969 MB | ~1.5 GB | Apache-2.0 | Candidate for code-switching; needs conversion, not integrated |
| Pipecat 1.19 | package | — | BSD-2-Clause | Not used: a pipeline framework for real-time agents; the loop here needs none of it |

whisper.cpp is preferred because it is a separate process that can be stopped to free memory, and needs no Python
machine-learning stack.

## Speech output options

| Option | Download | RAM | License | Verdict |
|---|---|---|---|---|
| macOS `say` (Samantha, Majed) | none | negligible | part of macOS | **Default.** Majed is Modern Standard Arabic, not Egyptian |
| VoiceTut-TTS GGUF q8_0 (audio.cpp) | 1.35 GB | ~2.5 GB peak (their GPU figure) | Apache-2.0; its audio tokenizer is under Boson's Higgs Audio 2 community license (extra terms above 100,000 annual users) | Best Egyptian candidate. Published speed is 1.3–2.8× slower than real time on a GTX 16xx; unknown on M3. Not integrated |
| NAMAA Egyptian TTS | ~5.4 GB repository | not stated | MIT | Too large for 8 GB beside recognition |
| Piper ar_JO | 63 MB | small | MIT repository; check each voice's card | Jordanian, not Egyptian |

`ORACLE_TTS_COMMAND` (a JSON argument list with `{text_file}` and `{out}`) plugs in another local synthesizer without
code changes. It is read from the environment only, so the web page cannot set it.

## Enabling recognition (needs the owner's approval)

1. `brew install whisper.cpp`
2. Put `ggml-large-v3-turbo-q5_0.bin` in `~/.personal_ai_oracle/models/` (Oracle never downloads models itself).
3. In Voice settings allow the microphone; the browser then asks for permission.

## Not done

- No real recognition run: the whisper-server request format is checked only against a stand-in.
- Endpoint thresholds are untuned for a real room; steady loud noise would read as speech.
- Echo cancellation and barge-in are untested with real speakers.
- Listening stops when you leave the Voice screen; there is no background or menu-bar listening.
- MCP: only the Mac tools Oracle already exposes (including Peekaboo through the planner). Declared third-party MCP
  tools have no voice route.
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
