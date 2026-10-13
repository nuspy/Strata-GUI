"""serve/loader.py - the web page's Loader view: the engine settings of the run config (strata-<model>.json), what a
setting costs in VRAM, RAM and Windows commit before it is loaded, how fast it should run, and the load itself.

Everything here is a plain function of its inputs (the run config, the model's figures from the engine's own start
log, a snapshot of the PC's memory, the calibration file), so the tests run them without an engine; server.py wires
them to GET /loader, POST /loader/predict, /loader/apply and /loader/calibrate.

Where the numbers come from
---------------------------
* KV cache: the engine's cell sizes (src/core/layer.cpp kv_pool_bytes, generate.cpp's --kv help: K+V of 2 KV heads x
  256 dims per QSA layer and token - fp16 2,048 B, int8 1,056 B, k8v4 816 B, q4_0 576 B) over 12 QSA layers + the
  draft layer (setup.py kv_streaming_ram_gb), plus the rope tables (~0.26 KB per token, docs/DETAILS.md).  With
  --kv-resident N only N cells per layer (at least 20,480, layer.cpp qsa_kv_resident_min) are in VRAM and the whole
  K/V is in pinned RAM.
* Dense weights, the MTP draft layer and head, the verify buffers, the expert slot size, the expert arena, the PLE
  table's rows, the CPU pool's time per missed expert: the lines the engine writes when it starts (parse_start_log),
  else the figures of this PC's run of 2026-10-12 (DEFAULT_PROFILE).
* The expert cache is what is left: --expert-cache auto takes the free VRAM minus the reserve (generate.cpp), so the
  prediction is "VRAM free once the engine is gone - everything else - the reserve".  When the engine is loaded the
  VRAM it holds now is added back (its cache from INFO plus the same model of its fixed part), so a mistake in the
  fixed part cancels out between two configurations.
* --ple-ram auto: the engine's own rule (src/ngram/ple_ram.cpp ple_ram_room): the largest of the whole table, 16, 8,
  4, 2, 0.5 GiB that leaves 15% of the physical RAM free, in the available RAM and in the commit headroom.
* Windows charges VRAM to the commit, so the commit a plan needs is its RAM plus the VRAM the engine allocates.

The owner's rules (checked here and again by the server before it writes or loads anything): at least 15% of the
physical RAM and 15% of the commit limit stay free, and the page file is never expected to grow.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path

from serve import runconfig

MIB = 1 << 20
GIB = 1 << 30
ROOT = Path(__file__).resolve().parents[1]

KV_FORMATS = ("fp16", "int8", "k8v4", "q4_0")
KV_CELL_BYTES = {"fp16": 2048, "int8": 1056, "k8v4": 816, "q4_0": 576}   # per QSA layer and token (see above)
KV_LAYERS = 13                       # 12 QSA layers + the draft layer (setup.py kv_streaming_ram_gb)
KV_RESIDENT_MIN = 20480              # layer.cpp qsa_kv_resident_min
ROPE_BYTES_PER_TOKEN = 266           # docs/DETAILS.md: "~0.26 KB per token"
MODEL_MAX_CONTEXT = 262144           # the trained context of the Qwen3.8-Flash-Next family (rope scaling beyond it is
CONTEXT_MIN = 4096                   # experimental and not offered here)
PLE_ROW_BYTES = 90                   # generate.cpp: --ple-row-cache "90 B each"; the whole table = rows x 90 B
PLE_LADDER = (16 * GIB, 8 * GIB, 4 * GIB, 2 * GIB, GIB // 2)   # ple_ram.cpp kPleRamLadder
LOOKUPS_PER_TOKEN = 480              # 48 MoE layers x top-10 routing (the profile's 24,576 pairs = 48 x 512 experts)
RESERVE_FRAC = 0.15                  # the engine's own rule for --ple-ram auto (ple_ram.cpp): 15% stays free
FREE_SHARE_DEFAULT = 0.15            # the RAM and commit left free for other programs: the owner's rule, and the
FREE_SHARE_MIN, FREE_SHARE_MAX = 0.10, 0.50   # default of a per-user setting (the wizard asks; never below 10%)
VISION_GPU_MIB = 1200                # setup.py: the GPU image encoder takes ~1.2 GB
MIN_EXPERT_CACHE_MIB = 1024          # below this the expert cache is a warning: most experts come from RAM
PARALLEL_MAX = 8
SPEC_MAX = 8
PREFILL_AUTO = ("auto", "auto:16384", "auto:32768")
PREFILL_FIXED_MIN, PREFILL_FIXED_MAX = 128, 32768

# The figures of this PC's start on 2026-10-12 (OrcaRouter IQ3_XXS, engine 0.1.43, strata-orca-iq3_xxs.log), used
# for whatever the engine's log does not say.
DEFAULT_PROFILE = {
    "arena_mib": 51000.0,             # INFO arena_mib (49.8 GiB pinned)
    "dense_mib": 1416 + 1234.77 + 416.8,   # pack weights + native projection matrices + the native Q5_K head
    "mtp_mib": 978.0,                 # "strata mtp: draft layer loaded, 978 MiB of VRAM"
    "draft_head_mib": 184.0,          # "(+184 MiB for the draft head)"
    "verify_mib": 68.4,               # "strata verify: ... 68.4 MiB of device buffers"
    "runtime_mib": 1200.0,            # CUDA context, captured graphs, workspaces: the ~717 MiB the engine found it
                                      # was missing once the slots were written, plus ~500 MiB of context (estimate)
    "slot_mib": 16.89 * 1024 / 8334,  # "expert cache 8334 slots, 16.89 GiB of VRAM"
    "expert_pairs": 24576,            # "profile ...: 24576 ranked pairs"
    "ple_rows": 320001536,            # "PLE on, table 320001536 rows"
    "miss_us": 80.0,                  # "the CPU pool takes 80 us per missed expert"
    "host_mib": 3.9 * 1024,           # measured: private bytes 77.7 GiB - arena 49.8 - VRAM ~24.0 (2026-10-12)
}

# Today's measurements (2026-10-12, the same PC), the speed model's seed until a calibration exists.
SEED_CALIBRATION = {
    "date": "2026-10-12", "source": "seed",
    "form": {"kv": "q4_0", "max_context": 262144, "prefill": "512", "mtp": True, "spec": 4, "spec_min_p": 0.5,
             "expert_cache": "auto", "vram_reserve_mib": 6144, "ple_ram": "auto", "pool_workers": 15, "parallel": 1,
             "kv_resident": 0},
    "decode_plain": 188.0,            # 1,500 tokens, reasoning off
    "decode_reasoning": 128.0,        # a long reasoning answer (all tokens)
    "decode_reasoning_visible": None,
    "prefill": 892.0, "prefill_tokens": 10000,   # --prefill 512 on 10K tokens
    "hit_rate": 0.984, "accept_rate": 0.61,
    "expert_slots": 8334, "expert_cache_mib": 17294,
}

# "Valori sicuri" are computed for the PC and the model (safe_values below: the free RAM, VRAM and commit, the CPU's
# cores, the model's arena and MTP runtime).  A documented example: on the PC the Loader was written on (i9-14900K,
# 8 P-cores + 16 E-cores, RTX 5090 32 GB, 128 GB RAM, 144 GB commit limit) with OrcaRouter IQ3_XXS on 2026-10-12 they
# came to these values; the tests check that safe_values reproduces them from that PC's figures.
SAFE_DEFAULTS = {
    "kv": "q4_0", "max_context": 262144, "kv_resident": 0, "prefill": "auto", "mtp": True, "spec": 4,
    "spec_min_p": 0.5, "expert_cache": "auto", "vram_reserve_mib": 6144, "ple_ram": "auto", "pool_workers": 15,
    "parallel": 1, "vision": False, "port": 7232,
}
SAFE_CONTEXTS = (262144, 131072, 65536, 32768, 16384, 8192)
DEFAULT_PORT = 7232                  # this fork's default port


def msg(en: str, it: str) -> dict:
    return {"en": en, "it": it}


class LoaderError(ValueError):
    """A form value the engine would refuse: the field, and what is expected (English and Italian)."""

    def __init__(self, field: str, en: str, it: str):
        super().__init__(f"{field}: {en}")
        self.field, self.en, self.it = field, en, it

    def body(self) -> dict:
        return {"error": {"type": "invalid_request_error", "field": self.field, "message": str(self),
                          "message_it": f"{self.field}: {self.it}"}}


# ------------------------------------------------------------------------------------------------ the run config
def _arg(args: list, flag: str):
    if flag in args[:-1]:
        return str(args[args.index(flag) + 1])
    return None


def _set_arg(args: list, flag: str, value) -> list:
    """`flag value` in args (replaced where it is, else appended); None takes it out."""
    a = list(args)
    if value is not None and a.count(flag) == 1:
        i = a.index(flag)
        if i + 1 < len(a) and not str(a[i + 1]).startswith("--"):
            a[i + 1] = str(value)
        else:
            a.insert(i + 1, str(value))
        return a
    while flag in a:
        i = a.index(flag)
        n = 2 if i + 1 < len(a) and not str(a[i + 1]).startswith("--") else 1
        del a[i:i + n]
    if value is not None:
        a += [flag, str(value)]
    return a


def _set_switch(args: list, flag: str, on: bool) -> list:
    a = [x for x in args if x != flag]
    return a + [flag] if on else a


def native_dir(cfg: dict) -> Path | None:
    n = _arg(list(cfg.get("args") or []), "--native")
    return Path(n).parent if n else None


def native_model(cfg: dict) -> str:
    """The run config's model: its --native shard 1 as an absolute path ("" without one)."""
    n = _arg([str(x) for x in (cfg.get("args") or [])], "--native")
    if not n:
        return ""
    p = Path(n)
    return str(p if p.is_absolute() else Path(cfg.get("cwd") or ROOT) / p)


def default_mmproj(cfg: dict) -> str:
    v = cfg.get("vision")
    if isinstance(v, dict) and v.get("mmproj"):
        return str(v["mmproj"])
    d = native_dir(cfg)
    if d is not None and d.is_dir():
        found = sorted(d.glob("mmproj*.gguf"))
        if found:
            return str(found[0])
    return ""


def vision_exe(cfg: dict) -> Path:
    exe = Path(cfg.get("exe") or "strata.exe")
    if not exe.is_absolute():
        exe = Path(cfg.get("cwd") or ROOT) / exe
    v = cfg.get("vision")
    if isinstance(v, dict) and v.get("exe"):
        p = Path(v["exe"])
        return p if p.is_absolute() else Path(cfg.get("cwd") or ROOT) / p
    return exe.parent / ("strata-vision.exe" if os.name == "nt" else "strata-vision")


def form_from_config(cfg: dict) -> dict:
    """The Loader form's values for a run config (what the engine starts with; the engine's defaults where a flag is
    absent)."""
    a = [str(x) for x in (cfg.get("args") or [])]
    ec = _arg(a, "--expert-cache")
    ple = _arg(a, "--ple-ram")
    if ple is None and any(x == "--ple-io" and y == "ram" for x, y in zip(a, a[1:])):
        ple = "full"
    if ple is None:
        ple = runconfig.ple_ram_value(cfg.get("ple_ram")) if cfg.get("ple_ram") is not None else "off"
    par = cfg.get("parallel")
    if _arg(a, "--batch") or _arg(a, "--slots"):
        par = int(_arg(a, "--batch") or _arg(a, "--slots"))
    spec = _arg(a, "--spec")
    smp = _arg(a, "--spec-min-p")
    return {
        "model": native_model(cfg),
        "kv": _arg(a, "--kv") or "fp16",
        "max_context": int(_arg(a, "--max-context") or 4096),
        "kv_resident": int(_arg(a, "--kv-resident") or 0),
        "prefill": _arg(a, "--prefill") or "off",
        "mtp": "--mtp" in a,
        "mtp_path": _arg(a, "--mtp") or "",
        "spec": int(spec) if spec and spec.isdigit() else (4 if "--mtp" in a else 0),
        "spec_min_p": float(smp) if smp else 0.5,
        "expert_cache": "auto" if ec == "auto" else int(ec) if ec and ec.isdigit() else 0,
        "vram_reserve_mib": int(_arg(a, "--vram-reserve-mib") or 700),
        "ple_ram": ple,
        "pool_workers": int(_arg(a, "--pool-workers") or 0),
        "parallel": int(par) if isinstance(par, int) and not isinstance(par, bool) and par > 1 else 1,
        "conversation_cache_mib": int(_arg(a, "--conversation-cache-mib") or 0),
        "port": int(cfg.get("port") or 7232) if str(cfg.get("port") or 7232).isdigit() else 7232,
        "vision": bool(cfg.get("vision")) or "--vision" in a,
        "mmproj": default_mmproj(cfg),
    }


def _int(field, v, lo, hi, en_what, it_what):
    if isinstance(v, str) and re.fullmatch(r"\s*\d+\s*", v):
        v = int(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise LoaderError(field, f"{en_what}: a whole number from {lo} to {hi}, not {v!r}",
                          f"{it_what}: un numero intero da {lo} a {hi}, non {v!r}")
    return v


def validate(form: dict, cpus: int | None = None) -> dict:
    """The form checked as the engine checks its flags; a LoaderError names the first bad field."""
    if not isinstance(form, dict):
        raise LoaderError("form", "send the form as a JSON object", "invia il modulo come oggetto JSON")
    f = dict(form)
    out = {}
    model = f.get("model") or ""
    if not isinstance(model, str) or len(model) > 1024:
        raise LoaderError("model", "the model's shard 1 as a path", "lo shard 1 del modello come percorso")
    out["model"] = model.strip()
    kv = f.get("kv")
    if kv not in KV_FORMATS:
        raise LoaderError("kv", f"one of {', '.join(KV_FORMATS)}, not {kv!r}",
                          f"uno tra {', '.join(KV_FORMATS)}, non {kv!r}")
    out["kv"] = kv
    out["max_context"] = _int("max_context", f.get("max_context"), CONTEXT_MIN, MODEL_MAX_CONTEXT,
                              "max context", "contesto massimo")
    kr = f.get("kv_resident") or 0
    kr = _int("kv_resident", kr, 0, MODEL_MAX_CONTEXT, "KV cells in VRAM", "celle KV in VRAM")
    if 0 < kr < KV_RESIDENT_MIN:
        raise LoaderError("kv_resident", f"0 (all in VRAM) or at least {KV_RESIDENT_MIN} cells",
                          f"0 (tutto in VRAM) o almeno {KV_RESIDENT_MIN} celle")
    out["kv_resident"] = kr
    pf = str(f.get("prefill") if f.get("prefill") is not None else "").strip().lower()
    if pf in PREFILL_AUTO or pf == "off":
        out["prefill"] = pf
    elif re.fullmatch(r"\d+", pf) and PREFILL_FIXED_MIN <= int(pf) <= PREFILL_FIXED_MAX:
        out["prefill"] = str(int(pf))
    else:
        raise LoaderError("prefill", f"auto, auto:16384, auto:32768, off or a chunk of {PREFILL_FIXED_MIN}-"
                                     f"{PREFILL_FIXED_MAX} tokens, not {f.get('prefill')!r}",
                          f"auto, auto:16384, auto:32768, off o un blocco da {PREFILL_FIXED_MIN} a "
                          f"{PREFILL_FIXED_MAX} token, non {f.get('prefill')!r}")
    mtp = f.get("mtp")
    if not isinstance(mtp, bool):
        raise LoaderError("mtp", "true or false", "vero o falso")
    out["mtp"] = mtp
    out["mtp_path"] = str(f.get("mtp_path") or "").strip()
    if mtp and not out["mtp_path"]:
        raise LoaderError("mtp", "the MTP draft layer's folder is unknown (no --mtp in the run config)",
                          "la cartella del livello di bozza MTP non è nota (nessun --mtp nella configurazione)")
    out["spec"] = _int("spec", f.get("spec"), 1, SPEC_MAX, "speculative window", "finestra speculativa") if mtp else 0
    smp = f.get("spec_min_p")
    if isinstance(smp, str):
        try:
            smp = float(smp)
        except ValueError:
            pass
    if mtp and (isinstance(smp, bool) or not isinstance(smp, (int, float)) or not 0 <= smp <= 1):
        raise LoaderError("spec_min_p", f"a number from 0 to 1, not {smp!r}", f"un numero da 0 a 1, non {smp!r}")
    out["spec_min_p"] = float(smp) if mtp else 0.5
    ec = f.get("expert_cache")
    if ec == "auto":
        out["expert_cache"] = "auto"
    else:
        out["expert_cache"] = _int("expert_cache", ec, 0, 1 << 20, "expert slots", "slot di esperti")
    out["vram_reserve_mib"] = _int("vram_reserve_mib", f.get("vram_reserve_mib"), 0, 262144, "VRAM reserve (MiB)",
                                   "riserva di VRAM (MiB)")
    ple = runconfig.ple_ram_value(f.get("ple_ram"))
    if ple is None:
        raise LoaderError("ple_ram", f"off, auto, full or a size such as 8GiB, not {f.get('ple_ram')!r}",
                          f"off, auto, full o una dimensione come 8GiB, non {f.get('ple_ram')!r}")
    out["ple_ram"] = ple.lower() if ple.lower() in ("off", "auto", "full") else ple
    out["pool_workers"] = _int("pool_workers", f.get("pool_workers") or 0, 0, max(1, (cpus or os.cpu_count() or 64)),
                               "pool workers", "worker del pool")
    out["parallel"] = _int("parallel", f.get("parallel") or 1, 1, PARALLEL_MAX, "parallel requests",
                           "richieste in parallelo")
    out["conversation_cache_mib"] = _int("conversation_cache_mib", f.get("conversation_cache_mib") or 0, 0, 1 << 20,
                                         "conversation cache (MiB)", "cache delle conversazioni (MiB)")
    out["port"] = _int("port", f.get("port") or 7232, 1, 65535, "port", "porta")
    vision = f.get("vision", False)
    if not isinstance(vision, bool):
        raise LoaderError("vision", "true or false", "vero o falso")
    out["vision"] = vision
    out["mmproj"] = str(f.get("mmproj") or "").strip()
    if vision and not out["mmproj"]:
        raise LoaderError("mmproj", "the mmproj file of the image encoder is needed",
                          "serve il file mmproj dell'encoder delle immagini")
    return out


def same_path(a, b) -> bool:
    return bool(a) and bool(b) and os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def apply_form(cfg: dict, form: dict, model: dict | None = None) -> tuple[dict, list[str]]:
    """The run config with the (validated) form's engine flags written into "args"; every other key stays.  Returns
    the new config and the flags that changed.  `model` (serve/models.py engine_settings) is the form's model when
    it is not the run config's: its --pack, --native, --ple-gguf, --expert-profile, MTP runtime, tokenizer and served
    name replace the config's."""
    new = json.loads(json.dumps(cfg))
    a = [str(x) for x in (new.get("args") or [])]
    before = list(a)
    model_changed = bool(model) and not same_path(model["native"], native_model(cfg))
    if model_changed:
        form = dict(form)
        a = _set_arg(a, "--pack", model["pack"])
        a = _set_arg(a, "--native", model["native"])
        a = _set_arg(a, "--ple-gguf", model.get("ple_gguf"))
        if model.get("expert_profile"):
            a = _set_arg(a, "--expert-profile", model["expert_profile"])
        if model.get("mtp"):
            form["mtp_path"] = model["mtp"]
        else:
            form["mtp"] = False
        if form.get("vision") and not form.get("mmproj"):
            form["mmproj"] = model.get("mmproj") or ""
        new["tokenizer"] = model["tokenizer"]
        new["model_name"] = model["model_name"]
    a = _set_arg(a, "--kv", form["kv"])
    a = _set_arg(a, "--max-context", form["max_context"])
    a = _set_arg(a, "--kv-resident", form["kv_resident"] or None)
    a = _set_arg(a, "--prefill", None if form["prefill"] == "off" else form["prefill"])
    if form["mtp"]:
        a = _set_arg(a, "--mtp", form["mtp_path"])
        a = _set_arg(a, "--spec", form["spec"])
        a = _set_arg(a, "--spec-min-p", f"{form['spec_min_p']:g}")
    else:
        for flag in ("--mtp", "--spec", "--spec-min-p"):
            a = _set_arg(a, flag, None)
    a = _set_arg(a, "--expert-cache", form["expert_cache"] if form["expert_cache"] != 0 else None)
    a = _set_arg(a, "--vram-reserve-mib", form["vram_reserve_mib"])
    if any(x == "--ple-io" and y == "ram" for x, y in zip(a, a[1:])):
        a = _set_arg(a, "--ple-io", None)          # --ple-io ram is --ple-ram full: one setting, the form's
    a = _set_arg(a, "--ple-ram", form["ple_ram"])
    new.pop("ple_ram", None)                         # the args' --ple-ram wins anyway (server.ple_ram_args)
    a = _set_arg(a, "--pool-workers", form["pool_workers"] or None)
    a = _set_arg(a, "--conversation-cache-mib", form["conversation_cache_mib"] or None)
    a = _set_arg(a, "--batch", None)
    a = _set_arg(a, "--slots", None)
    if form.get("port") and form["port"] != new.get("port"):
        new["port"] = form["port"]                   # used from the server's next start (Avvia-Strata.ps1, the app)
    if form["parallel"] > 1:
        new["parallel"] = form["parallel"]
    else:
        new.pop("parallel", None)
    if form["vision"]:
        exe = vision_exe(cfg)
        if not exe.is_file():
            raise LoaderError("vision", f"the image encoder is not built ({exe.name} is missing next to the engine)",
                              f"l'encoder delle immagini non è compilato (manca {exe.name} accanto al motore)")
        v = dict(new.get("vision") or {})
        v.update(exe=str(exe), mmproj=form["mmproj"])
        v.setdefault("gpu", True)
        new["vision"] = v
        a = _set_switch(a, "--vision", True)
    else:
        new.pop("vision", None)
        a = _set_switch(a, "--vision", False)
    new["args"] = a
    changed = sorted({x for x in set(a) ^ set(before) if x.startswith("--")} |
                     {x for x in a if x.startswith("--") and _arg(a, x) != _arg(before, x)})
    for key in ("parallel", "port"):
        if cfg.get(key) != new.get(key):
            changed.append(key)
    if bool(cfg.get("vision")) != bool(new.get("vision")):
        changed.append("vision")
    if model_changed:
        changed.append("model")
    return new, changed


def fingerprint(model: str, form: dict, version=None) -> str:
    keys = ("kv", "max_context", "kv_resident", "prefill", "mtp", "spec", "spec_min_p", "expert_cache",
            "vram_reserve_mib", "ple_ram", "pool_workers", "parallel")
    blob = json.dumps({"model": model, "engine": version, **{k: form.get(k) for k in keys}}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


# ------------------------------------------------------------------------------------------------ the engine's log
_LOG_FACTS = [
    ("pack_mib", r"([\d.]+) MiB of weights loaded from", 1.0),
    ("proj_mib", r"native projection matrices, ([\d.]+) MiB of weights", 1.0),
    ("head_bytes", r"native Q5_K head, (\d+) bytes", 1.0),
    ("mtp_mib", r"draft layer loaded, ([\d.]+) MiB of VRAM", 1.0),
    ("draft_head_mib", r"\(\+(\d+) MiB for the draft head\)", 1.0),
    ("verify_mib", r"strata verify: window up to \d+ tokens, ([\d.]+) MiB of device buffers", 1.0),
    ("expert_pairs", r"profile \S+: (\d+) ranked pairs", 1.0),
    ("ple_rows", r"PLE on, table (\d+) rows", 1.0),
    ("arena_gib", r"expert arena[^\n]*?\n?[^\n]*loaded ([\d.]+) GiB at", 1.0),
    ("miss_us", r"the CPU pool takes (\d+) us per missed expert", 1.0),
]


def last_start_section(text: str) -> str:
    """The lines of the engine's last start in its log (the server writes "engine started:" before each)."""
    i = text.rfind("engine started:")
    return text[i:] if i >= 0 else text


def parse_start_log(text: str) -> dict:
    """The model's figures from the engine's last start in its log; only what the log says (no defaults)."""
    sec = last_start_section(text)
    out: dict = {}
    for key, rx, _ in _LOG_FACTS:
        found = re.findall(rx, sec)
        if found:
            out[key] = float(found[-1]) if key != "miss_us" else float(found[0])
    m = re.search(r"expert cache (\d+) slots, ([\d.]+) GiB of VRAM", sec)
    if m and int(m.group(1)) > 0:
        out["slot_mib"] = float(m.group(2)) * 1024 / int(m.group(1))
    m = re.search(r"loaded ([\d.]+) GiB at [\d.]+ GiB/s", sec)
    if m:
        out["arena_mib"] = float(m.group(1)) * 1024
    out.pop("arena_gib", None)
    parts = [out.pop(k) for k in ("pack_mib", "proj_mib") if k in out]
    if "head_bytes" in out:
        parts.append(out.pop("head_bytes") / MIB)
    if parts:
        out["dense_mib"] = sum(parts)
    return out


def model_profile(log_path: str | None = None, info: dict | None = None) -> dict:
    """The figures the plan uses: the engine's log where it says them, INFO arena_mib, else DEFAULT_PROFILE."""
    prof = dict(DEFAULT_PROFILE)
    src = {k: "default" for k in prof}
    text = ""
    if log_path:
        try:
            with open(log_path, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - (4 << 20)))
                text = fh.read().decode("utf-8", "replace")
        except OSError:
            text = ""
    for k, v in parse_start_log(text).items():
        prof[k] = v
        src[k] = "log"
    if info and isinstance(info.get("arena_mib"), (int, float)) and info["arena_mib"] > 0:
        prof["arena_mib"] = float(info["arena_mib"])
        src["arena_mib"] = "engine"
    prof["sources"] = src
    return prof


# ------------------------------------------------------------------------------------------------ this PC's memory
def memory_status() -> dict:
    """Physical RAM and the commit (RAM + page file), in bytes: total_phys, avail_phys, commit_limit, commit_avail."""
    from serve import hardware   # noqa: PLC0415
    fake = hardware.fake_memory()                     # STRATA_FAKE_SYSTEM (tests, demos): another PC
    if fake is not None:
        return fake
    if os.name == "nt":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return {"total_phys": m.ullTotalPhys, "avail_phys": m.ullAvailPhys,
                    "commit_limit": m.ullTotalPageFile, "commit_avail": m.ullAvailPageFile}
    try:
        import psutil
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        return {"total_phys": vm.total, "avail_phys": vm.available, "commit_limit": vm.total + sw.total,
                "commit_avail": vm.available + sw.free}
    except Exception:  # noqa: BLE001 - no psutil: nothing known
        return {}


def nvml_vram(index: int = 0) -> tuple[int | None, int | None]:
    """(free, total) MiB of the GPU from NVML, (None, None) when it cannot be read."""
    from serve import hardware   # noqa: PLC0415
    fake = hardware.fake("STRATA_FAKE_GPU")
    if fake is not None:                              # STRATA_FAKE_GPU (tests, demos): another card, or none
        g = (hardware._fake_gpus(fake) or [])[index:index + 1]
        return (g[0]["vram_free_mib"], g[0]["vram_total_mib"]) if g else (None, None)
    try:
        from serve.telemetry import _Nvml
        nv = _Nvml(index)
        if not nv.ok():
            return None, None
        m = nv.Mem()
        if nv.lib.nvmlDeviceGetMemoryInfo(nv.dev, ctypes.byref(m)) != 0:
            return None, None
        return int(m.free >> 20), int(m.total >> 20)
    except Exception:  # noqa: BLE001 - no NVIDIA driver
        return None, None


def nvml_processes(index: int = 0, skip=()) -> list[dict] | None:
    """The processes using the GPU (NVML compute and graphics lists): pid, name, MiB (None where the driver does not
    say, as on Windows' WDDM); None when NVML cannot be read (no NVIDIA driver, another GPU)."""
    from serve import hardware   # noqa: PLC0415
    fake = hardware.fake("STRATA_FAKE_GPU")
    if fake is not None:
        g = (hardware._fake_gpus(fake) or [])[index:index + 1]
        return [p for p in g[0]["processes"] if p.get("pid") not in skip] if g else None
    try:
        from serve.telemetry import _Nvml
        nv = _Nvml(index)
        if not nv.ok():
            return None

        class Proc(ctypes.Structure):
            _fields_ = [("pid", ctypes.c_uint), ("used", ctypes.c_ulonglong), ("gi", ctypes.c_uint), ("ci", ctypes.c_uint)]
        found: dict = {}
        for kind in ("Compute", "Graphics"):
            fn = next((getattr(nv.lib, f"nvmlDeviceGet{kind}RunningProcesses{v}", None) for v in ("_v3", "_v2")
                       if getattr(nv.lib, f"nvmlDeviceGet{kind}RunningProcesses{v}", None) is not None), None)
            if fn is None:
                continue
            n = ctypes.c_uint(0)
            fn(nv.dev, ctypes.byref(n), None)
            if not n.value:
                continue
            cap = ctypes.c_uint(n.value + 8)
            arr = (Proc * cap.value)()
            if fn(nv.dev, ctypes.byref(cap), arr) != 0:
                continue
            for p in arr[:cap.value]:
                used = None if p.used >= (1 << 63) else int(p.used >> 20)
                if p.pid in skip:
                    continue
                prev = found.get(p.pid)
                found[p.pid] = {"pid": int(p.pid), "mib": used if prev is None else max(used or 0, prev["mib"] or 0) or None}
        try:
            import psutil
            for p in found.values():
                try:
                    p["name"] = psutil.Process(p["pid"]).name()
                except Exception:  # noqa: BLE001 - gone, or not ours to read
                    p["name"] = f"PID {p['pid']}"
        except ImportError:
            for p in found.values():
                p["name"] = f"PID {p['pid']}"
        return sorted(found.values(), key=lambda p: -(p["mib"] or 0))
    except Exception:  # noqa: BLE001 - no NVIDIA driver
        return None


RESERVE_MIN_MIB = 1024               # below this the desktop and the driver may run out of VRAM
RESERVE_MIN_SHARED_MIB = 1536        # ... and this much when other programs use the GPU


def reserve_warnings(form: dict, procs: list[dict] | None) -> list[dict]:
    """Warnings about the VRAM left free: below 1 GiB, or below 1.5 GiB while other programs use the GPU."""
    r = form["vram_reserve_mib"]
    out = []
    if r < RESERVE_MIN_MIB:
        out.append({"kind": "reserve", **msg(f"only {r / 1024:.2f} GiB of VRAM left free: below 1 GiB the desktop and the driver may run out "
                       "(stutters, or the engine stops on an allocation)",
                       f"solo {r / 1024:.2f} GiB di VRAM lasciati liberi: sotto 1 GiB desktop e driver possono restare "
                       "senza (scatti, o il motore si ferma su un'allocazione)")})
    elif procs and r < RESERVE_MIN_SHARED_MIB:
        names = ", ".join(dict.fromkeys(p["name"] for p in procs[:4]))
        out.append({"kind": "reserve", **msg(f"other programs use the GPU ({names}): keep at least 1.5 GiB of VRAM free for them",
                       f"altri programmi usano la GPU ({names}): lascia libero almeno 1,5 GiB di VRAM per loro")})
    return out


def process_memory(pid: int | None) -> dict:
    """The engine process's private bytes (what it charges to the commit) and working set, in bytes."""
    if not pid:
        return {}
    try:
        import psutil
        mi = psutil.Process(pid).memory_info()
        return {"private": int(getattr(mi, "private", 0) or mi.rss), "working_set": int(mi.rss)}
    except Exception:  # noqa: BLE001 - gone, or no psutil
        return {}


# ------------------------------------------------------------------------------------------------ the plan
def kv_mib(form: dict) -> tuple[float, float]:
    """(VRAM, pinned RAM) of the KV cache and the rope tables, in MiB, for every parallel slot."""
    ctx, cell, par = form["max_context"], KV_CELL_BYTES[form["kv"]], max(1, form.get("parallel") or 1)
    kr = form.get("kv_resident") or 0
    streamed = kr > 0 and ctx > kr
    cells = max(kr, KV_RESIDENT_MIN) if streamed else ctx
    vram = cells * KV_LAYERS * cell * par / MIB + ctx * ROPE_BYTES_PER_TOKEN / MIB
    host = ctx * KV_LAYERS * cell * par / MIB if streamed else 0.0
    return vram, host


def fixed_vram_mib(form: dict, prof: dict) -> dict:
    """Everything the engine puts in VRAM besides the expert cache, by part (MiB)."""
    kv_vram, _ = kv_mib(form)
    parts = {"dense": prof["dense_mib"],
             "mtp": (prof["mtp_mib"] + prof["draft_head_mib"]) if form["mtp"] else 0.0,
             "kv": kv_vram,
             "buffers": prof["runtime_mib"] + (prof["verify_mib"] if form["mtp"] else 0.0),
             "vision": VISION_GPU_MIB if form.get("vision") else 0.0}
    return parts


def ple_full_bytes(prof: dict) -> int:
    return int(prof["ple_rows"] * PLE_ROW_BYTES)


def ple_choice(asked: str, full: int, room: float) -> tuple[str, int, bool]:
    """The engine's --ple-ram decision (ple_ram.cpp choose_ple_ram): (kind, bytes, lowered)."""
    rungs = [("full", full)] + [("cache", c) for c in PLE_LADDER if c < full]
    a = (asked or "off").lower()
    if a == "off":
        return "off", 0, False
    if a == "auto":
        for kind, b in rungs:
            if b <= room:
                return kind, b, False
        return "off", 0, False
    if a == "full":
        want = rungs[0]
    else:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(gib|gb|g|mib|mb|m)?", a)
        size = float(m.group(1)) * (MIB if (m.group(2) or "g").startswith("m") else GIB) if m else 0
        want = ("cache", int(size)) if size < full else rungs[0]
    if want[1] <= room:
        return want[0], want[1], False
    for kind, b in rungs:
        if b < want[1] and b <= room:
            return kind, b, True
    return "off", 0, True


def plan(form: dict, prof: dict, snap: dict) -> dict:
    """What `form` needs in VRAM, RAM and commit, next to what this PC has, and whether it fits the owner's rules.

    snap: {"vram_total_mib", "vram_free_mib", "mem": memory_status(), "loaded": bool, "engine_vram_mib" (what the
    running engine holds), "engine_private": bytes, "engine_working_set": bytes, "host_mib" (measured, optional)}."""
    mem = snap.get("mem") or {}
    loaded = bool(snap.get("loaded"))
    fixed = fixed_vram_mib(form, prof)
    fixed_total = sum(fixed.values())
    vram_free = snap.get("vram_free_mib")
    held = (snap.get("engine_vram_mib") or 0) if loaded else 0     # what the running engine gives back first
    free_if_gone = None if vram_free is None else vram_free + held
    reserve = form["vram_reserve_mib"]
    slot = prof["slot_mib"]
    problems, warnings = [], []
    if form["expert_cache"] == "auto":
        cache = max(0.0, (free_if_gone or 0) - fixed_total - reserve) if free_if_gone is not None else 0.0
        slots = int(cache // slot)
    else:
        slots = int(form["expert_cache"])
    cache = slots * slot
    vram_engine = fixed_total + cache
    vram_ok = True
    if free_if_gone is not None:
        if vram_engine + reserve > free_if_gone + 1e-6:
            vram_ok = False
            short = vram_engine + reserve - free_if_gone
            problems.append(msg(f"VRAM: the plan needs {vram_engine + reserve:,.0f} MiB with the reserve, "
                                f"{free_if_gone:,.0f} MiB are free ({short:,.0f} MiB short)",
                                f"VRAM: il piano chiede {vram_engine + reserve:,.0f} MiB con la riserva, ne sono liberi "
                                f"{free_if_gone:,.0f} (mancano {short:,.0f} MiB)"))
        elif cache < MIN_EXPERT_CACHE_MIB:
            warnings.append(msg(f"only {cache:,.0f} MiB of VRAM is left for experts: decoding will be slow",
                                f"restano solo {cache:,.0f} MiB di VRAM per gli esperti: la generazione sarà lenta"))
    _, kv_host = kv_mib(form)
    host = snap.get("host_mib") or prof["host_mib"]
    ram_parts = {"arena": prof["arena_mib"], "host": host, "kv_host": kv_host,
                 "conversation_cache": float(form.get("conversation_cache_mib") or 0)}
    ram_fixed = sum(ram_parts.values())
    total_phys = mem.get("total_phys")
    ws = (snap.get("engine_working_set") or 0) if loaded else 0
    priv = (snap.get("engine_private") or 0) if loaded else 0
    ram_avail = None if total_phys is None else (mem["avail_phys"] + ws) / MIB
    commit_avail = None if mem.get("commit_limit") is None else (mem["commit_avail"] + priv) / MIB
    # --ple-ram: the engine's own room (ple_ram.cpp: 15% of the physical RAM kept free in the RAM, and in the commit
    # headroom the larger of that and 15% of the commit limit)
    ple_kind, ple_bytes, lowered = "off", 0, False
    if total_phys is not None:
        keep = total_phys * RESERVE_FRAC / MIB
        keep_c = max(keep, (mem.get("commit_limit") or 0) * RESERVE_FRAC / MIB)
        room = min(ram_avail - ram_fixed - keep, commit_avail - ram_fixed - vram_engine - keep_c) * MIB
        ple_kind, ple_bytes, lowered = ple_choice(form["ple_ram"], ple_full_bytes(prof), max(0.0, room))
        if lowered:
            warnings.append(msg(f"--ple-ram {form['ple_ram']} does not fit: the engine would lower it to "
                                f"{'off' if ple_kind == 'off' else f'{ple_bytes / GIB:g} GiB'}",
                                f"--ple-ram {form['ple_ram']} non ci sta: il motore lo abbasserebbe a "
                                f"{'off' if ple_kind == 'off' else f'{ple_bytes / GIB:g} GiB'}"))
    ram_parts["ple"] = ple_bytes / MIB
    ram_needed = sum(ram_parts.values())
    frac = float(snap.get("free_share") or free_share())   # the RAM and commit to leave free: the per-user setting
    pct = f"{frac * 100:g}%"
    commit_parts = {**ram_parts, "vram": vram_engine}
    commit_needed = sum(commit_parts.values())
    ram_ok = commit_ok = True
    ram_usable = commit_usable = None
    if total_phys is not None:
        ram_usable = ram_avail - total_phys * frac / MIB
        if ram_needed > ram_usable:
            ram_ok = False
            problems.append(msg(f"RAM: the plan needs {ram_needed / 1024:,.1f} GiB, {ram_usable / 1024:,.1f} GiB can be "
                                f"used keeping {pct} of the RAM free ({(ram_needed - ram_usable) / 1024:,.1f} GiB short)",
                                f"RAM: il piano chiede {ram_needed / 1024:,.1f} GiB, se ne possono usare "
                                f"{ram_usable / 1024:,.1f} tenendo libero il {pct} della RAM (mancano "
                                f"{(ram_needed - ram_usable) / 1024:,.1f} GiB)"))
    if commit_avail is not None:
        commit_usable = commit_avail - mem["commit_limit"] * frac / MIB
        if commit_needed > commit_usable:
            commit_ok = False
            problems.append(msg(f"commit: the plan needs {commit_needed / 1024:,.1f} GiB (RAM + VRAM: Windows counts "
                                f"both), {commit_usable / 1024:,.1f} GiB can be used keeping {pct} of the commit limit "
                                f"free and the page file as it is ({(commit_needed - commit_usable) / 1024:,.1f} GiB "
                                "short). A larger VRAM reserve, a shorter context or closing programs lowers it",
                                f"commit: il piano chiede {commit_needed / 1024:,.1f} GiB (RAM + VRAM: Windows conta "
                                f"entrambe), se ne possono usare {commit_usable / 1024:,.1f} tenendo libero il {pct} del "
                                f"limite e senza far crescere il file di paging (mancano "
                                f"{(commit_needed - commit_usable) / 1024:,.1f} GiB). Una riserva di VRAM più grande, "
                                "un contesto più corto o chiudere programmi lo abbassano"))
    if not mem:
        warnings.append(msg("the PC's memory could not be read: RAM and commit are not checked",
                            "non è stato possibile leggere la memoria del PC: RAM e commit non sono controllati"))
    if vram_free is None:
        warnings.append(msg("the free VRAM could not be read (NVML): the expert cache is not predicted",
                            "non è stato possibile leggere la VRAM libera (NVML): la cache degli esperti non è stimata"))
    r = lambda x: None if x is None else round(x, 1)   # noqa: E731
    return {
        "vram": {"total_mib": snap.get("vram_total_mib"), "free_mib": r(vram_free), "available_mib": r(free_if_gone),
                 "reserve_mib": reserve, "needed_mib": r(vram_engine), "parts": {k: r(v) for k, v in fixed.items()},
                 "expert_cache_mib": r(cache), "expert_slots": slots, "ok": vram_ok},
        "ram": {"total_mib": r(total_phys / MIB) if total_phys else None, "available_mib": r(ram_avail),
                "usable_mib": r(ram_usable), "needed_mib": r(ram_needed), "parts": {k: r(v) for k, v in ram_parts.items()},
                "ok": ram_ok},
        "commit": {"limit_mib": r(mem["commit_limit"] / MIB) if mem.get("commit_limit") else None,
                   "available_mib": r(commit_avail), "usable_mib": r(commit_usable), "needed_mib": r(commit_needed),
                   "parts": {k: r(v) for k, v in commit_parts.items()}, "ok": commit_ok},
        "ple": {"asked": form["ple_ram"], "kind": ple_kind, "mib": r(ple_bytes / MIB), "lowered": lowered},
        "fits": vram_ok and ram_ok and commit_ok,
        "problems": problems, "warnings": warnings,
        "basis": {"loaded": loaded, "engine_vram_mib": r(snap.get("engine_vram_mib")) if loaded else None,
                  "engine_private_mib": r(priv / MIB) if loaded else None,
                  "reserve_frac": frac, "profile_sources": prof.get("sources", {})},
    }


# ------------------------------------------------------------------------------------------------ safe values
def vram_reserve_for(total_mib) -> int:
    """The VRAM a safe plan leaves free: about 3/16 of the card (the desktop, the browser, the captured graphs),
    rounded to 512 MiB and kept within 1-6 GiB; 1.5 GiB when the card's size cannot be read."""
    if not total_mib:
        return 1536
    return int(min(6144, max(1024, round(total_mib * 0.1875 / 512) * 512)))


def safe_values(prof: dict, snap: dict, cores=None, mtp_path: str = "", model: str = "", mmproj: str = "",
                model_name: str = "", port: int = DEFAULT_PORT, reserve_mib: int | None = None,
                reserve_why: dict | None = None) -> tuple[dict, dict]:
    """("Valori sicuri" as a validated form, why each value) for this PC (`snap`: the free VRAM, RAM and commit, as
    plan() reads them; `cores`: (P, E) of a hybrid CPU) and this model (`prof`: its arena, slots, n-gram rows;
    `mtp_path`: its MTP runtime, "" without one).  The rules: 4-bit KV all in VRAM, the experts take every MiB of VRAM
    the rest leaves less a reserve sized to the card, the longest context of SAFE_CONTEXTS whose plan fits the owner's
    rules (the per-user share of the RAM and of the commit limit free, 15% unless the wizard changed it; the page file
    never counted on) with at least 1 GiB of experts on the GPU, MTP with a 4-token window when the model has a draft
    runtime, the n-gram table in the RAM that is left (auto), and on a hybrid CPU setup.py's pool size - the values
    measured best on the example PC (SAFE_DEFAULTS).  `reserve_mib` (the configuration wizard): the VRAM to leave free
    as the user confirmed it, with `reserve_why` saying why."""
    from serve import hardware   # noqa: PLC0415
    total = snap.get("vram_total_mib")
    reserve = vram_reserve_for(total) if reserve_mib is None else int(reserve_mib)
    shared = reserve_mib is None and bool(snap.get("gpu_processes")) and reserve < RESERVE_MIN_SHARED_MIB
    if shared:                                         # other programs on the GPU: at least 1.5 GiB for them
        reserve = RESERVE_MIN_SHARED_MIB
    workers = hardware.hybrid_pool_workers(cores) or 0
    base = {"model": model, "kv": "q4_0", "kv_resident": 0, "prefill": "auto", "mtp": bool(mtp_path), "mtp_path": mtp_path,
            "spec": 4, "spec_min_p": 0.5, "expert_cache": "auto", "vram_reserve_mib": reserve, "ple_ram": "auto",
            "pool_workers": workers, "parallel": 1, "conversation_cache_mib": 0, "port": port, "vision": False,
            "mmproj": mmproj}
    chosen, chosen_plan, refused = None, None, None
    # --ple-ram auto keeps the engine's own 15% free; with a larger share chosen in the wizard a fixed row cache that
    # keeps that share is tried too (the largest of the engine's ladder), then none
    frac = float(snap.get("free_share") or free_share())
    ples = ["auto"] + ([f"{c / GIB:g}GiB" for c in PLE_LADDER] + ["off"] if frac > RESERVE_FRAC + 1e-9 else [])
    for ctx in SAFE_CONTEXTS:
        for ple in ples:
            form = validate({**base, "max_context": ctx, "ple_ram": ple})
            p = plan(form, prof, snap)
            enough = snap.get("vram_free_mib") is None or p["vram"]["expert_cache_mib"] >= MIN_EXPERT_CACHE_MIB
            if p["fits"] and enough:
                chosen, chosen_plan = form, p
                break
            if refused is None:
                refused = p
        if chosen is not None:
            break
    fits = chosen is not None
    if chosen is None:                                  # nothing fits now: the smallest, said so
        chosen = validate({**base, "max_context": SAFE_CONTEXTS[-1]})
        chosen_plan = plan(chosen, prof, snap)
    ctx = chosen["max_context"]
    p = chosen_plan
    pct = f"{p['basis']['reserve_frac'] * 100:g}%"
    why = {}
    if model_name:
        why["model"] = msg(f"{model_name}: the model these values are computed for.",
                           f"{model_name}: il modello per cui sono calcolati questi valori.")
    if not fits:
        why["max_context"] = msg(f"Even {ctx:,} tokens do not fit this PC now: " +
                                 "; ".join(x["en"] for x in p["problems"]) + ".",
                                 f"Neanche {ctx:,} token entrano ora in questo PC: " +
                                 "; ".join(x["it"] for x in p["problems"]) + ".")
    elif ctx == SAFE_CONTEXTS[0]:
        why["max_context"] = msg(f"The model's whole trained context, {ctx:,} tokens: it fits this PC now.",
                                 f"Tutto il contesto per cui il modello è addestrato, {ctx:,} token: ora entra in "
                                 "questo PC.")
    else:
        bigger = SAFE_CONTEXTS[SAFE_CONTEXTS.index(ctx) - 1]
        why["max_context"] = msg(f"The longest context that fits this PC now: {ctx:,} tokens ({bigger:,} would not "
                                 f"keep {pct} of the RAM and of the commit free, or would leave less than 1 GiB of experts "
                                 "on the GPU).",
                                 f"Il contesto più lungo che ora entra in questo PC: {ctx:,} token ({bigger:,} non "
                                 f"lascerebbe libero il {pct} della RAM e del commit, o lascerebbe meno di 1 GiB di "
                                 "esperti sulla GPU).")
    kv_v, _ = kv_mib(chosen)
    why["kv"] = msg(f"4-bit KV, the fewest bytes per token: {kv_v / 1024:.1f} GiB of VRAM at this context, so more "
                    "experts stay on the GPU.",
                    f"KV a 4 bit, il minor numero di byte per token: {kv_v / 1024:.1f} GiB di VRAM a questo contesto, "
                    "così più esperti restano sulla GPU.")
    why["kv_resident"] = msg("The whole KV in VRAM (no streaming to RAM): the RAM stays for the experts.",
                             "Tutto il KV in VRAM (niente streaming in RAM): la RAM resta agli esperti.")
    why["prefill"] = msg("auto: the largest prompt chunk (up to 8,192 tokens) whose buffers the expert cache can lend.",
                         "auto: il blocco di prompt più grande (fino a 8,192 token) i cui buffer la cache degli esperti "
                         "può prestare.")
    if mtp_path:
        why["mtp"] = msg(f"The model's MTP draft runtime ({mtp_path}) proposes tokens the model checks in one pass.",
                         f"Il runtime della bozza MTP del modello ({mtp_path}) propone token che il modello verifica in "
                         "un solo passaggio.")
        why["spec"] = msg("A verify window of 4 tokens, the window the speed measurements were made with.",
                          "Una finestra di verifica di 4 token, quella con cui sono state fatte le misure di velocità.")
        why["spec_min_p"] = msg("The draft extends a window only when it is at least 50% sure.",
                                "La bozza allunga la finestra solo se è sicura almeno al 50%.")
    else:
        why["mtp"] = msg("Off: this model has no MTP draft runtime yet (Prepare builds it).",
                         "Spenta: questo modello non ha ancora un runtime della bozza MTP («Prepara» lo crea).")
    v = p["vram"]
    why["expert_cache"] = (msg(f"auto: the VRAM the rest leaves, less the reserve: ~{v['expert_cache_mib'] / 1024:.1f} "
                               f"GiB, {v['expert_slots']:,} experts on the GPU now.",
                               f"auto: la VRAM lasciata dal resto, meno la riserva: ~{v['expert_cache_mib'] / 1024:.1f} "
                               f"GiB, ora {v['expert_slots']:,} esperti sulla GPU.")
                           if snap.get("vram_free_mib") is not None else
                           msg("auto: the engine takes the VRAM the rest leaves (the free VRAM could not be read here).",
                               "auto: il motore prende la VRAM lasciata dal resto (qui la VRAM libera non si legge)."))
    why["vram_reserve_mib"] = reserve_why if reserve_why else (msg(f"{reserve / 1024:.1f} GiB of this {total / 1024:.0f} GiB card left free for the "
                                   "desktop, the browser and the captured graphs (about 3/16 of the card, 1-6 GiB).",
                                   f"{reserve / 1024:.1f} GiB di questa scheda da {total / 1024:.0f} GiB lasciati liberi "
                                   "per desktop, browser e grafi catturati (circa 3/16 della scheda, da 1 a 6 GiB).")
                               if total else
                               msg("The card's size could not be read (no NVIDIA driver, or another GPU): 1.5 GiB left "
                                   "free.", "La dimensione della scheda non si legge (nessun driver NVIDIA, o un'altra "
                                   "GPU): 1,5 GiB lasciati liberi."))
    pk = p["ple"]
    what_en = ("the whole table" if pk["kind"] == "full" else f"a {pk['mib'] / 1024:g} GiB row cache"
               if pk["kind"] == "cache" else "none of it (read from the disk)")
    what_it = ("tutta la tabella" if pk["kind"] == "full" else f"una cache di righe da {pk['mib'] / 1024:g} GiB"
               if pk["kind"] == "cache" else "niente (letta dal disco)")
    if chosen["ple_ram"] == "auto":
        why["ple_ram"] = msg(f"auto: the n-gram table in the RAM that is left with {pct} of the RAM and of the commit free"
                             f" - now {what_en}.",
                             f"auto: la tabella n-gram nella RAM che resta lasciando libero il {pct} della RAM e del "
                             f"commit - ora {what_it}.")
    else:
        why["ple_ram"] = msg(f"{chosen['ple_ram']}: auto keeps only the engine's 15% free; this keeps {pct} of the RAM and "
                             f"of the commit free - {what_en}.",
                             f"{chosen['ple_ram']}: auto lascia libero solo il 15% del motore; così resta libero il {pct} "
                             f"della RAM e del commit - {what_it}.")
    if workers:
        pc, ec = cores
        why["pool_workers"] = msg(f"{workers} CPU workers: the {pc} performance cores less the host thread's, and half of "
                                  f"the {ec} efficiency cores (an efficiency core is ~2.2x slower on experts).",
                                  f"{workers} worker della CPU: i {pc} core ad alte prestazioni meno quello del thread "
                                  f"principale, e metà dei {ec} core efficienti (un core efficiente è ~2,2 volte più "
                                  "lento sugli esperti).")
    else:
        why["pool_workers"] = msg("0: the engine's own count, one worker per physical core but the host thread's.",
                                  "0: il numero scelto dal motore, un worker per core fisico meno quello del thread "
                                  "principale.")
    why["parallel"] = msg("One request at a time: every slot would need its own KV cache.",
                          "Una richiesta alla volta: ogni slot vorrebbe la sua cache KV.")
    why["vision"] = msg("Off: turn it on under Images when the image encoder is built.",
                        "Spenta: si accende in Immagini quando l'encoder delle immagini è compilato.")
    for k, w in why.items():                           # Italian numbers: 262.144 token, 6,0 GiB
        if k not in ("model", "mtp"):
            w["it"] = re.sub(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+",
                             lambda m: m.group(0).translate(str.maketrans(",.", ".,")), w["it"])
    return chosen, why


# ------------------------------------------------------------------------------------------------ the speed model
def hit_rate_for(slots: int, prof: dict, cal_slots: int, cal_hit: float) -> float:
    """The expert-cache hit rate for `slots`, from one measured point.  The cache holds the profile's most-routed
    experts (PROFILE, no eviction), so the misses fall off fast as it grows: hit(f) = 1 - (1 - f)^k, f = slots / all
    expert pairs, k fitted to the calibration's (slots, hit rate)."""
    pairs = max(1.0, float(prof.get("expert_pairs") or 24576))
    f0 = min(0.999, max(1e-6, cal_slots / pairs))
    h0 = min(0.9999, max(1e-4, cal_hit))
    k = math.log(1 - h0) / math.log(1 - f0)
    f = min(1.0, max(0.0, slots / pairs))
    return 1.0 if f >= 1 else 1 - (1 - f) ** k


def spec_gain(mtp: bool, spec: int, accept: float) -> float:
    """Output tokens per verify window over its cost, relative to plain decoding: the window of n tokens yields
    1 + p + p^2 + ... + p^(n-1) tokens (p: the drafts' acceptance), and each extra token checked costs ~12% of one
    step (the experts are shared by the window).  A documented assumption, refined by a calibration."""
    if not mtp or spec <= 1:
        return 1.0
    p = min(0.95, max(0.05, accept))
    tokens = (1 - p ** spec) / (1 - p)
    return tokens / (1 + 0.12 * (spec - 1))


def prefill_chunk(prefill: str, prompt_tokens: int = 8192) -> int:
    if prefill in PREFILL_AUTO:
        return min(8192 if prefill == "auto" else int(prefill.split(":")[1]), prompt_tokens)
    if prefill == "off":
        return 1
    return min(int(prefill), prompt_tokens)


PREFILL_EXP = math.log(2.26) / math.log(4)   # docs/DETAILS.md: 2,048 -> 8,192-token chunks, 572 -> 1,290 tok/s


def predict_speed(form: dict, plan_out: dict, prof: dict, cal: dict | None, model_fp: str | None = None) -> dict:
    """tok/s without and with reasoning, and the prompt-reading tok/s, for `form`, from the calibration `cal` (or the
    seed): decode time per token = t0 + misses x 480 lookups x the CPU pool's time per missed expert; t0 is solved
    from the calibration; the MTP window scales it by spec_gain; reasoning keeps the calibration's ratio; the prompt
    rate scales with the chunk as (c / c0)^0.59 (the docs' 2K -> 8K gain), held within 0.5x-2x."""
    base = cal or SEED_CALIBRATION
    seeded = cal is None or base.get("source") == "seed"
    bform = base.get("form") or {}
    notes = []
    slots = plan_out["vram"]["expert_slots"]
    cal_slots = int(base.get("expert_slots") or slots or 1)
    cal_hit = float(base.get("hit_rate") or 0.95)
    hit = hit_rate_for(slots, prof, cal_slots, cal_hit) if slots else 0.0
    t_miss = (prof.get("miss_us") or 80.0) * 1e-6 * LOOKUPS_PER_TOKEN
    accept = float(base.get("accept_rate") or 0.6)
    g_new = spec_gain(form["mtp"], form["spec"], accept)
    g_old = spec_gain(bool(bform.get("mtp", True)), int(bform.get("spec") or 4), accept)

    def decode(tps0):
        if not tps0:
            return None
        per_window0 = g_old / tps0                     # a plain step's time at the calibration
        t0 = per_window0 - (1 - cal_hit) * t_miss
        if t0 <= 0:                                    # the miss model says more than the measurement: proportional
            t0 = per_window0 * 0.5
        step = t0 + (1 - hit) * t_miss
        return g_new / step

    plain = decode(base.get("decode_plain"))
    reasoning = decode(base.get("decode_reasoning"))
    visible = None
    if base.get("decode_reasoning_visible") and base.get("decode_reasoning"):
        visible = reasoning * base["decode_reasoning_visible"] / base["decode_reasoning"] if reasoning else None
    pf0 = base.get("prefill")
    prefill = None
    if pf0:
        c0 = prefill_chunk(str(bform.get("prefill") or "auto"), int(base.get("prefill_tokens") or 8192))
        c1 = prefill_chunk(form["prefill"], int(base.get("prefill_tokens") or 8192))
        factor = min(2.0, max(0.5, (c1 / max(1, c0)) ** PREFILL_EXP))
        prefill = pf0 * factor
        if c1 != c0:
            notes.append(msg("prompt reading for another chunk size is scaled from the docs' 2K -> 8K gain (low "
                             "confidence): press Calibrate after loading",
                             "la lettura del prompt con un altro blocco è scalata dal guadagno 2K -> 8K della "
                             "documentazione (poco affidabile): premi Calibra dopo il caricamento"))
    if form["parallel"] > 1:
        notes.append(msg("the speeds are for one request; several at once share the GPU",
                         "le velocità sono per una richiesta; più richieste insieme si dividono la GPU"))
    notes.append(msg("the maximum context changes the speed only through the VRAM it leaves to the experts; a long "
                     "conversation decodes slower as the attention reads more",
                     "il contesto massimo cambia la velocità solo attraverso la VRAM che lascia agli esperti; una "
                     "conversazione lunga rallenta perché l'attenzione legge di più"))
    same = model_fp is not None and base.get("fingerprint") == model_fp
    confidence = "high" if same else "low" if seeded else "medium"
    date = base.get("date") or "?"
    basis = (msg(f"estimate from today's measurements ({date}); no calibration yet",
                 f"stima dalle misure di oggi ({date}); nessuna calibrazione ancora") if seeded else
             msg(f"estimate from the calibration of {date}" + (" (this configuration)" if same else
                                                              " (another configuration)"),
                 f"stima da calibrazione del {date}" + (" (questa configurazione)" if same else
                                                       " (un'altra configurazione)")))
    r = lambda x: None if x is None else round(x, 1)   # noqa: E731
    return {"decode": r(plain), "decode_reasoning": r(reasoning), "decode_reasoning_visible": r(visible),
            "prefill": r(prefill), "hit_rate": round(hit, 4), "confidence": confidence, "basis": basis,
            "notes": notes, "calibrated_at": None if seeded else date}


# ------------------------------------------------------------------------------------------------ calibration file
LEGACY_DATA = ROOT / "data" / "loader"     # before 2026-10-12 the per-user files lived in the engine's folder


def user_data_dir() -> Path:
    """The per-user folder of the Loader's files (the models folder setting, load profiles, Chat presets,
    calibrations, the scan cache): $STRATA_LOADER_DATA, else %APPDATA%\\StrataPannello on Windows,
    ~/Library/Application Support/Strata on macOS, $XDG_DATA_HOME/strata (~/.local/share/strata) elsewhere - never
    inside the repository.  Files left in the old data/loader of the engine's folder are copied over once."""
    env = os.environ.get("STRATA_LOADER_DATA")
    if env:
        return Path(env)
    if os.name == "nt":
        d = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "StrataPannello"
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / "Strata"
    else:
        d = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "strata"
    _migrate(d)
    return d


_migrated = set()


def _migrate(d: Path) -> None:
    if d in _migrated:
        return
    _migrated.add(d)
    try:
        if LEGACY_DATA.is_dir() and not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            for f in LEGACY_DATA.glob("*.json"):
                shutil.copy2(f, d / f.name)
    except OSError:
        pass


def calibration_path() -> Path:
    return user_data_dir() / "calibration.json"


def load_calibrations(path: Path | None = None) -> dict:
    path = path or calibration_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("models"), dict) else {"version": 1, "models": {}}
    except (OSError, ValueError):
        return {"version": 1, "models": {}}


def best_calibration(data: dict, model: str, fp: str | None) -> dict | None:
    """The calibration of this model with this fingerprint, else its newest one, else None."""
    entries = ((data.get("models") or {}).get(model) or {}).get("entries") or []
    same = [e for e in entries if e.get("fingerprint") == fp]
    pick = (same or entries)
    return max(pick, key=lambda e: e.get("time", 0)) if pick else None


def save_calibration(entry: dict, model: str, path: Path | None = None) -> Path:
    path = path or calibration_path()
    data = load_calibrations(path)
    m = data["models"].setdefault(model, {"entries": []})
    m["entries"] = [e for e in m["entries"] if e.get("fingerprint") != entry.get("fingerprint")] + [entry]
    m["entries"] = m["entries"][-20:]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return path


# ------------------------------------------------------------------------------------------------ saved profiles
# Named load profiles (the Loader's engine settings) and inference presets (the Chat's settings), kept next to the
# calibration so the browser and the desktop window share them.  "Valori sicuri" is a built-in load profile that
# cannot be renamed or deleted.
SAFE_PROFILE_ID = "builtin:safe"
# "Machine Default": the load profile and the Chat preset the configuration wizard writes (fixed ids, so "Ripristina
# Machine Default" finds them); saved items like the others, made the defaults by the wizard
MACHINE_ID = "machine-default"
MACHINE_NAME = "Machine Default"
NAME_MAX = 80


def store_path(kind: str) -> Path:
    return calibration_path().with_name({"profiles": "profiles.json", "presets": "presets.json"}[kind])


def load_store(kind: str) -> list[dict]:
    try:
        data = json.loads(store_path(kind).read_text(encoding="utf-8"))
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict) and isinstance(x.get("name"), str)] if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def _stored_default(kind: str) -> tuple[str | None, bool]:
    """(the default id written in the store, whether someone chose it: "Rendi predefinito", the wizard)."""
    try:
        doc = json.loads(store_path(kind).read_text(encoding="utf-8"))
        d = doc.get("default") if isinstance(doc, dict) else None
        # files written before the choice was recorded: any default but "Valori sicuri" was chosen by hand
        chosen = bool(doc.get("default_chosen", d not in (None, SAFE_PROFILE_ID))) if isinstance(doc, dict) else False
        return (d if isinstance(d, str) else None), chosen
    except (OSError, ValueError, AttributeError):
        return None, False


def default_id(kind: str = "profiles") -> str | None:
    """The default load profile (Avvia-Strata.ps1 without --config, the desktop app) or Chat preset (what a page uses
    until it picks another): the one chosen by hand ("Rendi predefinito") while it exists, else "Machine Default" once
    the configuration wizard wrote it, else "Valori sicuri" (profiles) / none (presets: the model's own values)."""
    d, chosen = _stored_default(kind)
    items = load_store(kind)
    if d and chosen and (d == SAFE_PROFILE_ID and kind == "profiles" or any(x.get("id") == d for x in items)):
        return d
    if any(x.get("id") == MACHINE_ID for x in items):
        return MACHINE_ID
    return SAFE_PROFILE_ID if kind == "profiles" else None


def _write_store(kind: str, items: list[dict], default: str | None = None, chosen: bool = False) -> None:
    path = store_path(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"version": 1, "items": items}
    old, was_chosen = _stored_default(kind)
    if default is not None:                            # a choice: kept as such
        doc["default"], doc["default_chosen"] = default, chosen
    elif old is not None:                              # unchanged
        doc["default"], doc["default_chosen"] = old, was_chosen
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _clean_name(name) -> str:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > NAME_MAX:
        raise LoaderError("name", f"a name of 1-{NAME_MAX} characters", f"un nome da 1 a {NAME_MAX} caratteri")
    return " ".join(name.split())


def _clean_preset(data) -> dict:
    """An inference preset: the Chat settings as the page keeps them (a flat object of plain values, at most 64 KB)."""
    if not isinstance(data, dict):
        raise LoaderError("data", "the preset's settings as an object", "le impostazioni del preset come oggetto")
    blob = json.dumps(data, ensure_ascii=False)
    if len(blob) > 65536:
        raise LoaderError("data", "at most 64 KB of settings", "al massimo 64 KB di impostazioni")
    for k, v in data.items():
        if not isinstance(k, str) or isinstance(v, (dict, list)) and k not in ("response_format", "stop"):
            raise LoaderError("data", f"{k!r}: a plain value", f"{k!r}: un valore semplice")
    return json.loads(blob)


def store_action(kind: str, req: dict, builtin: list[dict] | None = None) -> list[dict]:
    """save (name, data[, id]) | rename (id, name) | delete (id) | import (items): the store's items afterwards.  A
    profile's data is a validated Loader form plus its summary; a preset's the Chat settings."""
    items = load_store(kind)
    action = req.get("action")
    ids = {x.get("id") for x in builtin or []}
    if action == "set_default":                       # a profile, or a preset ("" for presets: the model's values)
        target = req.get("id")
        if not (kind == "presets" and target in ("", None)) and target not in ids and \
                not any(x.get("id") == target for x in items):
            raise LoaderError("id", "no such profile", "profilo inesistente") if kind == "profiles" else \
                LoaderError("id", "no such preset", "preset inesistente")
        _write_store(kind, items, target or "", chosen=True)
        return items

    def new_id():
        return f"{kind[:-1]}-{int(time.time() * 1000):x}-{len(items)}"

    def clean(data):
        if kind == "profiles":
            form = validate(data.get("form") if isinstance(data, dict) else None)
            summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
            return {"form": form, "summary": {k: summary.get(k) for k in ("vram_gib", "decode", "fits", "model_name")
                                              if k in summary}}
        return _clean_preset(data)

    if action == "save":
        name = _clean_name(req.get("name"))
        data = clean(req.get("data"))
        target = req.get("id")
        if target in ids:
            raise LoaderError("id", "a built-in profile cannot be changed", "un profilo predefinito non si modifica")
        same = next((x for x in items if x.get("id") == target or (target is None and x["name"] == name)), None)
        if same is not None:
            same.update(name=name, data=data, updated=time.time())
        else:
            items.append({"id": MACHINE_ID if target == MACHINE_ID else new_id(), "name": name, "data": data,
                          "updated": time.time()})
    elif action == "rename":
        if req.get("id") in ids:
            raise LoaderError("id", "a built-in profile cannot be renamed", "un profilo predefinito non si rinomina")
        x = next((x for x in items if x.get("id") == req.get("id")), None)
        if x is None:
            raise LoaderError("id", "no such item", "elemento inesistente")
        x["name"] = _clean_name(req.get("name"))
    elif action == "delete":
        if req.get("id") in ids:
            raise LoaderError("id", "a built-in profile cannot be deleted", "un profilo predefinito non si elimina")
        if not any(x.get("id") == req.get("id") for x in items):
            raise LoaderError("id", "no such item", "elemento inesistente")
        items = [x for x in items if x.get("id") != req.get("id")]
    elif action == "import":
        incoming = req.get("items")
        if not isinstance(incoming, list) or len(incoming) > 200:
            raise LoaderError("items", "a list of at most 200 items", "una lista di al massimo 200 elementi")
        for raw in incoming:
            if not isinstance(raw, dict):
                raise LoaderError("items", "objects with name and data", "oggetti con name e data")
            name, data = _clean_name(raw.get("name")), clean(raw.get("data"))
            same = next((x for x in items if x["name"] == name), None)
            if same is not None:
                same.update(data=data, updated=time.time())
            else:
                items.append({"id": new_id(), "name": name, "data": data, "updated": time.time()})
    else:
        raise LoaderError("action", "save, rename, delete or import", "save, rename, delete o import")
    _write_store(kind, items)
    return items


def safe_profile(saved_form: dict, computed: dict | None = None) -> dict:
    """"Valori sicuri", the built-in load profile: `computed` (safe_values for this PC and the run config's model),
    else the documented example SAFE_DEFAULTS on the run config's model."""
    form = dict(computed) if computed else {
        **SAFE_DEFAULTS, "mtp_path": saved_form.get("mtp_path") or "", "mtp": bool(saved_form.get("mtp_path")),
        "mmproj": saved_form.get("mmproj", ""), "conversation_cache_mib": 0, "model": saved_form.get("model", "")}
    return {"id": SAFE_PROFILE_ID, "name": "Valori sicuri", "builtin": True, "data": {"form": form, "summary": {}}}


# ------------------------------------------------------------------------------------------------ per-user settings
def settings_path() -> Path:
    """settings.json next to the profiles (serve/models.py keeps the models folder and the default model in it)."""
    return calibration_path().with_name("settings.json")


def load_settings() -> dict:
    try:
        d = json.loads(settings_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**changes) -> dict:
    """Merge `changes` into settings.json (a key set to None is removed); the file afterwards."""
    s = load_settings()
    for k, v in changes.items():
        if v is None:
            s.pop(k, None)
        else:
            s[k] = v
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return s


def ui_lang() -> str:
    """The language for people ("it" or "en"): STRATA_LANG (--lang of the scripts and the app), else the per-user
    setting "lang" (chosen in the app or the web page), else English - never the OS's (the owner's rule)."""
    v = (os.environ.get("STRATA_LANG") or "").strip().lower()
    if v in ("it", "en"):
        return v
    s = load_settings().get("lang")
    return s if s in ("it", "en") else "en"


def set_ui_lang(v) -> str | None:
    """Save the per-user language ("it", "en", or None / "" / "auto": the default, English); what is saved."""
    v = (v or "").strip().lower() if isinstance(v, str) or v is None else None
    if v not in ("it", "en", "", "auto"):
        raise LoaderError("lang", "it, en or auto", "it, en o auto")
    save_settings(lang=v if v in ("it", "en") else None)
    return v if v in ("it", "en") else None


def clean_free_share(v) -> float:
    """The share of the RAM and of the commit limit to leave free: a number 0.10-0.50 (10-50 also read as percent)."""
    if isinstance(v, str):
        try:
            v = float(v.strip().rstrip("%").replace(",", "."))
        except ValueError:
            v = None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise LoaderError("free_share", f"a share from {FREE_SHARE_MIN:g} to {FREE_SHARE_MAX:g} (or a percent)",
                          f"una quota da {FREE_SHARE_MIN:g} a {FREE_SHARE_MAX:g} (o una percentuale)")
    if v > 1:
        v = v / 100
    if not FREE_SHARE_MIN - 1e-9 <= v <= FREE_SHARE_MAX + 1e-9:
        raise LoaderError("free_share", f"at least {FREE_SHARE_MIN:.0%} and at most {FREE_SHARE_MAX:.0%}, not {v:.0%}: "
                                        "below 10% Windows itself runs short",
                          f"almeno il {FREE_SHARE_MIN:.0%} e al massimo il {FREE_SHARE_MAX:.0%}, non il {v:.0%}: sotto "
                          "il 10% resta senza memoria Windows stesso")
    return round(float(v), 4)


def free_share() -> float:
    """The RAM and commit to leave free for other programs (the plan's rule, the scripts' too): the share chosen in the
    configuration wizard, else 15%.  The page file never counts as room, whatever the share."""
    try:
        return clean_free_share(load_settings().get("free_share", FREE_SHARE_DEFAULT))
    except LoaderError:
        return FREE_SHARE_DEFAULT


# ------------------------------------------------------------------------------------------------ the wizard
# The configuration wizard ("Configurazione guidata"): it reads this PC (RAM, commit limit and page file, the CPU's
# cores, the GPUs and which card drives the monitors), asks what to leave to other programs, computes the settings
# with the rules above (safe_values) for the chosen model, can measure them with the model loaded (serve/loader_api.py),
# and saves them as the load profile and the Chat preset "Machine Default", made the defaults.
VRAM_BASE_MIB = 512                  # a card that drives no monitor: the driver's and CUDA's own slack
VRAM_PRIMARY_MIB = 1536              # ... the main monitor: the desktop (dwm), the browsers' GPU processes
VRAM_SECONDARY_MIB = 384             # ... only a secondary monitor: what turning it on takes (~0.25-0.5 GB)
MEASURE_COMMIT_MAX = 0.75            # the measurement loads the model: only while less than 75% of the commit is in use
DISPLAY_CHOICES = ("primary", "secondary", "none")


def _same_adapter(a: str | None, b: str | None) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()   # noqa: E731
    return bool(norm(a)) and bool(norm(b)) and (norm(a) == norm(b) or norm(a) in norm(b) or norm(b) in norm(a))


def display_layout(gpus: list[dict] | None, displays: list[dict] | None, index: int = 0) -> dict:
    """Which monitors the compute GPU drives, from Windows' display outputs (the adapter of the primary monitor, the
    outputs attached to the desktop) and NVML's display-active flag: "primary" (the main monitor is on this card),
    "secondary" (only another monitor - also a monitor NVML sees but that is off or not part of the desktop), "none".
    A guess the wizard shows and asks to confirm: NVML says display active for a card whose monitor is switched off."""
    gpu = (gpus or [])[index] if gpus and index < len(gpus) else None
    name = (gpu or {}).get("name")
    adapters: dict = {}
    for d in displays or []:
        a = adapters.setdefault(d.get("adapter") or "?", {"name": d.get("adapter") or "?", "outputs": 0, "attached": 0,
                                                          "primary": False})
        a["outputs"] += 1
        a["attached"] += 1 if d.get("attached") else 0
        a["primary"] = a["primary"] or bool(d.get("primary"))
    primary = next((a["name"] for a in adapters.values() if a["primary"]), None)
    mine = [a for a in adapters.values() if _same_adapter(a["name"], name)]
    attached = sum(a["attached"] for a in mine)
    nvml_active = (gpu or {}).get("display_active")
    if displays is None:                               # not Windows, or not readable: NVML only
        guess = "primary" if nvml_active else "none" if nvml_active is False else "primary"
        basis = "nvml" if nvml_active is not None else "unknown"
    elif primary and _same_adapter(primary, name):
        guess, basis = "primary", "windows"
    elif attached or nvml_active:
        guess, basis = "secondary", "windows" if attached else "nvml"
    else:
        guess, basis = "none", "windows"
    off = guess == "secondary" and not attached        # NVML only: a monitor that is off / not on the desktop
    others = [a["name"] for a in adapters.values() if not _same_adapter(a["name"], name)]
    if gpu is None:
        why = msg("No NVIDIA GPU could be read (NVML): the monitors are not checked.",
                  "Nessuna GPU NVIDIA leggibile (NVML): i monitor non si controllano.")
    elif guess == "primary":
        why = msg(f"The main monitor is connected to the {name}: the desktop and the browsers use its VRAM.",
                  f"Il monitor principale è collegato alla {name}: desktop e browser usano la sua VRAM.")
    elif guess == "secondary":
        why = msg(f"The main monitor is on {primary or 'another card'}; the {name} also has a secondary monitor"
                  + (" (now off or not part of the desktop: NVML still sees it)" if off else "")
                  + ": turning it on takes a little VRAM.",
                  f"Il monitor principale è sulla {primary or 'altra scheda'}; la {name} ha anche un monitor secondario"
                  + (" (ora spento o fuori dal desktop: NVML lo vede comunque)" if off else "")
                  + ": accenderlo usa un po' di VRAM.")
    else:
        why = msg(f"The {name} drives no monitor{f' (the main one is on {primary})' if primary else ''}: almost all its "
                  "VRAM can go to the model.",
                  f"La {name} non pilota nessun monitor{f' (il principale è sulla {primary})' if primary else ''}: quasi "
                  "tutta la sua VRAM può andare al modello.")
    return {"guess": guess, "basis": basis, "compute_adapter": name, "primary_adapter": primary,
            "compute_attached": attached, "compute_outputs": sum(a["outputs"] for a in mine),
            "secondary_off": off, "nvml_display_active": nvml_active, "other_adapters": others,
            "adapters": list(adapters.values()), "why": why}


def vram_proposal(choice: str, gpu: dict | None) -> tuple[int, dict]:
    """(MiB of VRAM to leave free, why) for the monitor layout the user confirmed: 0.5 GiB, plus ~1.5 GiB when the card
    drives the main monitor or ~0.4 GiB when it drives only a secondary one; rounded up to 256 MiB.  What the other
    programs hold on the card now is not added (--expert-cache auto takes only the VRAM that is free): it is said."""
    total, free = (gpu or {}).get("vram_total_mib"), (gpu or {}).get("vram_free_mib")
    others = max(0, int(total - free)) if total and free is not None else None
    extra = {"primary": VRAM_PRIMARY_MIB, "secondary": VRAM_SECONDARY_MIB}.get(choice, 0)
    mib = int(math.ceil((VRAM_BASE_MIB + extra) / 256) * 256)
    if total:
        mib = min(mib, int(total * 0.5) // 256 * 256)   # never half the card or more: then the model needs another GPU
    parts_en = [f"{VRAM_BASE_MIB / 1024:.1f} GiB for the driver"]
    parts_it = [f"{VRAM_BASE_MIB / 1024:.1f} GiB per il driver"]
    if choice == "primary":
        parts_en.append(f"{extra / 1024:.1f} GiB for the main monitor (desktop, browsers)")
        parts_it.append(f"{extra / 1024:.1f} GiB per il monitor principale (desktop, browser)")
    elif choice == "secondary":
        parts_en.append(f"{extra / 1024:.2f} GiB for the secondary monitor when it is on")
        parts_it.append(f"{extra / 1024:.2f} GiB per il monitor secondario quando è acceso")
    note_en = note_it = ""
    if others is not None:
        note_en = (f" The other programs use {others / 1024:.1f} GiB of the card now: not counted here, the experts "
                   "take only the VRAM that is free when the model loads.")
        note_it = (f" Gli altri programmi usano ora {others / 1024:.1f} GiB della scheda: qui non si contano, gli esperti "
                   "prendono solo la VRAM libera quando il modello si carica.")
    why = msg(f"{mib / 1024:.2f} GiB left free: " + " + ".join(parts_en) + "." + note_en,
              f"{mib / 1024:.2f} GiB lasciati liberi: " + " + ".join(parts_it) + "." + note_it)
    return mib, why


def hardware_report(gpu_index: int = 0, mem: dict | None = None) -> dict:
    """What the wizard shows in its first step: RAM, commit limit and page file, the CPU, the GPUs, the monitors."""
    from serve import hardware   # noqa: PLC0415
    mem = mem if mem is not None else memory_status()
    gpus = hardware.gpus()
    displays = hardware.displays()
    cores = hardware.cpu_cores()
    g = lambda b: None if b is None else round(b / GIB, 1)   # noqa: E731
    total, limit = mem.get("total_phys"), mem.get("commit_limit")
    used = (limit - mem["commit_avail"]) if limit and mem.get("commit_avail") is not None else None
    gpu = (gpus or [])[gpu_index] if gpus and gpu_index < len(gpus) else None
    cc = (gpu or {}).get("cc")
    return {
        "ram_gb": g(total), "ram_available_gb": g(mem.get("avail_phys")), "commit_limit_gb": g(limit),
        "commit_used_gb": g(used), "commit_used_frac": round(used / limit, 3) if used is not None and limit else None,
        "pagefile_gb": g(max(0, limit - total)) if limit and total else None,
        "cpu": {"p_cores": cores[0] if cores else None, "e_cores": cores[1] if cores else None,
                "physical": hardware.physical_cores(), "logical": os.cpu_count(),
                "pool_workers": hardware.hybrid_pool_workers(cores) or 0},
        "gpus": gpus, "gpu_index": gpu_index, "gpu": gpu,
        "blackwell": None if not cc else int(cc[0]) in (10, 12),
        "displays": displays, "layout": display_layout(gpus, displays, gpu_index),
    }


def wizard_proposal(report: dict) -> dict:
    """The answers the wizard proposes: the monitor layout it detected, the VRAM to leave free for it, 15% of the RAM
    and commit (or the share chosen before); and whether the measurement may run (commit in use under 75%)."""
    layout = report["layout"]
    mib, why = vram_proposal(layout["guess"], report.get("gpu"))
    used = report.get("commit_used_frac")
    notes = []
    if report.get("blackwell") is False:
        cc = (report.get("gpu") or {}).get("cc") or []
        notes.append(msg(f"This GPU (compute capability {'.'.join(map(str, cc))}) is not a Blackwell card: the speeds "
                         "measured for these defaults (RTX 5090) will not apply; measure them here.",
                         f"Questa GPU (compute capability {'.'.join(map(str, cc))}) non è una Blackwell: le velocità "
                         "misurate per questi valori (RTX 5090) non valgono; misurale qui."))
    if not report.get("gpus"):
        notes.append(msg("No NVIDIA GPU could be read: the VRAM is not checked and the experts' cache is not predicted.",
                         "Nessuna GPU NVIDIA leggibile: la VRAM non si controlla e la cache degli esperti non si stima."))
    return {"display": layout["guess"], "vram_reserve_mib": mib, "vram_why": why,
            "free_share": free_share(), "free_share_min": FREE_SHARE_MIN, "free_share_max": FREE_SHARE_MAX,
            "measure_allowed": used is None or used < MEASURE_COMMIT_MAX, "measure_commit_max": MEASURE_COMMIT_MAX,
            "notes": notes}


def chat_preset_from(sampling: dict | None) -> dict:
    """The Chat preset "Machine Default": the model's own recommended sampling, as the Chat settings name it."""
    names = {"temperature": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
             "repetition_penalty": "repeat", "presence_penalty": "presence", "frequency_penalty": "frequency"}
    out = {"thinking": "high"}
    for k, v in (sampling or {}).items():
        if k in names:
            out[names[k]] = v
    return out


def save_machine_default(form: dict, summary: dict, chat: dict, info: dict) -> dict:
    """The wizard's last step: the load profile and the Chat preset "Machine Default" (made the defaults), the RAM /
    commit share, and what the wizard found (settings.json "machine_default")."""
    safe = [safe_profile(form)]
    store_action("profiles", {"action": "save", "id": MACHINE_ID, "name": MACHINE_NAME,
                              "data": {"form": form, "summary": summary}}, safe)
    store_action("profiles", {"action": "set_default", "id": MACHINE_ID}, safe)
    store_action("presets", {"action": "save", "id": MACHINE_ID, "name": MACHINE_NAME, "data": chat})
    store_action("presets", {"action": "set_default", "id": MACHINE_ID})
    save_settings(free_share=clean_free_share(info.get("free_share", FREE_SHARE_DEFAULT)),
                  machine_default={**info, "time": time.time(), "date": time.strftime("%Y-%m-%d %H:%M")})
    return {"profile": MACHINE_ID, "preset": MACHINE_ID, "default_profile": default_id("profiles"),
            "default_preset": default_id("presets"), "free_share": free_share()}


def machine_default() -> dict | None:
    """The saved "Machine Default" load profile (None until the wizard ran)."""
    return next((x for x in load_store("profiles") if x.get("id") == MACHINE_ID), None)


# ------------------------------------------------------------------------------------------------ the calibration run
CAL_PLAIN = ("Write a long, detailed essay about the history of the printing press, from Gutenberg to the digital "
             "age. Use several paragraphs and keep writing until you are stopped.")
CAL_REASON = ("A farmer has 17 sheep, 9 goats and 4 cows. He sells a third of the sheep (rounded down), buys twice as "
              "many goats as he has cows, and gives away half of all his animals (rounded up). How many animals of "
              "each kind could he have left? Explain your reasoning, then give a short final answer.")
_WORDS = ("river mountain lantern harbor orchard meadow copper violet thunder garden silver canyon market winter "
          "compass feather granite meteor island candle bridge forest pepper saddle anchor velvet glacier").split()


def long_prompt(n_tokens: int, count, nonce: str) -> str:
    """A prompt of about n_tokens (count: text -> tokens) that no cache holds: a nonce, then numbered lines."""
    lines, i = [f"Reference log {nonce}. Read it, then answer the question at the end."], 0
    text = lines[0]
    while True:
        chunk = "\n".join(f"{i + j}. {_WORDS[(i + j) % len(_WORDS)]} {_WORDS[(3 * (i + j) + 7) % len(_WORDS)]} "
                          f"{(i + j) * 7919 % 100003}" for j in range(50))
        i += 50
        if count(text + "\n" + chunk) > n_tokens:
            break
        text += "\n" + chunk
    return text + "\nQuestion: how many lines does the log have? Answer with the number only."


def run_calibration(post, count, last_request, model: str, on_step=lambda step, total, what: None) -> dict:
    """Three requests through the server's own API (post(body) -> response dict): a 512-token answer without
    reasoning, one with reasoning (its visible and total tokens counted apart), and an ~8K-token prompt.  count(text)
    gives tokens; last_request() the server's record of the last request (hit rate, drafts)."""
    out: dict = {}
    common = {"model": model, "stream": False, "temperature": 0.6, "top_p": 0.95, "top_k": 20, "seed": 1234,
              "strata_checkpoint": False}
    on_step(1, 3, msg("an answer without reasoning (512 tokens)", "una risposta senza ragionamento (512 token)"))
    r = post({**common, "messages": [{"role": "user", "content": CAL_PLAIN}], "reasoning_effort": "none",
              "max_tokens": 512})
    t = r.get("timings") or {}
    out["decode_plain"] = t.get("predicted_per_second")
    out["decode_plain_tokens"] = (r.get("usage") or {}).get("completion_tokens")
    rec = last_request() or {}
    out["hit_rate"] = rec.get("hit_rate")
    if t.get("draft_n"):
        out["accept_rate"] = round(t.get("draft_n_accepted", 0) / t["draft_n"], 4)
    on_step(2, 3, msg("an answer with reasoning", "una risposta con ragionamento"))
    r = post({**common, "messages": [{"role": "user", "content": CAL_REASON}], "reasoning_effort": "medium",
              "reasoning_budget_tokens": 768, "max_tokens": 1536})
    t = r.get("timings") or {}
    total = (r.get("usage") or {}).get("completion_tokens") or 0
    msg_ = ((r.get("choices") or [{}])[0].get("message") or {})
    visible = count(msg_.get("content") or "") if msg_.get("content") else 0
    secs = (t.get("predicted_ms") or 0) / 1000
    out["decode_reasoning"] = t.get("predicted_per_second")
    out["decode_reasoning_visible"] = round(visible / secs, 1) if secs > 0 and visible else None
    out["reasoning_total_tokens"], out["reasoning_visible_tokens"] = total, visible
    on_step(3, 3, msg("reading an ~8K-token prompt", "lettura di un prompt di ~8K token"))
    prompt = long_prompt(8000, count, nonce=hashlib.sha256(str(time.time()).encode()).hexdigest()[:12])
    r = post({**common, "messages": [{"role": "user", "content": prompt}], "reasoning_effort": "none",
              "max_tokens": 8})
    t = r.get("timings") or {}
    out["prefill"] = t.get("prompt_per_second")
    out["prefill_tokens"] = t.get("prompt_n") or (r.get("usage") or {}).get("prompt_tokens")
    return out
