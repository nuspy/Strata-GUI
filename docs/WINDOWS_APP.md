# Strata GUI on Windows: the app, the launcher, load profiles and agents

## Strata GUI, StrataGUI.exe (the main interface)

`desktop\build.ps1` builds `desktop\dist\StrataGUI\StrataGUI.exe`: .NET 8 WinForms plus WebView2. It needs
the .NET 8 Desktop Runtime and the Edge WebView2 Runtime, which Windows 11 includes. The app is deliberately not named
`Strata.exe`, so it can never be confused with the engine, which is `strata.exe`. Its icon (`strata.ico`, drawn
by `desktop\StrataApp\make_icon.py`) is a white "S" on green with a "GUI" badge from 32 px up; the web page's
favicon is the same "S".

- **Start.** The app starts the web server **without the model**: `Avvia-Strata.ps1 -perApp` (with `--config`,
  `--model`, `--port`, `--vram-libera` when given to the app) inside a kill-on-close Job Object. In a few seconds it
  shows the web app on its **Loader**: the models folder (with the native *Sfoglia…* picker), the model, the load
  profiles, every engine setting, the VRAM to leave free, the plan and the predicted speed, *Valori sicuri*, *Machine
  Default*, the configuration wizard and *Carica*. The app and the browser show the same pages. On its first start,
  while no Machine Default exists, the app proposes the configuration wizard. `--subito` loads the model at once and
  opens the chat. Under the model picker, *Scarica modelli* opens the list of models Strata has checked (sizes, what
  fits this PC, licences) and downloads one into the models folder with a progress bar and *Annulla*.
- **Another model.** The server reads a model's tokenizer when it starts, so saving another model in the Loader
  restarts the server; the app then loads it with the values chosen.
- **When the web server does not start** (no model yet, a model to prepare, a missing file, the port taken), the old
  native start dialog appears with the reason; the script's whole log stays in the window behind it.
- **Close (X).** The window hides and Strata keeps running, with an icon in the notification area. The first time,
  a balloon says so. The icon's menu has *Apri* (also on double-click), *Ricarica con altri parametri…* (opens the
  Loader), *Avvia solo server (per agenti)…* (runs `Avvia-Strata.ps1 -server`) and *Spegni*. *Spegni* unloads the
  model, ends the server and the engine through the job, and reports the RAM available before and after.
- **One instance.** Starting the app a second time brings the first window back. `StrataGUI.exe --spegni` tells
  the running app to switch Strata off.
- **A server is already running** (on any port): the app offers *Collegati al server in esecuzione* or *Cambia
  modello* (only that server is stopped, then the app starts its own and the Loader picks the model).
- **Without WebView2** the app offers to open Strata in the browser.
- **Its state** (the model used last time, the hints shown) is in `%APPDATA%\StrataPannello\app-state.json`, next to
  the profiles; earlier versions' `%LOCALAPPDATA%\Strata\app-state.json` is copied over once. The WebView2 cache stays
  in `%LOCALAPPDATA%\Strata\WebView2`.
- **Tests.** `desktop\test_app.ps1 -Porta 7291 -Config <a copy of a run config>` runs the app with the mock engine
  (`--mock --porta N`) and covers start, close-to-tray, the second instance and `--spegni`. It never touches port 7232.
  `StrataGUI.exe --solo-migrazione --dati <folder>` only copies the old app state, for a test.

## Load profiles and Machine Default

The Loader saves named load profiles per user, in `%APPDATA%\StrataPannello\profiles.json` (see
[README-FORK.md](../README-FORK.md)). A profile holds the engine settings and the port. *Valori sicuri* is built in,
computed for the PC and the model, and cannot be deleted. The configuration wizard saves **Machine Default** (a load
profile and a Chat preset). The **default** profile is the one chosen by hand with *Rendi predefinito* while it exists,
else Machine Default, else *Valori sicuri*; the wizard makes Machine Default the default. A profile's settings are
written to `<run config>.run-<port>.json` next to the base config, and the server started with it uses that file.

## Avvia-Strata.ps1 / Ferma-Strata.ps1

The same option names as `Avvia-Basalt.ps1`, with one or two dashes, in any case:

| Option | What it does |
|---|---|
| *(none)* = `-gui` | Opens StrataGUI.exe (passing `--config` / `--model` / `--port` / `--vram-libera`); prints the address; no browser. Without the built app: how to build it, then `-browser`. |
| `-browser` | Server tied to this window, model loaded at once, chat in the browser. |
| `-server` | Server only, detached; returns once the model is loaded; stop it with `Ferma-Strata.ps1`. |
| `--config "<profile>"`, `--model "<path or name>"`, `--port N`, `--vram-libera GB` | The profile, the model, the port, the VRAM to leave free. |
| `-prova` | Checks only. |
| `-prepara` | Prepares a "to prepare" model, then starts. |

```powershell
pwsh -File .\Avvia-Strata.ps1                                         # the app
pwsh -File .\Avvia-Strata.ps1 -server --config "Contesto corto" --port 7300
pwsh -File .\Ferma-Strata.ps1 --port 7300                             # -prova: only say what it would stop
```

- An unknown `--config` lists the available profile names and exits with 1. `--port` must be between 1 and 65535 and
  overrides the profile's port.
- If a Strata server from this folder already answers on **any** port: `-gui` opens the app (which asks *Collegati /
  Cambia modello*), `-browser` opens the browser on it. `-server` compares the load settings asked for (without
  `--config`: the current default profile) with the running server's: the same, it attaches and exits with 0;
  different, a window lists the differences and asks *Riusa il server avviato* / *Riavvia con i nuovi parametri*
  (`-riusa` / `-riavvia` answer in advance; no desktop and no answer, or no answer in 60 s: reuse). See
  [README-FORK.md](../README-FORK.md#starting-it-the-app-the-browser-the-server).
- Messages in English, or Italian with `--lang it` / `STRATA_LANG=it` / the per-user setting.
- The memory checks keep the per-user share of the RAM and of the commit limit free (15% unless the wizard changed
  it); the page file never grows.
- `-Sfondo` (= `-server`) and `-SenzaBrowser` are old names that still work, with a note. `-perApp` is the app's own.
- Processes are identified by PID files (`logs\strata-orca[-<port>].pid`), by the process listening on the port and
  its children, or by the engine's full executable path. Never by name. `Ferma-Strata.ps1 --port N` stops only that
  server and its own engine. Without a server it only cleans up orphans (an engine whose parent process is gone). It
  never touches the engine of another running server.

## For agents

**Start a server:**

```powershell
pwsh -File <Strata>\Avvia-Strata.ps1 -server --config "<profile>" --port <N> -riusa
```

This runs in the background, with no window, app or browser. `-riusa` keeps a running server even when its settings differ (`-riavvia` replaces it); without either, a
server with other settings is reused after 60 s with no answer. It returns once the model is loaded (exit 0), or exits
with 1 and a reason (an unknown profile, not enough memory, the port taken). Its output can be read through a pipe: the
server does not keep the caller's handles open. If a server is already running, the script says so and exits with 0;
read the address from its output.

**Configure a PC without a page** (the wizard's steps 1-4 and 6):

```powershell
<Strata>\.venv\Scripts\python.exe -m serve.loader_cli wizard --display auto --free-share 15
```

It prints JSON with what it detected (the GPU, which card drives the monitors), the answers, the settings and why;
exit 0 saved as Machine Default, 2 does not fit now (nothing saved), 3 invalid values. `--dry` only reports.

**Find a running server and its port:**

```powershell
<Strata>\.venv\Scripts\python.exe -m serve.loader_cli running
```

This prints JSON listing every server: `port`, `pid`, `profile`, `model`, `loaded`, `url`. It looks at port 7232 and
at the port of every profile.

**Check a server:**

`GET http://127.0.0.1:<N>/health` returns `{"service": "strata", "loaded": true|false, "max_context": ...}`. The API is
OpenAI-compatible at `http://127.0.0.1:<N>/v1`; `GET /props` also reports the sampling the model recommends
(`model_defaults`).

**Stop it:**

```powershell
pwsh -File <Strata>\Ferma-Strata.ps1 --port <N>
```

This unloads the model, ends that server and its engine, and checks that the RAM came back.
