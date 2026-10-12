"""serve/loader_api.py - the Loader view's endpoints on a running Service (GET /loader, GET /loader/status,
POST /loader/predict, /loader/apply, /loader/calibrate).  The plan and the speed model are serve/loader.py's; this
file reads the live state (the engine's INFO facts and process, NVML, the PC's memory), writes the run config (the
earlier one kept as .bak) and unloads + reloads the engine with the new arguments on a thread, saying how far it got.

Only this PC (a loopback client), the API key when there is one, and JSON from Strata's own page (server.py checks
those before calling in here)."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from serve import loader as L
from serve import runconfig

BUSY_PHASES = ("saving", "unloading", "loading", "calibrating")
UNLOAD_WAIT_S = 120.0


def _job(svc) -> dict:
    if not hasattr(svc, "loader_job"):
        svc.loader_job = {"phase": "idle"}
        svc.loader_lock = threading.Lock()
    return svc.loader_job


def _set_job(svc, **kw) -> None:
    _job(svc)
    with svc.loader_lock:
        svc.loader_job = {**svc.loader_job, **kw, "updated": time.time()}


def running_form(svc, cfg: dict) -> dict:
    """The form of the arguments the engine runs with (its spawn line), else the run config's."""
    spawn = getattr(svc.engine, "spawn", None)
    if spawn:
        return L.form_from_config({**cfg, "args": list(spawn[1])})
    return L.form_from_config(cfg)


def snapshot(svc, cfg: dict, prof: dict) -> dict:
    """What the plan is measured against: free VRAM (NVML), the PC's RAM and commit, and what the running engine holds
    (its expert cache from INFO plus the model of its fixed part; its process's private bytes and working set)."""
    hook = getattr(svc, "loader_snapshot", None)          # tests: a fixed PC
    if callable(hook):
        return hook(cfg, prof)
    fake = os.environ.get("STRATA_LOADER_SNAPSHOT")       # demos and browser tests with the mock engine: a PC from
    if fake:                                             # a JSON file instead of this one's live memory
        try:
            return json.loads(Path(fake).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"[strata] STRATA_LOADER_SNAPSHOT={fake}: not read ({e}); using this PC's memory", flush=True)
    hw = {}
    tel = getattr(svc, "telemetry", None)
    if tel is not None:
        try:
            hw = tel.snapshot().get("now") or {}
        except Exception:  # noqa: BLE001 - no telemetry: no total
            hw = {}
    free = svc.free_vram_mib()
    total = hw.get("gpu_mem_total")
    loaded = svc.loaded() and getattr(svc.engine, "proc", None) is not None
    info = dict(getattr(svc.engine, "info", {}) or {})
    snap = {"vram_total_mib": round(total / L.MIB) if total else None, "vram_free_mib": free,
            "mem": L.memory_status(), "loaded": loaded}
    if loaded:
        cur = running_form(svc, cfg)
        fixed = sum(L.fixed_vram_mib(cur, prof).values())
        snap["engine_vram_mib"] = float(info.get("expert_cache_mib") or 0) + fixed
        pm = L.process_memory(getattr(getattr(svc.engine, "proc", None), "pid", None))
        snap["engine_private"] = pm.get("private")
        snap["engine_working_set"] = pm.get("working_set")
        if pm.get("private"):
            host = pm["private"] / L.MIB - prof["arena_mib"] - snap["engine_vram_mib"]
            if 256 <= host <= 65536:                         # a plausible host part: measured beats the default
                snap["host_mib"] = host
    return snap


def _calibration(svc, form: dict):
    version = (getattr(svc.engine, "info", {}) or {}).get("version")
    fp = L.fingerprint(svc.model, form, version)
    return fp, L.best_calibration(L.load_calibrations(), svc.model, fp)


def predict(svc, cfg: dict, form: dict) -> dict:
    v = L.validate(form)
    prof = L.model_profile(getattr(svc.engine, "log_path", None) or cfg.get("log"), getattr(svc.engine, "info", None))
    snap = snapshot(svc, cfg, prof)
    p = L.plan(v, prof, snap)
    fp, cal = _calibration(svc, v)
    return {"form": v, "plan": p, "speed": L.predict_speed(v, p, prof, cal, fp), "slot_mib": round(prof["slot_mib"], 4)}


def vision_info(cfg: dict) -> dict:
    exe = L.vision_exe(cfg)
    return {"exe": str(exe), "built": exe.is_file(),
            "build_hint": L.msg("Build the image encoder once: SETUP.bat / python setup.py --vision gpu (it compiles "
                                "tools/vision into build-vision and copies strata-vision.exe next to the engine, 10-20 "
                                "minutes), then restart Strata: the encoder starts with the server.",
                                "Compila l'encoder delle immagini una volta: SETUP.bat / python setup.py --vision gpu "
                                "(compila tools/vision in build-vision e copia strata-vision.exe accanto al motore, "
                                "10-20 minuti), poi riavvia Strata: l'encoder parte con il server.")}


def view(svc) -> tuple[int, dict]:
    if not svc.config_path:
        return 404, {"error": {"message": "this server was started without a run config"}}
    try:
        cfg = runconfig.load(svc.config_path)
    except (OSError, ValueError) as e:
        return 500, {"error": {"type": "server_error", "message": f"the run config cannot be read: {e}"}}
    saved = L.form_from_config(cfg)
    running = running_form(svc, cfg)
    try:
        out = predict(svc, cfg, saved)
    except L.LoaderError as e:              # a hand-edited config the form cannot show: the safe set instead
        out = {"form": None, "plan": None, "speed": None, "config_error": e.body()["error"]}
    info = dict(getattr(svc.engine, "info", {}) or {})
    safe = {**L.SAFE_DEFAULTS, "mtp_path": saved.get("mtp_path") or "mtp/rt-orca", "mmproj": saved.get("mmproj", ""),
            "conversation_cache_mib": saved.get("conversation_cache_mib", 0)}
    fp, cal = _calibration(svc, running)
    return 200, {
        "file": Path(svc.config_path).name, "model": svc.model, "loaded": svc.loaded(),
        "server_port": getattr(svc, "http_port", None),
        "engine": {k: info.get(k) for k in ("version", "kv", "context", "expert_slots", "expert_cache_mib",
                                             "vram_free_mib", "arena_mib", "spec", "pool_workers")},
        "saved": saved, "running": running, "differs": {k: v for k, v in saved.items() if running.get(k) != v},
        **out,
        "safe_defaults": safe, "safe_why": {k: L.msg(*v) for k, v in L.SAFE_WHY.items()},
        "limits": {"max_context": L.MODEL_MAX_CONTEXT, "min_context": L.CONTEXT_MIN, "kv_formats": list(L.KV_FORMATS),
                   "kv_cell_bytes": L.KV_CELL_BYTES, "kv_resident_min": L.KV_RESIDENT_MIN, "spec_max": L.SPEC_MAX,
                   "parallel_max": L.PARALLEL_MAX, "prefill_auto": list(L.PREFILL_AUTO),
                   "prefill_fixed": [L.PREFILL_FIXED_MIN, L.PREFILL_FIXED_MAX], "reserve_frac": L.RESERVE_FRAC,
                   "cpus": __import__("os").cpu_count()},
        "vision": vision_info(cfg),
        "calibration": cal, "calibration_fingerprint": fp,
        "reloadable": hasattr(svc.engine, "spawn") or not hasattr(svc.engine, "alive"),
        "job": dict(_job(svc)),
    }


def status(svc) -> dict:
    job = dict(_job(svc))
    log = getattr(svc.engine, "log_path", None)
    if job.get("phase") == "loading" and log and job.get("log_offset") is not None:
        try:
            with open(log, "rb") as fh:
                fh.seek(job["log_offset"])
                lines = fh.read()[-65536:].decode("utf-8", "replace").splitlines()
            job["log"] = [x.strip()[:240] for x in lines if x.strip()][-8:]
        except OSError:
            pass
    job.pop("log_offset", None)
    return {"job": job, "loaded": svc.loaded()}


def _wait_unload(svc) -> str:
    deadline = time.time() + UNLOAD_WAIT_S
    while True:
        r = svc.unload()
        if r != "busy" or time.time() > deadline:
            return r
        time.sleep(1.0)


def _reload(svc, cfg_old: dict, cfg_new: dict, form: dict, changed: list[str]) -> None:
    from serve.server import EngineDied, EngineStuck, GpuBusy, engine_args   # noqa: PLC0415 - no import cycle
    extra = list(getattr(svc, "engine_extra_args", []) or [])
    eng = svc.engine
    spawn = getattr(eng, "spawn", None)
    try:
        _set_job(svc, phase="unloading", message=L.msg("unloading the model", "scarico il modello"))
        r = _wait_unload(svc)
        if r == "busy":
            raise RuntimeError("a request kept the model busy for 2 minutes; the new settings are saved and load "
                               "with the next start")
        if spawn:
            eng.spawn = (spawn[0], engine_args(cfg_new) + extra, *spawn[2:])
            print(f"[strata] loader: loading the model with {' '.join(changed) or 'the same settings'} changed",
                  flush=True)
            log = getattr(eng, "log_path", None)
            offset = Path(log).stat().st_size if log and Path(log).exists() else None
            _set_job(svc, phase="loading", log_offset=offset,
                     message=L.msg("loading the model (a minute or two)", "carico il modello (un minuto o due)"))
            svc.load()
        else:                                            # the mock engine: nothing to start, its context changes
            _set_job(svc, phase="loading", message=L.msg("loading the model", "carico il modello"))
            if hasattr(eng, "max_context"):
                eng.max_context = form["max_context"]
            time.sleep(float(getattr(svc, "loader_mock_load_s", 0.3)))
        _set_job(svc, phase="ready", finished=time.time(),
                 message=L.msg("the model is loaded with the new settings", "il modello è caricato con le nuove impostazioni"))
        if getattr(svc, "loader_auto_calibrate", True) and spawn:
            fp, cal = _calibration(svc, form)
            if cal is None:                               # the first load of this model: measure it once
                start_calibration(svc)
    except (GpuBusy, EngineDied, EngineStuck, RuntimeError, OSError) as e:
        note_en = note_it = ""
        if spawn:                                        # back to what ran before: the engine stays unloaded
            eng.spawn = spawn
            try:
                with svc.config_lock:
                    runconfig.save(svc.config_path, cfg_old)
                note_en = " The previous settings were written back; the next request loads them."
                note_it = " Le impostazioni precedenti sono state ripristinate; la prossima richiesta le carica."
            except OSError as e2:
                note_en = f" The previous settings could not be written back ({e2})."
                note_it = f" Non è stato possibile ripristinare le impostazioni precedenti ({e2})."
        print(f"[strata] loader: the new settings did not load: {e}.{note_en}", flush=True)
        _set_job(svc, phase="error", finished=time.time(),
                 message=L.msg(f"the model did not load: {e}.{note_en}", f"il modello non si è caricato: {e}.{note_it}"))


def apply(svc, body: dict) -> tuple[int, dict]:
    if not svc.config_path:
        return 404, {"error": {"message": "this server was started without a run config"}}
    if _job(svc).get("phase") in BUSY_PHASES:
        return 409, {"error": {"type": "busy", "message": "a load or a calibration is already running",
                               "message_it": "un caricamento o una calibrazione è già in corso"}}
    form = body.get("form") if isinstance(body, dict) else None
    try:
        cfg = runconfig.load(svc.config_path)
        out = predict(svc, cfg, form)
    except L.LoaderError as e:
        return 400, e.body()
    except (OSError, ValueError) as e:
        return 500, {"error": {"type": "server_error", "message": f"the run config cannot be read: {e}"}}
    v, p = out["form"], out["plan"]
    if not p["fits"]:                                    # the same rules as the page: checked here again
        return 409, {"error": {"type": "does_not_fit", "message": "; ".join(x["en"] for x in p["problems"]),
                               "message_it": "; ".join(x["it"] for x in p["problems"])}, **out}
    try:
        new, changed = L.apply_form(cfg, v)
    except L.LoaderError as e:
        return 400, e.body()
    if not (hasattr(svc.engine, "spawn") or not hasattr(svc.engine, "alive")):
        return 409, {"error": {"type": "not_reloadable",
                               "message": "this engine (replicas) cannot be reloaded from the page: restart Strata",
                               "message_it": "questo motore (repliche) non si ricarica dalla pagina: riavvia Strata"}}
    _set_job(svc, phase="saving", started=time.time(), changed=changed, finished=None, message=L.msg("saving", "salvo"))
    try:
        with svc.config_lock:
            bak = runconfig.save(svc.config_path, new) if changed else None
    except OSError as e:
        _set_job(svc, phase="error", message=L.msg(f"not saved: {e}", f"non salvato: {e}"))
        return 500, {"error": {"type": "server_error", "message": f"the run config cannot be written: {e}"}}
    if bak:
        print(f"[strata] loader: {', '.join(changed)} changed in {Path(svc.config_path).name} (the earlier file: "
              f"{bak.name})", flush=True)
    restart = "vision" in changed or changed == ["port"]  # the image encoder and the port: from the next start
    if restart:
        _set_job(svc, phase="ready", finished=time.time(),
                 message=L.msg("saved; restart Strata to start the image encoder",
                               "salvato; riavvia Strata per avviare l'encoder delle immagini"))
        return 200, {"status": "saved", "restart_needed": True, "changed": changed,
                     "backup": bak.name if bak else None, **out}
    threading.Thread(target=_reload, args=(svc, cfg, new, v, changed), daemon=True,
                     name="strata-loader").start()
    return 202, {"status": "reloading", "changed": changed, "backup": bak.name if bak else None, **out}


# ------------------------------------------------------------------------------------------------ saved profiles
def _saved_form(svc) -> dict:
    try:
        return L.form_from_config(runconfig.load(svc.config_path)) if svc.config_path else {}
    except (OSError, ValueError):
        return {}


def profiles(svc, req: dict | None = None) -> tuple[int, dict]:
    """GET (req None) or POST /loader/profiles: the load profiles, "Valori sicuri" first (built in)."""
    safe = L.safe_profile(_saved_form(svc))
    try:
        items = L.load_store("profiles") if req is None else L.store_action("profiles", req, [safe])
    except L.LoaderError as e:
        return 400, e.body()
    except OSError as e:
        return 500, {"error": {"type": "server_error", "message": f"the profiles cannot be written: {e}"}}
    return 200, {"items": [safe, *items], "default": L.default_id(), "file": str(L.store_path("profiles"))}


def presets(req: dict | None = None) -> tuple[int, dict]:
    """GET (req None) or POST /presets: the Chat's inference presets, kept on this PC for every page."""
    try:
        items = L.load_store("presets") if req is None else L.store_action("presets", req)
    except L.LoaderError as e:
        return 400, e.body()
    except OSError as e:
        return 500, {"error": {"type": "server_error", "message": f"the presets cannot be written: {e}"}}
    return 200, {"items": items}


# ------------------------------------------------------------------------------------------------ the chat's context
def chat_fit(svc, req: dict) -> tuple[int, dict]:
    """POST /chat/fit: the chat's messages fitted to the context by the chosen policy (serve/context_fit.py), counted
    with this server's tokenizer; compaction asks the model once (through the server's own API)."""
    from serve import context_fit as CF
    from serve.frontend import openai_to_messages

    messages = req.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return 400, {"error": {"type": "invalid_request_error", "message": "messages: a list of chat messages"}}
    ctx = svc.reported_ctx()
    asked = req.get("context")
    if isinstance(asked, int) and not isinstance(asked, bool) and 0 < asked < (ctx or asked + 1):
        ctx = asked
    if not ctx:
        return 503, {"error": {"type": "server_error", "message": "the context size is not known yet (the engine is "
                               "starting)"}}
    reserve = req.get("reserve", 4096)
    threshold = req.get("threshold", 0.8)
    keep = req.get("keep_recent", 4)
    if isinstance(reserve, bool) or not isinstance(reserve, int) or reserve < 0 or \
            isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 64 or \
            isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        return 400, {"error": {"type": "invalid_request_error",
                               "message": "reserve: tokens >= 0; keep_recent: 1-64; threshold: a number"}}

    def count(msgs):
        m, tools, kw = openai_to_messages({"messages": msgs})
        return len(svc.encode_prompt(m, tools, kw))

    def summarize(system, user):
        post = getattr(svc, "loader_post", None) or _self_post(svc)
        r = post({"model": svc.model, "stream": False, "reasoning_effort": "none", "temperature": 0.2,
                  "max_tokens": CF.MAX_SUMMARY_TOKENS, "strata_checkpoint": False,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        return ((r.get("choices") or [{}])[0].get("message") or {}).get("content") or ""

    try:
        out = CF.fit(messages, str(req.get("policy") or "stop"), count, ctx, min(reserve, ctx // 2), summarize,
                     float(threshold), keep)
    except (ValueError, TypeError, KeyError) as e:
        return 400, {"error": {"type": "invalid_request_error", "message": str(e)}}
    except (RuntimeError, OSError) as e:                  # the summary request failed
        return 502, {"error": {"type": "server_error", "message": f"the compaction failed: {e}",
                               "message_it": f"la compattazione non è riuscita: {e}"}}
    return 200, out


# ------------------------------------------------------------------------------------------------ calibration
def _self_post(svc):
    url = f"http://127.0.0.1:{svc.http_port}/v1/chat/completions"
    key = svc.api_key[0] if isinstance(svc.api_key, (list, tuple)) and svc.api_key else svc.api_key

    def post(body: dict) -> dict:
        h = {"Content-Type": "application/json"}
        if key:
            h["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                raise RuntimeError(f"HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}") from None
    return post


def _calibrate(svc) -> None:
    try:
        post = getattr(svc, "loader_post", None) or _self_post(svc)
        count = lambda text: len(svc.tok.encode(text))          # noqa: E731
        last = lambda: (svc.metrics().get("requests") or [None])[0]   # noqa: E731
        res = L.run_calibration(post, count, last, svc.model,
                                on_step=lambda i, n, what: _set_job(svc, phase="calibrating", step=i, steps=n,
                                                                    message=what))
        if not res.get("decode_plain"):
            raise RuntimeError("the engine reported no speed (the mock engine keeps no clock)")
        cfg = runconfig.load(svc.config_path) if svc.config_path else {}
        form = running_form(svc, cfg)
        info = dict(getattr(svc.engine, "info", {}) or {})
        fp = L.fingerprint(svc.model, form, info.get("version"))
        entry = {"fingerprint": fp, "time": time.time(), "date": time.strftime("%Y-%m-%d %H:%M"), "source": "calibration",
                 "engine": info.get("version"), "form": form, "expert_slots": info.get("expert_slots"),
                 "expert_cache_mib": info.get("expert_cache_mib"), **res}
        path = L.save_calibration(entry, svc.model)
        print(f"[strata] loader: calibrated {svc.model}: {res.get('decode_plain')} tok/s without reasoning, "
              f"{res.get('decode_reasoning')} with, prompt {res.get('prefill')} tok/s ({path})", flush=True)
        _set_job(svc, phase="ready", finished=time.time(), calibration=entry,
                 message=L.msg("calibrated", "calibrazione fatta"))
    except Exception as e:  # noqa: BLE001 - said on the page, the server goes on
        _set_job(svc, phase="error", finished=time.time(),
                 message=L.msg(f"the calibration failed: {e}", f"la calibrazione non è riuscita: {e}"))


def start_calibration(svc) -> tuple[int, dict]:
    if _job(svc).get("phase") in BUSY_PHASES:
        return 409, {"error": {"type": "busy", "message": "a load or a calibration is already running",
                               "message_it": "un caricamento o una calibrazione è già in corso"}}
    _set_job(svc, phase="calibrating", started=time.time(), finished=None, step=0, steps=3,
             message=L.msg("calibrating", "calibrazione in corso"))
    threading.Thread(target=_calibrate, args=(svc,), daemon=True, name="strata-calibrate").start()
    return 202, {"status": "calibrating"}
