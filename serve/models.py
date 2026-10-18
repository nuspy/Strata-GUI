"""serve/models.py - the models folder: which GGUF files it holds, which of them Strata can run, and the preparation
of a compatible one (its pack and its MTP draft runtime).

The folder (data/loader/settings.json "models_dir", next to the load profiles) is chosen in the Loader, in About and in
the Windows app; until it is set they ask for it.  The scan walks it recursively and reads only the GGUF headers (the
tensor table and the metadata, through a read-only mapping: the weights are never read); each file's summary is
cached by path, size and modification time (data/loader/models-cache.json), so a second scan reads nothing.

A model's status for Strata:
* "ready" (Pronto): a pack for it exists (packs/<name>: index.txt, native_experts.txt naming this shard 1 at the
  offsets of its experts, tokenizer/vocab.json) and an MTP draft runtime (experts.bin, dense.bin, draft_vocab.bin);
* "prepare" (Da preparare): Qwen3.8-Flash-Next's architecture and geometry (qwen4exp: 48 layers, 2560 wide, 640-wide
  experts, the n-gram table) and expert formats the engine's GPU kernels take (src/kernels/cuda/iq_kernels.cu,
  native_expert_supported) - "Prepara" runs tools/iq_pack.py (--compat-bf16 when small projections are stored
  quantized, docs/ORCA.md) and the MTP tools (mtp_fetch/mtp_pack/mtp_rt, or mtp_overlay.py for a fine-tune that ships
  its own MTP draft GGUF in the same folder);
* "setup" (Si avvia con il setup / Avvia): a Qwen3.6/3.8-35B-A3B file (general.architecture qwen35moe) that the
  engine's own path for that family (src/qwen35) accepts by its header: the checks of check_qwen35moe, which repeat the
  engine's load rules.  It has no pack and no separate MTP draft (the file's own MTP block drafts) and is started from
  setup's run config (strata-qwen36-*.json, setup.py OWN_PATH_FAMILIES), not from the Loader: it is never offered to
  load, prepare or serve from the Loader, and /v1/models does not list it;
* "incompatible" (Non compatibile): with the reason (another architecture, expert formats without GPU kernels,
  missing shards, a truncated file, ...).  mmproj files are image projectors attached to the models of their folder,
  MTP draft GGUFs are drafters.
"""
from __future__ import annotations

import collections
import json
import mmap
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from serve import loader as L

ROOT = L.ROOT
MIB, GIB = L.MIB, L.GIB
sys.path.insert(0, str(ROOT / "tools"))
from gguf_reader import BLOCK_GEOMETRY, GGML_TYPES  # noqa: E402

SHARD_RX = re.compile(r"^(?P<stem>.+)-(?P<i>\d{5})-of-(?P<n>\d{5})\.gguf$", re.I)
EXPERT_RX = re.compile(r"^blk\.(\d+)\.ffn_(gate|up|down)_exps\.weight$")
# setup.py's GGUF_QUANT (#444): the quantization a file's name says
NAME_QUANT = re.compile(r"(?<![A-Za-z0-9])((?:UD-)?(?:I?Q\d+(?:_[A-Za-z0-9]+)*|BF16|F16|F32))"
                        r"(?=-\d{5}-of-\d{5}\.gguf$|\.gguf$)", re.I)
# llama.cpp's llama_ftype (general.file_type) for files whose name does not say it
FTYPES = {0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1", 10: "Q2_K", 11: "Q3_K_S",
          12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K",
          19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S", 22: "IQ3_XS", 23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL",
          26: "IQ3_S", 27: "IQ3_M", 28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16", 36: "TQ1_0",
          37: "TQ2_0", 38: "MXFP4_MOE"}

# The engine's GPU expert kernels (src/kernels/cuda/iq_kernels.cu:645-654): STRATA_GU_FMTS and STRATA_D_FMTS, and
# native_expert_supported's block rules (:3533).  The list is the one of an engine built with STRATA_Q6K_EXPERTS=ON, which
# is CMakeLists.txt:83's default (ON since MODEL-UPDATE Phase 1; setup.py:279 "every engine has" the Q6_K kernels, and
# setup requires an engine of 0.1.44 or later, setup.py MIN_ENGINE), so Q6_K (14) is a gate/up type here and a Q5_K /
# Q6_K down (13, 14) is a down type: for Flash-Next's 640-wide experts native_expert_supported still refuses a K-quant
# down (640 is not whole 256-blocks), for Qwen3.6's 512-wide ones it takes them.  This scanner used to refuse Q6_K
# experts as an opt-in build's; only an engine built by hand with -DSTRATA_Q6K_EXPERTS=OFF lacks them.  NVFP4 (40) is
# left to the unknown-format check (tools/gguf_reader.py has no NVFP4 block table for this scan's byte arithmetic).
GU_TYPES = {16, 17, 18, 21, 22, 23, 29, 42, 12, 13, 14, 6, 2, 3, 8}
D_TYPES = {20, 23, 42, 7, 6, 2, 3, 8, 13, 14}
QWEN36_ARCH = "qwen35moe"
# Qwen3.8-Flash-Next's geometry, the one Strata's kernels are written for (src/core/model geometry)
QWEN_ARCH = "qwen4exp"
QWEN_GEOMETRY = {"block_count": 48, "embedding_length": 2560, "expert_ff": 640, "hc": 4}
MTP_FILES = ("experts.bin", "dense.bin", "draft_vocab.bin")
# The dense weights the engine put in VRAM for OrcaRouter IQ3_XXS (its log of 2026-10-12: 3,068 MiB) over this
# file's estimate from its header (every non-expert tensor but the n-gram table, BF16 conversions included: 3,329 MiB)
DENSE_FIT = (1416 + 1234.77 + 416.8) / 3328.8
COMMIT_MAX_FRAC = 0.75          # a preparation starts only while less than 75% of the commit limit is in use
DISK_MARGIN = 2 * GIB


def msg(en: str, it: str) -> dict:
    return {"en": en, "it": it}


def norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


# ------------------------------------------------------------------------------------------------ settings
def data_dir() -> Path:
    return L.calibration_path().parent


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> dict:
    try:
        d = json.loads(settings_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def models_dir() -> str | None:
    d = load_settings().get("models_dir")
    return d if isinstance(d, str) and d.strip() else None


def check_dir(path) -> tuple[str | None, dict | None]:
    """(the folder as an absolute path, None) when it exists and can be read, else (None, the reason)."""
    if not isinstance(path, str) or not path.strip():
        return None, msg("write the folder's path", "scrivi il percorso della cartella")
    p = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
    if not os.path.isabs(p):
        return None, msg(f"{path!r} is not a full path (for example C:\\Users\\name\\.lmstudio\\models)",
                         f"{path!r} non è un percorso completo (per esempio C:\\Users\\nome\\.lmstudio\\models)")
    p = os.path.abspath(p)
    if not os.path.exists(p):
        return None, msg(f"{p} does not exist", f"{p} non esiste")
    if not os.path.isdir(p):
        return None, msg(f"{p} is a file, not a folder", f"{p} è un file, non una cartella")
    try:
        with os.scandir(p) as it:
            next(it, None)
    except OSError as e:
        return None, msg(f"{p} cannot be read: {e.strerror or e}", f"{p} non si può leggere: {e.strerror or e}")
    return p, None


def set_models_dir(path) -> tuple[str | None, dict | None]:
    p, err = check_dir(path)
    if err:
        return None, err
    s = load_settings()
    s["models_dir"] = p
    _write_json(settings_path(), s)
    invalidate()
    return p, None


def default_model() -> str | None:
    """The default server model ("Usa come modello predefinito per il server"): what Avvia-Strata.ps1 serves without
    --model and without a profile that names one."""
    d = load_settings().get("server_model")
    return d if isinstance(d, str) and d.strip() else None


def set_default_model(model) -> tuple[str | None, dict | None]:
    """Set (a model of the folder that Strata can run) or clear (None / "") the default server model."""
    s = load_settings()
    if not model:
        s.pop("server_model", None)
        _write_json(settings_path(), s)
        return None, None
    rec = find(resolve_model_arg(model) or model)
    if rec is None:
        return None, msg(f"{model} is not in the models folder", f"{model} non è nella cartella dei modelli")
    if rec["status"] in ("incompatible", "setup"):     # "setup": started from its own run config, not served by default
        return None, msg(f"{rec['name']}: {rec['reason']['en']}", f"{rec['name']}: {rec['reason']['it']}")
    s["server_model"] = rec["id"]
    _write_json(settings_path(), s)
    return rec["id"], None


def resolve_model_arg(arg) -> str | None:
    """--model as given: a GGUF path (any shard of a split model: its shard 1), else a model of the folder by its
    name, file name or short name (case ignored).  None when nothing matches."""
    if not isinstance(arg, str) or not arg.strip():
        return None
    a = arg.strip().strip('"')
    if os.path.isfile(a):
        return shard_paths(os.path.abspath(a))[0]
    want = a.casefold()
    for r in listing().get("models", []):
        if want in (r["name"].casefold(), r["file"].casefold(), r["slug"].casefold(), norm(r["id"]).casefold()):
            return r["id"]
    return None


def candidate_dirs() -> list[str]:
    """Where model downloaders keep GGUF files on this user's PC: LM Studio (~/.lmstudio/models, the older
    ~/.cache/lm-studio/models) and the Hugging Face cache (HF_HUB_CACHE, HF_HOME/hub, ~/.cache/huggingface/hub)."""
    home = Path.home()
    c = [home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models"]
    for env in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if os.environ.get(env):
            c.append(Path(os.environ[env]))
    if os.environ.get("HF_HOME"):
        c.append(Path(os.environ["HF_HOME"]) / "hub")
    c.append(home / ".cache" / "huggingface" / "hub")
    return [str(p) for p in c]


def suggestions() -> list[dict]:
    """The candidate folders that exist on this PC (none are suggested otherwise)."""
    seen, out = set(), []
    for d in candidate_dirs():
        if norm(d) in seen or not os.path.isdir(d):
            continue
        seen.add(norm(d))
        out.append({"path": d, "exists": True})
    return out


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------------------------------------ GGUF headers
_SCALAR = {0: ("<B", 1), 1: ("<b", 1), 2: ("<H", 2), 3: ("<h", 2), 4: ("<I", 4), 5: ("<i", 4), 6: ("<f", 4),
           7: ("<?", 1), 10: ("<Q", 8), 11: ("<q", 8), 12: ("<d", 8)}


def read_header(path) -> tuple[dict, list, int, int]:
    """(metadata, tensors [(name, dims, type id, offset)], data_start, file size) from a GGUF v2/v3 header.  Only the
    header's pages are touched (a read-only mapping); long strings and arrays (the tokenizer's) are skipped."""
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        if size < 24:
            raise ValueError("too short for a GGUF header")
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        return _parse(mm, size)
    finally:
        mm.close()


def _parse(mm, size: int):
    if mm[0:4] != b"GGUF":
        raise ValueError("not a GGUF file")
    version = struct.unpack_from("<I", mm, 4)[0]
    if version not in (2, 3):
        raise ValueError(f"GGUF version {version} (2 and 3 are read)")
    n_tensors, n_kv = struct.unpack_from("<QQ", mm, 8)
    if n_tensors > 1 << 20 or n_kv > 1 << 20:
        raise ValueError("implausible header counts")
    pos = 24
    unpack = struct.unpack_from

    def need(n):
        if n < 0 or pos + n > size:
            raise ValueError("the header runs past the end of the file")

    def rd_str(keep=True):
        nonlocal pos
        need(8)
        n = unpack("<Q", mm, pos)[0]
        pos += 8
        need(n)
        s = mm[pos:pos + n] if keep and n <= 512 else None
        pos += n
        return s.decode("utf-8", "replace") if s is not None else None

    def rd_val(t):
        nonlocal pos
        if t in _SCALAR:
            fmt, sz = _SCALAR[t]
            need(sz)
            v = unpack(fmt, mm, pos)[0]
            pos += sz
            return v
        if t == 8:
            return rd_str()
        if t == 9:
            need(12)
            et, count = unpack("<IQ", mm, pos)
            pos += 12
            if et == 8:
                for _ in range(count):
                    need(8)
                    n = unpack("<Q", mm, pos)[0]
                    pos += 8 + n
                need(0)
                return {"array": "string", "count": count}
            if et == 9:
                for _ in range(count):
                    rd_val(9)
                return {"array": "array", "count": count}
            if et not in _SCALAR:
                raise ValueError(f"unknown metadata type {et}")
            fmt, sz = _SCALAR[et]
            need(sz * count)
            out = list(unpack(f"<{count}{fmt[1]}", mm, pos)) if count <= 64 else {"array": fmt[1], "count": count}
            pos += sz * count
            return out
        raise ValueError(f"unknown metadata type {t}")

    meta = {}
    for _ in range(n_kv):
        key = rd_str() or ""
        need(4)
        t = unpack("<I", mm, pos)[0]
        pos += 4
        meta[key] = rd_val(t)
    tensors = []
    for _ in range(n_tensors):
        name = rd_str() or ""
        need(4)
        nd = unpack("<I", mm, pos)[0]
        pos += 4
        if nd > 8:
            raise ValueError(f"tensor {name} has {nd} dimensions")
        need(8 * nd + 12)
        dims = list(unpack(f"<{nd}Q", mm, pos))
        pos += 8 * nd
        tid, off = unpack("<IQ", mm, pos)
        pos += 12
        tensors.append((name, dims, tid, off))
    align = meta.get("general.alignment")
    align = align if isinstance(align, int) and align > 0 else 32
    return meta, tensors, (pos + align - 1) // align * align, size


# The sampling a GGUF recommends (llama.cpp's general.sampling.* keys, gguf-py constants.py), by the request field
# it is the default of; presence_penalty / frequency_penalty are not llama.cpp keys but are read when a file has them
SAMPLING_KEYS = {"temp": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
                 "penalty_repeat": "repetition_penalty", "penalty_last_n": "penalty_last_n",
                 "presence_penalty": "presence_penalty", "frequency_penalty": "frequency_penalty"}


def sampling_of(meta: dict) -> dict:
    """The model's own sampling defaults from its header (general.sampling.temp, top_p, top_k, ...), as the request
    fields they are defaults of; {} when the file declares none.  Values out of range are left out."""
    out = {}
    for key, field in SAMPLING_KEYS.items():
        v = meta.get(f"general.sampling.{key}")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
            continue
        if field in ("top_k", "penalty_last_n"):
            if v == int(v) and v >= 0:
                out[field] = int(v)
        elif field in ("top_p", "min_p"):
            if 0 <= v <= 1:
                out[field] = round(float(v), 4)
        elif v >= 0:
            out[field] = round(float(v), 4)
    return out


def model_sampling(path) -> dict:
    """sampling_of() for a model file (its shard 1's header; a read-only look at its first pages); {} when the file
    cannot be read or declares nothing."""
    try:
        first = shard_paths(os.path.abspath(str(path)))[0]
        return sampling_of(read_header(first)[0])
    except (OSError, ValueError, struct.error, IndexError, TypeError):
        return {}


def tensor_bytes(type_name: str, dims) -> int | None:
    geom = BLOCK_GEOMETRY.get(type_name)
    if geom is None:
        return None
    n = 1
    for d in dims:
        n *= d
    if n % geom[0]:
        return None
    return n // geom[0] * geom[1]


_IQ = None


def _iq_pack():
    """tools/iq_pack.py's FORM table (the float form the engine reads each small projection in), imported once."""
    global _IQ
    if _IQ is None:
        import iq_pack   # noqa: PLC0415 - numpy, only when a header is summarized
        _IQ = iq_pack
    return _IQ


def summarize(meta: dict, tensors: list, data_start: int, size: int) -> dict:
    """What the status and the plan need from one file's header (kept in the scan cache)."""
    iq = _iq_pack()
    arch = meta.get("general.architecture")
    a = f"{arch}." if isinstance(arch, str) else ""
    kv = lambda k: meta.get(a + k)   # noqa: E731
    types = collections.Counter()
    experts: dict = {}
    unknown, compat = set(), []
    dense = max_end = 0
    ple = None
    names = set()
    for name, dims, tid, off in tensors:
        tn = GGML_TYPES.get(tid, f"type{tid}")
        names.add(name)
        types[tn] += 1
        nb = tensor_bytes(tn, dims)
        if nb is None:
            unknown.add(tn)
        else:
            max_end = max(max_end, data_start + off + nb)
        m = EXPERT_RX.match(name)
        if m:
            experts.setdefault(m.group(1), {})[m.group(2)] = {"t": tid, "dims": dims, "bytes": nb or 0,
                                                              "at": data_start + off}
            continue
        if name == "per_layer_token_embd.weight":
            ple = {"type": tn, "cols": dims[0] if dims else 0, "rows": dims[1] if len(dims) > 1 else 0, "bytes": nb or 0}
            continue
        if arch == QWEN36_ARCH:                      # no pack: the engine reads the file as it is (no BF16 conversions)
            dense += nb or 0
            continue
        form = iq.form_of(name)
        elems = 1
        for d in dims:
            elems *= d
        if form and form != tn and not (name == "blk.1.ple_key.weight" and tn in iq.NATIVE_PLE_KEY):
            if not (form == "F16" and tn == "F32") and not (form == "F32" and tn in ("F16", "BF16")):
                compat.append(name)
            dense += elems * (4 if form == "F32" else 2)
        else:
            dense += nb or 0
    return {
        "arch": arch, "type": meta.get("general.type"), "name": str(meta.get("general.name") or "")[:160],
        "file_type": meta.get("general.file_type"), "size_label": meta.get("general.size_label"),
        "license": str(meta.get("general.license") or "")[:80],
        "split_no": meta.get("split.no"), "split_count": meta.get("split.count"),
        "block_count": kv("block_count"), "embedding_length": kv("embedding_length"),
        "expert_count": kv("expert_count"), "expert_ff": kv("expert_feed_forward_length"),
        "nextn": kv("nextn_predict_layers"), "hc": kv("hyper_connection.count"),
        "context_length": kv("context_length"), "projector_type": meta.get("clip.projector_type"),
        "n_tensors": len(tensors), "types": dict(types.most_common()), "experts": experts,
        "unknown": sorted(unknown), "compat": len(compat), "compat_some": compat[:4], "dense_bytes": dense,
        "ple": ple, "token_embd": "token_embd.weight" in names, "truncated": max_end > size,
        "data_start": data_start, "sampling": sampling_of(meta),
        **({"q36": q36_summary(meta, tensors)} if arch == QWEN36_ARCH else {}),
    }


# ------------------------------------------------------------------------------------------------ qwen35moe
# Qwen3.6-35B-A3B and the files made from it (Qwen3.8-35B-A3B distills, Heretic, abliterations, Unsloth's sizes): the
# family with an engine path of its own (src/qwen35, program/generate.cpp:2266-2287 picks it from general.architecture).
# check_qwen35moe repeats what that path checks when it opens a file, from the file's header alone:
#   guard    include/strata/artifact/gguf_reader.hpp:599-619 check_architecture_qwen35moe: 17 numeric keys, all present
#            (nextn_predict_layers too), the MTP layers fewer than the blocks, full_attention_interval >= 2
#   geometry include/strata/core/family_layout.hpp:30-95 geometry_from_gguf (values in range, key_length == value_length,
#            inner_size == state_size * time_step_rank, ...) and src/qwen35/q36_engine.cu:1054 (head 256, state 128,
#            conv 4, <= 512 experts, top-k <= 15)
#   layout   family_layout.hpp:154-283 layer_tensors / global_tensors / check_gguf_layout: every tensor of the table
#            with its exact shape, and (layout_table_complete) no tensor the table does not name
#   types    q36_engine.cu:936-951 f32(): the norms, the router, ssm_alpha / ssm_beta, ssm_dt, ssm_a, ssm_conv1d, the
#            shared-expert gate and the output norm only as F32, BF16, F16 or Q8_0 (llama.cpp's K-quants of ssm_alpha /
#            ssm_beta are refused: exit(1) while loading); q36_engine.cu:1001-1008 mat(): the other matrices among
#            native_mmvq_supported (native_mmvq.cu:2790); q36_engine.cu:1070-1076 the routed experts: gate and up of one
#            type and native_expert_supported (iq_kernels.cu:3533) - so a Q4_K / Q3_K / Q2_K / IQ3_S / IQ3_XXS / MXFP4
#            down has no kernel; iq_kernels.cu:3443 and :3511 the token embedding among is_iq() or BF16
# What it cannot know: that the file runs.  "setup" means the header passes; nothing here ran a GPU.
Q36_KEYS = ("block_count", "embedding_length", "attention.head_count", "attention.head_count_kv", "attention.key_length",
            "attention.value_length", "expert_count", "expert_used_count", "expert_feed_forward_length",
            "expert_shared_feed_forward_length", "ssm.conv_kernel", "ssm.state_size", "ssm.group_count",
            "ssm.time_step_rank", "ssm.inner_size", "full_attention_interval", "nextn_predict_layers")
Q36_F32_TYPES = {0, 1, 30}                      # F32, F16, BF16 (Q8_0 too, in whole blocks of 32)
Q36_MAT_TYPES = {2, 6, 7, 8, 11, 12, 13, 14, 16, 17, 18, 20, 21, 22, 23, 29, 42}      # native_mmvq_supported
Q36_EMBD_TYPES = {16, 17, 18, 20, 21, 22, 23, 29, 42, 11, 12, 13, 14, 7, 6, 2, 3, 8, 40, 30}   # is_iq() or BF16
Q36_MAX_FAILS = 3


def q36_summary(meta: dict, tensors: list) -> dict:
    """What check_qwen35moe needs of one file: the guard's keys, the vocabulary size, every tensor's name, shape, type."""
    toks = meta.get("tokenizer.ggml.tokens")
    vocab = toks.get("count") if isinstance(toks, dict) else None
    return {"keys": {k: meta.get(f"{QWEN36_ARCH}.{k}") for k in Q36_KEYS}, "vocab": vocab if vocab and vocab > 0 else None,
            "tensors": [[n, list(d), t] for n, d, t, _ in tensors]}


def _isnum(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def q36_layout(k: dict, vocab: int) -> tuple[list, int, int]:
    """(the layout table [(name, shape)], trunk layers, MTP layers) of family_layout.hpp layer_tensors / global_tensors
    for qwen35moe, from the guard's keys."""
    nx, nl = int(k["nextn_predict_layers"]), int(k["block_count"])
    n, ne, ff, fs = int(k["embedding_length"]), int(k["expert_count"]), int(k["expert_feed_forward_length"]), \
        int(k["expert_shared_feed_forward_length"])
    nh, nkv, hd = int(k["attention.head_count"]), int(k["attention.head_count_kv"]), int(k["attention.key_length"])
    state, kh, vh = int(k["ssm.state_size"]), int(k["ssm.group_count"]), int(k["ssm.time_step_rank"])
    conv, vdim, interval = int(k["ssm.conv_kernel"]), int(k["ssm.inner_size"]), int(k["full_attention_interval"])
    chan = 2 * state * kh + vdim
    layers = nl - nx
    table = [("token_embd.weight", [n, vocab]), ("output.weight", [n, vocab]), ("output_norm.weight", [n])]
    for layer in range(layers + nx):
        mtp = layer >= layers
        attn = mtp or layer % interval == interval - 1
        b = f"blk.{layer}."
        t = [("ffn_gate_inp.weight", [n, ne]), ("ffn_gate_inp_shexp.weight", [n]), ("ffn_gate_shexp.weight", [n, fs]),
             ("ffn_up_shexp.weight", [n, fs]), ("ffn_down_shexp.weight", [fs, n]), ("ffn_gate_exps.weight", [n, ff, ne]),
             ("ffn_up_exps.weight", [n, ff, ne]), ("ffn_down_exps.weight", [ff, n, ne]), ("attn_norm.weight", [n]),
             ("post_attention_norm.weight", [n])]
        if not attn:
            t += [("attn_qkv.weight", [n, chan]), ("attn_gate.weight", [n, vdim]), ("ssm_out.weight", [vdim, n]),
                  ("ssm_conv1d.weight", [conv, chan]), ("ssm_alpha.weight", [n, vh]), ("ssm_beta.weight", [n, vh]),
                  ("ssm_a", [vh]), ("ssm_dt.bias", [vh]), ("ssm_norm.weight", [state])]
        else:
            t += [("attn_q.weight", [n, 2 * nh * hd]), ("attn_k.weight", [n, nkv * hd]), ("attn_v.weight", [n, nkv * hd]),
                  ("attn_output.weight", [nh * hd, n]), ("attn_q_norm.weight", [hd]), ("attn_k_norm.weight", [hd])]
        if mtp:
            t += [("nextn.eh_proj.weight", [2 * n, n]), ("nextn.enorm.weight", [n]), ("nextn.hnorm.weight", [n]),
                  ("nextn.shared_head_norm.weight", [n])]
        table += [(b + name, shape) for name, shape in t]
    return table, layers, nx


def check_qwen35moe(m: dict) -> dict | None:
    """None when a qwen35moe file's header passes the engine's rules above, else the reason (English and Italian): the
    first problems, the same kind from many layers counted once."""
    q = m.get("q36")
    if not q:
        return None                                   # no header table (a summary of an older scan): file_summaries reads it again
    k = q["keys"]
    for key in Q36_KEYS:
        v = k.get(key)
        if v is None:
            return msg(f"qwen35moe file without {QWEN36_ARCH}.{key}: the engine refuses it (the guard needs all of "
                       f"{len(Q36_KEYS)} keys, nextn_predict_layers too)",
                       f"file qwen35moe senza {QWEN36_ARCH}.{key}: il motore lo rifiuta (servono tutte le "
                       f"{len(Q36_KEYS)} chiavi, anche nextn_predict_layers)")
        if not _isnum(v):
            return msg(f"{QWEN36_ARCH}.{key} is not a number: the engine refuses the file",
                       f"{QWEN36_ARCH}.{key} non è un numero: il motore rifiuta il file")
    nl, nx, interval = int(k["block_count"]), int(k["nextn_predict_layers"]), int(k["full_attention_interval"])
    layers = nl - nx
    n_exp, top_k = int(k["expert_count"]), int(k["expert_used_count"])
    state, kh, vh = int(k["ssm.state_size"]), int(k["ssm.group_count"]), int(k["ssm.time_step_rank"])
    vdim = int(k["ssm.inner_size"])
    nh, nkv, hd = int(k["attention.head_count"]), int(k["attention.head_count_kv"]), int(k["attention.key_length"])
    bad = None
    if nx >= nl:
        bad = ("nextn_predict_layers is not smaller than block_count", "nextn_predict_layers non è minore di block_count")
    elif interval < 2:
        bad = ("full_attention_interval must be at least 2", "full_attention_interval deve essere almeno 2")
    elif (layers <= 0 or int(k["embedding_length"]) <= 0 or nh <= 0 or nkv <= 0 or hd <= 0 or n_exp <= 0 or top_k <= 0
          or top_k > n_exp or int(k["expert_feed_forward_length"]) <= 0 or state <= 0 or kh <= 0 or vh <= 0
          or int(k["ssm.conv_kernel"]) <= 0):
        bad = ("a geometry key is zero or out of range", "una chiave della geometria è zero o fuori intervallo")
    elif int(k["attention.value_length"]) != hd:
        bad = ("attention.key_length differs from attention.value_length",
               "attention.key_length è diverso da attention.value_length")
    elif vdim != state * vh:
        bad = ("ssm.inner_size is not ssm.state_size * ssm.time_step_rank",
               "ssm.inner_size non è ssm.state_size * ssm.time_step_rank")
    elif vh % kh or nh % nkv or layers % interval:
        bad = ("the head, state-group or layer counts do not divide (time_step_rank / group_count, head_count / "
               "head_count_kv, layers / full_attention_interval)",
               "i conteggi di teste, gruppi di stato o strati non si dividono (time_step_rank / group_count, "
               "head_count / head_count_kv, strati / full_attention_interval)")
    elif hd != 256 or state != 128 or int(k["ssm.conv_kernel"]) != 4 or n_exp > 512 or top_k > 15:
        bad = ("a geometry the engine's kernels do not take (head 256, state 128, conv 4, at most 512 experts, top-k at "
               "most 15)", "una geometria che i kernel del motore non prendono (testa 256, stato 128, conv 4, al più 512 "
               "esperti, top-k al più 15)")
    if bad:
        return msg(f"qwen35moe file the engine refuses: {bad[0]}", f"file qwen35moe che il motore rifiuta: {bad[1]}")
    table, layers, nx = q36_layout(k, q.get("vocab") or 248320)
    have = {name: (dims, tid) for name, dims, tid in q["tensors"]}
    fails: dict = {}                                  # the message without its layer number -> [count, first English, first Italian]

    def fail(en: str, it: str) -> None:
        cur = fails.setdefault(re.sub(r"blk\.\d+", "blk.N", en), [0, en, it])
        cur[0] += 1

    def tname(t) -> str:
        return GGML_TYPES.get(t, f"type{t}")

    f32_names = ("attn_norm.weight", "post_attention_norm.weight", "ssm_alpha.weight", "ssm_beta.weight", "ssm_dt.bias",
                 "ssm_a", "ssm_conv1d.weight", "ssm_norm.weight", "attn_q_norm.weight", "attn_k_norm.weight",
                 "ffn_gate_inp.weight", "ffn_gate_inp_shexp.weight", "nextn.enorm.weight", "nextn.hnorm.weight",
                 "nextn.shared_head_norm.weight", "output_norm.weight")
    mat_names = ("attn_qkv.weight", "attn_gate.weight", "ssm_out.weight", "attn_q.weight", "attn_k.weight", "attn_v.weight",
                 "attn_output.weight", "ffn_gate_shexp.weight", "ffn_up_shexp.weight", "ffn_down_shexp.weight",
                 "nextn.eh_proj.weight", "output.weight")
    for name, shape in table:
        if name not in have:
            fail(f"missing tensor {name}", f"manca il tensore {name}")
            continue
        dims, tid = have[name]
        if list(dims) != shape:
            fail(f"{name} is {dims}, the layout wants {shape}", f"{name} è {dims}, il layout vuole {shape}")
            continue
        base = re.sub(r"^blk\.\d+\.", "", name)
        elems = 1
        for d in dims:
            elems *= d
        if base in f32_names and not (tid in Q36_F32_TYPES or (tid == 8 and elems % 32 == 0)):
            fail(f"{name} is {tname(tid)}: the engine reads this tensor only as F32, BF16, F16 or Q8_0",
                 f"{name} è {tname(tid)}: il motore legge questo tensore solo come F32, BF16, F16 o Q8_0")
        elif base in mat_names and tid not in Q36_MAT_TYPES:
            fail(f"{name} is {tname(tid)}: no native matrix kernel for this format",
                 f"{name} è {tname(tid)}: nessun kernel di matrici nativo per questo formato")
        elif name == "token_embd.weight" and (tid not in Q36_EMBD_TYPES or dims[0] % 256):
            fail(f"token_embd is {tname(tid)}: the engine reads rows of i-quants, K-quants, legacy quants and BF16 only",
                 f"token_embd è {tname(tid)}: il motore legge righe solo di i-quant, K-quant, quant legacy e BF16")
    named = {name for name, _ in table}
    for name in have:
        if name not in named:
            fail(f"{name} is not in the qwen35moe layout", f"{name} non è nel layout qwen35moe")
    n_embd, n_ff = int(k["embedding_length"]), int(k["expert_feed_forward_length"])
    for layer in range(layers + nx):
        g, u, d = (have.get(f"blk.{layer}.ffn_{r}_exps.weight") for r in ("gate", "up", "down"))
        if not (g and u and d):
            continue                                  # reported above as missing
        if g[1] != u[1]:
            fail(f"blk.{layer}: gate and up experts differ in format",
                 f"blk.{layer}: gli esperti gate e up hanno formati diversi")
        elif not expert_supported(g[1], d[1], n_embd, n_ff):
            fail(f"blk.{layer}: experts {tname(g[1])}/{tname(d[1])} (gate-up/down): Strata has no GPU kernel for this pair",
                 f"blk.{layer}: esperti {tname(g[1])}/{tname(d[1])} (gate-up/down): Strata non ha il kernel GPU per questa coppia")
    if not fails:
        return None
    shown = list(fails.items())[:Q36_MAX_FAILS]
    cnt = lambda c: f" (x{c})" if c > 1 else ""   # noqa: E731
    more = len(fails) - len(shown)
    en = "; ".join(f"{first}{cnt(c)}" for c, first, _ in (v for _, v in shown))
    it = "; ".join(f"{itx}{cnt(c)}" for c, _, itx in (v for _, v in shown))
    return msg(f"qwen35moe file the engine refuses: {en}" + (f"; and {more} more kind(s) of problem" if more else ""),
               f"file qwen35moe che il motore rifiuta: {it}" + (f"; e altri {more} tipo/i di problema" if more else ""))


# ------------------------------------------------------------------------------------------------ the scan
_memo: dict = {"key": None, "time": 0.0, "listing": None}
_memo_lock = threading.Lock()
MEMO_S = 15.0


def cache_path() -> Path:
    return data_dir() / "models-cache.json"


def invalidate() -> None:
    with _memo_lock:
        _memo.update(key=None, listing=None)


def _load_cache() -> dict:
    try:
        d = json.loads(cache_path().read_text(encoding="utf-8"))
        return d.get("files", {}) if isinstance(d, dict) and d.get("version") == 1 else {}
    except (OSError, ValueError):
        return {}


def walk(folder: str, limit: int = 5000) -> list[str]:
    """Every *.gguf under folder (hidden folders such as .cache skipped), at most `limit`."""
    out, stack = [], [folder]
    while stack and len(out) < limit:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir(follow_symlinks=True):
                    stack.append(e.path)
                elif e.name.lower().endswith(".gguf") and e.is_file(follow_symlinks=True):
                    out.append(e.path)
            except OSError:
                continue
    return sorted(out, key=str.lower)


def file_summaries(paths: list[str], cache: dict, force: bool = False) -> tuple[dict, int]:
    """path -> summary (or {"error": ...}); `cache` is updated in place.  Returns (summaries, headers read)."""
    out, read = {}, 0
    for p in paths:
        try:
            st = os.stat(p)
        except OSError as e:
            out[p] = {"error": str(e), "size": 0}
            continue
        hit = cache.get(p)
        # a summary cached before the sampling defaults were read is read again (once)
        fresh = hit and ("sampling" in hit.get("summary", {}) or "error" in hit.get("summary", {}))
        # a qwen35moe summary cached before check_qwen35moe existed has no tensor table: read again (once)
        if fresh and hit["summary"].get("arch") == QWEN36_ARCH and "q36" not in hit["summary"]:
            fresh = False
        if not force and fresh and hit.get("size") == st.st_size and hit.get("mtime_ns") == st.st_mtime_ns:
            out[p] = hit["summary"]
            continue
        try:
            s = summarize(*read_header(p))
        except (OSError, ValueError, struct.error, IndexError) as e:
            s = {"error": str(e)}
        read += 1
        s["size"] = st.st_size
        cache[p] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "summary": s}
        out[p] = s
    return out, read


def shard_paths(first: str) -> list[str]:
    m = SHARD_RX.match(os.path.basename(first))
    if not m:
        return [first]
    n = int(m.group("n"))
    d = os.path.dirname(first)
    return [os.path.join(d, "%s-%05d-of-%05d.gguf" % (m.group("stem"), i, n)) for i in range(1, n + 1)]


def display_name(first: str) -> str:
    b = os.path.basename(first)
    m = SHARD_RX.match(b)
    return m.group("stem") if m else re.sub(r"\.gguf$", "", b, flags=re.I)


def slug_of(first: str) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9._-]+", "-", display_name(first).lower())).strip("-.") or "model"


def quant_of(first: str, s: dict) -> str:
    m = NAME_QUANT.search(os.path.basename(first))
    if m:
        return m.group(1).upper()
    ft = s.get("file_type")
    return FTYPES.get(ft, f"tipo {ft}") if ft is not None else "?"


def kind_of(path: str, s: dict) -> str:
    if s.get("error"):
        return "unreadable"
    if s.get("type") == "mmproj" or s.get("arch") == "clip" or os.path.basename(path).lower().startswith("mmproj"):
        return "projector"
    if s.get("nextn") and not s.get("ple") and s.get("n_tensors", 0) < 200:   # blk.<n>.nextn.* only (+ the embedding)
        return "drafter"
    return "model"


def merged(paths: list[str], sums: dict) -> dict:
    """A model's shards as one: shard 1's metadata, every shard's tensors (each expert role and the PLE table say
    which shard holds them, 1-based)."""
    first = sums[paths[0]]
    out = {k: v for k, v in first.items() if k not in ("experts", "types", "unknown", "compat_some", "q36")}
    types = collections.Counter()
    experts, unknown, some, q36_tensors = {}, set(), [], []
    out.update(dense_bytes=0, compat=0, ple=None, truncated=False, size=0)
    for i, p in enumerate(paths, 1):
        s = sums.get(p) or {}
        out["size"] += s.get("size", 0)
        if s.get("error"):
            continue
        types.update(s.get("types") or {})
        for layer, roles in (s.get("experts") or {}).items():
            for role, v in roles.items():
                experts.setdefault(layer, {})[role] = {**v, "shard": i}
        unknown |= set(s.get("unknown") or [])
        some += s.get("compat_some") or []
        out["dense_bytes"] += s.get("dense_bytes", 0)
        out["compat"] += s.get("compat", 0)
        out["truncated"] = out["truncated"] or bool(s.get("truncated"))
        if s.get("ple"):
            out["ple"] = {**s["ple"], "shard": i}
        if first.get("q36") and s.get("q36"):
            q36_tensors += s["q36"]["tensors"]
    out.update(types=dict(types.most_common()), experts=experts, unknown=sorted(unknown), compat_some=some[:4])
    if first.get("q36"):
        out["q36"] = {**first["q36"], "tensors": q36_tensors}
    return out


def expert_supported(gu: int, d: int, n_embd: int, n_ff: int) -> bool:
    """iq_kernels.cu native_expert_supported: both formats among the kernels' and whole blocks per row."""
    if gu not in GU_TYPES or d not in D_TYPES:
        return False
    qg = BLOCK_GEOMETRY.get(GGML_TYPES.get(gu, ""), (0, 0))[0]
    qd = BLOCK_GEOMETRY.get(GGML_TYPES.get(d, ""), (0, 0))[0]
    return bool(qg and qd and n_embd % qg == 0 and n_ff % qd == 0 and n_embd % 256 == 0 and (n_ff * n_embd) % 256 == 0)


def expert_formats(m: dict) -> list[tuple[str, str]]:
    """The distinct (gate/up, down) format pairs of the model's expert layers, by count."""
    c = collections.Counter()
    for roles in (m.get("experts") or {}).values():
        g, dn = roles.get("gate"), roles.get("down")
        if g and dn:
            c[(GGML_TYPES.get(g["t"], f"type{g['t']}"), GGML_TYPES.get(dn["t"], f"type{dn['t']}"))] += 1
    return [k for k, _ in c.most_common()]


def check_compatible(m: dict) -> dict | None:
    """None when Strata can run the merged model's tensors, else the reason (English and Italian)."""
    arch = m.get("arch")
    if arch == QWEN36_ARCH:
        return check_qwen35moe(m)
    if arch != QWEN_ARCH:
        return msg(f"different architecture ({arch or 'unknown'}): Strata runs only Qwen3.8-Flash-Next (qwen4exp) and "
                   "Qwen3.6/3.8-35B-A3B (qwen35moe)",
                   f"architettura diversa ({arch or 'sconosciuta'}): Strata esegue solo Qwen3.8-Flash-Next (qwen4exp) e "
                   "Qwen3.6/3.8-35B-A3B (qwen35moe)")
    exps = m.get("experts") or {}
    got = {"block_count": m.get("block_count"), "embedding_length": m.get("embedding_length"),
           "expert_ff": m.get("expert_ff"), "hc": m.get("hc")}
    bad = [f"{k} {got[k]}" for k, v in QWEN_GEOMETRY.items() if got[k] != v]
    if len(exps) != QWEN_GEOMETRY["block_count"] and not bad:
        bad.append(f"{len(exps)} expert layers")
    if bad:
        return msg(f"qwen4exp with another geometry ({', '.join(bad)}): Strata's kernels are written for "
                   "Qwen3.8-Flash-Next (48 layers, 2560 wide, 640-wide experts, 4 hyper-connections)",
                   f"qwen4exp con un'altra geometria ({', '.join(bad)}): i kernel di Strata sono scritti per "
                   "Qwen3.8-Flash-Next (48 strati, larghezza 2560, esperti da 640, 4 hyper-connection)")
    if not m.get("ple"):
        return msg("no n-gram table (per_layer_token_embd): not a complete Qwen3.8-Flash-Next model",
                   "nessuna tabella n-gram (per_layer_token_embd): non è un modello Qwen3.8-Flash-Next completo")
    if m.get("unknown"):
        return msg(f"tensor formats this reader does not know ({', '.join(m['unknown'])})",
                   f"formati di tensore che questo lettore non conosce ({', '.join(m['unknown'])})")
    bad_gu, bad_d = set(), set()
    for layer, roles in exps.items():
        g, u, dn = roles.get("gate"), roles.get("up"), roles.get("down")
        if not (g and u and dn):
            return msg(f"expert layer {layer} is incomplete", f"lo strato di esperti {layer} è incompleto")
        if g["t"] != u["t"]:
            return msg(f"layer {layer}: gate and up experts differ in format",
                       f"strato {layer}: gli esperti gate e up hanno formati diversi")
        n_embd, n_ff = g["dims"][0], g["dims"][1]
        if expert_supported(g["t"], dn["t"], n_embd, n_ff):
            continue
        if not expert_supported(g["t"], 8, n_embd, n_ff):
            bad_gu.add(GGML_TYPES.get(g["t"], f"type{g['t']}"))
        if not expert_supported(8, dn["t"], n_embd, n_ff):
            bad_d.add(GGML_TYPES.get(dn["t"], f"type{dn['t']}"))
    if bad_gu or bad_d:
        what = sorted(bad_gu | bad_d)
        roles_en = " and ".join(x for x in (f"gate/up {', '.join(sorted(bad_gu))}" if bad_gu else "",
                                            f"down {', '.join(sorted(bad_d))}" if bad_d else "") if x)
        roles_it = " e ".join(x for x in (f"gate/up {', '.join(sorted(bad_gu))}" if bad_gu else "",
                                          f"down {', '.join(sorted(bad_d))}" if bad_d else "") if x)
        return msg(f"experts {', '.join(what)} ({roles_en}): Strata has no GPU kernels for this format",
                   f"esperti {', '.join(what)} ({roles_it}): Strata non ha i kernel GPU per questo formato")
    return None


# ------------------------------------------------------------------------------------------------ packs and MTP
def packs_index() -> dict:
    """shard 1 file name -> [(pack dir, layer 0's gate offset or None)] for every finished native pack in packs/."""
    out: dict = {}
    base = ROOT / "packs"
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        ne = d / "native_experts.txt"
        if not ne.is_file() or not (d / "index.txt").is_file():
            continue
        try:
            with open(ne, encoding="utf-8") as fh:
                head = fh.readline()
                first = fh.readline().split()
        except OSError:
            continue
        m = re.search(r"absolute offsets in (.+?\.gguf)", head)
        if not m:
            continue
        gate = int(first[5]) if len(first) >= 8 and first[0] == "0" and first[5].isdigit() else None
        shard = first[8] if len(first) > 8 else ""
        out.setdefault(m.group(1).lower(), []).append((d, gate, shard))
    return out


def find_pack(first: str, m: dict, index: dict) -> Path | None:
    g0 = ((m.get("experts") or {}).get("0") or {}).get("gate")
    for d, gate, shard in index.get(os.path.basename(first).lower(), []):
        if not (d / "tokenizer" / "vocab.json").is_file():
            continue
        if g0 and gate is not None and not shard and g0.get("shard") == 1 and g0["at"] != gate:
            continue                                  # another model of the same file name
        return d
    return None


def mtp_ready(d) -> bool:
    d = Path(d)
    return d.is_dir() and all((d / f).is_file() for f in MTP_FILES)


def registry_path() -> Path:
    return data_dir() / "models.json"


def load_registry() -> dict:
    try:
        d = json.loads(registry_path().read_text(encoding="utf-8"))
        return d.get("models", {}) if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_registry_entry(model_id: str, entry: dict) -> None:
    reg = load_registry()
    reg[norm(model_id)] = {**entry, "file": os.path.basename(model_id), "time": time.time()}
    _write_json(registry_path(), {"version": 1, "models": reg})


def config_hints() -> dict:
    """The run configs next to the engine (strata-*.json): their model (--native) -> (pack, mtp), so a model
    prepared by hand (docs/ORCA.md) finds its MTP runtime."""
    out = {}
    for f in sorted(ROOT.glob("strata-*.json")):
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        a = [str(x) for x in (cfg.get("args") or [])]
        cwd = Path(cfg.get("cwd") or ROOT)
        get = lambda flag: (str(cwd / a[a.index(flag) + 1]) if flag in a[:-1] else None)   # noqa: E731
        native = get("--native")
        if native:
            out.setdefault(norm(native), {"pack": get("--pack"), "mtp": get("--mtp"), "config": f.name})
    return out


def rel(p) -> str:
    """A path inside the engine's folder as the run configs write it (packs/x, mtp/rt-x), others absolute."""
    if p is None:
        return ""
    try:
        return Path(p).resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(p)


def find_mtp(first: str, slug: str, drafter: str | None, reg: dict, hints: dict) -> tuple[str | None, str | None]:
    """(the MTP runtime folder, "own" | "original") for a model: the one its preparation wrote, the one a run config
    uses with it, mtp/rt-<name> when the folder ships its own draft, else the original model's mtp/rt."""
    for src in (reg.get(norm(first)) or {}, hints.get(norm(first)) or {}):
        p = src.get("mtp")
        if p and mtp_ready(ROOT / p if not os.path.isabs(p) else p):
            own = Path(p).name != "rt"
            return rel(ROOT / p if not os.path.isabs(p) else p), "own" if own else "original"
    if drafter and mtp_ready(ROOT / "mtp" / f"rt-{slug}"):
        return f"mtp/rt-{slug}", "own"
    if mtp_ready(ROOT / "mtp" / "rt"):
        return "mtp/rt", "original"
    return None, None


# ------------------------------------------------------------------------------------------------ the listing
def _gib(b) -> float:
    return round((b or 0) / GIB, 2)


def model_record(first: str, members: list[str], sums: dict, folder: str | None, ctx: dict) -> dict:
    found = [p for p in members if os.path.isfile(p)]
    m = merged(found, sums) if found and found[0] == members[0] else {"size": sum(
        (sums.get(p) or {}).get("size", 0) for p in found)}
    s1 = sums.get(members[0]) or {}
    relp = os.path.relpath(os.path.dirname(first), folder) if folder and norm(first).startswith(norm(folder)) else ""
    parts = [x for x in Path(relp).parts if x not in (".", "")] if relp else []
    if parts and parts[0].startswith("models--"):      # the Hugging Face cache: models--<org>--<repo>/snapshots/<rev>
        parts = parts[0][8:].split("--", 1)
    exps = m.get("experts") or {}
    blobs = []
    for roles in exps.values():
        n = (roles.get("gate") or {}).get("dims", [0, 0, 1])
        n_exp = n[2] if len(n) > 2 and n[2] else 1
        blobs.append(sum(r.get("bytes", 0) for r in roles.values()) / n_exp)
    ple = m.get("ple")
    fmts = expert_formats(m)
    rec = {
        "id": first, "file": os.path.basename(first), "name": display_name(first), "title": m.get("name") or "",
        "folder": os.path.dirname(first), "publisher": parts[0] if parts else "", "repo": parts[1] if len(parts) > 1 else "",
        "quant": quant_of(first, s1), "experts_quant": " / ".join(dict.fromkeys(f"{g}/{d}" for g, d in fmts[:2])),
        "arch": m.get("arch") or s1.get("arch"), "license": s1.get("license") or "", "size_bytes": m.get("size", 0), "size_gb": round(m.get("size", 0) / 1e9, 2),
        "sampling": dict(s1.get("sampling") or {}),
        "shards": len(members), "shards_found": len(found), "shard_files": members,
        "n_expert": m.get("expert_count"), "context_length": m.get("context_length"),
        "arena_mib": round(sum(r.get("bytes", 0) for roles in exps.values() for r in roles.values()) / MIB, 1),
        "slot_mib": round(max(blobs) / MIB, 4) if blobs else None,
        "dense_mib": round(m.get("dense_bytes", 0) / MIB, 1),
        "ple": ({"shard": ple.get("shard"), "file": os.path.basename(members[ple["shard"] - 1]), "type": ple["type"],
                 "rows": ple["rows"], "gib": _gib(ple["bytes"])} if ple else None),
        "compat_bf16": bool(m.get("compat")), "compat_tensors": m.get("compat", 0),
        "projectors": ctx["projectors"].get(norm(os.path.dirname(first)), []),
        "drafter": None, "pack": None, "mtp": None, "mtp_kind": None, "notes": [], "steps": [],
        "slug": slug_of(first), "kind": "model", "family": m.get("arch") or s1.get("arch"),
    }
    missing = [os.path.basename(p) for p in members if p not in found]
    reason = None
    if s1.get("error"):
        reason = msg(f"not a readable GGUF: {s1['error']}", f"non è un GGUF leggibile: {s1['error']}")
    elif missing:
        reason = msg(f"{len(missing)} of {len(members)} shards missing ({', '.join(missing[:2])}): wait for the download "
                     "to finish", f"mancano {len(missing)} shard su {len(members)} ({', '.join(missing[:2])}): aspetta "
                     "la fine del download")
    elif any((sums.get(p) or {}).get("error") for p in members):
        reason = msg("a shard is not a readable GGUF", "uno shard non è un GGUF leggibile")
    elif m.get("truncated"):
        reason = msg("the file is shorter than its header says (an interrupted download?)",
                     "il file è più corto di quanto dice la sua intestazione (download interrotto?)")
    else:
        reason = check_compatible(m)
    if reason:
        rec.update(status="incompatible", reason=reason)
        return rec
    if m.get("arch") == QWEN36_ARCH:                   # its own engine path: started from setup's run config, no pack or MTP runtime
        rec.update(status="setup", reason=msg(
            "compatible by its header, not run on a GPU here: it runs with Strata's setup / Avvia (its engine path has its "
            "own run config, strata-qwen36-*.json), not from the Loader",
            "compatibile dall'intestazione, non provato su una GPU qui: si avvia con il setup / Avvia di Strata (il suo "
            "percorso del motore ha una configurazione propria, strata-qwen36-*.json), non dal Loader"),
            status_label=msg("runs with setup", "si avvia con il setup / Avvia"))
        return rec
    drafters = ctx["drafters"].get(norm(os.path.dirname(first)), [])
    rec["drafter"] = drafters[0] if drafters else None
    pack = find_pack(first, m, ctx["packs"])
    reg = ctx["registry"].get(norm(first)) or {}
    if pack is None and reg.get("pack") and (ROOT / reg["pack"] / "native_experts.txt").is_file():
        pack = ROOT / reg["pack"]
    mtp, kind = find_mtp(first, rec["slug"], rec["drafter"], ctx["registry"], ctx["hints"])
    rec.update(pack=rel(pack) if pack else None, mtp=mtp, mtp_kind=kind)
    if ple:
        rec["notes"].append(msg(f"n-gram table in shard {ple['shard']} ({ple['type']}, {_gib(ple['bytes'])} GiB, read "
                                "from the disk)", f"tabella n-gram nello shard {ple['shard']} ({ple['type']}, "
                                f"{_gib(ple['bytes'])} GiB, letta dal disco)"))
    if rec["compat_bf16"]:
        rec["notes"].append(msg(f"{rec['compat_tensors']} small projections are stored quantized: the pack rounds them "
                                "to BF16 (--compat-bf16, docs/ORCA.md)",
                                f"{rec['compat_tensors']} piccole proiezioni sono quantizzate: il pack le arrotonda a "
                                "BF16 (--compat-bf16, docs/ORCA.md)"))
    if kind == "original" and rec["drafter"]:
        rec["notes"].append(msg("uses the original model's MTP draft; the folder's own draft can be prepared",
                                "usa la bozza MTP del modello originale; si può preparare quella propria della cartella"))
    if pack and mtp:
        rec.update(status="ready", reason=None)
    else:
        rec.update(status="prepare", reason=msg("compatible: it needs its pack" + (" and the MTP draft" if not mtp else "")
                                                if not pack else "compatible: it needs the MTP draft runtime",
                                                "compatibile: serve il suo pack" + (" e la bozza MTP" if not mtp else "")
                                                if not pack else "compatibile: serve la bozza MTP"))
        rec["steps"] = [s["id"] for s in plan_steps(rec)["steps"]]
    return rec


def listing(current: str | None = None, force: bool = False, folder: str | None = None) -> dict:
    """The models folder's state and its models, compatible first.  `current` (the run config's --native) is listed
    even when it lies outside the folder.  Remembered for MEMO_S seconds (and until the folder or a pack changes)."""
    folder = folder if folder is not None else models_dir()
    key = (folder, norm(current) if current else None)
    with _memo_lock:
        if not force and _memo["key"] == key and time.time() - _memo["time"] < MEMO_S and _memo["listing"]:
            return _memo["listing"]
    t0 = time.perf_counter()
    out = {"dir": folder, "dir_set": bool(folder), "dir_ok": False, "dir_error": None, "suggestions": suggestions(),
           "models": [], "others": [], "current": current, "scanned": 0, "headers_read": 0,
           "default_model": default_model()}
    paths = []
    if folder:
        ok, err = check_dir(folder)
        out["dir_ok"], out["dir_error"] = bool(ok), err
        if ok:
            paths = walk(ok)
    if current and os.path.isfile(current) and norm(current) not in {norm(p) for p in paths}:
        paths += [p for p in shard_paths(current) if os.path.isfile(p)]
        for d in (os.path.dirname(current),):
            for p in walk(d, 64):
                if norm(p) not in {norm(x) for x in paths}:
                    paths.append(p)
    cache = _load_cache()
    sums, read = file_summaries(paths, cache, force)
    if read or force:
        try:
            keep = {p: cache[p] for p in cache if os.path.exists(p)}
            _write_json(cache_path(), {"version": 1, "files": keep})
        except OSError:
            pass
    groups: dict = {}
    projectors, drafters = collections.defaultdict(list), collections.defaultdict(list)
    others = []
    for p in paths:
        s = sums[p]
        k = kind_of(p, s)
        if k == "projector":
            projectors[norm(os.path.dirname(p))].append(p)
            others.append({"id": p, "file": os.path.basename(p), "folder": os.path.dirname(p), "kind": "projector",
                           "size_gb": round(s.get("size", 0) / 1e9, 2), "status": "incompatible",
                           "reason": msg("vision projector, not a model: attached to the model of its folder",
                                         "vision projector, non un modello: si abbina al modello della sua cartella")})
            continue
        if k == "drafter":
            drafters[norm(os.path.dirname(p))].append(p)
            others.append({"id": p, "file": os.path.basename(p), "folder": os.path.dirname(p), "kind": "drafter",
                           "size_gb": round(s.get("size", 0) / 1e9, 2), "status": "incompatible",
                           "reason": msg("MTP draft layer (drafter), not a model: Prepara uses it for the model of its "
                                         "folder", "bozza MTP (drafter), non un modello: «Prepara» la usa per il "
                                         "modello della sua cartella")})
            continue
        members = shard_paths(p)
        groups.setdefault(norm(members[0]), (members[0], members))
    ctx = {"projectors": projectors, "drafters": drafters, "packs": packs_index(), "registry": load_registry(),
           "hints": config_hints()}
    recs = [model_record(first, members, sums, folder, ctx) for first, members in groups.values()]
    order = {"ready": 0, "prepare": 1, "setup": 2, "incompatible": 3}
    for r in recs:
        r["current"] = bool(current) and norm(r["id"]) == norm(current)
    recs.sort(key=lambda r: (order[r["status"]], not r["current"], r["name"].lower()))
    for o in others:                                  # a projector or drafter whose folder has a model: shown with it
        o["attached"] = any(norm(r["folder"]) == norm(o["folder"]) for r in recs if r["status"] != "incompatible")
    out.update(models=recs, others=others, scanned=len(paths), headers_read=read,
               scan_ms=round((time.perf_counter() - t0) * 1000), counts=dict(collections.Counter(
                   r["status"] for r in recs)))
    with _memo_lock:
        _memo.update(key=key, time=time.time(), listing=out)
    return out


def find(model_id: str, current: str | None = None) -> dict | None:
    if not model_id:
        return None
    want = norm(model_id)
    for r in listing(current).get("models", []):
        if norm(r["id"]) == want:
            return r
    lst = listing(model_id, force=False)              # a model outside the folder: listed through `current`
    return next((r for r in lst.get("models", []) if norm(r["id"]) == want), None)


# ------------------------------------------------------------------------------------------------ figures for the plan
def model_profile(rec: dict, base: dict | None = None) -> dict:
    """The Loader's plan figures for a model that is not the one the engine's log describes: its expert arena, slot
    size, routed pairs and n-gram rows from its header, the dense weights estimated from its tensors (with the BF16
    conversions), the rest (MTP draft, buffers) as measured for OrcaRouter IQ3_XXS; the CPU's time per missed expert
    scaled by the slot size."""
    prof = dict(base or L.DEFAULT_PROFILE)
    src = dict(prof.get("sources") or {k: "default" for k in L.DEFAULT_PROFILE})
    orca_slot = L.DEFAULT_PROFILE["slot_mib"]
    if rec.get("arena_mib"):
        prof["arena_mib"], src["arena_mib"] = float(rec["arena_mib"]), "header"
    if rec.get("slot_mib"):
        prof["miss_us"] = L.DEFAULT_PROFILE["miss_us"] * rec["slot_mib"] / orca_slot
        prof["slot_mib"], src["slot_mib"] = float(rec["slot_mib"]), "header"
    if rec.get("n_expert"):
        prof["expert_pairs"] = int(rec["n_expert"]) * QWEN_GEOMETRY["block_count"]
    if rec.get("ple") and rec["ple"].get("rows"):
        prof["ple_rows"], src["ple_rows"] = int(rec["ple"]["rows"]), "header"
    if rec.get("dense_mib"):
        prof["dense_mib"], src["dense_mib"] = float(rec["dense_mib"]) * DENSE_FIT, "header"
    prof["sources"] = src
    return prof


def engine_settings(rec: dict) -> dict:
    """What the run config needs for a model: --pack, --native, --ple-gguf (two shards or fewer: the engine finds the
    table itself in a larger split, as setup writes it), --mtp, the tokenizer, the served name, the projector."""
    pack = rec.get("pack") or f"packs/{rec['slug']}"
    ple = rec.get("ple") or {}
    ple_path = rec["shard_files"][ple["shard"] - 1] if ple.get("shard") and rec["shards"] <= 2 else None
    return {"pack": pack, "native": rec["id"], "ple_gguf": ple_path, "mtp": rec.get("mtp") or "",
            "tokenizer": str((ROOT / pack / "tokenizer") if not os.path.isabs(pack) else Path(pack) / "tokenizer"),
            "model_name": rec["slug"], "mmproj": (rec.get("projectors") or [""])[0],
            "expert_profile": "data/expert-profile-coder.bin" if (rec.get("n_expert") or 512) <= 256
            else "data/expert-profile.bin"}


def check_files(cfg: dict) -> dict:
    """label -> path of what the run config needs on the disk (Avvia-Strata.ps1 checks them before it starts)."""
    a = [str(x) for x in (cfg.get("args") or [])]
    cwd = Path(cfg.get("cwd") or ROOT)
    get = lambda flag: (str(cwd / a[a.index(flag) + 1]) if flag in a[:-1] else None)   # noqa: E731
    out = {}
    if cfg.get("exe"):
        out["motore"] = str(cwd / cfg["exe"])
    pack = get("--pack")
    if pack:
        out["pack: index.txt"] = str(Path(pack) / "index.txt")
        out["pack: native_experts"] = str(Path(pack) / "native_experts.txt")
    if cfg.get("tokenizer"):
        out["tokenizer"] = str(cwd / cfg["tokenizer"] / "vocab.json")
    native = get("--native")
    if native:
        for i, p in enumerate(shard_paths(native), 1):
            out[f"modello, shard {i}"] = p
    if get("--ple-gguf"):
        out["tabella PLE"] = get("--ple-gguf")
    if get("--expert-profile"):
        out["profilo esperti"] = get("--expert-profile")
    mtp = get("--mtp")
    if mtp:
        for f in MTP_FILES:
            out[f"bozza MTP: {f}"] = str(Path(mtp) / f)
    return out


# ------------------------------------------------------------------------------------------------ preparation
def gguf_py_env() -> dict:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    if not env.get("STRATA_GGUF_PY"):
        for c in [*sorted(ROOT.glob("build*/_deps/strata_llamacpp-src/gguf-py")), ROOT / "third_party/llama.cpp/gguf-py"]:
            if (c / "gguf").is_dir():
                env["STRATA_GGUF_PY"] = str(c)
                break
    return env


def mtp_fetched(d: Path) -> bool:
    """Whether tools/mtp_fetch.py's tensors are all in `d` (sizes from its manifest; nothing is read)."""
    try:
        man = json.loads((d / "mtp-manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    try:
        return bool(man) and all((d / e["file"]).is_file() and (d / e["file"]).stat().st_size == e["bytes"]
                                 for e in man)
    except (KeyError, TypeError, OSError):
        return False


def free_pack_dir(slug: str, first: str) -> str:
    """packs/<slug>, or packs/<slug>-2 ... when that folder already holds another model's pack."""
    for i in range(1, 50):
        name = slug if i == 1 else f"{slug}-{i}"
        d = ROOT / "packs" / name
        ne = d / "native_experts.txt"
        if not d.exists() or not any(d.iterdir()):
            return f"packs/{name}"
        if ne.is_file() and os.path.basename(first).lower() in ne.read_text(encoding="utf-8", errors="replace")[:600].lower():
            return f"packs/{name}"
    return f"packs/{slug}-{int(time.time())}"


def plan_steps(rec: dict) -> dict:
    """The documented preparation of a compatible model (docs/ORCA.md), as commands: the pack (tools/iq_pack.py,
    --compat-bf16 when needed) and the MTP draft runtime (the folder's own draft through tools/mtp_overlay.py, else the
    original model's mtp/rt), with the disk they take."""
    py, tools = sys.executable, ROOT / "tools"
    steps, disk = [], 0
    out = {"pack": rec.get("pack"), "mtp": rec.get("mtp")}
    if not rec.get("pack"):
        pack = free_pack_dir(rec["slug"], rec["id"])
        out["pack"] = pack
        cmd = [py, str(tools / "iq_pack.py"), "--gguf", rec["id"], "--out", str(ROOT / pack)]
        if rec.get("compat_bf16"):
            cmd.append("--compat-bf16")
        steps.append({"id": "pack", "label": msg(f"the pack ({pack})", f"il pack ({pack})"), "cmd": cmd})
        disk += int((rec.get("dense_mib") or 1500) * MIB) + 64 * MIB
    if not rec.get("mtp"):
        src = ROOT / "mtp"
        if not mtp_fetched(src):
            steps.append({"id": "mtp_fetch", "label": msg("the original MTP tensors (~5.5 GB download)",
                                                          "i tensori MTP originali (~5,5 GB da scaricare)"),
                          "cmd": [py, str(tools / "mtp_fetch.py"), "fetch", "--out", str(src)]})
            disk += int(5.6 * GIB)
        if rec.get("drafter"):
            slug = rec["slug"]
            osrc, gg, rt = src / f"{slug}-src", src / f"mtp-{slug}-q2_0.gguf", src / f"rt-{slug}"
            steps += [
                {"id": "mtp_overlay", "label": msg("the model's own MTP draft over the original tensors",
                                                   "la bozza MTP propria del modello sui tensori originali"),
                 "cmd": [py, str(tools / "mtp_overlay.py"), "--src", str(src), "--gguf", rec["drafter"], "--out", str(osrc)]},
                {"id": "mtp_pack", "label": msg("the MTP draft packed (Q2_0 experts)", "la bozza MTP compressa (esperti Q2_0)"),
                 "cmd": [py, str(tools / "mtp_pack.py"), "--src", str(osrc), "--experts", "q2_0", "--out", str(gg)]}]
            disk += int(6.5 * GIB)
        else:
            rt, gg = src / "rt", src / "mtp-q2_0.gguf"
            steps.append({"id": "mtp_pack", "label": msg("the MTP draft packed (Q2_0 experts)",
                                                         "la bozza MTP compressa (esperti Q2_0)"),
                          "cmd": [py, str(tools / "mtp_pack.py"), "--src", str(src), "--experts", "q2_0", "--out", str(gg)]})
            disk += int(0.9 * GIB)
        steps += [
            {"id": "mtp_rt", "label": msg(f"the MTP runtime ({rel(rt)})", f"il runtime MTP ({rel(rt)})"),
             "cmd": [py, str(tools / "mtp_rt.py"), "--gguf", str(gg), "--out", str(rt)]},
            {"id": "draft_vocab", "label": msg("the draft vocabulary", "il vocabolario della bozza"),
             "cmd": [py, "-c", "import shutil, sys; shutil.copyfile(sys.argv[1], sys.argv[2])",
                     str(ROOT / "data" / "draft_vocab.bin"), str(rt / "draft_vocab.bin")]}]
        disk += int(0.9 * GIB)
        out["mtp"] = rel(rt)
    return {"steps": steps, "disk_bytes": disk, "result": out}


def preflight(rec: dict, plan: dict, mem: dict | None = None, disk_free: int | None = None) -> list[dict]:
    """Why a preparation must not start now: the disk the outputs take (plus 2 GiB), and the commit (less than 75% of
    the limit in use, the page file never counted on)."""
    problems = []
    if disk_free is None:
        try:
            disk_free = shutil.disk_usage(ROOT).free
        except OSError:
            disk_free = None
    need = plan["disk_bytes"] + DISK_MARGIN
    if disk_free is not None and disk_free < need:
        problems.append(msg(f"disk: the preparation writes ~{need / GIB:.1f} GiB (with 2 GiB to spare) in {ROOT.drive or ROOT}, "
                            f"{disk_free / GIB:.1f} GiB are free",
                            f"disco: la preparazione scrive ~{need / GIB:.1f} GiB (con 2 GiB di margine) in "
                            f"{ROOT.drive or ROOT}, ne sono liberi {disk_free / GIB:.1f}"))
    if mem is None and os.environ.get("STRATA_LOADER_SNAPSHOT"):   # demos and browser tests: the fixed PC's memory
        try:
            mem = json.loads(Path(os.environ["STRATA_LOADER_SNAPSHOT"]).read_text(encoding="utf-8")).get("mem")
        except (OSError, ValueError):
            mem = None
    mem = L.memory_status() if mem is None else mem
    if mem.get("commit_limit"):
        used = (mem["commit_limit"] - mem["commit_avail"]) / mem["commit_limit"]
        if used >= COMMIT_MAX_FRAC:
            problems.append(msg(f"memory: {used:.0%} of the commit limit is in use; the preparation starts below "
                                f"{COMMIT_MAX_FRAC:.0%} (close programs or unload the model first)",
                                f"memoria: è impegnato il {used:.0%} del limite di commit; la preparazione parte sotto "
                                f"il {COMMIT_MAX_FRAC:.0%} (chiudi programmi o scarica prima il modello)"))
    if rec.get("status") != "prepare":
        problems.append(msg("this model is not one to prepare (ready or not compatible)",
                            "questo modello non è da preparare (è pronto o non è compatibile)"))
    return problems


_job = {"phase": "idle"}
_job_lock = threading.Lock()
LOG_LINES = 400


def job_state() -> dict:
    with _job_lock:
        j = dict(_job)
    j.pop("proc", None)
    j["log"] = list(j.get("log") or [])[-60:]
    return j


def _set(**kw) -> None:
    with _job_lock:
        _job.update(kw, updated=time.time())


def _log(line: str) -> None:
    with _job_lock:
        _job.setdefault("log", collections.deque(maxlen=LOG_LINES)).append(line.rstrip()[:400])
        _job["log_n"] = _job.get("log_n", 0) + 1
        f = _job.get("log_file")
    if f:
        try:
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(line.rstrip() + "\n")
        except OSError:
            pass


def start_prepare(model_id: str, current: str | None = None, mem: dict | None = None,
                  disk_free: int | None = None) -> tuple[int, dict]:
    """POST /loader/models {action: prepare}: checks, then the steps on a thread (one preparation at a time)."""
    with _job_lock:
        if _job.get("phase") == "running":
            return 409, {"error": {"type": "busy", "message": "a preparation is already running",
                                   "message_it": "una preparazione è già in corso"}}
    rec = find(model_id, current)
    if rec is None:
        return 404, {"error": {"type": "not_found", "message": "no such model in the models folder",
                               "message_it": "questo modello non è nella cartella dei modelli"}}
    plan = plan_steps(rec)
    problems = preflight(rec, plan, mem, disk_free)
    if problems:
        return 409, {"error": {"type": "preflight", "message": "; ".join(p["en"] for p in problems),
                               "message_it": "; ".join(p["it"] for p in problems)}, "problems": problems}
    dry = os.environ.get("STRATA_PREPARE_DRY") == "1"
    log_file = data_dir() / f"prepare-{rec['slug']}.log"
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} {rec['id']}\n", encoding="utf-8")
    except OSError:
        log_file = None
    with _job_lock:
        _job.clear()
        _job.update(phase="running", model=rec["id"], name=rec["name"], started=time.time(), finished=None,
                    steps=[{"id": s["id"], "label": s["label"], "state": "todo"} for s in plan["steps"]],
                    step=0, total=len(plan["steps"]), dry=dry, result=plan["result"], cancel=False,
                    log=collections.deque(maxlen=LOG_LINES), log_file=str(log_file) if log_file else None,
                    message=msg("preparing", "preparazione in corso"), updated=time.time())
    threading.Thread(target=_run, args=(rec, plan, dry), daemon=True, name="strata-prepare").start()
    return 202, {"status": "preparing", "steps": [s["id"] for s in plan["steps"]], "dry": dry}


def _step_state(i: int, state: str) -> None:
    with _job_lock:
        steps = [dict(s) for s in _job.get("steps", [])]
        if 0 <= i < len(steps):
            steps[i]["state"] = state
        _job["steps"] = steps


def _run(rec: dict, plan: dict, dry: bool) -> None:
    env = gguf_py_env()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        for i, s in enumerate(plan["steps"]):
            if _job.get("cancel"):
                raise InterruptedError
            _set(step=i + 1, message=s["label"])
            _step_state(i, "now")
            cmd = s["cmd"]
            _log(f"$ {subprocess.list2cmdline(cmd)}")
            if dry:
                cmd = [sys.executable, "-c", "import sys, time; print('dry run:', sys.argv[1]); time.sleep(0.4)", s["id"]]
            proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", creationflags=flags)
            with _job_lock:
                _job["proc"] = proc
            with proc.stdout:
                for line in proc.stdout:
                    _log(line)
            rc = proc.wait()
            with _job_lock:
                _job.pop("proc", None)
            if _job.get("cancel"):
                raise InterruptedError
            if rc != 0:
                _step_state(i, "error")
                raise RuntimeError(f"{s['id']} exited with code {rc}")
            _step_state(i, "done")
        if not dry:
            save_registry_entry(rec["id"], {"pack": plan["result"]["pack"], "mtp": plan["result"]["mtp"],
                                            "compat_bf16": rec.get("compat_bf16", False)})
        invalidate()
        _set(phase="done", finished=time.time(),
             message=msg("prepared: the model is ready" if not dry else "dry run finished (nothing written)",
                         "preparato: il modello è pronto" if not dry else "prova finita (niente scritto)"))
        _log("# done")
    except InterruptedError:
        _set(phase="cancelled", finished=time.time(), message=msg("cancelled", "annullata"))
        _log("# cancelled")
    except Exception as e:  # noqa: BLE001 - said on the page
        _set(phase="error", finished=time.time(), message=msg(f"the preparation stopped: {e}",
                                                               f"la preparazione si è fermata: {e}"))
        _log(f"# error: {e}")


def cancel_prepare() -> tuple[int, dict]:
    with _job_lock:
        if _job.get("phase") != "running":
            return 409, {"error": {"type": "idle", "message": "no preparation is running",
                                   "message_it": "nessuna preparazione in corso"}}
        _job["cancel"] = True
        proc = _job.get("proc")
    if proc is not None and proc.poll() is None:      # the step this job started (its own Popen), nothing by name
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return 202, {"status": "cancelling"}
