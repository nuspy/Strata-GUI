# Strata GUI - a fork of Strata

This repository is a fork of **[Strata](https://github.com/Niko1221/Strata)** by Niko1221 and the Strata
contributors, released under the [MIT License](LICENSE). The upstream README is kept unchanged in
[README.md](README.md) (and its translations); everything the engine does comes from that project. This page
describes what the fork - **Strata GUI** - adds and how to run it. The name is the fork's; the engine
(`strata.exe`), the server's code, the scripts' file names and the per-user folder `%APPDATA%\StrataPannello`
keep theirs.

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
- **The configuration wizard and "Machine Default"** (below): it reads the PC (including which graphics card drives
  the monitors), asks what to leave to other programs, computes and optionally measures the settings, and saves them
  as the default load profile and Chat preset.
- **The models folder**: choose the folder with your GGUF files; Strata lists them with their status, prepares the
  compatible ones, and lets you pick the model (below).
- **"VRAM to leave free"**: a prominent control for `--vram-reserve-mib` (below).
- **Chat settings**: they start from the sampling the model's GGUF recommends; sampling presets saved on the PC,
  **context policies** when a conversation outgrows the context (stop at the limit, rolling window, or compaction by
  the model, `POST /chat/fit`) with a context meter, **structured output** (`response_format` JSON object / JSON
  schema, validated and regenerated on failure).
- **Scripts** `Avvia-Strata.ps1` / `Ferma-Strata.ps1` with the same options as Basalt's (`-gui` / `-browser` /
  `-server`, `--config`, `--model`, `--port`, `--vram-libera`), attach-to-running, processes managed by PID file,
  port owner and full executable path only.
- **Strata GUI (StrataGUI.exe)**, the main interface on Windows: the web app in its own window (WebView2), opened on the
  Loader, with a tray icon.
- Italian and English in the new parts of the web app.

## Requirements

- An NVIDIA (CUDA) or AMD (HIP) graphics card with 12 GB or more, 64 GB of RAM or more for the full models (see
  [docs/MODELS.md](docs/MODELS.md)), an SSD.
- Windows 10 or 11, or Linux. The web app and the server run on both; the PowerShell scripts and StrataGUI.exe
  are for Windows (run the scripts with PowerShell 7, `pwsh`).
- Python 3.10+ in `.venv` (created by setup), with `requirements.txt` and llama.cpp's `gguf-py` (setup fetches it;
  `STRATA_GGUF_PY` can point to it).
- For StrataGUI.exe: the .NET 8 Desktop Runtime and the Microsoft Edge WebView2 Runtime (included in Windows 11;
  without it the app offers to open Strata in the browser). Building it needs the .NET 8 SDK.

## Build

- The engine, the virtual environment and a first model: `SETUP.bat` (Windows) or `./setup.sh` (Linux), as in the
  upstream README; `--help` lists the choices. On Windows, building from source needs the Visual Studio Build Tools (MSVC)
  and the CUDA toolkit (or the HIP SDK); the build scripts clear `_CL_`/`CL` themselves.
- The app: `pwsh -File desktop\build.ps1` writes `desktop\dist\StrataGUI\StrataGUI.exe`.

## Models: the folder, the status, the choice

The first time, the Loader (in the app or in the browser) asks for the **models folder** - where your GGUF files are.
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

**Which model the server serves** (`Avvia-Strata.ps1`, StrataGUI.exe):

1. `--model "<path or name>"` - a GGUF (any shard of a split model) or a model's name from the folder;
2. else the model of the load profile named with `--config`;
3. else the **default server model** - set in the Loader with *Usa come modello predefinito per il server*, stored
   per user;
4. else the model of the base run config `strata-orca-iq3_xxs.json`, if that file exists;
5. else the script stops and says how to choose one.

A model to prepare stops with instructions (or is prepared in the window with `-Prepara`); an incompatible one is
refused with its reason. Load profiles store their model; the profile dropdown shows it.

## VRAM to leave free

*VRAM da lasciare libera* (Loader, the reload card in *About*, the wizard; `--vram-reserve-mib`, or `--vram-libera
<GB>` for the scripts and the app) is the VRAM the engine leaves untouched for the desktop, the browser, other
programs and the driver. With `--expert-cache auto` the experts take everything else, so:

- **less reserve**: more experts in VRAM, a higher hit rate, faster answers - but if another program needs VRAM the
  desktop can stutter or the engine can fail an allocation;
- **more reserve**: fewer experts in VRAM, a little slower; on Windows also **less commit** (the driver charges the
  engine's VRAM to the commit), which helps on PCs whose commit limit is tight.

While you move it, the Loader recomputes the VRAM left for the experts, how many of the model's experts fit (for
example "8,152 of 24,576"), the hit rate, the decode and prompt speeds, the n-gram cache and the commit. It warns
below 1 GiB, and below 1.5 GiB while other programs use the GPU (it lists them through NVML). The computed safe value
is about 3/16 of the card, between 1 and 6 GiB (6 GiB on a 32 GB card, 2 GiB on a 12 GB card); the wizard proposes
its own from what drives the monitors (below). Lower it in steps while you watch the hit rate, and keep more free if
you game or render on the same GPU.

## "Valori sicuri" (safe values)

The built-in profile is computed from this PC now and the chosen model, with the values measured best on the PC the
Loader was written on: 4-bit KV all in VRAM; `--prefill auto` (up to 8,192-token chunks); MTP with a 4-token window
and `--spec-min-p 0.5` when the model has an MTP runtime; `--ple-ram auto`; `--expert-cache auto`; the VRAM reserve
above; the longest context of 262,144 / 131,072 / 65,536 / 32,768 / 16,384 / 8,192 tokens whose plan keeps the
chosen share of the RAM and of the commit limit free (15% unless the wizard changed it; the page file is never
counted on) with at least 1 GiB of experts on the GPU; on a hybrid CPU with more efficiency than performance cores,
the performance cores less one plus half of the efficiency cores as CPU workers. *Why these values* lists the reason
for each. Example: on an i9-14900K (8 P + 16 E cores), RTX 5090 32 GB and 128 GB of RAM with OrcaRouter IQ3_XXS this
gave 262,144 tokens, 6 GiB free, 15 CPU workers; measured there (2026-10-12): 188 tok/s without reasoning, 128 tok/s
on a long reasoning answer, 98.2-98.4% of the experts found in VRAM, ~61% of the drafts accepted, 892 tok/s prompt
reading with 512-token chunks.

## The configuration wizard and "Machine Default"

*Configurazione guidata* (in the Loader's *Carica* card; the app proposes it on its first start while no Machine
Default exists; `python -m serve.loader_cli wizard` without a page) finds the settings for this PC and saves them:

1. **This PC.** RAM, the commit limit and how much of it is in use, the page file (which must never grow), the CPU's
   performance and efficiency cores, the GPU (name, VRAM, compute capability; a card that is not a Blackwell is
   noted, since the measured speeds come from an RTX 5090), and **which card drives the monitors**: Windows' display
   outputs (the adapter of the primary monitor, the outputs attached to the desktop) and NVML's display-active flag.
   The detection is shown and asked to confirm: *the main monitor*, *only a secondary monitor* (also one that is off,
   which NVML still reports) or *no monitor* on the compute GPU. Many PCs drive the monitor from the processor's
   graphics (an Intel UHD 770 here), so the big card needs almost no VRAM for the desktop.
2. **What to leave to other programs.** The share of the RAM and of the commit limit to keep free (15% proposed,
   10-50%; it becomes a per-user setting that the Loader and the scripts use; the page file never grows whatever the
   share), and the VRAM to leave free: 0.5 GiB, plus ~1.5 GiB when the card drives the main monitor or ~0.4 GiB
   when it drives only a secondary one. What the other programs hold on the card now is shown but not added:
   `--expert-cache auto` takes only the VRAM that is free when the model loads.
3. **The model** chosen in the Loader, with the sampling its GGUF recommends.
4. **The computed settings** ("Valori sicuri" with these answers), each with its reason, the plan and the speed.
5. **Measure** (optional, 5-10 minutes, only while less than 75% of the commit limit is in use and with the model
   the server runs): loads the settings, compares the memory really left free with the share (one context step
   shorter and again when it is under it, at most twice) and calibrates, with a verify window of 3, 4 and 6 tokens
   (the engine takes `--spec` only at its start, so each candidate is a reload); it keeps the fastest by the measured
   decode (a tie goes to the shorter window) and loads it. The table shows
   each candidate's speed, hit rate and the commit the engine really charges next to the plan's.
6. **Save as Machine Default**: the load profile and the Chat preset "Machine Default" (the model's recommended
   sampling), both made the defaults, and the answers in `settings.json`.

*Ripristina Machine Default* (in the Loader next to *Ripristina valori sicuri*, and in the Chat settings next to
*Model defaults*) puts those values back. *Valori sicuri* stays as the computed fallback.

**Which load profile is the default** (the scripts without `--config`, the app): one chosen by hand with *Rendi
predefinito* while it exists, else "Machine Default" once the wizard saved it, else "Valori sicuri". The wizard makes
Machine Default the default when it saves.

```powershell
.venv\Scripts\python.exe -m serve.loader_cli wizard --dry                       # what it would save
.venv\Scripts\python.exe -m serve.loader_cli wizard --display none --free-share 15 --vram-libera 2
```

`wizard` options: `--display auto|primary|secondary|none`, `--free-share` (15 or 0.15), `--vram-libera GB`,
`--model`, `--port`, `--dry`, `--force` (save even when it does not fit now). Exit 0 saved, 2 does not fit (nothing
saved), 3 invalid values or no model.

## Chat settings: where they start

The Chat drawer starts from the sampling the model's GGUF recommends (`general.sampling.temp`, `top_p`, `top_k`,
`min_p`, `penalty_repeat`, ...; OrcaRouter IQ3_XXS declares temperature 1.0, top-p 0.95, top-k 20); `GET /props`
reports them as `model_defaults`. Only when a model declares nothing, Qwen's generic 0.6 / 0.95 / 20 are used, and
the drawer says so. *Model defaults* goes back to them.

Each page (a browser, the app) remembers what it uses, in its own storage: the **default** (the "Machine Default"
preset when it exists, else the model's values - followed when it changes), a **saved preset** (back to the default
if it was deleted), or **values edited here**. The drawer shows which one is in use. Other API clients keep their own
settings; *Use for other apps too* shares the page's values with them, as before.

## Starting Strata

The same options as Basalt's `Avvia-Basalt.ps1`; each with one or two dashes, in any case (`-gui`, `--gui`, `-GUI`),
and `--name=value` too:

| Option | What it does |
|---|---|
| *(none)* = `-gui` | Opens **StrataGUI.exe** with `--config` / `--model` / `--port` / `--vram-libera`. The app starts the web server without the model and shows the Loader. The browser does not open; the address is printed and stays available. Without the built app: says how to build it and falls back to `-browser`. |
| `-browser` | The server tied to this window (closing it or Ctrl+C stops server and engine), the model loaded at once, the chat in the browser; no app. |
| `-server` | The server only, detached from the window, no app and no browser; returns once the model is loaded (also when its output is read by an agent). Stop it with `Ferma-Strata.ps1`. |
| `--config "<profile>"` | A load profile by name (else the default one). An unknown name lists the profiles and exits with 1. |
| `--model "<path or name>"` | The model to serve (below). |
| `--port N` | The port (1-65535), over the profile's. |
| `--vram-libera GB` | The VRAM to leave free, over the profile's (same name and unit as Basalt). |
| `-prova` | Only the checks; starts nothing. |
| `-prepara` | Prepare a "to prepare" model here, then start. |
| `-TimeoutMinuti N` | How long to wait for the load (10). |

When a Strata server of this folder already answers (any port): `-gui` opens the app, which asks *Collegati al
server in esecuzione* or *Cambia modello*; `-browser` opens the browser on it; `-server` attaches, says which, and
exits with 0. The old `-Sfondo` (now `-server`) and `-SenzaBrowser` still work, with a note. `-perApp` is internal:
the app starts its server with it (tied to the app, no UI, the model not loaded).

```powershell
pwsh -File Avvia-Strata.ps1                                   # the app, default profile and model
pwsh -File Avvia-Strata.ps1 -browser --model "C:\models\...\Model-00001-of-00002.gguf" --port 7300
pwsh -File Avvia-Strata.ps1 -server --config "Contesto corto" --vram-libera 4   # agents
pwsh -File Avvia-Strata.ps1 -prova -server                    # only the checks
pwsh -File Ferma-Strata.ps1 --port 7300                       # unload, stop that server and its engine (-prova: say what)
```

The script checks the files, the memory (the chosen share of the RAM and of the commit limit free) and the VRAM,
starts `python -m serve.server --engine strata --config <run config> --lazy` and loads the model with `POST /load`.
`Ferma-Strata.ps1` finds the server by its PID file or the port owner and stops only that process tree; it accepts
`-port` / `--port` and `-prova`.

On Linux (or by hand): `python -m serve.loader_cli resolve --base strata-orca-iq3_xxs.json --model "<model>"` writes
the run config next to the base one (and prints the checks), then `python -m serve.server --engine strata --config
<that file>`. `python -m serve.loader_cli --help` lists the other commands (`models`, `models-dir`, `default-model`,
`prepare`, `profiles`, `running`, `wizard`).

Agents and scripts: `GET http://127.0.0.1:<port>/health` answers `{"service": "strata", "loaded": ..., "model":
...}`; the API is OpenAI- and Anthropic-compatible under `/v1` (see the upstream README).

### The app is the main interface

**Strata GUI** (`StrataGUI.exe` in `desktop\dist\StrataGUI\`, built by `pwsh -File desktop\build.ps1`) starts the web server
**without the model** (`Avvia-Strata.ps1 -perApp`, inside a kill-on-close Job Object) and opens the web app on its
**Loader**: the models folder (with a native *Sfoglia…* folder picker), the model, the profiles, every setting, the
VRAM to leave free, the predictions, *Valori sicuri* / *Machine Default*, the wizard and *Carica*. The app and the
browser show the same pages, so every setting is in both. Saving another model restarts the server (it reads the
model's tokenizer at its start) and loads it with the values chosen. `--subito` loads at once and opens the chat.

Closing the window keeps Strata running in the notification area (*Apri*, *Ricarica con altri parametri…*, *Avvia
solo server (per agenti)…*, *Spegni*). If a server is already running, it offers *Collegati al server in esecuzione* or
*Cambia modello* (stops only that server, then its own and the Loader). The old native start dialog appears only when
the web server cannot start, with the reason. Without the WebView2 runtime the app offers the browser.

The browser: `http://127.0.0.1:7232/` - the chat, the Monitor, the Loader and About.

## Where your settings live

Per user, in `%APPDATA%\StrataPannello` on Windows (`~/.local/share/strata` on Linux, `$XDG_DATA_HOME/strata`;
`~/Library/Application Support/Strata` on macOS; `STRATA_LOADER_DATA` overrides it):

- `profiles.json` - the load profiles and the default one ("Machine Default" after the wizard);
- `presets.json` - the Chat presets and the default one;
- `settings.json` - the models folder, the default server model, the RAM / commit share to keep free, what the wizard
  found;
- `calibration.json`, `models.json`, `models-cache.json` - calibrations, prepared models, the scan cache;
- `app-state.json` - Strata GUI's state (the model used last time, the hints shown). Earlier versions kept it in
  `%LOCALAPPDATA%\Strata`; it is copied over once.

The app's WebView2 cache stays in `%LOCALAPPDATA%\Strata\WebView2`. The Chat's current values are kept by each page
(browser or app) in its own storage. Files left by earlier versions in `data\loader` are copied once. Run configs
(`strata-*.json`) hold paths of your PC and are git-ignored.

## Tests on other PCs

`STRATA_FAKE_SYSTEM`, `STRATA_FAKE_GPU`, `STRATA_FAKE_CPU` and `STRATA_FAKE_DISPLAYS` (JSON, read only with
`STRATA_FAKE_OK=1`; see `serve/hardware.py`) make the Loader, the wizard and the scripts read another PC;
`STRATA_ENGINE=mock` makes the scripts start the mock engine. `serve/test_wizard.py` runs the wizard on a monitor
on the compute GPU, a separate iGPU (with a secondary monitor on the GPU, on and off), a 16 GB card, 32 and 64 GB of
RAM, a non-Blackwell GPU and no NVML; `serve/test_defaults.py` covers the models' sampling and the default rules.
