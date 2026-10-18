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
from serve import models as M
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
    if os.environ.get("STRATA_FAKE_OK") == "1":           # STRATA_FAKE_* (serve/hardware.py): another PC's card
        free, total_mib = L.nvml_vram(int(cfg.get("gpu") or 0) if str(cfg.get("gpu") or 0).isdigit() else 0)
        total = total_mib * L.MIB if total_mib else None
    loaded = svc.loaded() and getattr(svc.engine, "proc", None) is not None
    info = dict(getattr(svc.engine, "info", {}) or {})
    snap = {"vram_total_mib": round(total / L.MIB) if total else None, "vram_free_mib": free,
            "mem": L.memory_status(), "loaded": loaded}
    gpu = int(cfg.get("gpu") or 0) if str(cfg.get("gpu") or 0).isdigit() else 0
    snap["gpu_processes"] = L.nvml_processes(gpu, skip={os.getpid(),
                                                        getattr(getattr(svc.engine, "proc", None), "pid", None)})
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
                remember_host(svc.model, host)
    return snap


def remember_host(model: str, host_mib: float) -> None:
    """The engine's host part (private bytes - arena - its VRAM) measured with the model loaded, kept per model in
    settings.json, so a plan made while it is unloaded (the app's start, the wizard) does not fall back to the 3.9 GiB
    of DEFAULT_PROFILE (on this PC the real commit was ~1.7 GiB above such a plan).  Written only when it moved by more
    than 256 MiB."""
    try:
        known = dict(L.load_settings().get("host_mib") or {})
        if model and abs(float(known.get(model) or 0) - host_mib) > 256:
            known[model] = round(host_mib, 1)
            L.save_settings(host_mib=known)
    except (OSError, ValueError, TypeError):
        pass


def with_measured_host(prof: dict, model: str) -> dict:
    """`prof` with the host part measured for `model` (remember_host), when there is one."""
    v = (L.load_settings().get("host_mib") or {}).get(model)
    if isinstance(v, (int, float)) and 256 <= v <= 65536:
        prof = {**prof, "host_mib": float(v), "sources": {**prof.get("sources", {}), "host_mib": "measured"}}
    return prof


def _calibration(svc, form: dict):
    version = (getattr(svc.engine, "info", {}) or {}).get("version")
    fp = L.fingerprint(svc.model, form, version)
    return fp, L.best_calibration(L.load_calibrations(), svc.model, fp)


def model_of(cfg: dict, form: dict) -> dict | None:
    """The form's model record (serve/models.py) when it is not the run config's own model, else None; a model that
    is not in the folder, or that Strata cannot run, is a LoaderError on the "model" field."""
    want = (form or {}).get("model") or ""
    cur = L.native_model(cfg)
    if not want or L.same_path(want, cur):
        return None
    rec = M.find(want, cur)
    if rec is None:
        raise L.LoaderError("model", f"{Path(want).name} is not in the models folder",
                            f"{Path(want).name} non è nella cartella dei modelli")
    if rec["status"] in ("incompatible", "setup"):       # "setup": its own engine path, started from setup's run config
        raise L.LoaderError("model", f"{rec['name']}: {rec['reason']['en']}", f"{rec['name']}: {rec['reason']['it']}")
    return rec


def model_brief(rec: dict | None) -> dict | None:
    if not rec:
        return None
    return {k: rec.get(k) for k in ("id", "name", "file", "status", "reason", "quant", "experts_quant", "size_gb",
                                    "shards", "pack", "mtp", "mtp_kind", "ple", "arena_mib", "notes", "projectors",
                                    "publisher", "sampling")}


def own_profile(svc, cfg: dict) -> dict:
    """The plan figures of the run config's own model (the engine's log, the host part measured)."""
    return with_measured_host(L.model_profile(getattr(svc.engine, "log_path", None) or cfg.get("log"),
                                              getattr(svc.engine, "info", None)), svc.model)


def _plan_of(svc, cfg: dict, form: dict, snap: dict | None = None):
    """(values, model record or None, figures, snapshot, plan, fingerprint, calibration, speed) of a form, against
    `snap` (else this PC now): with the model loaded the snapshot holds what the running engine gives back first."""
    v = L.validate(form)
    rec = model_of(cfg, v)
    prof = own_profile(svc, cfg)
    if rec is not None:                                  # another model: its own arena, slots, PLE rows, dense weights
        prof = M.model_profile(rec)
        if rec.get("mtp"):
            v = {**v, "mtp_path": rec["mtp"]}
    snap = snapshot(svc, cfg, prof) if snap is None else snap
    p = L.plan(v, prof, snap)
    if rec is None:
        fp, cal = _calibration(svc, v)
    else:
        version = (getattr(svc.engine, "info", {}) or {}).get("version")
        fp = L.fingerprint(rec["slug"], v, version)
        cal = L.best_calibration(L.load_calibrations(), rec["slug"], fp)
    return v, rec, prof, snap, p, fp, cal, L.predict_speed(v, p, prof, cal, fp)


def predict(svc, cfg: dict, form: dict) -> dict:
    v, rec, prof, snap, p, fp, cal, speed = _plan_of(svc, cfg, form)
    p["warnings"] += L.reserve_warnings(v, snap.get("gpu_processes"))
    if rec is not None and cal is None:
        speed["confidence"] = "low"
        speed["notes"].insert(0, L.msg("another model: the speed is scaled from OrcaRouter IQ3_XXS's measurements by "
                                       "its expert size (low confidence); press Calibrate once it is loaded",
                                       "un altro modello: la velocità è scalata dalle misure di OrcaRouter IQ3_XXS in "
                                       "base alla dimensione dei suoi esperti (poco affidabile); premi Calibra quando "
                                       "è caricato"))
    return {"form": v, "plan": p, "speed": speed, "slot_mib": round(prof["slot_mib"], 4),
            "experts_total": int(prof.get("expert_pairs") or 0), "gpu_processes": snap.get("gpu_processes"),
            "reserve_min_mib": L.RESERVE_MIN_MIB,
            "model_rec": model_brief(rec) if rec else None, "model_changed": rec is not None,
            "model_ready": rec is None or rec["status"] == "ready"}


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
    models = models_listing(cfg)
    try:
        safe, safe_why = safe_for(svc, cfg)
    except L.LoaderError:
        safe, safe_why = L.safe_profile(saved)["data"]["form"], {}
    fp, cal = _calibration(svc, running)
    return 200, {
        "file": Path(svc.config_path).name, "model": svc.model, "loaded": svc.loaded(),
        "server_port": getattr(svc, "http_port", None),
        "engine": {k: info.get(k) for k in ("version", "kv", "context", "expert_slots", "expert_cache_mib",
                                             "vram_free_mib", "arena_mib", "spec", "pool_workers")},
        "saved": saved, "running": running, "differs": {k: v for k, v in saved.items() if running.get(k) != v},
        **out,
        "safe_defaults": safe, "safe_why": safe_why,
        "limits": {"max_context": L.MODEL_MAX_CONTEXT, "min_context": L.CONTEXT_MIN, "kv_formats": list(L.KV_FORMATS),
                   "kv_cell_bytes": L.KV_CELL_BYTES, "kv_resident_min": L.KV_RESIDENT_MIN, "spec_max": L.SPEC_MAX,
                   "parallel_max": L.PARALLEL_MAX, "prefill_auto": list(L.PREFILL_AUTO),
                   "prefill_fixed": [L.PREFILL_FIXED_MIN, L.PREFILL_FIXED_MAX], "reserve_frac": L.free_share(),
                   "cpus": __import__("os").cpu_count()},
        "vision": vision_info(cfg),
        "calibration": cal, "calibration_fingerprint": fp,
        "reloadable": hasattr(svc.engine, "spawn") or not hasattr(svc.engine, "alive"),
        "job": dict(_job(svc)),
        "models": models,
    }


def model_context(svc, cfg: dict, model_id: str | None = None) -> dict:
    """What the computed values need about a model: `model_id` (another one from the folder), else the run config's
    own (its figures from the engine's log): its plan figures, MTP runtime, projector, name, recommended sampling."""
    saved = L.form_from_config(cfg)
    rec = model_of(cfg, {"model": model_id}) if model_id else None
    if rec is not None:
        prof = M.model_profile(rec)
        model, name, mtp = rec["id"], rec["name"], rec.get("mtp") or ""
        mmproj = (rec.get("projectors") or [""])[0]
        sampling = rec.get("sampling") or M.model_sampling(rec["id"])
    else:
        prof = with_measured_host(L.model_profile(getattr(svc.engine, "log_path", None) or cfg.get("log"),
                                                  getattr(svc.engine, "info", None)), svc.model)
        model = saved.get("model", "")
        name = M.display_name(model) if model else ""
        cur = M.find(model, model) if model else None
        mtp = (cur or {}).get("mtp") or (saved.get("mtp_path") if saved.get("mtp_path") and
                                         M.mtp_ready(M.ROOT / saved["mtp_path"]) else "")
        mmproj = saved.get("mmproj", "") or ((cur or {}).get("projectors") or [""])[0]
        sampling = dict(getattr(svc, "model_defaults", {}) or {}) or (M.model_sampling(model) if model else {})
    return {"rec": rec, "prof": prof, "model": model, "name": name, "mtp": mtp, "mmproj": mmproj,
            "sampling": sampling, "own": rec is None}


def safe_for(svc, cfg: dict, model_id: str | None = None) -> tuple[dict, dict]:
    """"Valori sicuri" computed for this PC (the live snapshot, the CPU's cores) and a model: `model_id` (another one
    from the folder), else the run config's own (its figures from the engine's log)."""
    from serve import hardware   # noqa: PLC0415
    m = model_context(svc, cfg, model_id)
    snap = snapshot(svc, cfg, m["prof"])
    return L.safe_values(m["prof"], snap, hardware.cpu_cores(), m["mtp"], m["model"], m["mmproj"], m["name"],
                         L.DEFAULT_PORT)


def safe_post(svc, req: dict) -> tuple[int, dict]:
    """POST /loader/safe {model}: "Valori sicuri" for that model (or the run config's) on this PC now."""
    cfg = _cfg(svc)
    if cfg is None:
        return 404, {"error": {"message": "this server was started without a run config"}}
    try:
        form, why = safe_for(svc, cfg, req.get("model") or None)
    except L.LoaderError as e:
        return 400, e.body()
    return 200, {"form": form, "why": why}


# ------------------------------------------------------------------------------------------------ the models folder
def models_listing(cfg: dict | None, force: bool = False) -> dict:
    """The models folder (serve/models.py) with the run config's model marked current; never fails the view."""
    try:
        out = dict(M.listing(L.native_model(cfg) if cfg else None, force=force))
    except Exception as e:  # noqa: BLE001 - a folder that cannot be scanned: said on the page
        out = {"dir": M.models_dir(), "dir_set": bool(M.models_dir()), "dir_ok": False, "models": [], "others": [],
               "suggestions": M.suggestions(), "dir_error": M.msg(f"the scan failed: {e}", f"la scansione non è riuscita: {e}")}
    out["job"] = M.job_state()
    try:                                                 # which catalog size each model is (the page's tooltip), if any
        from serve import model_catalog as MC   # noqa: PLC0415
        out["models"] = [{**r, "catalog": MC.match_model(r)} for r in out.get("models", [])]
    except (OSError, ValueError):
        pass
    return out


def _cfg(svc) -> dict | None:
    try:
        return runconfig.load(svc.config_path) if svc.config_path else None
    except (OSError, ValueError):
        return None


def models_view(svc) -> tuple[int, dict]:
    """GET /loader/models: the folder (or that it is not set yet), its models with their status, the preparation."""
    return 200, models_listing(_cfg(svc))


def models_job() -> dict:
    return {"job": M.job_state()}


def models_post(svc, req: dict) -> tuple[int, dict]:
    """POST /loader/models: set_dir (path) | rescan | prepare (id) | cancel."""
    action = req.get("action")
    cfg = _cfg(svc)
    if action in ("set_dir", "rescan", "set_default_model") and getattr(svc, "model_catalog", None) is not None:
        svc.model_catalog.invalidate()                 # GET /v1/models scans the folder again
    if action == "set_dir":
        p, err = M.set_models_dir(req.get("path"))
        if err:
            return 400, {"error": {"type": "invalid_request_error", "field": "path", "message": err["en"],
                                   "message_it": err["it"]}}
        return 200, models_listing(cfg)
    if action == "rescan":
        M.invalidate()
        return 200, models_listing(cfg, force=bool(req.get("full")))
    if action == "prepare":
        if not isinstance(req.get("id"), str):
            return 400, {"error": {"type": "invalid_request_error", "message": "id: the model's shard 1",
                                   "message_it": "id: lo shard 1 del modello"}}
        return M.start_prepare(req["id"], L.native_model(cfg) if cfg else None)
    if action == "cancel":
        return M.cancel_prepare()
    if action == "set_default_model":                 # "Usa come modello predefinito per il server" (null clears)
        got, err = M.set_default_model(req.get("id") or None)
        if err:
            return 400, {"error": {"type": "invalid_request_error", "field": "id", "message": err["en"],
                                   "message_it": err["it"]}}
        M.invalidate()
        return 200, models_listing(cfg)
    return 400, {"error": {"type": "invalid_request_error",
                           "message": "action: set_dir, rescan, prepare, cancel or set_default_model",
                           "message_it": "action: set_dir, rescan, prepare, cancel o set_default_model"}}


# ------------------------------------------------------------------------------------------------ the model catalog
def catalog_view(svc) -> tuple[int, dict]:
    """GET /loader/catalog: the curated catalog (serve/model_catalog.py) with, per size, what is on the disk, whether it fits
    this PC (informational) and whether it can be downloaded now; the download job."""
    from serve import model_catalog as MC   # noqa: PLC0415
    try:
        return 200, MC.view()
    except (OSError, ValueError) as e:
        return 500, {"error": {"type": "server_error", "message": f"the catalog cannot be read: {e}",
                               "message_it": f"il catalogo non si può leggere: {e}"}}


def download_view() -> dict:
    """GET /loader/download: the download job (phase idle | running | done | error | cancelled, bytes, files, speed, ETA)."""
    from serve import model_catalog as MC   # noqa: PLC0415
    return {"job": MC.job_state()}


def download_post(svc, req: dict) -> tuple[int, dict]:
    """POST /loader/download {action: start, id, variant} | {action: cancel}."""
    from serve import model_catalog as MC   # noqa: PLC0415
    action = req.get("action")
    if action == "start":
        def done() -> None:
            M.invalidate()
            if getattr(svc, "model_catalog", None) is not None:
                svc.model_catalog.invalidate()           # GET /v1/models scans the folder again
        return MC.start(req.get("id"), req.get("variant"), on_done=done)
    if action == "cancel":
        return MC.cancel()
    return 400, {"error": {"type": "invalid_request_error", "message": "action: start (id, variant) or cancel",
                           "message_it": "action: start (id, variant) o cancel"}}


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
    return {"job": job, "loaded": svc.loaded(), "wizard": dict(getattr(svc, "wizard_job", None) or {"phase": "idle"})}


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
    if not out["model_ready"]:
        return 409, {"error": {"type": "model_not_ready",
                               "message": f"{out['model_rec']['name']} is not prepared yet: press Prepare first",
                               "message_it": f"{out['model_rec']['name']} non è ancora preparato: premi prima «Prepara»"},
                     **out}
    if not p["fits"]:                                    # the same rules as the page: checked here again
        return 409, {"error": {"type": "does_not_fit", "message": "; ".join(x["en"] for x in p["problems"]),
                               "message_it": "; ".join(x["it"] for x in p["problems"])}, **out}
    try:
        rec = model_of(cfg, v)
        new, changed = L.apply_form(cfg, v, M.engine_settings(rec) if rec else None)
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
    # the image encoder, the port and another model (its tokenizer and served name are read when the server starts):
    # from the next start
    restart = "vision" in changed or changed == ["port"] or "model" in changed
    if restart:
        _set_job(svc, phase="ready", finished=time.time(),
                 message=L.msg("saved; restart Strata to load the new model", "salvato; riavvia Strata per caricare il "
                               "nuovo modello") if "model" in changed else
                 L.msg("saved; restart Strata to start the image encoder",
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
    cfg = _cfg(svc)
    try:
        computed = safe_for(svc, cfg)[0] if cfg else None
    except L.LoaderError:
        computed = None
    safe = L.safe_profile(_saved_form(svc), computed)
    try:
        items = L.load_store("profiles") if req is None else L.store_action("profiles", req, [safe])
    except L.LoaderError as e:
        return 400, e.body()
    except OSError as e:
        return 500, {"error": {"type": "server_error", "message": f"the profiles cannot be written: {e}"}}
    return 200, {"items": live_summaries(svc, cfg, [safe, *items]), "default": L.default_id(),
                 "file": str(L.store_path("profiles"))}


def live_summaries(svc, cfg: dict | None, items: list[dict]) -> list[dict]:
    """The profiles with each summary (VRAM, speed, fits) planned now, as the Loader plans that load: with the model
    loaded, the running engine's VRAM, RAM and commit count as given back (the snapshot's engine holds), not as used
    by other programs.  One snapshot for all; the saved summary stays for a form that no longer validates."""
    if not cfg:
        return items
    try:
        snap = snapshot(svc, cfg, own_profile(svc, cfg))
    except Exception:  # noqa: BLE001 - a PC that cannot be read: the saved summaries
        return items
    out = []
    for it in items:
        data = it.get("data") if isinstance(it.get("data"), dict) else {}
        try:
            _, _, _, _, p, _, _, speed = _plan_of(svc, cfg, data.get("form") or {}, snap)
        except (L.LoaderError, OSError, ValueError, KeyError, TypeError):
            out.append(it)
            continue
        live = {"vram_gib": round((p["vram"]["needed_mib"] or 0) / 1024, 1), "decode": speed.get("decode"),
                "fits": p["fits"]}
        out.append({**it, "data": {**data, "summary": {**(data.get("summary") or {}), **live}}})
    return out


def presets(req: dict | None = None) -> tuple[int, dict]:
    """GET (req None) or POST /presets: the Chat's inference presets, kept on this PC for every page."""
    try:
        items = L.load_store("presets") if req is None else L.store_action("presets", req)
    except L.LoaderError as e:
        return 400, e.body()
    except OSError as e:
        return 500, {"error": {"type": "server_error", "message": f"the presets cannot be written: {e}"}}
    # the default preset (what a page uses until it picks another): "Machine Default" after the wizard, or one chosen
    # by hand; null = the model's own values
    return 200, {"items": items, "default": L.default_id("presets"), "machine_default": L.MACHINE_ID}


# ------------------------------------------------------------------------------------------------ the language
def lang_view() -> tuple[int, dict]:
    """GET /lang: the language of the page, the app and the scripts ("it" or "en": STRATA_LANG, else the per-user
    setting, else English) and the setting itself (null = not chosen: English)."""
    saved = L.load_settings().get("lang")
    return 200, {"lang": L.ui_lang(), "saved": saved if saved in ("it", "en") else None}


def lang_post(req: dict) -> tuple[int, dict]:
    """POST /lang {"lang": "it" | "en" | "auto"}: the per-user setting (the app and the scripts read it at their next
    start; this server at once)."""
    try:
        v = L.set_ui_lang(req.get("lang"))
    except L.LoaderError as e:
        return 400, e.body()
    if v:
        os.environ["STRATA_LANG"] = v
    else:
        os.environ.pop("STRATA_LANG", None)
    return lang_view()


def prefs_view() -> tuple[int, dict]:
    """GET /prefs: the page's About > Settings preferences: the language (as GET /lang) and the share of the RAM and of
    the commit limit every plan keeps free (the wizard's answer or the one chosen here, else 15%)."""
    _, out = lang_view()
    return 200, {**out, "free_share": {"value": L.free_share(), "default": L.FREE_SHARE_DEFAULT,
                                       "min": L.FREE_SHARE_MIN, "max": L.FREE_SHARE_MAX}}


def prefs_post(req: dict) -> tuple[int, dict]:
    """POST /prefs {"lang": "it" | "en" | "auto", "free_share": 0.15}: either or both; one bad value changes nothing."""
    try:
        share = L.clean_free_share(req["free_share"]) if "free_share" in req else None
        if "lang" in req:
            code, body = lang_post(req)
            if code != 200:
                return code, body
        if share is not None:
            L.save_settings(free_share=share)
    except L.LoaderError as e:
        return 400, e.body()
    return prefs_view()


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


# ------------------------------------------------------------------------------------------------ the wizard
def _gpu_index(cfg: dict) -> int:
    return int(cfg.get("gpu") or 0) if str(cfg.get("gpu") or 0).isdigit() else 0


def _proposal_gpu(svc, cfg: dict, gpu: dict | None) -> dict | None:
    """The card as the VRAM proposal must see it: with the model loaded, the engine's own VRAM (its expert cache and
    fixed part) is not "what the other programs use"."""
    if not gpu or not (svc.loaded() and getattr(svc.engine, "proc", None) is not None):
        return gpu
    prof = L.model_profile(getattr(svc.engine, "log_path", None) or cfg.get("log"), getattr(svc.engine, "info", None))
    held = snapshot(svc, cfg, prof).get("engine_vram_mib") or 0
    free = gpu.get("vram_free_mib")
    return {**gpu, "vram_free_mib": None if free is None else min(gpu.get("vram_total_mib") or free + held, free + held)}


def wizard_view(svc) -> tuple[int, dict]:
    """GET /loader/wizard: this PC as the wizard's first step shows it (RAM, commit and page file, CPU, GPUs, which card
    drives the monitors), the answers it proposes, the run config's model and its recommended sampling, and whether a
    "Machine Default" exists already."""
    cfg = _cfg(svc)
    if cfg is None:
        return 404, {"error": {"message": "this server was started without a run config"}}
    report = L.hardware_report(_gpu_index(cfg))
    m = model_context(svc, cfg)
    proposal = L.wizard_proposal({**report, "gpu": _proposal_gpu(svc, cfg, report.get("gpu"))})
    return 200, {"hardware": report, "proposal": proposal,
                 "model": {"id": m["model"], "name": m["name"], "sampling": m["sampling"], "mtp": m["mtp"]},
                 "machine_default": L.machine_default(), "settings": (L.load_settings().get("machine_default") or None),
                 "loaded": svc.loaded(), "job": dict(getattr(svc, "wizard_job", None) or {"phase": "idle"})}


def _wizard_answers(req: dict) -> tuple[str, float, int | None]:
    display = req.get("display")
    if display not in L.DISPLAY_CHOICES:
        raise L.LoaderError("display", "primary, secondary or none", "primary, secondary o none")
    share = L.clean_free_share(req.get("free_share", L.FREE_SHARE_DEFAULT))
    r = req.get("vram_reserve_mib")
    reserve = None if r is None else L._int("vram_reserve_mib", r, 0, 262144, "VRAM reserve (MiB)", "riserva di VRAM (MiB)")
    return display, share, reserve


def wizard_compute(svc, req: dict) -> dict:
    """The wizard's settings for this PC and the chosen model: safe_values with the VRAM reserve and the RAM / commit
    share the user confirmed (the tested values: 4-bit KV, prefill auto, MTP spec 4 / spec-min-p 0.5, --ple-ram auto,
    the CPU workers, the longest context that fits), its plan and predicted speed, and the Chat preset."""
    from serve import hardware   # noqa: PLC0415
    cfg = _cfg(svc) or {}
    display, share, reserve = _wizard_answers(req)
    m = model_context(svc, cfg, req.get("model") or None)
    snap = {**snapshot(svc, cfg, m["prof"]), "free_share": share}
    gpus = hardware.gpus() or []
    gpu = _proposal_gpu(svc, cfg, gpus[_gpu_index(cfg)] if _gpu_index(cfg) < len(gpus) else None)
    if reserve is None:
        reserve, why_r = L.vram_proposal(display, gpu)
    else:
        why_r = L.msg(f"{reserve / 1024:.2f} GiB left free, as chosen in the wizard.",
                      f"{reserve / 1024:.2f} GiB lasciati liberi, come scelto nella procedura guidata.")
    port = req.get("port") or L.form_from_config(cfg).get("port") or L.DEFAULT_PORT
    form, why = L.safe_values(m["prof"], snap, hardware.cpu_cores(), m["mtp"], m["model"], m["mmproj"], m["name"],
                              int(port), reserve_mib=reserve, reserve_why=why_r)
    p = L.plan(form, m["prof"], snap)
    if display == "primary":                          # the reserve warnings are about the desktop on this card
        p["warnings"] += L.reserve_warnings(form, snap.get("gpu_processes"))
    version = (getattr(svc.engine, "info", {}) or {}).get("version")
    slug = m["rec"]["slug"] if m["rec"] else svc.model
    fp = L.fingerprint(slug, form, version)
    speed = L.predict_speed(form, p, m["prof"], L.best_calibration(L.load_calibrations(), slug, fp), fp)
    return {"form": form, "why": why, "plan": p, "speed": speed, "chat": L.chat_preset_from(m["sampling"]),
            "sampling": m["sampling"], "model_name": m["name"], "own_model": m["own"],
            "summary": {"vram_gib": round((p["vram"]["needed_mib"] or 0) / 1024, 1), "decode": speed.get("decode"),
                        "fits": p["fits"], "model_name": m["name"]},
            "answers": {"display": display, "free_share": share, "vram_reserve_mib": reserve}}


def wizard_save(req: dict) -> dict:
    """The "Machine Default" load profile and Chat preset from the wizard's (computed or measured) settings."""
    form = L.validate(req.get("form"))
    chat = L._clean_preset(req.get("chat") if isinstance(req.get("chat"), dict) else {})
    display, share, _ = _wizard_answers(req)
    summary = req.get("summary") if isinstance(req.get("summary"), dict) else {}
    info = {"display": display, "free_share": share, "vram_reserve_mib": form["vram_reserve_mib"],
            "model": form.get("model"), "measured": bool(req.get("measured")),
            "results": [{k: r.get(k) for k in ("spec", "max_context", "decode_plain", "decode_reasoning", "prefill",
                                                "hit_rate", "accept_rate", "ram_left", "commit_left")}
                        for r in req["results"] if isinstance(r, dict)] if isinstance(req.get("results"), list) else None}
    out = L.save_machine_default(form, {k: summary.get(k) for k in ("vram_gib", "decode", "fits", "model_name")
                                        if k in summary}, chat, info)
    print(f"[strata] wizard: \"Machine Default\" saved (context {form['max_context']}, VRAM left free "
          f"{form['vram_reserve_mib']} MiB, {share:.0%} of the RAM and commit free) and made the default", flush=True)
    return {**out, "form": form, "chat": chat}


def wizard_post(svc, req: dict) -> tuple[int, dict]:
    """POST /loader/wizard: compute (the answers) | measure (load and calibrate the computed settings; a job) | save
    (the "Machine Default" profile and preset, made the defaults)."""
    action = req.get("action")
    try:
        if action == "compute":
            return 200, wizard_compute(svc, req)
        if action == "measure":
            return start_measure(svc, req)
        if action == "save":
            return 200, wizard_save(req)
    except L.LoaderError as e:
        return 400, e.body()
    except OSError as e:
        return 500, {"error": {"type": "server_error", "message": f"not saved: {e}"}}
    return 400, {"error": {"type": "invalid_request_error", "message": "action: compute, measure or save",
                           "message_it": "action: compute, measure o save"}}


MEASURE_SPECS = (3, 4, 6)          # the verify windows the wizard measures (4: the tested value)


def _wjob(svc, **kw) -> None:
    svc.wizard_job = {**(getattr(svc, "wizard_job", None) or {}), **kw, "updated": time.time()}


def start_measure(svc, req: dict) -> tuple[int, dict]:
    """The wizard's optional measurement: only with the run config's own model (another one needs a restart first) and
    while less than 75% of the commit limit is in use."""
    if (getattr(svc, "wizard_job", None) or {}).get("phase") == "running" or _job(svc).get("phase") in BUSY_PHASES:
        return 409, {"error": {"type": "busy", "message": "a load, a calibration or a measurement is already running",
                               "message_it": "è già in corso un caricamento, una calibrazione o una misura"}}
    cfg = _cfg(svc)
    if cfg is None:
        return 404, {"error": {"message": "this server was started without a run config"}}
    form = L.validate(req.get("form"))
    if model_of(cfg, form) is not None:
        return 409, {"error": {"type": "model_changed",
                               "message": "measure the model the server runs: load the chosen model first (the app "
                                          "restarts the server), then measure",
                               "message_it": "si misura il modello del server: carica prima il modello scelto (l'app "
                                             "riavvia il server), poi misura"}}
    mem = L.memory_status()
    if mem.get("commit_limit"):
        used = 1 - mem["commit_avail"] / mem["commit_limit"]
        if used >= L.MEASURE_COMMIT_MAX:
            return 409, {"error": {"type": "commit", "message": f"{used:.0%} of the commit limit is in use: the "
                                   "measurement loads the model only below 75%; close programs or skip it",
                                   "message_it": f"è in uso il {used:.0%} del limite di commit: la misura carica il "
                                   "modello solo sotto il 75%; chiudi dei programmi o saltala"}}
    share = L.clean_free_share(req.get("free_share", L.free_share()))
    svc.wizard_job = {"phase": "running", "started": time.time(), "results": [], "best": None,
                      "message": L.msg("measuring", "misuro")}
    threading.Thread(target=_measure, args=(svc, form, share), daemon=True, name="strata-wizard").start()
    return 202, {"status": "measuring"}


def _wait_loader(svc, timeout: float = 1800.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = dict(_job(svc))
        if j.get("phase") in ("ready", "error", "idle"):
            return j
        time.sleep(0.25)
    return {"phase": "error", "message": L.msg("the load took longer than 30 minutes",
                                                "il caricamento ha superato i 30 minuti")}


def _measure(svc, form: dict, share: float) -> None:
    """Load each candidate (the computed settings with a verify window of 3, 4 and 6 tokens when the model has MTP:
    the engine takes --spec only when it starts, so each one is a reload), compare the memory really left free with
    the share to keep (one context step shorter and again when it is under it, at most twice), calibrate, keep the
    fastest by the measured decode (a tie goes to the shorter window), and load it."""
    cands = [{**form, "spec": s} for s in MEASURE_SPECS] if form.get("mtp") else [form]
    results = []
    try:
        for i, cand in enumerate(cands, 1):
            f = dict(cand)
            left_ram = left_commit = None
            over = False
            planned = real = None
            for attempt in range(3):
                cfg = _cfg(svc) or {}
                prof = L.model_profile(getattr(svc.engine, "log_path", None) or cfg.get("log"),
                                       getattr(svc.engine, "info", None))
                planned = L.plan(L.validate(f), prof, {**snapshot(svc, cfg, prof), "free_share": share})["commit"]["needed_mib"]
                _wjob(svc, step=i, steps=len(cands), message=L.msg(
                    f"candidate {i}/{len(cands)}: loading with spec {f['spec']}, {f['max_context']:,} tokens",
                    f"candidato {i}/{len(cands)}: carico con spec {f['spec']}, {f['max_context']:,} token"))
                code, out = apply(svc, {"form": f})
                if code not in (200, 202):
                    raise RuntimeError((out.get("error") or {}).get("message") or f"HTTP {code}")
                job = _wait_loader(svc) if code == 202 else {"phase": "ready"}
                if job.get("phase") != "ready":
                    raise RuntimeError((job.get("message") or {}).get("en") or "the model did not load")
                mem = L.memory_status()
                after = snapshot(svc, cfg, prof)               # the engine's own private bytes and VRAM, when known
                real = ((after.get("engine_private") or 0) / L.MIB + (after.get("engine_vram_mib") or 0)) \
                    if after.get("loaded") and after.get("engine_private") else None
                left_ram = mem["avail_phys"] / mem["total_phys"] if mem.get("total_phys") else None
                left_commit = mem["commit_avail"] / mem["commit_limit"] if mem.get("commit_limit") else None
                over = any(x is not None and x < share for x in (left_ram, left_commit))
                smaller = [c for c in L.SAFE_CONTEXTS if c < f["max_context"]]
                if over and smaller and attempt < 2:
                    _wjob(svc, message=L.msg(f"less memory is free than planned: {f['max_context']:,} -> {smaller[0]:,} "
                                             "tokens", f"resta meno memoria libera del previsto: {f['max_context']:,} -> "
                                             f"{smaller[0]:,} token"))
                    f = {**f, "max_context": smaller[0]}
                    continue
                break
            _wjob(svc, message=L.msg(f"candidate {i}/{len(cands)}: calibrating",
                                     f"candidato {i}/{len(cands)}: calibrazione"))
            post = getattr(svc, "loader_post", None) or _self_post(svc)
            count = lambda text: len(svc.tok.encode(text))            # noqa: E731
            last = lambda: (svc.metrics().get("requests") or [None])[0]   # noqa: E731
            cal = L.run_calibration(post, count, last, svc.model)
            results.append({"form": f, "spec": f["spec"], "max_context": f["max_context"],
                            "decode_plain": cal.get("decode_plain"), "decode_reasoning": cal.get("decode_reasoning"),
                            "prefill": cal.get("prefill"), "hit_rate": cal.get("hit_rate"),
                            "accept_rate": cal.get("accept_rate"),
                            "ram_left": None if left_ram is None else round(left_ram, 3),
                            "commit_left": None if left_commit is None else round(left_commit, 3), "over": over,
                            # the plan's commit next to what the engine really charges (private bytes + its VRAM)
                            "commit_plan_gib": None if planned is None else round(planned / 1024, 1),
                            "commit_real_gib": None if real is None else round(real / 1024, 1)})
            _wjob(svc, results=list(results))
        timed = [r for r in results if r["decode_plain"]]
        best = max(timed, key=lambda r: (round(r["decode_plain"], 1), -r["spec"])) if timed else results[0]
        if best["form"] != results[-1]["form"]:                     # the engine runs the last one: load the best
            _wjob(svc, message=L.msg("loading the fastest", "carico il più veloce"))
            code, _ = apply(svc, {"form": best["form"]})
            if code == 202:
                _wait_loader(svc)
        note = None if timed else L.msg("the engine reported no speed (the mock engine keeps no clock): the computed "
                                        "settings are kept", "il motore non ha dato velocità (il motore finto non misura "
                                        "il tempo): restano i valori calcolati")
        _wjob(svc, phase="done", finished=time.time(), best=best, note=note, results=list(results),
              message=L.msg("measured", "misura fatta"))
    except Exception as e:  # noqa: BLE001 - said on the page; the computed settings stay
        _wjob(svc, phase="error", finished=time.time(), results=list(results),
              message=L.msg(f"the measurement stopped: {e}", f"la misura si è fermata: {e}"))
