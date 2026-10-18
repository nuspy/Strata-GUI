"""python -m serve.loader_cli [--lang it|en] <command> - the load profiles for Avvia-Strata.ps1, Ferma-Strata.ps1 and
the desktop app (desktop/StrataApp).  Every command prints one JSON object on stdout: the messages in English under
their plain key and in Italian under "*_it"; the language chosen (--lang, STRATA_LANG, the per-user setting, else
English) names the files and the wizard's `lang`.

  profiles
      the saved load profiles (per user: serve/loader.py user_data_dir; "Valori sicuri" built in and computed for this
      PC) and the default one
  resolve --base CFG [--profile NAME] [--port N] [--model SHARD1|NAME] [--vram-reserve-mib N] [--check-only]
      the run config of a profile (the default one without --profile; --port overrides the profile's port, --model
      its model): checked like the Loader page (the form, the model ready, then VRAM / RAM / commit with the per-user
      share of the RAM and of the commit limit kept free, 15% unless the wizard changed it) and written next to the base config as <base>.run-<port>.json; "files"
      lists what it needs on the disk (--write-tight: written also when it does not fit, for the app's Loader to fix).
      Exit 0 fine, 1 unknown profile (the names are listed), 2 does not fit (why),
      3 invalid values, no model, an incompatible model or the base config, 4 a model to prepare (how is said)
  models [--base CFG] [--rescan]
      the models folder and its models with their status for Strata (ready / prepare / incompatible and why)
  models-dir [--set PATH]
      the models folder (set: checked that it exists and can be read, then saved with the profiles)
  default-model [--set MODEL | --clear]
      the default server model (Avvia-Strata.ps1 without --model and without a profile that names one)
  prepare --model MODEL [--dry]
      prepare a compatible model (its pack and MTP runtime) here, its log printed as it goes
  running [--ports 7232,7300]
      the Strata servers of this folder that answer: the pid files in logs/ (strata-orca*.pid) and a /health probe on
      their ports, on the given ports and on every profile's port
  compare --base CFG --running-port N [--profile NAME] [--model MODEL] [--vram-reserve-mib N]
      the load settings a start would use (as resolve: without --profile the default profile) next to the running
      server's on port N; exit 0 the same, 5 different (each field listed), 3 not known
  wizard [--base CFG] [--model MODEL] [--display auto|primary|secondary|none] [--free-share 15] [--vram-libera GB]
         [--port N] [--dry] [--force]
      the configuration wizard without a page (agents, scripts): reads this PC (RAM, commit, page file, CPU, GPUs and
      which card drives the monitors), takes the answers from the flags (else what it proposes: the detected monitor
      layout, 15% of the RAM and commit free, the VRAM reserve for that layout), computes the settings for the model
      and saves them as the load profile and the Chat preset "Machine Default", made the defaults (--dry: only says
      what it would save).  The measurement with the model loaded is in the Loader's wizard.  Exit 0 saved (or --dry),
      2 the settings do not fit this PC now (nothing saved without --force), 3 invalid values or no model
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from serve import loader as L
from serve import models as M
from serve import runconfig

ROOT = L.ROOT
LOGS = ROOT / "logs"


def pid_file(port: int) -> Path:
    """Avvia-Strata.ps1's pid file: logs/strata-orca.pid on 7232 (as before), logs/strata-orca-<port>.pid else."""
    return LOGS / ("strata-orca.pid" if port == 7232 else f"strata-orca-{port}.pid")


def computed_safe(base_cfg: dict | None) -> dict | None:
    """"Valori sicuri" for this PC now and the model the server would serve without --model (the default server
    model, else the base config's); None when neither is known."""
    try:
        from serve import hardware   # noqa: PLC0415
        cur = L.native_model(base_cfg) if base_cfg else ""
        want = M.default_model() or cur
        if not want:
            return None
        rec = M.find(want, cur) if not L.same_path(want, cur) else None
        prof = M.model_profile(rec) if rec else L.model_profile((base_cfg or {}).get("log"))
        mtp = (rec or {}).get("mtp") or (L.form_from_config(base_cfg).get("mtp_path") if base_cfg else "") or ""
        mmproj = ((rec or {}).get("projectors") or [""])[0] if rec else (L.form_from_config(base_cfg).get("mmproj") or "")
        return L.safe_values(prof, snapshot_now(), hardware.cpu_cores(), mtp, rec["id"] if rec else cur, mmproj)[0]
    except Exception:  # noqa: BLE001 - the documented example instead
        return None


def profiles_doc(base_cfg: dict | None = None, compute: bool = False) -> dict:
    saved = L.form_from_config(base_cfg) if base_cfg else {}
    safe = L.safe_profile(saved, computed_safe(base_cfg) if compute else None)
    items = [safe, *L.load_store("profiles")]
    return {"items": [{"id": x["id"], "name": x["name"], "builtin": bool(x.get("builtin")),
                       "port": (x.get("data") or {}).get("form", {}).get("port", 7232),
                       "model": (x.get("data") or {}).get("form", {}).get("model") or saved.get("model", ""),
                       "vram_reserve_mib": (x.get("data") or {}).get("form", {}).get("vram_reserve_mib"),
                       "summary": summary(x.get("data") or {})} for x in items],
            "default": L.default_id(), "_full": items}


def lang() -> str:
    """The language of the messages for people: STRATA_LANG (the scripts set it), else the per-user setting, else
    the OS's (serve/loader.py ui_lang)."""
    return L.ui_lang()


FILE_LABELS_EN = (("motore", "engine"), ("modello, shard", "model, shard"), ("tabella PLE", "PLE table"),
                  ("profilo esperti", "expert profile"), ("bozza MTP", "MTP draft"))


def file_labels(files: dict) -> dict:
    """serve/models.py check_files' labels in the language of the messages."""
    if lang() == "it":
        return files
    out = {}
    for k, v in files.items():
        for it, en in FILE_LABELS_EN:
            if k.startswith(it):
                k = en + k[len(it):]
                break
        out[k] = v
    return out


def model_label(path: str | None) -> str | None:
    return M.display_name(path) if path else None


def summary(data: dict) -> str:
    """A profile in one line, as the page's dropdown shows it:
    "Qwen3.8-Flash-Next-Uncensored-IQ3_XXS · 256K · q4_0 · spec 4 · VRAM ~25.5 GB · ~180 tok/s"."""
    f, s = data.get("form") or {}, data.get("summary") or {}
    ctx = f.get("max_context")
    bits = [model_label(f.get("model")), f"{ctx // 1024}K" if isinstance(ctx, int) else None, f.get("kv"),
            (f"spec {f.get('spec')}" if f.get("mtp") else "senza MTP") if f else None,
            f"VRAM ~{s['vram_gib']:.1f} GB" if isinstance(s.get("vram_gib"), (int, float)) else None,
            f"~{s['decode']:.0f} tok/s" if isinstance(s.get("decode"), (int, float)) else None,
            f":{f['port']}" if f.get("port") not in (None, 7232) else None]
    return " · ".join(b for b in bits if b)


def find_profile(doc: dict, name: str | None) -> dict | None:
    if not name:
        return next((x for x in doc["_full"] if x["id"] == doc["default"]), doc["_full"][0])
    want = name.strip().casefold()
    return next((x for x in doc["_full"] if x["name"].casefold() == want or x["id"] == name), None)


def health(port: int, timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
            h = json.loads(r.read())
            return h if isinstance(h, dict) and h.get("service") == "strata" else None
    except Exception:  # noqa: BLE001 - nothing (or something else) listens there
        return None


def pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid)
    except ImportError:
        return True


def running(ports: list[int]) -> list[dict]:
    found: dict[int, dict] = {}
    for f in sorted(LOGS.glob("strata-orca*.pid")) if LOGS.is_dir() else []:
        try:
            info = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        port = int(info.get("porta") or 7232)
        pid = int(info.get("pid") or 0)
        if not pid or not pid_alive(pid):
            continue
        h = health(port)
        found[port] = {"port": port, "pid": pid, "profile": info.get("profilo"), "mode": info.get("modo"),
                       "model": (h or {}).get("model") or info.get("modello"), "loaded": (h or {}).get("loaded"),
                       "answers": h is not None, "pid_file": str(f), "url": f"http://127.0.0.1:{port}/"}
    for port in ports:
        if port in found:
            continue
        h = health(port)
        if h is not None:
            found[port] = {"port": port, "pid": None, "profile": None, "mode": None, "model": h.get("model"),
                           "loaded": h.get("loaded"), "answers": True, "pid_file": None,
                           "url": f"http://127.0.0.1:{port}/"}
    return sorted(found.values(), key=lambda x: x["port"])


def snapshot_now(gpu: int = 0) -> dict:
    free, total = L.nvml_vram(gpu)
    return {"vram_total_mib": total, "vram_free_mib": free, "mem": L.memory_status(), "loaded": False,
            "gpu_processes": L.nvml_processes(gpu)}


def find_engine() -> str:
    """The engine next to this folder: the newest build*/strata(.exe), else bin/, else the default build path."""
    name = "strata.exe" if os.name == "nt" else "strata"
    found = sorted(ROOT.glob(f"build*/{name}"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in [*found, ROOT / "bin" / name, ROOT / "engine" / name]:
        if p.is_file():
            return str(p)
    return str(ROOT / "build" / name)


def base_config(base: Path) -> dict:
    """The base run config, or - on a PC that has none (a fresh clone) - a minimal one that the chosen model's
    settings complete (serve/models.py engine_settings)."""
    if base.is_file():
        return runconfig.load(base)
    return {"exe": find_engine(), "args": ["--expert-cache", "auto", "--prefill", "auto"], "cwd": str(ROOT),
            "host": "127.0.0.1", "port": L.DEFAULT_PORT, "log": str(LOGS / "strata-engine.log"), "open_browser": False}


def choose_model(model: str | None, prof: dict, named: bool, base_model: str) -> tuple[str | None, str]:
    """The model to serve and why: --model > the profile's model (--config) > the default server model > the base
    run config's model."""
    if model:
        return model, "--model"
    pm = ((prof.get("data") or {}).get("form") or {}).get("model")
    if named and pm and not prof.get("builtin"):
        return pm, "profile"
    dm = M.default_model()
    if dm:
        return dm, "default"
    if pm and not prof.get("builtin"):
        return pm, "profile"
    return (base_model or None), "base"


NO_MODEL = M.msg("no model to serve: pass --model \"<shard 1 of the GGUF, or its name>\", or choose one in the Loader "
                 "(web page or Strata GUI) and press \"Use as the default server model\"",
                 "nessun modello da servire: passa --model \"<shard 1 del GGUF, o il suo nome>\", oppure scegline uno "
                 "nel Loader (pagina web o Strata GUI) e premi «Usa come modello predefinito per il server»")


def resolve(base: Path, profile: str | None, port: int | None, check_only: bool,
            model: str | None = None, vram_reserve_mib: int | None = None, write_tight: bool = False) -> tuple[int, dict]:
    try:
        cfg = base_config(base)
    except (OSError, ValueError) as e:
        return 3, {"ok": False, "error": f"the base config cannot be read: {e}",
                   "error_it": f"non riesco a leggere la configurazione di base: {e}"}
    doc = profiles_doc(cfg)
    prof = find_profile(doc, profile)
    if prof is None:
        names = [x["name"] for x in doc["items"]]
        return 1, {"ok": False, "profiles": names, "error": f"no load profile named {profile!r}",
                   "error_it": f"nessun profilo di carico si chiama {profile!r}. Profili disponibili: "
                               + ", ".join(names)}
    want, source = choose_model(model, prof, bool(profile), L.native_model(cfg))
    if not want:
        return 3, {"ok": False, "error": NO_MODEL["en"], "error_it": NO_MODEL["it"], "status": "no_model"}
    model_id = M.resolve_model_arg(want) or want
    rec = None
    if not L.same_path(model_id, L.native_model(cfg)) or not base.is_file():
        rec = M.find(model_id, L.native_model(cfg))
        if rec is None:
            return 3, {"ok": False, "status": "not_found",
                       "error": f"model: {want} is neither a GGUF file nor a model of the models folder",
                       "error_it": f"modello: {want} non è un file GGUF né un modello della cartella dei modelli"}
        if rec["status"] in ("incompatible", "setup"):   # "setup": a qwen35moe file, started from setup's run config
            return 3, {"ok": False, "status": rec["status"], "error": f"model: {rec['name']}: {rec['reason']['en']}",
                       "error_it": f"modello: {rec['name']}: {rec['reason']['it']}"}
        if rec["status"] == "prepare":
            hint = f'Avvia-Strata.ps1 --model "{rec["id"]}" -Prepara'
            return 4, {"ok": False, "status": "prepare", "model_file": rec["id"], "steps": rec["steps"],
                       "error": f"model: {rec['name']} is not prepared yet ({rec['reason']['en']}). Prepare it in the "
                                f"Loader (Prepare), or: {hint}",
                       "error_it": f"modello: {rec['name']} non è ancora preparato ({rec['reason']['it']}). Preparalo "
                                   f"nel Loader («Prepara»), oppure: {hint}"}
    from serve.loader_api import with_measured_host   # noqa: PLC0415
    if rec is None:                                   # the base config's own model: its engine log's figures
        mprof = with_measured_host(L.model_profile(cfg.get("log")), cfg.get("model_name") or "")
        mtp_dir = L.form_from_config(cfg).get("mtp_path") or ""
    else:
        mprof = with_measured_host(M.model_profile(rec), rec["slug"])
        mtp_dir = rec.get("mtp") or ""
    snap = snapshot_now(int(cfg.get("gpu") or 0) if str(cfg.get("gpu") or 0).isdigit() else 0)
    if prof.get("builtin"):                            # "Valori sicuri": computed for this PC and this model now
        from serve import hardware   # noqa: PLC0415
        saved = L.form_from_config(cfg)
        form, _ = L.safe_values(mprof, snap, hardware.cpu_cores(), mtp_dir, model_id,
                                (rec or {}).get("projectors", [""])[0] if rec else saved.get("mmproj", ""),
                                port=L.DEFAULT_PORT)
    else:
        form = dict((prof.get("data") or {}).get("form") or {})
    form["model"] = model_id
    if port is not None:
        form["port"] = port
    if vram_reserve_mib is not None:
        form["vram_reserve_mib"] = vram_reserve_mib
    try:
        v = L.validate(form)
        new, _ = L.apply_form(cfg, v, M.engine_settings(rec) if rec else None)
        v = L.form_from_config(new)                    # what the run config now says (the model's MTP runtime)
        v = L.validate({**v, "port": form["port"] if form.get("port") else v["port"]})
    except L.LoaderError as e:
        return 3, {"ok": False, "error": str(e), "error_it": f"{e.field}: {e.it}"}
    p = L.plan(v, mprof, snap)
    out = {"ok": p["fits"], "profile": prof["name"], "profile_id": prof["id"], "port": v["port"],
           "model_source": source, "vram_reserve_mib": v["vram_reserve_mib"],
           "model": new.get("model_name"), "model_file": L.native_model(new),
           "model_label": model_label(L.native_model(new)), "files": file_labels(M.check_files(new)),
           "exe": str(Path(new.get("cwd") or ROOT) / new["exe"]) if new.get("exe") else None,
           "pid_file": str(pid_file(v["port"])),
           "free_share": L.free_share(),
           "problems": [x["en"] for x in p["problems"]], "problems_it": [x["it"] for x in p["problems"]],
           "warnings": [x["en"] for x in p["warnings"]], "warnings_it": [x["it"] for x in p["warnings"]],
           "summary": (f"VRAM ~{(p['vram']['needed_mib'] or 0) / 1024:.1f} GiB ({p['vram']['expert_slots']} experts), "
                       f"RAM ~{(p['ram']['needed_mib'] or 0) / 1024:.1f} GiB, commit ~"
                       f"{(p['commit']['needed_mib'] or 0) / 1024:.1f} GiB"),
           "summary_it": (f"VRAM ~{(p['vram']['needed_mib'] or 0) / 1024:.1f} GiB ({p['vram']['expert_slots']} esperti), "
                          f"RAM ~{(p['ram']['needed_mib'] or 0) / 1024:.1f} GiB, commit ~"
                          f"{(p['commit']['needed_mib'] or 0) / 1024:.1f} GiB"),
           "form": v, "builtin": bool(prof.get("builtin"))}
    if not p["fits"] and not write_tight:
        return 2, out
    if check_only:
        return (0 if p["fits"] else 2), out
    if v["port"] != 7232 and new.get("log"):           # two servers must not write one engine log
        lp = Path(new["log"])
        new["log"] = str(lp.with_name(f"{lp.stem}-{v['port']}{lp.suffix}"))
    new["port"] = v["port"]
    target = base.with_name(f"{base.stem if base.is_file() else 'strata'}.run-{v['port']}.json")
    target.write_text(json.dumps(new, indent=1), encoding="utf-8")
    out["config"] = str(target)
    return (0 if p["fits"] else 2), out


def wizard(base: Path, model: str | None, display: str, share, vram_gb: float | None, port: int | None,
           dry: bool, force: bool) -> tuple[int, dict]:
    """`wizard`: the Loader's configuration wizard, non-interactive."""
    from serve import hardware   # noqa: PLC0415
    try:
        cfg = base_config(base)
        share = L.clean_free_share(L.free_share() if share is None else share)
    except (OSError, ValueError) as e:
        return 3, {"ok": False, "error": str(e), "error_it": getattr(e, "it", str(e))}
    gpu_index = int(cfg.get("gpu") or 0) if str(cfg.get("gpu") or 0).isdigit() else 0
    report = L.hardware_report(gpu_index)
    proposal = L.wizard_proposal(report)
    # a Strata server with its model loaded holds VRAM and memory that are not "other programs": said, not guessed
    busy = [s for s in running([L.DEFAULT_PORT]) if s.get("loaded")] if os.environ.get("STRATA_FAKE_OK") != "1" else []
    choice = proposal["display"] if display == "auto" else display
    cur = L.native_model(cfg) if base.is_file() else ""
    want = M.resolve_model_arg(model) or model if model else (M.default_model() or cur)
    if not want:
        return 3, {"ok": False, "error": NO_MODEL["en"], "error_it": NO_MODEL["it"]}
    rec = M.find(want, cur) if not L.same_path(want, cur) else None
    if rec is None and not L.same_path(want, cur):
        return 3, {"ok": False, "error": f"model: {want} is not in the models folder",
                   "error_it": f"modello: {want} non è nella cartella dei modelli"}
    from serve.loader_api import with_measured_host   # noqa: PLC0415
    prof = with_measured_host(M.model_profile(rec), rec["slug"]) if rec else \
        with_measured_host(L.model_profile(cfg.get("log")), cfg.get("model_name") or "")
    mtp = (rec or {}).get("mtp") or ("" if rec else L.form_from_config(cfg).get("mtp_path") or "")
    mmproj = ((rec or {}).get("projectors") or [""])[0] if rec else (L.form_from_config(cfg).get("mmproj") or "")
    sampling = (rec or {}).get("sampling") or M.model_sampling(want)
    name = rec["name"] if rec else M.display_name(want)
    snap = {**snapshot_now(gpu_index), "free_share": share}
    if vram_gb is not None:
        reserve = int(round(vram_gb * 1024))
        why_r = L.msg(f"{vram_gb:g} GB left free (--vram-libera).", f"{vram_gb:g} GB lasciati liberi (--vram-libera).")
    else:
        reserve, why_r = L.vram_proposal(choice, report.get("gpu"))
    form, why = L.safe_values(prof, snap, hardware.cpu_cores(), mtp, (rec or {}).get("id") or want, mmproj, name,
                              port or L.DEFAULT_PORT, reserve_mib=reserve, reserve_why=why_r)
    p = L.plan(form, prof, snap)
    chat = L.chat_preset_from(sampling)
    out = {"ok": p["fits"], "detected": {k: report["layout"][k] for k in ("guess", "primary_adapter", "compute_adapter",
                                                                          "compute_attached", "secondary_off",
                                                                          "nvml_display_active")},
           "hardware": {k: report[k] for k in ("ram_gb", "commit_limit_gb", "commit_used_frac", "pagefile_gb", "cpu")},
           "answers": {"display": choice, "free_share": share, "vram_reserve_mib": reserve},
           "model": name, "sampling": sampling, "form": form, "chat": chat,
           "warnings": [f"a Strata server runs with its model loaded ({s['url']}): its VRAM and memory count as other "
                        f"programs; stop it first (Ferma-Strata.ps1 --port {s['port']}) or pass --vram-libera" for s in busy],
           "warnings_it": [f"un server Strata è acceso con il modello caricato ({s['url']}): la sua VRAM e la sua memoria "
                           "contano come altri programmi; fermalo prima (Ferma-Strata.ps1 --port "
                           f"{s['port']}) o passa --vram-libera" for s in busy],
           "why": {k: v["en"] for k, v in why.items()}, "problems": [x["en"] for x in p["problems"]],
           "why_it": {k: v["it"] for k, v in why.items()}, "problems_it": [x["it"] for x in p["problems"]],
           "summary": (f"context {form['max_context']:,} tokens, VRAM ~{(p['vram']['needed_mib'] or 0) / 1024:.1f} GiB "
                       f"({p['vram']['expert_slots']} experts), RAM ~{(p['ram']['needed_mib'] or 0) / 1024:.1f} GiB, commit "
                       f"~{(p['commit']['needed_mib'] or 0) / 1024:.1f} GiB"),
           "summary_it": (f"contesto {form['max_context']:,} token".replace(",", ".") +
                          f", VRAM ~{(p['vram']['needed_mib'] or 0) / 1024:.1f} GiB ({p['vram']['expert_slots']} esperti), "
                          f"RAM ~{(p['ram']['needed_mib'] or 0) / 1024:.1f} GiB, commit "
                          f"~{(p['commit']['needed_mib'] or 0) / 1024:.1f} GiB")}
    if not p["fits"] and not force:
        out["saved"] = False
        return 2, out
    if dry:
        out["saved"] = False
        return 0, out
    summary = {"vram_gib": round((p["vram"]["needed_mib"] or 0) / 1024, 1), "fits": p["fits"], "model_name": name}
    out["saved"] = L.save_machine_default(form, summary, chat, {"display": choice, "free_share": share,
                                                                 "vram_reserve_mib": reserve, "model": form["model"],
                                                                 "measured": False, "source": "loader_cli"})
    return 0, out


# The load settings compared when a server already runs (Avvia-Strata.ps1 -server): the model and every field of a
# load profile but the port (where it listens is not how it loads).  "Valori sicuri" is computed from the memory free
# now, which the running server holds: its memory-sized fields are not compared.
COMPARE_FIELDS = ("model", "kv", "max_context", "kv_resident", "prefill", "mtp", "spec", "spec_min_p", "expert_cache",
                  "vram_reserve_mib", "ple_ram", "pool_workers", "parallel", "conversation_cache_mib", "vision")
COMPUTED_FIELDS = ("max_context", "vram_reserve_mib", "ple_ram", "pool_workers", "expert_cache")
FIELD_NAMES = {"model": ("model", "modello"), "kv": ("KV cache format", "formato della cache KV"),
               "max_context": ("maximum context", "contesto massimo"), "kv_resident": ("KV cells in VRAM", "celle KV in VRAM"),
               "prefill": ("prompt reading", "lettura del prompt"), "mtp": ("MTP", "MTP"),
               "spec": ("verify window (spec)", "finestra di verifica (spec)"),
               "spec_min_p": ("spec-min-p", "spec-min-p"), "expert_cache": ("experts in VRAM", "esperti in VRAM"),
               "vram_reserve_mib": ("VRAM left free (MiB)", "VRAM lasciata libera (MiB)"),
               "ple_ram": ("n-gram table in RAM", "tabella n-gram in RAM"), "pool_workers": ("CPU workers", "worker della CPU"),
               "parallel": ("parallel requests", "richieste in parallelo"),
               "conversation_cache_mib": ("conversation cache (MiB)", "cache delle conversazioni (MiB)"),
               "vision": ("images", "immagini")}


def _same(field: str, a, b) -> bool:
    if field == "model":
        return L.same_path(a, b) or (not a and not b)
    if field == "ple_ram":
        return str(a or "off").lower() == str(b or "off").lower()
    if field == "spec_min_p":
        return a is not None and b is not None and abs(float(a) - float(b)) < 1e-6
    if field in ("spec",):
        return int(a or 0) == int(b or 0)
    return a == b or (not a and not b and field in ("kv_resident", "pool_workers", "conversation_cache_mib", "vision"))


def running_form(port: int, api_key: str = "") -> dict | None:
    """The load settings a running server uses (GET /loader "running": its engine's arguments)."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/loader",
                                 headers={"Authorization": f"Bearer {api_key}"} if api_key else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read())
        return j.get("running") if isinstance(j, dict) else None
    except Exception:  # noqa: BLE001 - an older server, a key we do not have
        return None


def compare(base: Path, profile: str | None, model: str | None, vram_reserve_mib: int | None,
            running_port: int) -> tuple[int, dict]:
    """`compare`: the load settings a start would use (resolved as resolve does: no --config = the default profile)
    next to the running server's.  Exit 0 the same, 5 different (listed), 3 not known (why)."""
    code, req = resolve(base, profile, None, True, model, vram_reserve_mib)
    if code not in (0, 2):
        return 3, {"same": None, "error": req.get("error"), "error_it": req.get("error_it")}
    cur = running_form(running_port, str((base_config(base) or {}).get("api_key") or ""))
    if cur is None:
        return 3, {"same": None, "error": f"the settings of the server on port {running_port} cannot be read",
                   "error_it": f"non riesco a leggere le impostazioni del server sulla porta {running_port}"}
    want = req["form"]
    skipped = list(COMPUTED_FIELDS) if req.get("builtin") else []
    diffs = [{"field": f, "name": FIELD_NAMES[f][0], "name_it": FIELD_NAMES[f][1],
              "running": model_label(cur.get(f)) if f == "model" else cur.get(f),
              "requested": model_label(want.get(f)) if f == "model" else want.get(f)}
             for f in COMPARE_FIELDS if f not in skipped and not _same(f, cur.get(f), want.get(f))]
    out = {"same": not diffs, "differences": diffs, "skipped": skipped, "profile": req["profile"],
           "requested_port": req["port"], "running_port": running_port}
    return (0 if not diffs else 5), out


def prepare(model: str, dry: bool = False) -> int:
    """Avvia-Strata.ps1 -Prepara: the model's preparation (serve/models.py) in this window, its log printed as it
    goes; the last line is a JSON object.  Exit 0 prepared, 1 failed or cancelled, 3 refused (why)."""
    mid = M.resolve_model_arg(model) or model
    if dry:
        os.environ["STRATA_PREPARE_DRY"] = "1"
    code, body = M.start_prepare(mid)
    if code != 202:
        err = body.get("error") or {}
        print(json.dumps({"ok": False, "error": err.get("message"), "error_it": err.get("message_it")},
                         ensure_ascii=False))
        return 3
    shown = 0
    while True:
        j = M.job_state()
        with M._job_lock:
            lines, total = list(M._job.get("log") or []), M._job.get("log_n", 0)
        for line in lines[len(lines) - min(len(lines), total - shown):]:
            print("    " + line, flush=True)
        shown = total
        if j["phase"] != "running":
            break
        time.sleep(0.5)
    ok = j["phase"] == "done"
    print(json.dumps({"ok": ok, "phase": j["phase"], "message": j["message"]["en"], "message_it": j["message"]["it"],
                      "result": j.get("result")}, ensure_ascii=False))
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m serve.loader_cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lang", choices=["it", "en"],
                    help="the language of the messages for people (else STRATA_LANG, the per-user setting, English); "
                         "every message is also in the other language under its *_it / plain key")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("profiles").add_argument("--base")
    r = sub.add_parser("resolve")
    r.add_argument("--base", required=True)
    r.add_argument("--profile")
    r.add_argument("--port", type=int)
    r.add_argument("--check-only", action="store_true")
    r.add_argument("--model")
    r.add_argument("--vram-reserve-mib", type=int)
    r.add_argument("--write-tight", action="store_true")   # the app's server (-perApp): the run config also when the
    #                                                      plan does not fit now (exit 2): its Loader fixes it
    rn = sub.add_parser("running")
    rn.add_argument("--ports", default="")
    ms = sub.add_parser("models")
    ms.add_argument("--base")
    ms.add_argument("--rescan", action="store_true")
    ms.add_argument("--find")
    md = sub.add_parser("models-dir")
    md.add_argument("--set")
    dm = sub.add_parser("default-model")
    dm.add_argument("--set")
    dm.add_argument("--clear", action="store_true")
    cp = sub.add_parser("compare")
    cp.add_argument("--base", required=True)
    cp.add_argument("--profile")
    cp.add_argument("--model")
    cp.add_argument("--vram-reserve-mib", type=int)
    cp.add_argument("--running-port", type=int, required=True)
    wz = sub.add_parser("wizard")
    wz.add_argument("--base", default=str(ROOT / "strata-orca-iq3_xxs.json"))
    wz.add_argument("--model")
    wz.add_argument("--display", choices=["auto", *L.DISPLAY_CHOICES], default="auto")
    wz.add_argument("--free-share")
    wz.add_argument("--vram-libera", type=float)
    wz.add_argument("--port", type=int)
    wz.add_argument("--dry", action="store_true")
    wz.add_argument("--force", action="store_true")
    pr = sub.add_parser("prepare")
    pr.add_argument("--model", required=True)
    pr.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv)
    if a.lang:
        os.environ["STRATA_LANG"] = a.lang
    if a.cmd == "default-model":
        if a.clear or a.set is not None:
            got, err = M.set_default_model(None if a.clear else a.set)
            print(json.dumps({"ok": err is None, "model": got if not a.clear else None,
                              "error": (err or {}).get("en"), "error_it": (err or {}).get("it")}, ensure_ascii=False))
            return 0 if err is None else 3
        d = M.default_model()
        print(json.dumps({"ok": True, "model": d, "label": model_label(d)}, ensure_ascii=False))
        return 0
    if a.cmd == "prepare":
        return prepare(a.model, a.dry)
    if a.cmd == "compare":
        code, out = compare(Path(a.base), a.profile, a.model, a.vram_reserve_mib, a.running_port)
        print(json.dumps(out, ensure_ascii=False))
        return code
    if a.cmd == "wizard":
        try:
            code, out = wizard(Path(a.base), a.model, a.display, a.free_share, a.vram_libera, a.port, a.dry, a.force)
        except L.LoaderError as e:
            code, out = 3, {"ok": False, "error": str(e), "error_it": f"{e.field}: {e.it}"}
        print(json.dumps(out, ensure_ascii=False))
        return code
    if a.cmd == "models-dir":
        if a.set is not None:
            p, err = M.set_models_dir(a.set)
            print(json.dumps({"ok": err is None, "dir": p or M.models_dir(), "error": (err or {}).get("en"),
                              "error_it": (err or {}).get("it"), "suggestions": M.suggestions()}, ensure_ascii=False))
            return 0 if err is None else 3
        d = M.models_dir()
        ok, err = M.check_dir(d) if d else (None, None)
        print(json.dumps({"ok": bool(ok), "dir": d, "set": bool(d), "error": (err or {}).get("en"),
                          "error_it": (err or {}).get("it"), "suggestions": M.suggestions()}, ensure_ascii=False))
        return 0
    if a.cmd == "models":
        cfg = runconfig.load(a.base) if a.base and Path(a.base).is_file() else None
        lst = M.listing(L.native_model(cfg) if cfg else None, force=a.rescan)
        keep = ("id", "name", "file", "publisher", "quant", "experts_quant", "size_gb", "shards", "status", "reason",
                "pack", "mtp", "current", "arch", "slug", "license", "steps", "arena_mib", "n_expert", "sampling")
        if a.find is not None:
            mid = M.resolve_model_arg(a.find)
            rec = M.find(mid) if mid else None
            names = ([rec["slug"]] + ([cfg["model_name"]] if cfg and cfg.get("model_name") and
                                      L.same_path(rec["id"], L.native_model(cfg)) else [])) if rec else []
            print(json.dumps({"found": bool(rec), "model": {k: rec.get(k) for k in keep} if rec else None,
                              "served_names": names}, ensure_ascii=False))
            return 0 if rec else 1
        print(json.dumps({**{k: lst.get(k) for k in ("dir", "dir_set", "dir_ok", "dir_error", "suggestions", "counts")},
                          "models": [{k: r.get(k) for k in keep} for r in lst["models"]]}, ensure_ascii=False))
        return 0
    if a.cmd == "profiles":
        cfg = runconfig.load(a.base) if a.base and Path(a.base).is_file() else None
        doc = profiles_doc(cfg, compute=True)
        doc.pop("_full")
        doc["default_model"] = M.default_model()
        print(json.dumps(doc, ensure_ascii=False))
        return 0
    if a.cmd == "resolve":
        if a.port is not None and not 1 <= a.port <= 65535:
            print(json.dumps({"ok": False, "error": "port: 1-65535", "error_it": "porta: da 1 a 65535"}))
            return 3
        code, out = resolve(Path(a.base), a.profile, a.port, a.check_only, a.model, a.vram_reserve_mib, a.write_tight)
        print(json.dumps(out, ensure_ascii=False))
        return code
    ports = {7232}
    ports |= {int(x) for x in re.split(r"[,\s]+", a.ports) if x.isdigit()}
    try:
        ports |= {int(x["port"]) for x in profiles_doc()["items"] if str(x.get("port")).isdigit()}
    except Exception:  # noqa: BLE001 - no profiles yet
        pass
    print(json.dumps({"servers": running(sorted(ports))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(main())
