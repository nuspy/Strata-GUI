# Strata GUI - a fork of Strata

**English** · [Italiano](README-FORK.it.md)

This repository is a fork of **[Strata](https://github.com/Niko1221/Strata)** by Niko1221 and the Strata
contributors, released under the [MIT License](LICENSE). The upstream README is kept unchanged in
[README.md](README.md) (and its translations); everything the engine does comes from that project. This page
describes what the fork - **Strata GUI** - adds and how to use it. The name is the fork's; the engine (`strata.exe`),
the server's code, the scripts' file names and the per-user folder `%APPDATA%\StrataPannello` keep theirs.

Licences:

- Strata and this fork: MIT ([LICENSE](LICENSE)); the copyright notice of the original authors is kept.
- Bundled third-party code keeps its own licence (`third_party/`, for example ggml's MIT licence) and the font notice
  in `serve/web/fonts/OFL.txt` (SIL Open Font License 1.1).
- **Model weights are not part of this repository** and have their own licences. Qwen3.8-Flash-Next is published by
  Qwen under the terms on its model card (Qwen releases use the Qwen Community License or Apache 2.0 - check the
  card of the exact model you download); fine-tunes and quantizations (OrcaRouter, Swift 1.5, Unsloth, ISTA-DASLab)
  may add their own terms. The Loader shows the licence each GGUF declares in its header (`general.license`), but
  the model card is what counts.

## Contents

- [How Strata works](#how-strata-works)
- [What this fork adds](#what-this-fork-adds)
- [Requirements and build](#requirements-and-build)
- [Starting it: the app, the browser, the server](#starting-it-the-app-the-browser-the-server)
- [Using it as a server (OpenAI and Anthropic APIs)](#using-it-as-a-server-openai-and-anthropic-apis)
- [Models: the folder, the status, the choice](#models-the-folder-the-status-the-choice)
- [Load settings, one by one](#load-settings-one-by-one)
- [Chat (inference) settings, one by one](#chat-inference-settings-one-by-one)
- [Valori sicuri, the wizard and Machine Default](#valori-sicuri-the-wizard-and-machine-default)
- [Calibration](#calibration)
- [Language](#language)
- [Where your settings live](#where-your-settings-live)
- [Changes in this round](#changes-in-this-round)

## How Strata works

Strata runs one model family, Qwen3.8-Flash-Next (architecture `qwen4exp`: 48 layers, 512 experts per layer, 10
experts per token, a per-layer n-gram table), on a PC whose graphics card is far smaller than the model.

- **Expert tiers.** The dense part of the model (attention, shared experts, embeddings, the head) lives in VRAM.
  The routed experts (most of the model) live in an *expert arena* in RAM. The VRAM that is left becomes an *expert
  cache*: the most frequently routed experts (ranked by an expert profile) are copied there. An expert found in
  VRAM is computed on the GPU; a missed one is computed by a pool of CPU workers on the copy in RAM. The share of
  experts found in VRAM (the hit rate) is the main lever on speed.
- **MTP speculative decoding.** A small draft layer proposes up to `--spec` tokens; the model checks the whole window
  in one pass and keeps the accepted prefix. `--spec-min-p` sets how sure the draft must be to extend the window.
- **Prompt chunking.** Long prompts are read in chunks (`--prefill auto`: up to 8,192 tokens, or 16K / 32K
  variants); bigger chunks read faster and borrow expert-cache slots for their buffers while they run.
- **The n-gram table (PLE).** Each token also looks up rows of a large per-layer table (~27-29 GB) that stays in the
  GGUF on disk; `--ple-ram` puts all of it, or a row cache, in RAM.

## What this fork adds

- **Strata GUI (StrataGUI.exe)**, the main interface on Windows: the web app in its own window (WebView2), opened on
  the Loader, with a tray icon; the scripts open it by default.
- **The Loader** (web tab *Loader* / *Carica modello*): every engine setting with its VRAM, RAM and commit plan and
  the predicted speed before anything is loaded, calibration, reload; **load profiles**; **Valori sicuri** computed
  for your PC and model.
- **Which tab holds what.** *Loader*: everything decided when the model loads (the model, max context, KV cache and
  its streaming, prompt reading, MTP and its window and min-p, expert cache, CPU workers, parallel slots, **VRAM to
  leave free**, the n-gram RAM, port, images and projector), the load profiles and the **default profile** (★, Machine
  Default, Valori sicuri: the default loading values live there), the wizard, calibration and Load. *About >
  Settings*: the app's own preferences: API key, theme, language, the models folder, the **default server model**,
  the share of RAM and commit left to other programs, whether the wizard is offered at start, and a *Loading
  parameters* card with what runs now (for example "256K · q4_0 · spec 4 · 6 GB VRAM free"), the profile it matches
  and **Open the Loader**. *About > Server options and API defaults*: run-config keys that are not loading values
  (aliases, idle unload, lazy load, engine silence, API monitor, open browser) and what the server does for API
  clients that send none (sampling, reasoning budget, fit_max_tokens, Anthropic thinking, effort position). The
  Chat's own sampling and thinking are in the Chat's settings panel; the Monitor only shows.
- **The configuration wizard and Machine Default**: it reads the PC (including which graphics card drives the
  monitors), asks what to leave to other programs, computes and optionally measures the settings, and saves them as
  the default load profile and Chat preset.
- **The models folder**: the GGUF files with their status, the preparation of compatible ones, the model picker.
- **Chat settings that start from the model's own sampling** (its GGUF header), presets saved on the PC, context
  policies (stop, rolling window, compaction), structured output.
- **Scripts** `Avvia-Strata.ps1` / `Ferma-Strata.ps1` with the same options as Basalt's (`-gui` / `-browser` /
  `-server`), the question before replacing a running server, processes handled by PID file, port owner and full
  path only - never by name.
- **English and Italian** in the app, the scripts, the command line, the web page and the wizard.
- Port 7232 by default; `--ple-ram` in the engine; Windows build safeguards (`_CL_`/`CL` cleared); OrcaRouter
  IQ3_XXS support (docs/ORCA.md).

## Requirements and build

- An NVIDIA (CUDA) or AMD (HIP) graphics card with 12 GB or more, 64 GB of RAM or more for the full models (see
  [docs/MODELS.md](docs/MODELS.md)), an SSD.
- Windows 10 or 11, or Linux. The web app and the server run on both; the PowerShell scripts and Strata GUI are for
  Windows (run the scripts with PowerShell 7, `pwsh`).
- Python 3.10+ in `.venv` (created by setup), with `requirements.txt` and llama.cpp's `gguf-py`.
- For Strata GUI: the .NET 8 Desktop Runtime and the Microsoft Edge WebView2 Runtime (in Windows 11; without it the
  app offers the browser). Building it needs the .NET 8 SDK.
- The engine, the virtual environment and a first model: `SETUP.bat` (Windows) or `./setup.sh` (Linux), as in the
  upstream README. The app: `pwsh -File desktop\build.ps1` writes `desktop\dist\StrataGUI\StrataGUI.exe`.

## Starting it: the app, the browser, the server

`Avvia-Strata.ps1` has the same options as Basalt's `Avvia-Basalt.ps1`; each works with one or two dashes, in any
case (`-gui`, `--gui`, `-GUI`), and as `--name=value` too:

| Option | What it does |
|---|---|
| *(none)* = `-gui` | Opens **Strata GUI** with `--config` / `--model` / `--port` / `--vram-libera`. The app starts the web server **without the model** and shows the Loader. The browser does not open; the address is printed and stays available. Without the built app: says how to build it and falls back to `-browser`. |
| `-browser` | The server tied to this window (closing it or Ctrl+C stops server and engine), the model loaded at once, the chat in the browser; no app. |
| `-server` | The server only, detached from the window, no app and no browser; returns once the model is loaded (also when an agent reads its output). Stop it with `Ferma-Strata.ps1`. |
| `-riusa` / `-riavvia` | With `-server`: the answer, given in advance, to "a server with other settings is running" (below). |
| `--config "<profile>"` | A load profile by name (else the default one). An unknown name lists the profiles and exits with 1. |
| `--model "<path or name>"` | The model to serve. |
| `--port N` | The port (1-65535), over the profile's. |
| `--vram-libera GB` | The VRAM to leave free, over the profile's (same name and unit as Basalt). |
| `--lang it\|en` | The language of the messages. |
| `-prova` | Only the checks; starts nothing. |
| `-prepara` | Prepare a "to prepare" model here, then start. |
| `-TimeoutMinuti N` | How long to wait for the load (10). |

```powershell
pwsh -File Avvia-Strata.ps1                                   # the app, default profile and model
pwsh -File Avvia-Strata.ps1 -browser --model "C:\models\...\Model-00001-of-00002.gguf" --port 7300
pwsh -File Avvia-Strata.ps1 -server --config "Contesto corto" --vram-libera 4   # agents
pwsh -File Avvia-Strata.ps1 -prova -server                    # only the checks
pwsh -File Ferma-Strata.ps1 --port 7300                       # unload, stop that server and its engine (-prova: say what)
```

The script checks the files, the memory (the chosen share of the RAM and of the commit limit free, the page file
never counted on) and the VRAM, starts `python -m serve.server --engine strata --config <run config> --lazy` and loads
the model with `POST /load`. The old `-Sfondo` (now `-server`) and `-SenzaBrowser` still work, with a note.

**When a Strata server of this folder already answers** (on any port):

- **`-gui`**: the app opens and asks *Collegati al server in esecuzione* (attach) or *Cambia modello* (stops only that
  server, then starts its own and the Loader picks the model).
- **`-browser`**: the browser opens on the running server.
- **`-server`**: the load settings asked for are resolved as for a fresh start - **without `--config` the current
  default profile** (Machine Default, or the one chosen by hand) - and compared with the running server's: the model
  and every profile field (KV format, context, prefill, spec, spec-min-p, experts in VRAM, VRAM left free, n-gram
  table, workers, parallel requests, conversation cache, images; not the port). For *Valori sicuri*, which is
  computed from the memory free now, the fields that memory sizes are not compared while the server holds it.
  - **The same**: the script attaches and exits with 0, as before.
  - **Different**: a window lists the differences (*in use -> asked*) and asks **Riusa il server avviato** (reuse) or
    **Riavvia con i nuovi parametri** (restart). `-riusa` / `-riavvia` answer in advance. Without a desktop the
    console asks; with no desktop and no answer, or **no answer within 60 seconds, the server is reused** - a server is
    never stopped without an answer. The decision is printed. A restart stops only that server (as `Ferma-Strata.ps1
    --port` does) and starts one with the asked settings on the asked port.

`Ferma-Strata.ps1` finds the server by its PID file or the port owner and stops only that process tree; it accepts
`-port` / `--port`, `-prova` and `--lang`.

On Linux (or by hand): `python -m serve.loader_cli resolve --base strata-orca-iq3_xxs.json --model "<model>"` writes
the run config next to the base one, then `python -m serve.server --engine strata --config <that file>`.
`python -m serve.loader_cli --help` lists the other commands (`models`, `models-dir`, `default-model`, `prepare`,
`profiles`, `running`, `compare`, `wizard`).

### The app

**Strata GUI** (`StrataGUI.exe` in `desktop\dist\StrataGUI\`) starts the web server without the model
(`Avvia-Strata.ps1 -perApp`, inside a kill-on-close Job Object) and opens the web app on its **Loader**: the models
folder (with a native *Browse…* folder picker), the model, the profiles, every setting, the VRAM to leave free, the
predictions, *Valori sicuri* / *Machine Default*, the wizard and *Load*. The app and the browser show the same pages,
so every setting is in both. Saving another model restarts the server (it reads the model's tokenizer at its start)
and then loads it with the values chosen. `--subito` loads at once and opens the chat.

Closing the window keeps the server running in the notification area (*Open*, *Reload with other settings…*, *Start
a server only (for agents)…*, *Switch off*). The old native start dialog appears only when the web server cannot
start, with the reason. Without the WebView2 runtime the app offers the browser. The icon is a white "S" on green with
a "GUI" badge from 32 px up (`desktop\StrataApp\make_icon.py`); the web page's favicon is the same "S".

## Using it as a server (OpenAI and Anthropic APIs)

Start a server (`-server` for a headless one, or keep the app or the browser open) and point any client at
`http://127.0.0.1:7232` (or the port you chose). Only this PC can reach it unless the config says `"host":
"0.0.0.0"` - then set an API key.

| API | Endpoints |
|---|---|
| OpenAI | `POST /v1/chat/completions`, `POST /v1/responses`, `GET /v1/models`, `GET /v1/models/{id}` |
| Anthropic | `POST /v1/messages`, `POST /v1/messages/count_tokens` |
| Server | `GET /health`, `GET /v1/status`, `GET /props` (with `model_defaults`, the sampling the model recommends), `POST /load`, `POST /unload` |

- **Model name**: one model runs at a time; any `model` name is accepted, except the id of another model that
  `GET /v1/models` lists as unloaded (see *The model list* below).
- **API key**: none by default. With `--api-key`, `STRATA_API_KEY` or `"api_key"` in the run config, every `/v1/*`
  request needs `Authorization: Bearer <key>` or `x-api-key: <key>` (both SDKs send one of them); the web page asks
  for it under *About > Settings*.
- **Streaming**: `"stream": true` (server-sent events) on both APIs.
- **Thinking**: `reasoning_effort` `none` / `low` / `medium` / `high` (OpenAI), `thinking` (Anthropic);
  `reasoning_budget_tokens` (or `reasoning: {"max_tokens": N}`, or Anthropic's `thinking.budget_tokens`) caps it.
- **Token limits**: the answer and the thinking have limits of their own. The answer's is the API's length field
  (`max_tokens`, `max_completion_tokens`, `max_output_tokens`); the thinking's is `reasoning_budget_tokens`; each is
  unlimited when absent, and the context bounds the two together. A client that sends only the standard fields needs
  nothing else. `"token_limits": "total"` (in the run config, or in one request) restores the usual reading where
  `max_tokens` counts the thinking too.
- If the model is unloaded (`--lazy`, `--idle-unload`), the first request loads it and waits.

**The model list.** `GET /v1/models` lists the served model first (the run config's `model_name`, for example
`orcarouter-qwen3.8-flash-next-uncensored-iq3_xxs`, `"status": {"value": "loaded"}`, or `"unloaded"` while it loads on
the first request) and its aliases, then every model of the models folder that the Loader shows as **ready** (pack and
MTP draft prepared; one still to prepare, or one Strata cannot run, is not listed), each with
`"status": {"value": "unloaded"}`. The id of such a model is its short name, the one the Loader and
`Avvia-Strata.ps1 --model` accept (with a short hash after it when two files have the same name). Each entry has
`created` (the file's date), `owned_by`, `display_name`, the context length when the header says it
(`context_length`; the served model's `meta.n_ctx` is the context it runs with, another model's `meta.n_ctx_train`
the longest it was trained for), `architecture.input_modalities` (`image` when its folder has a vision projector)
and, only on a server bound to 127.0.0.1, the file's `path`. The folder is scanned from the GGUF headers on a thread, at
most every 30 seconds, so neither the list nor a chat request waits for the disk; it works with `--lazy` too. A
request that names a model the list shows as unloaded (by its id, file name or path) gets a 404 that says how to load
it, instead of an answer from the loaded model: OpenAI `{"error": {"code": "model_not_found", ...}}`, Anthropic
`{"type": "error", "error": {"type": "not_found_error", ...}}`. Generic names (`strata`, `default`, `x`, none) are
served as before.

```bash
# OpenAI shape
curl http://127.0.0.1:7232/v1/models
# {"object": "list", "data": [
#   {"id": "orcarouter-iq3_xxs", "object": "model", "created": 1791900000, "owned_by": "strata",
#    "display_name": "orcarouter-iq3_xxs", "status": {"value": "loaded"}, "meta": {"n_ctx": 262144},
#    "context_length": 262144, "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
#    "path": "C:/models/OrcaRouter-IQ3_XXS-00001-of-00002.gguf"},
#   {"id": "qwen3.8-flash-next-iq4_nl", "object": "model", "created": 1791900000, "owned_by": "strata",
#    "display_name": "Qwen3.8-Flash-Next-IQ4_NL", "status": {"value": "unloaded"}, "context_length": 262144,
#    "meta": {"n_ctx_train": 262144}, "quant": "IQ4_NL", "path": "C:/models/Qwen3.8-Flash-Next-IQ4_NL.gguf", ...}]}

# Anthropic shape: with an anthropic-version header (or x-api-key without Authorization)
curl http://127.0.0.1:7232/v1/models -H "anthropic-version: 2023-06-01"
# {"data": [{"type": "model", "id": "orcarouter-iq3_xxs", "display_name": "orcarouter-iq3_xxs",
#            "created_at": "2026-10-13T15:20:00Z"},
#           {"type": "model", "id": "qwen3.8-flash-next-iq4_nl", "display_name": "Qwen3.8-Flash-Next-IQ4_NL",
#            "created_at": "2026-10-13T15:20:00Z"}],
#  "has_more": false, "first_id": "orcarouter-iq3_xxs", "last_id": "qwen3.8-flash-next-iq4_nl"}

# one model, in either shape; 404 model_not_found / not_found_error otherwise
curl http://127.0.0.1:7232/v1/models/qwen3.8-flash-next-iq4_nl
curl http://127.0.0.1:7232/v1/models/qwen3.8-flash-next-iq4_nl -H "anthropic-version: 2023-06-01"

# a chat that names the unloaded model
curl http://127.0.0.1:7232/v1/chat/completions -H "Content-Type: application/json" \
  -d '{"model": "qwen3.8-flash-next-iq4_nl", "messages": [{"role": "user", "content": "Hello"}]}'
# 404 {"error": {"message": "The model 'qwen3.8-flash-next-iq4_nl' (C:/models/...) is not loaded (this server is
#   serving 'orcarouter-iq3_xxs'). Load it in the web page's Loader (choose it in the model list, then Load; Strata
#   loads it when it starts again), or start Strata with it: .\Avvia-Strata.ps1 --model qwen3.8-flash-next-iq4_nl",
#   "type": "invalid_request_error", "param": "model", "code": "model_not_found"}}
```

TODO (possible future: load on request): Strata does not switch models by itself when a request names another listed
model; it only says how to load it. Loading the asked model on request is left for later.

```bash
curl http://127.0.0.1:7232/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "strata", "messages": [{"role": "user", "content": "Hello"}], "reasoning_effort": "none"}'

curl http://127.0.0.1:7232/v1/messages -H "Content-Type: application/json" -H "anthropic-version: 2023-06-01" -d '{
  "model": "strata", "max_tokens": 512, "messages": [{"role": "user", "content": "Hello"}]}'

curl http://127.0.0.1:7232/v1/messages/count_tokens -H "Content-Type: application/json" -d '{
  "model": "strata", "messages": [{"role": "user", "content": "How many tokens is this?"}]}'
```

```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:7232/v1", api_key="none")   # or your key
r = client.chat.completions.create(model="strata", messages=[{"role": "user", "content": "Hello"}])
print(r.choices[0].message.content)
for chunk in client.chat.completions.create(model="strata", stream=True,
                                            messages=[{"role": "user", "content": "Count to five"}]):
    print(chunk.choices[0].delta.content or "", end="")
r = client.responses.create(model="strata", input="Hello")              # the Responses API
print(r.output_text)
```

```python
import anthropic
client = anthropic.Anthropic(base_url="http://127.0.0.1:7232", api_key="none")
m = client.messages.create(model="strata", max_tokens=512, messages=[{"role": "user", "content": "Hello"}])
print(m.content[-1].text)
with client.messages.stream(model="strata", max_tokens=512, messages=[{"role": "user", "content": "Hi"}]) as s:
    for text in s.text_stream:
        print(text, end="")
```

**Claude Code**: `ANTHROPIC_BASE_URL=http://127.0.0.1:7232` (PowerShell: `$env:ANTHROPIC_BASE_URL =
"http://127.0.0.1:7232"`), and `ANTHROPIC_API_KEY` set to the server's key if it has one, then start `claude`.

## Models: the folder, the status, the choice

The first time, the Loader asks for the **models folder** - where your GGUF files are (later it is changed in *About
> Settings*, which also holds the default server model). It suggests the folders it
finds (LM Studio's `~/.lmstudio/models` and `~/.cache/lm-studio/models`, the Hugging Face cache, `HF_HOME` /
`HF_HUB_CACHE`) and checks that the folder exists and can be read. The folder is scanned recursively; only GGUF
headers are read (never the weights), and the result is cached. Split models count as one. Each model gets a status:

- **Ready** (*Pronto*): a pack for it exists (`packs/<name>` with the tokenizer) and an MTP runtime.
- **To prepare** (*Da preparare*): Qwen3.8-Flash-Next's architecture and geometry, and expert formats the engine's
  GPU kernels support. **Prepare** runs the documented steps in the background with a log (`tools/iq_pack.py`, the
  MTP runtime); it first checks the disk space and that less than 75% of the commit limit is in use.
- **Not compatible**, with the reason (another architecture or geometry, expert formats without GPU kernels, missing
  shards, a truncated file). Image projectors (`mmproj`) and MTP draft GGUFs are attached to the model in their folder.

**Which model the server serves**: `--model` > the model of the profile named with `--config` > the **default
server model** (*About > Settings > Default server model*) > the base run config's model > the script stops and
says how to choose one.

## Load settings, one by one

Each is a field of the Loader and of a load profile; the plan next to them says what it costs before anything loads.

| Setting | What it is | Guidance |
|---|---|---|
| **Model** | The GGUF (shard 1) the server serves. | Another model restarts the server (its tokenizer is read at the start). |
| **KV cache format** (`--kv`) | fp16 / int8 / k8v4 / q4_0: bytes per token of the attention cache (24 / 12.9 / 9.8 / 6.9 KB). | **q4_0**: the most experts stay in VRAM; slightly less precise on very long documents. |
| **Maximum context** (`--max-context`) | Tokens a conversation can hold, up to 262,144 (the trained context). | The longest that fits; each token costs KV memory. |
| **Where the KV lives** (`--kv-resident`) | 0 = all in VRAM; else that many cells in VRAM, the rest streamed from pinned RAM. | All in VRAM unless VRAM is the limit and RAM is plenty. |
| **Prompt reading** (`--prefill`) | auto (up to 8,192-token chunks), auto:16384 / auto:32768, a fixed chunk, or off. | **auto**: bigger chunks read faster and borrow expert slots while they run. |
| **MTP** (`--mtp`) | The draft layer that proposes tokens checked in one pass. | On when the model has an MTP runtime. |
| **Verify window** (`--spec`, 1-8) | Tokens proposed per check. | **4** (measured best here); the wizard can measure 3, 4 and 6. |
| **Draft confidence** (`--spec-min-p`, 0-1) | How sure the draft must be to extend the window. | **0.5**. |
| **Experts in VRAM** (`--expert-cache`) | auto (all the VRAM left), a fixed size, or none. | **auto**: the main lever on speed. |
| **VRAM to leave free** (`--vram-reserve-mib`, `--vram-libera GB`) | What the engine leaves for the desktop, other programs and the driver. | Less: more experts, faster; more: safer for other programs, and less Windows commit. The wizard proposes it from what drives the monitors. |
| **N-gram table in RAM** (`--ple-ram`) | off (read from the SSD), auto (what the RAM can spare), full, or a size. | **auto** (keeps 15% of the RAM free; with a larger share chosen in the wizard a fixed size that keeps it). |
| **CPU pool workers** (`--pool-workers`) | Threads that compute the experts missing from VRAM; 0 = one per physical core but the host's. | On a hybrid CPU: the P-cores less one plus half the E-cores (15 on a 14900K). |
| **Parallel requests** | Requests decoded together; each slot needs its own KV cache. | 1 for a single user. |
| **Conversation cache** | RAM that keeps recent conversations for a quick resume. | 0 unless several clients alternate. |
| **Images** (`vision`, `mmproj`) | The image encoder and its projector. | Needs `strata-vision.exe` built; a restart starts it. |
| **Port** | Where the server listens. | Used from the next start. |
| **RAM / commit to leave free** | The share kept for other programs (a per-user setting, 15% by default, 10-50%). | Set in the wizard; the page file never grows whatever the share. |

## Chat (inference) settings, one by one

The Chat drawer (the gear next to the message box). They start from the model's recommended sampling (its GGUF's
`general.sampling.*`; OrcaRouter IQ3_XXS: temperature 1.0, top-p 0.95, top-k 20); only when a model declares nothing,
the model card's set (thinking 1.0 / 0.95 / 20; the drawer says so), and then the page sends no sampling at all: the
server picks the card's set for the request's thinking state (not thinking: 0.7 / 0.8 / 20 with a presence penalty).
*Model defaults* goes back to them.

| Setting | What it does | Guidance |
|---|---|---|
| **Thinking** | `reasoning_effort` none / low / medium / high. | high for hard questions; none for quick answers. |
| **Max thinking tokens** (`reasoning_budget_tokens`) | The most tokens the thinking may use (empty or 0 = no limit). | Caps long thinking. |
| **Temperature** | Randomness; 0 = always the most likely word (repeatable). | The model's value; lower for exact tasks. |
| **Top-p / Top-k / Min-p** | Which candidate words are kept (probability mass / count up to 64 / relative floor). | The model's values. |
| **Repeat / presence / frequency penalty** | Push away from repeating words. | 1.0 / 0 / 0 (off) unless the model loops. |
| **Seed** | A fixed seed repeats the same answer. | Empty = random. |
| **Stop strings** | Up to 4, one per line. | |
| **Max answer tokens** (`max_tokens`) | The longest answer, thinking not counted (empty = until done). | |
| **System prompt** | Instructions read before the conversation. | |
| **Answer format** | Text, JSON object, or a JSON schema: the answer is validated and regenerated on failure (up to 2 times, `structured_retries`); the retry is told the error and where the answer broke, never the rejected text, and the reasoning streams while the answer is held until it is checked. | |
| **When the context is full** | *Stop at the limit*, *Rolling window* (drops the oldest turns, keeps the system prompt, the first message and the recent turns), *Compact* (at the threshold the model summarizes the middle once). | Rolling for chats, Compact for long work. |
| **Compact at / recent messages kept / tokens kept for the answer** | The compaction threshold (50-95%), the turns kept verbatim (1-64), the room for the reply. | 80% / 4 / 4,096. |
| **Show thinking**, **MCP tools**, **Experimental speed projection** | Display, the MCP servers' tools, the engine's control vector. | |
| **Use for other apps too** | Shares these values with API clients that do not set their own (`POST /settings`). | |

**Presets** save a set of these on the PC (shared by the app and every browser). **Which settings a page uses**: each
page (a browser, the app) remembers, in its own storage, whether it follows **the default** (the *Machine Default*
preset when it exists, else the model's values - followed when it changes), **a saved preset** (back to the default
if it was deleted) or **values edited here**; the drawer shows which. *Make default* chooses another default preset.

## Valori sicuri, the wizard and Machine Default

**Valori sicuri** (*safe values*) is the built-in load profile computed from this PC now and the chosen model, with
the values measured best on the PC the Loader was written on: 4-bit KV all in VRAM; `--prefill auto`; MTP with a
4-token window and `--spec-min-p 0.5`; `--ple-ram auto`; `--expert-cache auto`; a VRAM reserve sized to the card
(about 3/16, 1-6 GiB); the longest context of 262,144 / 131,072 / 65,536 / 32,768 / 16,384 / 8,192 tokens whose plan
keeps the chosen share of the RAM and of the commit limit free with at least 1 GiB of experts on the GPU; the hybrid
CPU's pool. *Why these values* lists each reason. Measured on an i9-14900K, RTX 5090 32 GB, 128 GB with OrcaRouter
IQ3_XXS (2026-10-12): 188 tok/s without reasoning, 128 tok/s on a long reasoning answer, 98.2-98.4% of the experts
found in VRAM, ~61% of the drafts accepted, 892 tok/s prompt reading with 512-token chunks.

**The configuration wizard** (*Configuration wizard* in the Loader's Load card; the app proposes it on its first start
while no Machine Default exists; `python -m serve.loader_cli wizard` without a page) finds the settings for **this**
PC, because the app runs on very different machines:

1. **This PC.** RAM, the commit limit and how much is in use, the page file (which must never grow), the CPU's cores,
   the GPU (a non-Blackwell card is noted: the measured speeds come from an RTX 5090), and **which card drives the
   monitors** - Windows' display outputs (the primary monitor's adapter, the outputs attached to the desktop) and
   NVML's display-active flag. The detection is shown and must be confirmed: *the main monitor*, *only a secondary
   monitor* (also one that is off, which NVML still reports) or *no monitor* on the compute GPU. Many PCs drive the
   monitor from the processor's graphics (an Intel UHD 770 here), so the big card needs almost no VRAM for it.
2. **What to leave to other programs.** The RAM / commit share (15% proposed, 10-50%; changed later in *About >
   Settings*) and the VRAM to leave free:
   **0.5 GiB, plus ~1.5 GiB when the card drives the main monitor or ~0.4 GiB when it drives only a secondary one**.
   What other programs hold on the card now is shown but not added: the experts take only the VRAM free at the load.
3. **The model** chosen in the Loader, with the sampling its GGUF recommends.
4. **The computed settings**: *Valori sicuri* with these answers, each with its reason, the plan and the speed.
5. **Measure** (optional, 5-10 minutes, only below 75% of the commit limit in use and with the model the server
   runs): loads the settings with a verify window of **3, 4 and 6 tokens** (the engine takes `--spec` only at its
   start: one reload each), checks the memory really left free against the share (one context step shorter when it
   is under it, at most twice), calibrates each, keeps the **fastest by the measured decode** (a tie goes to the
   shorter window) and loads it. The table shows each candidate and the commit the engine really charges next to the
   plan's.
6. **Save as Machine Default**: the load profile and the Chat preset *Machine Default*, made the defaults.

*Ripristina Machine Default* (*Restore Machine Default*) is in the Loader next to *Restore safe values*, and in the
Chat drawer next to *Model defaults*. *Valori sicuri* stays as the computed fallback.

**Which load profile is the default** (the scripts without `--config`, the app): one chosen by hand with *Make
default* while it exists, else Machine Default once the wizard saved it, else Valori sicuri; saving in the wizard makes
Machine Default the default.

```powershell
.venv\Scripts\python.exe -m serve.loader_cli wizard --dry                       # what it would save
.venv\Scripts\python.exe -m serve.loader_cli wizard --display none --free-share 15 --vram-libera 1
```

`wizard` options: `--display auto|primary|secondary|none`, `--free-share` (15 or 0.15), `--vram-libera GB`, `--model`,
`--port`, `--dry`, `--force` (save even when it does not fit now), `--lang`. Exit 0 saved, 2 does not fit (nothing
saved), 3 invalid values or no model.

## Calibration

*Calibrate* (Loader, with the model loaded; also after the first load of a model, and in the wizard's measurement)
sends three requests through the server's own API: a 512-token answer without reasoning, an answer with reasoning,
and an ~8K-token prompt. It records the decode speed with and without reasoning, the prompt-reading speed, the share
of experts found in VRAM and the drafts' acceptance, per model and per settings (a fingerprint), in
`calibration.json`. The Loader's speed prediction starts from it: *calibrated* when the settings are the measured
ones, *estimate* from another calibration of the model, *rough estimate* from the seed measurements. The plan also
keeps the engine's host overhead measured with the model loaded, so later plans made while it is unloaded match the
real commit.

## Language

English or Italian everywhere - the app, the scripts, `loader_cli`, the web page and the wizard: `--lang it|en`
(scripts, app, `loader_cli`) or `STRATA_LANG`, else the per-user setting chosen in *About > Settings > Language*
(shared by the app, the scripts and every page), else **English**. The OS language is never used.

## Where your settings live

Per user, in `%APPDATA%\StrataPannello` on Windows (`~/.local/share/strata` on Linux, `$XDG_DATA_HOME/strata`;
`~/Library/Application Support/Strata` on macOS; `STRATA_LOADER_DATA` overrides it):

- `profiles.json` - the load profiles and the default one;
- `presets.json` - the Chat presets and the default one;
- `settings.json` - the models folder, the default server model, the RAM / commit share, the language, what the
  wizard found, the measured host overhead;
- `calibration.json`, `models.json`, `models-cache.json` - calibrations, prepared models, the scan cache;
- `app-state.json` - Strata GUI's state (earlier versions kept it in `%LOCALAPPDATA%\Strata`; copied once).

The app's WebView2 cache stays in `%LOCALAPPDATA%\Strata\WebView2`. The Chat's current values are kept by each page in
its own storage. Run configs (`strata-*.json`) hold paths of your PC and are git-ignored.

**Tests on other PCs**: `STRATA_FAKE_SYSTEM`, `STRATA_FAKE_GPU`, `STRATA_FAKE_CPU`, `STRATA_FAKE_DISPLAYS` (JSON, read
only with `STRATA_FAKE_OK=1`; see `serve/hardware.py`) make the Loader, the wizard and the scripts read another PC;
`STRATA_ENGINE=mock` makes the scripts start the mock engine.

## Changes in this round

- **Strata GUI**: the display name, the app `StrataGUI.exe` (was StrataPannello.exe) and a new icon; the engine,
  the server and the data folder keep their names.
- **The app is the main interface**: the scripts open it by default; it starts the server without the model and
  shows the web Loader, so every browser setting is in the app; the old start dialog is only a fallback.
- **Unified options** (`-gui` / `-browser` / `-server`, `--config`, `--model`, `--port`, `--vram-libera`, `-prova`),
  the same as Basalt's; `-server` no longer keeps an agent's pipe open; the question before replacing a running
  server, with `-riusa` / `-riavvia`.
- **Real defaults**: the Chat starts from the model's own sampling; the load defaults are the measured ones.
- **The configuration wizard and Machine Default**, with monitor detection, the RAM / commit share as a setting,
  an optional measurement, and restore buttons.
- **Default precedence**: load profile chosen by hand > Machine Default > Valori sicuri; Chat: per page, the default
  (Machine Default > the model's values), a preset, or edited values.
- **Data**: everything per user in `%APPDATA%\StrataPannello`, including the app's state.
- **English and Italian** across the project, English by default.
