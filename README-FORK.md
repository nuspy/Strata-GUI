# Strata - this fork

This repository is a fork of **[Strata](https://github.com/Niko1221/Strata)** by Niko1221 and the Strata
contributors, released under the [MIT License](LICENSE). The upstream README is kept unchanged in
[README.md](README.md) (and its translations); everything the engine does comes from that project. This page
describes what the fork adds and how to run it.

Licences:

- Strata and this fork: MIT ([LICENSE](LICENSE)); the copyright notice of the original authors is kept.
- Bundled third-party code keeps its own licence (`third_party/`, for example ggml's MIT licence) and the font notice
  in `serve/web/fonts/OFL.txt` (SIL Open Font License 1.1).
- **Model weights are not part of this repository** and have their own licences. Qwen3.8-Flash-Next is published by
  Qwen under the terms on its model card (Qwen releases use the Qwen Community License or Apache 2.0 - check the
  card of the exact model you download); fine-tunes and quantizations (OrcaRouter, Swift 1.5, Unsloth, ISTA-DASLab)
  may add their own terms. The Loader shows the licence each GGUF declares in its header (`general.license`), but
  the model card is what counts.

## How Strata works

Strata runs one model family, Qwen3.8-Flash-Next (architecture `qwen4exp`: 48 layers, 512 experts per layer, 10
experts per token, a per-layer n-gram table), on a PC whose graphics card is far smaller than the model.

- **Expert tiers.** The dense part of the model (attention, shared experts, embeddings, the head) lives in VRAM.
  The routed experts (most of the model) live in an *expert arena* in RAM. The VRAM that is left becomes an *expert
  cache*: the most frequently routed experts (ranked by an expert profile) are copied there. An expert found in
  VRAM is computed on the GPU; a missed one is computed by a pool of CPU workers on the copy in RAM. On PCs with
  little RAM the experts can also be read from the GGUF on the SSD (the low-RAM modes set up by `setup.py`).
  The share of experts found in VRAM (the hit rate) is the main lever on speed.
- **MTP speculative decoding.** A small draft layer (the model's multi-token-prediction block, packed into an MTP
  runtime such as `mtp/rt`) proposes up to `--spec` tokens; the model checks the whole window in one pass and keeps
  the accepted prefix. `--spec-min-p` sets how sure the draft must be to extend the window. A fine-tune that ships
  its own MTP draft GGUF (OrcaRouter does) can use it through `tools/mtp_overlay.py`.
- **Prompt chunking.** Long prompts are read in chunks (`--prefill auto`: up to 8,192 tokens, or 16K / 32K
  variants); bigger chunks read faster and borrow expert-cache slots for their buffers while they run.
- **The n-gram table (PLE) and `--ple-ram`.** Each token also looks up rows of a large per-layer embedding table
  (~27-29 GB, `per_layer_token_embd`), which stays in the GGUF on disk. `--ple-ram off|auto|full|<N>GiB` puts all
  of it, or a row cache of a given size, in RAM. `auto` takes the RAM that is left once the experts are in place,
  keeping 15% of the physical RAM and 15% of the Windows commit limit free.

## What this fork adds

- **Default port 7232** (upstream used 8080) in the server, setup, scripts, Docker, tools and docs.
- **`--ple-ram`** in the engine: the n-gram table in RAM (a CLOCK row cache sized in bytes, or the whole table copied
  in the background), with the 15% RAM and commit-limit reserve.
- **Windows build safeguards**: `_CL_`/`CL` environment variables are cleared after `vcvars` (they break MSVC/CUDA
  builds), and a configure whose ggml-cpu would be scalar on an AVX2 CPU stops.
- **OrcaRouter Qwen3.8-Flash-Next Uncensored IQ3_XXS** on Windows (docs/ORCA.md): `--compat-bf16` packing and its own
  MTP draft (`tools/mtp_overlay.py`).
- **The Loader** (web app tab *Loader* / *Carica modello*): the engine settings with their VRAM, RAM and commit plan
  and the predicted speed before anything is loaded, calibration, reload; **load profiles** (named sets of settings,
  one of them the default); **"Valori sicuri"** computed for your PC and model.
- **The models folder**: choose the folder with your GGUF files; Strata lists them with their status, prepares the
  compatible ones, and lets you pick the model (below).
- **"VRAM to leave free"**: a prominent control for `--vram-reserve-mib` (below).
- **Chat settings**: sampling presets saved on the PC, **context policies** when a conversation outgrows the context
  (stop at the limit, rolling window, or compaction by the model, `POST /chat/fit`) with a context meter,
  **structured output** (`response_format` JSON object / JSON schema, validated and regenerated on failure).
- **Scripts** `Avvia-Strata.ps1` / `Ferma-Strata.ps1` with `--config`, `--port`, `--model`, attach-to-running,
  processes managed by PID file, port owner and full executable path only.
- **StrataPannello.exe**, a native Windows app: Strata in its own window (WebView2) with a tray icon.
- Italian and English in the new parts of the web app.

## Requirements

- An NVIDIA (CUDA) or AMD (HIP) graphics card with 12 GB or more, 64 GB of RAM or more for the full models (see
  [docs/MODELS.md](docs/MODELS.md)), an SSD.
- Windows 10 or 11, or Linux. The web app and the server run on both; the PowerShell scripts and StrataPannello.exe
  are for Windows (run the scripts with PowerShell 7, `pwsh`).
- Python 3.10+ in `.venv` (created by setup), with `requirements.txt` and llama.cpp's `gguf-py` (setup fetches it;
  `STRATA_GGUF_PY` can point to it).
- For StrataPannello.exe: the .NET 8 Desktop Runtime and the Microsoft Edge WebView2 Runtime (included in Windows 11;
  without it the app offers to open Strata in the browser). Building it needs the .NET 8 SDK.

## Build

- The engine, the virtual environment and a first model: `SETUP.bat` (Windows) or `./setup.sh` (Linux), as in the
  upstream README; `--help` lists the choices. On Windows, building from source needs the Visual Studio Build Tools (MSVC)
  and the CUDA toolkit (or the HIP SDK); the build scripts clear `_CL_`/`CL` themselves.
- The app: `pwsh -File desktop\build.ps1` writes `desktop\dist\StrataPannello\StrataPannello.exe`.

## Models: the folder, the status, the choice

The first time, the Loader (and the app's start dialog) asks for the **models folder** - where your GGUF files are.
It suggests the folders it finds on your PC (LM Studio's `~/.lmstudio/models` and `~/.cache/lm-studio/models`, the
Hugging Face cache `~/.cache/huggingface/hub`, `HF_HOME` / `HF_HUB_CACHE`) and checks that the folder exists and can
be read. It is saved per user and can be changed in the Loader, in *About > Settings* and in the app.

The folder is scanned recursively; only GGUF headers are read (never the weights), and the result is cached by path,
size and modification time. Split models (`-00001-of-0000N`) count as one. Each model gets a status:

- **Pronto** (ready): a pack for it exists (`packs/<name>` with the tokenizer, its `native_experts.txt` naming this
  file) and an MTP runtime.
- **Da preparare** (to prepare): Qwen3.8-Flash-Next's architecture and geometry, and expert formats the engine's GPU
  kernels support (gate/up IQ1_M, IQ2_XXS, IQ2_XS, IQ2_S, IQ3_XXS, IQ3_S, IQ4_XS, Q2_0, Q4_0, Q4_1, Q4_K, Q5_0, Q5_K,
  Q8_0; down IQ4_NL, IQ4_XS, Q2_0, Q4_0, Q4_1, Q5_0, Q5_1, Q8_0 - each only where a row holds whole blocks). **Prepara** runs the documented
  steps in the background with a log: `tools/iq_pack.py` (with `--compat-bf16` when small projections are stored
  quantized), and the MTP runtime (`mtp_fetch` / `mtp_pack` / `mtp_rt`, or `mtp_overlay` when the folder has the
  model's own MTP draft). It first checks the disk space and that less than 75% of the commit limit is in use.
- **Non compatibile** (not compatible), with the reason: another architecture, another geometry, expert formats
  without GPU kernels (for example Q2_K or Q3_K experts), missing shards, a truncated file. Image projectors
  (`mmproj`) and MTP draft GGUFs are listed as such and attached to the model in the same folder.

**Which model the server serves** (`Avvia-Strata.ps1`, StrataPannello.exe):

1. `--model "<path or name>"` - a GGUF (any shard of a split model) or a model's name from the folder;
2. else the model of the load profile named with `--config`;
3. else the **default server model** - set in the Loader with *Usa come modello predefinito per il server* (also in
   the app's start dialog), stored per user;
4. else the model of the base run config `strata-orca-iq3_xxs.json`, if that file exists;
5. else the script stops and says how to choose one.

A model to prepare stops with instructions (or is prepared in the window with `-Prepara`); an incompatible one is
refused with its reason. Load profiles store their model; the profile dropdown shows it.

## VRAM to leave free

*VRAM da lasciare libera* (Loader, the reload card in *About*, the app's start dialog; `--vram-reserve-mib`, or
`--vram-libera <GB>` for the script) is the VRAM the engine leaves untouched for the desktop, the browser, other
programs and the driver. With `--expert-cache auto` the experts take everything else, so:

- **less reserve**: more experts in VRAM, a higher hit rate, faster answers - but if another program needs VRAM the
  desktop can stutter or the engine can fail an allocation;
- **more reserve**: fewer experts in VRAM, a little slower; on Windows also **less commit** (the driver charges the
  engine's VRAM to the commit), which helps on PCs whose commit limit is tight.

While you move it, the Loader recomputes the VRAM left for the experts, how many of the model's experts fit (for
example "8,152 of 24,576"), the hit rate, the decode and prompt speeds, the n-gram cache and the commit. It warns
below 1 GiB, and below 1.5 GiB while other programs use the GPU (it lists them through NVML). The computed safe value
is about 3/16 of the card, between 1 and 6 GiB (6 GiB on a 32 GB card, 2 GiB on a 12 GB card); start there, lower it
in steps while you watch the hit rate, and keep more free if you game or render on the same GPU.

## "Valori sicuri" (safe values)

The built-in profile is computed from this PC now and the chosen model: 4-bit KV all in VRAM; the VRAM reserve above;
the longest context of 262,144 / 131,072 / 65,536 / 32,768 / 16,384 / 8,192 tokens whose plan keeps 15% of the RAM
and of the commit limit free (the page file is never counted on) with at least 1 GiB of experts on the GPU; MTP with a
4-token window when the model has an MTP runtime; `--ple-ram auto`; on a hybrid CPU with more efficiency than
performance cores, the performance cores less one plus half of the efficiency cores as CPU workers. *Why these
values* lists the reason for each. Example: on an i9-14900K (8 P + 16 E cores), RTX 5090 32 GB and 128 GB of RAM with
OrcaRouter IQ3_XXS this gave 262,144 tokens, 6 GiB free, 15 CPU workers.

## Starting Strata

### As a server

```powershell
pwsh -File Avvia-Strata.ps1                         # the default profile and model, port 7232, opens the browser
pwsh -File Avvia-Strata.ps1 --model "C:\models\...\Model-00001-of-00002.gguf" --port 7300
pwsh -File Avvia-Strata.ps1 --config "Contesto corto" --vram-libera 4 -Sfondo -SenzaBrowser   # agents: no window
pwsh -File Avvia-Strata.ps1 -Prova                  # only the checks, starts nothing
pwsh -File Avvia-Strata.ps1 --model "<name>" -Prepara   # prepare a "to prepare" model, then start
pwsh -File Ferma-Strata.ps1 --port 7300             # unload, stop that server and its engine
```

Options: `--config "<profile>"`, `--port N`, `--model "<path or name>"`, `--vram-libera <GB>`, `-Sfondo` (detached,
PID file in `logs\`), `-SenzaBrowser`, `-Prova` (checks only), `-Prepara`, `-TimeoutMinuti N`. The script checks the
files, the memory (15% of RAM and of the commit limit free) and the VRAM, starts `python -m serve.server --engine
strata --config <run config> --lazy` and loads the model with `POST /load`. If any Strata server of this folder is
already running (any port) it attaches to it and starts nothing - also when `--model` asks for another model, which
it says. `Ferma-Strata.ps1` finds the server by its PID file or the port owner and stops only that process tree.

On Linux (or by hand): `python -m serve.loader_cli resolve --base strata-orca-iq3_xxs.json --model "<model>"` writes
the run config next to the base one (and prints the checks), then `python -m serve.server --engine strata --config
<that file>`. `python -m serve.loader_cli --help` lists the other commands (`models`, `models-dir`, `default-model`,
`prepare`, `profiles`, `running`).

Agents and scripts: `GET http://127.0.0.1:<port>/health` answers `{"service": "strata", "loaded": ..., "model":
...}`; the API is OpenAI- and Anthropic-compatible under `/v1` (see the upstream README).

### With the GUI

- **StrataPannello.exe** (`desktop\dist\StrataPannello\`): the start dialog asks for the models folder if needed,
  then shows the model (the one used last time is preselected), the load profile, the VRAM to leave free and the
  port; *Avvia* opens Strata in its own window, *Avvia solo server* starts it detached for agents. Closing the window
  keeps Strata running in the notification area (*Spegni* switches it off). If a server is already running, it offers
  *Collegati al server in esecuzione* or *Cambia modello* (stops only that server, then starts the chosen model).
- **The browser**: `http://127.0.0.1:7232/` - the chat, the Monitor, the Loader and About.

## Where your settings live

The models folder, the default server model, load profiles, chat presets, calibrations and the scan cache are per
user: `%APPDATA%\StrataPannello` on Windows, `~/.local/share/strata` on Linux (`$XDG_DATA_HOME/strata`),
`~/Library/Application Support/Strata` on macOS; `STRATA_LOADER_DATA` overrides it. Files left by earlier versions
in `data\loader` are copied there once. Run configs (`strata-*.json`) hold paths of your PC and are git-ignored.
