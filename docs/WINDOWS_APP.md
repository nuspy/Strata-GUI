# Strata on Windows: the app, the launcher, load profiles and agents

## StrataPannello.exe (Strata in its own window)

`desktop\build.ps1` builds `desktop\dist\StrataPannello\StrataPannello.exe`: .NET 8 WinForms plus WebView2. It needs
the .NET 8 Desktop Runtime and the Edge WebView2 Runtime, which Windows 11 includes. The app is deliberately not named
`Strata.exe`, so it can never be confused with the engine, which is `strata.exe`.

- **Start.** Pick a load profile (each entry shows a one-line summary) and a port. The app checks memory with the same
  rules as the Loader: 15% of physical RAM and 15% of the commit limit stay free, and the page file never grows. It
  then runs `Avvia-Strata.ps1 --config "<profile>" --port N -SenzaBrowser` inside a kill-on-close Job Object, shows the
  script's lines while the model loads, and then shows the web app.
- **Close (X).** The window hides and Strata keeps running, with an icon in the notification area. The first time,
  a balloon says so. The icon's menu has *Apri* (also on double-click), *Ricarica con altri parametri…* (opens the
  Loader), *Avvia solo server (per agenti)…* and *Spegni*. *Spegni* unloads the model, ends the server and the engine
  through the job, and reports the RAM available before and after.
- **One instance.** Starting the app a second time brings the first window back. `StrataPannello.exe --spegni` tells
  the running app to switch Strata off.
- **A server is already running** (on any port): the app offers *Collegati al server in esecuzione* or *Cambia modello* (choose the model,
  then only that server is stopped and the new one started). The start dialog asks for the models folder first,
  preselects the model used last time and has *VRAM da lasciare libera*.
- **Tests.** `desktop\test_app.ps1 -Porta 7291 -Config <a copy of a run config>` runs the app with the mock engine
  (`--mock --porta N`) and covers start, close-to-tray, the second instance and `--spegni`. It never touches port 7232.

## Load profiles

The Loader (web app, *Carica modello* tab) saves named load profiles per user, in `%APPDATA%\StrataPannello\profiles.json` (see [README-FORK.md](../README-FORK.md)).
A profile holds the engine settings and the port. *Valori sicuri* is built in and cannot be deleted. One profile is the
**default**: *Valori sicuri* until you pick another. A profile's settings are written to `<run config>.run-<port>.json`
next to the base config, and the server started with it uses that file.

## Avvia-Strata.ps1 / Ferma-Strata.ps1

```powershell
pwsh -File .\Avvia-Strata.ps1                                  # the default profile, in this window
pwsh -File .\Avvia-Strata.ps1 --config "Contesto corto" --port 7300 -Sfondo -SenzaBrowser
pwsh -File .\Ferma-Strata.ps1 --port 7300
```

- An unknown `--config` lists the available profile names and exits with 1. `--port` must be between 1 and 65535 and
  overrides the profile's port.
- If a Strata server from this folder already answers on **any** port, the script starts nothing. It prints the
  address, profile and model, then exits with 0.
- Processes are identified by PID files (`logs\strata-orca[-<port>].pid`), by the process listening on the port and
  its children, or by the engine's full executable path. Never by name. `Ferma-Strata.ps1 --port N` stops only that
  server and its own engine. Without a server it only cleans up orphans (an engine whose parent process is gone). It
  never touches the engine of another running server.

## For agents

**Start a server:**

```powershell
pwsh -File <Strata>\Avvia-Strata.ps1 --config "<profile>" --port <N> -Sfondo -SenzaBrowser
```

This runs in the background, with no window. It returns once the model is loaded (exit 0), or exits with 1 and a
reason (an unknown profile, not enough memory, the port taken). If a server is already running, the script says so
and exits with 0; read the address from its output.

**Find a running server and its port:**

```powershell
<Strata>\.venv\Scripts\python.exe -m serve.loader_cli running
```

This prints JSON listing every server: `port`, `pid`, `profile`, `model`, `loaded`, `url`. It looks at port 7232 and
at the port of every profile.

**Check a server:**

`GET http://127.0.0.1:<N>/health` returns `{"service": "strata", "loaded": true|false, "max_context": ...}`. The API is
OpenAI-compatible at `http://127.0.0.1:<N>/v1`.

**Stop it:**

```powershell
pwsh -File <Strata>\Ferma-Strata.ps1 --port <N>
```

This unloads the model, ends that server and its engine, and checks that the RAM came back.
