# Local models and the specialist team

## Local model
Ollama runs on this computer. Choose it under Privacy, "Answered by" (or `ORACLE_DEFAULT_PROVIDER=ollama`).
Oracle holds one model, with a 4096-token context (`ORACLE_LOCAL_CONTEXT`) and a 60 s idle unload
(`ORACLE_LOCAL_KEEP_ALIVE`), and unloads speech models to make room, and the reverse. Any installed model can be chosen,
and outside providers remain available.

Where the model files live on this Mac: `~/.personal_ai_oracle/models/ollama` (the usual `~/.ollama/models` links to a
drive that was not connected). Start the server with:

    OLLAMA_MODELS="$HOME/.personal_ai_oracle/models/ollama" OLLAMA_MAX_LOADED_MODELS=1 ollama serve

## Measured with qwen2.5:3b on an M3 with 8 GB
| Check | Result |
|---|---|
| First answer / later answers | about 5 s / under 1 s; 79 s to load when the Mac was swapping heavily |
| Memory retrieval, English and Egyptian | correct in the cases tried |
| Tool choice, cases used while tuning | 7 of 7 |
| Tool choice, unseen cases | 7 of 8 (searched for files instead of listing a folder) |
| Changes (write, move, delete) | all waited for approval |

These are a handful of cases, not a benchmark. Egyptian replies often drift into standard Arabic or mix languages.
The planner sees a short tool list and a constrained schema; when a task names an existing path and the model answers
without looking, the path is read.

## Team
A goal gets one planned step, a specialist, a durable task and a review, up to three rounds. A specialist created
automatically can only read. The review is advisory: a 3B model can accept a wrong answer. Per agent: steps, minutes of
work (checked between steps) and the largest local model it may load.

## Workbench
`workbench.py` exposes the older Streamlit screens' actions in the Control Center. Payment links and WordPress posts
wait for approval, deleting and sending need a typed confirmation, and vault secrets are never shown. The WhatsApp,
scholarship and income actions were not run against real services.
