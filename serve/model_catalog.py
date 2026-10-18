"""serve/model_catalog.py - the curated catalog of models the page can download, and the download job.

The catalog (serve/model_catalog.json, written by tools/build_model_catalog.py from a survey of the repositories) is a
short, hand-picked list: per model "version" its sizes, each with the repository and the pinned revision, the files
(path, size, SHA-256 from the Hub's LFS pointers), the licence the repository declares and the base model's, a level of
proof ("run": a GPU run is documented; "header": the GGUF header passes the engine's rules, nothing ran it), the RAM it
needs where the docs measure it, and a one-sentence tip and a paragraph in English and Italian.  Nothing here asks the
Hub what exists: a file that is not in the catalog cannot be downloaded.

The download job mirrors serve/models.py's preparation job (job_state / start / cancel, one at a time, a log ring and a
log file).  It writes only under <models folder>/<model>/<size>/ (and the engine's mtp/rt for the ready MTP runtime a
repository ships), and every file is handled the way setup.py's download() and verify_sha256() do:
* `<file>.part` while it downloads (HTTP Range resumes it; a cancel keeps it), `<file>.done` when it is whole and
  its SHA-256 matched the catalog's - the mark holds "sha256 <hex>", the text setup.py's verify_sha256() writes and
  reads, so a later setup run recognises the file;
* a file whose hash is wrong is deleted, not kept;
* a file the models folder already holds under another name (same size and SHA-256: SC117's second shard is ISTA's) is
  hard-linked, never copied (without hard links on that disk it is downloaded);
* a gated repository needs the user's Hugging Face token (HF_TOKEN / HUGGING_FACE_HUB_TOKEN or the Hugging Face CLI's
  token file).  The token is sent only to https://huggingface.co (never to a mirror, never to the CDN it redirects to),
  never logged, never returned by the API and never written to a run config.

Setup is not imported (7,000 lines of installer): HF_ENDPOINT is read the way setup.py's hf_endpoint() reads it.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from serve import loader as L
from serve import models as M

CATALOG_FILE = Path(__file__).with_name("model_catalog.json")
CATALOG_ENV = "STRATA_MODEL_CATALOG"      # a path: another catalog file (a UI check with tiny fake files; same validation)
HF_DEFAULT = "https://huggingface.co"
TOKEN_ORIGINS = {HF_DEFAULT}         # the only origins an Authorization header is sent to (tests replace it)
SHA_RX = re.compile(r"^[0-9a-f]{64}$")
REV_RX = re.compile(r"^[0-9a-f]{40}$")
NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
TOKEN_RX = re.compile(r"^[A-Za-z0-9._~+/=-]{8,512}$")
TESTED = ("run", "header")
ROLES = ("model", "projector", "runtime")
FITS = ("fits", "tight", "too_big", "unknown")
CHUNK = 1 << 20
BACKOFF = (1, 2, 4, 8, 16, 30, 60, 60)       # seconds between retries of one file; the next failure without progress is fatal
IO_TIMEOUT = 60
LOG_LINES = 400
msg = M.msg
_sleep = time.sleep                          # tests replace it


class DownloadError(Exception):
    """A failure to say on the page: .text is the {en, it} message."""

    def __init__(self, text: dict, kind: str = "error"):
        super().__init__(text["en"])
        self.text, self.kind = text, kind


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------------------------------------ the catalog file
_loaded: dict = {}


def load(force: bool = False) -> dict:
    """The catalog (validated once; a file that fails validation is an error, never a half catalog)."""
    if force or not _loaded:
        src = Path(os.environ[CATALOG_ENV]) if os.environ.get(CATALOG_ENV) else CATALOG_FILE
        data = json.loads(src.read_text(encoding="utf-8"))
        problems = validate(data)
        if problems:
            raise ValueError(f"{src.name} is not a valid model catalog: " + "; ".join(problems[:5]))
        _loaded.clear()
        _loaded.update(data)
    return _loaded


def _text_ok(v) -> bool:
    return isinstance(v, dict) and all(isinstance(v.get(k), str) and v[k].strip() for k in ("en", "it"))


def _safe_name(name) -> bool:
    return isinstance(name, str) and bool(NAME_RX.match(name)) and ".." not in name


def validate(data: dict) -> list[str]:
    """Why the catalog is not usable: its schema, sizes, hashes, paths, revisions and texts.  [] when it is."""
    out: list[str] = []
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("entries"), list):
        return ["version 1 with a list of entries"]
    seen = set()
    for e in data["entries"]:
        eid = e.get("id") if isinstance(e, dict) else None
        if not _safe_name(eid) or eid in seen:
            out.append(f"entry id {eid!r}")
            continue
        seen.add(eid)
        w = f"{eid}"
        if e.get("arch") not in ("qwen4exp", "qwen35moe"):
            out.append(f"{w}: arch")
        for k in ("title", "tip", "about"):
            if not _text_ok(e.get(k)):
                out.append(f"{w}: {k} needs en and it")
        if _text_ok(e.get("tip")) and (len(e["tip"]["en"]) > 160 or len(e["tip"]["it"]) > 160):
            out.append(f"{w}: tip longer than 160 characters")
        lic = e.get("licenses") or {}
        for side in ("repo", "base"):
            if not isinstance(lic.get(side), dict) or not lic[side].get("label") or not str(lic[side].get("url", "")).startswith("https://"):
                out.append(f"{w}: licences.{side} needs a label and an https url")
        if not isinstance(e.get("gated"), bool):
            out.append(f"{w}: gated")
        if not isinstance(e.get("variants"), list) or (not e["variants"] and not e.get("setup_only")):
            out.append(f"{w}: variants")
            continue
        if e.get("setup_only") and e["variants"]:
            out.append(f"{w}: a setup-only entry has no variants")
        vseen = set()
        for v in e["variants"]:
            vid = v.get("id") if isinstance(v, dict) else None
            vw = f"{eid}/{vid}"
            if not _safe_name(vid) or vid in vseen:
                out.append(f"{vw}: variant id")
                continue
            vseen.add(vid)
            if not REV_RX.match(str(v.get("revision", ""))):
                out.append(f"{vw}: revision is not a pinned 40-hex commit")
            if v.get("tested") not in TESTED:
                out.append(f"{vw}: tested")
            for k in ("tip", "about"):
                if not _text_ok(v.get(k)):
                    out.append(f"{vw}: {k} needs en and it")
            if _text_ok(v.get("tip")) and (len(v["tip"]["en"]) > 160 or len(v["tip"]["it"]) > 160):
                out.append(f"{vw}: tip longer than 160 characters")
            if not isinstance(v.get("needs_compat_bf16"), bool):
                out.append(f"{vw}: needs_compat_bf16")
            files = v.get("files")
            if not isinstance(files, list) or not files or not any(f.get("role") == "model" for f in files):
                out.append(f"{vw}: files with at least one model file")
                continue
            names = set()
            for f in files:
                p = f.get("path")
                fw = f"{vw}:{p}"
                if not isinstance(f.get("size"), int) or isinstance(f.get("size"), bool) or f["size"] <= 0:
                    out.append(f"{fw}: size")
                if not SHA_RX.match(str(f.get("sha256", ""))):
                    out.append(f"{fw}: sha256")
                if f.get("role") not in ROLES:
                    out.append(f"{fw}: role")
                if not isinstance(p, str) or not p or p.startswith(("/", "\\")) or ":" in p or "\\" in p \
                        or any(part in ("", ".", "..") for part in p.split("/")):
                    out.append(f"{fw}: path")
                    continue
                if f.get("revision") is not None and not REV_RX.match(str(f["revision"])):
                    out.append(f"{fw}: revision")
                dest = f.get("dest")
                if dest is None:
                    name = p.rsplit("/", 1)[-1]
                    if not _safe_name(name):
                        out.append(f"{fw}: file name")
                    key = ("variant", name)
                elif dest.get("base") == "engine" and re.fullmatch(r"mtp/rt/(dense\.bin|dense\.txt|draft_vocab\.bin|experts\.bin)",
                                                                 str(dest.get("path"))):
                    key = ("engine", dest["path"])
                    if f.get("role") != "runtime":
                        out.append(f"{fw}: only the MTP runtime goes to the engine")
                else:
                    out.append(f"{fw}: dest")
                    continue
                if key in names:
                    out.append(f"{fw}: two files with the same destination")
                names.add(key)
            if sum(f["size"] for f in files if isinstance(f.get("size"), int)) != v.get("total_bytes"):
                out.append(f"{vw}: total_bytes")
            if sum(f["size"] for f in files if f.get("role") == "model" and isinstance(f.get("size"), int)) != v.get("model_bytes"):
                out.append(f"{vw}: model_bytes")
            ram = v.get("ram")
            if not isinstance(ram, dict) or not (ram.get("gb") is None or isinstance(ram["gb"], (int, float))):
                out.append(f"{vw}: ram")
        if e.get("setup_only") and not (isinstance(e["setup_only"], dict) and e["setup_only"].get("command")):
            out.append(f"{w}: setup_only needs a command")
    return out


def match_model(rec: dict) -> dict | None:
    """The catalog size a scanned model (a serve/models.py record) is, as {"id", "variant"}, or None.  First by where it lies:
    a download puts it in <models folder>/<model id>/<size>/ (the record's `publisher` and `repo` are those two folder names);
    else by its first file's name (a file fetched by hand or by setup)."""
    cat = load()
    pub, repo = rec.get("publisher"), rec.get("repo")
    e = next((x for x in cat["entries"] if x["id"] == pub), None)
    if e and repo and any(v["id"] == repo for v in e["variants"]):
        return {"id": e["id"], "variant": repo}
    first = str(rec.get("file") or "").lower()
    for x in cat["entries"]:
        for v in x["variants"]:
            for f in v["files"]:
                if f["role"] == "model" and f["path"].rsplit("/", 1)[-1].lower() == first:
                    return {"id": x["id"], "variant": v["id"]}
    return None


def entry_of(entry_id) -> dict | None:
    return next((e for e in load()["entries"] if e["id"] == entry_id), None)


def variant_of(entry: dict, variant_id) -> dict | None:
    return next((v for v in entry["variants"] if v["id"] == variant_id), None)


# ------------------------------------------------------------------------------------------------ Hugging Face access
def hf_endpoint() -> str:
    """setup.py's hf_endpoint(): HF_ENDPOINT (a mirror), else huggingface.co."""
    return (os.environ.get("HF_ENDPOINT") or "").strip().rstrip("/") or HF_DEFAULT


def hf_token() -> str | None:
    """The user's Hugging Face token: HF_TOKEN, HUGGING_FACE_HUB_TOKEN, else the Hugging Face CLI's token file (HF_TOKEN_PATH,
    $HF_HOME/token, ~/.cache/huggingface/token).  A value that is not a plain token is ignored.  Never logged or returned."""
    cands = [os.environ.get("HF_TOKEN"), os.environ.get("HUGGING_FACE_HUB_TOKEN")]
    files = [os.environ.get("HF_TOKEN_PATH")]
    if os.environ.get("HF_HOME"):
        files.append(os.path.join(os.environ["HF_HOME"], "token"))
    files.append(os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "token"))
    for f in files:
        if f and not any(cands):
            try:
                cands.append(Path(f).read_text(encoding="utf-8").strip())
            except OSError:
                pass
    for c in cands:
        c = (c or "").strip()
        if TOKEN_RX.match(c):
            return c
    return None


def _origin(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower()


class _HostBoundRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect keeps the Authorization header only for an origin that may have it (the Hub itself); the CDN a file
    redirects to, a mirror, any other host gets none."""

    def redirect_request(self, req, fp, code, msg_, headers, newurl):
        new = super().redirect_request(req, fp, code, msg_, headers, newurl)
        if new is not None and _origin(newurl) not in TOKEN_ORIGINS:
            for h in (new.headers, new.unredirected_hdrs):
                for k in [k for k in h if k.lower() == "authorization"]:
                    del h[k]
        return new


def _opener():
    return urllib.request.build_opener(_HostBoundRedirect())


def file_url(variant: dict, f: dict) -> str:
    repo = f.get("repo") or variant["repo"]
    rev = f.get("revision") or variant["revision"]
    return f"{hf_endpoint()}/{repo}/resolve/{rev}/{urllib.parse.quote(f['path'], safe='/')}"


def availability(entry: dict) -> tuple[bool, dict | None]:
    """(can it be downloaded now, why not): a gated repository needs the user's token, and the token goes to huggingface.co only."""
    if entry.get("setup_only"):
        return False, msg("this one is installed with setup (it needs a run config that only setup writes)",
                          "questo si installa con il setup (serve una configurazione di avvio che scrive solo il setup)")
    if not entry.get("gated"):
        return True, None
    if hf_endpoint() not in TOKEN_ORIGINS:
        return False, msg("this repository is gated and your Hugging Face token is sent to huggingface.co only, not to the "
                          "mirror HF_ENDPOINT points to",
                          "questo repository è ad accesso controllato e il tuo token Hugging Face va solo a huggingface.co, "
                          "non al mirror a cui punta HF_ENDPOINT")
    if hf_token() is None:
        url = entry["url"]
        return False, msg(f"this repository is gated: accept its terms at {url} while signed in, then set HF_TOKEN to your "
                          "Hugging Face token (or sign in with the Hugging Face CLI)",
                          f"questo repository è ad accesso controllato: accetta i suoi termini su {url} dopo aver fatto "
                          "l'accesso, poi imposta HF_TOKEN con il tuo token Hugging Face (oppure accedi con la CLI di Hugging Face)")
    return True, None


# ------------------------------------------------------------------------------------------------ this PC, the folder
def pc_info() -> dict:
    """The PC as the fit rule sees it: RAM (GiB, as setup counts), the largest card's VRAM (GiB), the models folder's free disk."""
    mem = {}
    try:
        mem = L.memory_status() or {}
    except Exception:  # noqa: BLE001 - no figure: "unknown"
        pass
    vram = None
    try:
        from serve import hardware   # noqa: PLC0415
        cards = [g.get("vram_total_mib") for g in (hardware.gpus() or []) if g.get("vram_total_mib")]
        vram = round(max(cards) / 1024, 1) if cards else None
    except Exception:  # noqa: BLE001
        pass
    folder = M.models_dir()
    free = None
    if folder:
        try:
            free = round(shutil.disk_usage(folder).free / 2**30, 1)
        except OSError:
            free = None
    return {"ram_gb": round(mem["total_phys"] / 2**30, 1) if mem.get("total_phys") else None, "vram_gb": vram,
            "disk_free_gb": free}


def fits(variant: dict, pc: dict) -> dict:
    """Informational, never blocking: "fits" (the RAM the docs say it needs), "tight" (below that, but at or above the least RAM
    the docs say it runs on - slower, the experts read from the SSD - and the card that goes with it), "too_big", or
    "unknown" (no figure for this PC, or the docs measure none for this size)."""
    ram, vram, d = pc.get("ram_gb"), pc.get("vram_gb"), variant.get("ram") or {}
    need = d.get("gb")
    if need is None:
        return {"status": "unknown", "reason": msg("no RAM measurement for this size in the docs", "nessuna misura di RAM per questa misura nella documentazione")}
    if ram is None:
        return {"status": "unknown", "reason": msg("this PC's RAM could not be read", "non si riesce a leggere la RAM di questo PC")}
    if ram >= need:
        return {"status": "fits", "reason": msg(f"needs about {need} GB of RAM; this PC has {ram:.0f} GB",
                                                f"servono circa {need} GB di RAM; questo PC ne ha {ram:.0f}")}
    lo, lo_v = d.get("min_gb"), d.get("min_vram_gb")
    if lo and ram >= lo and (not lo_v or (vram is not None and vram >= lo_v)):
        extra_en = f" with a {lo_v} GB card" if lo_v else ""
        extra_it = f" con una scheda da {lo_v} GB" if lo_v else ""
        return {"status": "tight", "reason": msg(
            f"needs about {need} GB of RAM; this PC has {ram:.0f} GB. It is documented to run on {lo} GB{extra_en}, slower: "
            "the experts are read from the SSD",
            f"servono circa {need} GB di RAM; questo PC ne ha {ram:.0f}. È documentato che parte con {lo} GB{extra_it}, più "
            "lento: gli esperti si leggono dall'SSD")}
    return {"status": "too_big", "reason": msg(f"needs about {need} GB of RAM; this PC has {ram:.0f} GB",
                                               f"servono circa {need} GB di RAM; questo PC ne ha {ram:.0f}")}


def variant_dir(folder: str | Path, entry: dict, variant: dict) -> Path:
    return Path(folder) / entry["id"] / variant["id"]


def dest_of(f: dict, vdir: Path, folder=None) -> tuple[Path, Path]:
    """(the file's destination, the folder it must stay inside): the size's folder (inside the models folder), or the engine's
    mtp/rt for the runtime."""
    d = f.get("dest")
    if d and d.get("base") == "engine":
        return M.ROOT / d["path"], M.ROOT / "mtp" / "rt"
    return vdir / f["path"].rsplit("/", 1)[-1], Path(folder) if folder else vdir


def _mark_sha(p: Path) -> str | None:
    """The SHA-256 a file's finish mark records (setup.py's verify_sha256 writes "sha256 <hex>"), or None."""
    try:
        m = re.search(r"sha256 ([0-9a-f]{64})", p.with_name(p.name + ".done").read_text(encoding="utf-8", errors="replace"))
        return m.group(1) if m else None
    except OSError:
        return None


def file_state(f: dict, dest: Path) -> dict:
    """One file on the disk: "complete" (whole, with a finish mark; `verified` when the mark holds this file's SHA-256),
    "partial" (a .part, or a file of the wrong size or without a mark) or "missing"."""
    size = f["size"]
    done = dest.with_name(dest.name + ".done").exists()
    try:
        have = dest.stat().st_size if dest.is_file() else None
    except OSError:
        have = None
    if have == size and done:
        return {"state": "complete", "bytes": size, "verified": _mark_sha(dest) == f["sha256"]}
    part = dest.with_name(dest.name + ".part")
    try:
        pb = part.stat().st_size if part.is_file() else 0
    except OSError:
        pb = 0
    if have is not None:
        return {"state": "partial", "bytes": have if have <= size else 0, "verified": False}
    if pb:
        return {"state": "partial", "bytes": min(pb, size), "verified": False}
    return {"state": "missing", "bytes": 0, "verified": False}


def local_state(entry: dict, variant: dict, folder: str | None) -> dict:
    """Which files of a size are on the disk and whole.  The MTP runtime counts as present when the engine already has a
    complete mtp/rt (then it is not downloaded)."""
    rt_ready = M.mtp_ready(M.ROOT / "mtp" / "rt")
    vdir = variant_dir(folder, entry, variant) if folder else None
    files, present = [], 0
    for f in variant["files"]:
        runtime = f["role"] == "runtime"
        if runtime and rt_ready:
            st = {"state": "complete", "bytes": f["size"], "verified": False, "already_in_engine": True}
        elif vdir is None and not runtime:
            st = {"state": "missing", "bytes": 0, "verified": False}
        else:
            st = file_state(f, dest_of(f, vdir)[0])
        files.append({"name": f["path"].rsplit("/", 1)[-1], "role": f["role"], "size": f["size"], **st})
        present += st["bytes"]
    complete = all(x["state"] == "complete" for x in files if x["role"] != "runtime") and \
        all(x["state"] == "complete" for x in files if x["role"] == "runtime") if folder else False
    return {"dir": str(vdir) if vdir else None, "files": files, "complete": complete, "bytes_present": present,
            "bytes_total": variant["total_bytes"]}


def view(pc: dict | None = None) -> dict:
    """GET /loader/catalog: the entries with, per size, what is on the disk, whether it fits this PC and whether it can be
    downloaded now.  Both languages everywhere (the other endpoints do the same)."""
    cat = load()
    pc = pc if pc is not None else pc_info()
    folder = M.models_dir()
    token = hf_token() is not None
    out = []
    for e in cat["entries"]:
        ok, why = availability(e)
        vs = []
        for v in e["variants"]:
            vs.append({
                "id": v["id"], "quant": v["quant"], "tip": v["tip"], "about": v["about"], "tested": v["tested"],
                "revision": v["revision"], "model_bytes": v["model_bytes"], "total_bytes": v["total_bytes"],
                "needs_compat_bf16": v["needs_compat_bf16"], "compat_tensors": v["compat_tensors"],
                "experts_gib": v.get("experts_gib"), "bits_per_weight": v.get("bits_per_weight"), "ram": v["ram"],
                "files": [{"name": f["path"].rsplit("/", 1)[-1], "role": f["role"], "size": f["size"], "sha256": f["sha256"]}
                          for f in v["files"]],
                "local": local_state(e, v, folder), "fits": fits(v, pc), "available": ok, "unavailable_reason": why,
                "gated": e["gated"]})
        out.append({k: e[k] for k in ("id", "arch", "kind", "title", "by", "repo", "url", "tip", "about", "licenses", "gated")}
                   | {"gated_kind": e.get("gated_kind"), "setup_only": e.get("setup_only"), "available": ok,
                      "unavailable_reason": why, "variants": vs})
    return {"version": cat["version"], "models_dir": folder, "models_dir_set": bool(folder), "hf_token": token, "pc": pc,
            "entries": out, "job": job_state()}


# ------------------------------------------------------------------------------------------------ the job
_job: dict = {"phase": "idle"}
_job_lock = threading.Lock()
_cancel = threading.Event()


def job_state() -> dict:
    with _job_lock:
        j = dict(_job)
    for k in ("cancel_event", "on_done"):
        j.pop(k, None)
    j["log"] = list(j.get("log") or [])[-60:]
    return j


def _set(**kw) -> None:
    with _job_lock:
        _job.update(kw, updated=time.time())


def _log(line: str) -> None:
    with _job_lock:
        _job.setdefault("log", collections.deque(maxlen=LOG_LINES)).append(line.rstrip()[:400])
        f = _job.get("log_file")
    if f:
        try:
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(line.rstrip() + "\n")
        except OSError:
            pass


def _step(i: int, **kw) -> None:
    with _job_lock:
        steps = [dict(s) for s in _job.get("steps", [])]
        if 0 <= i < len(steps):
            steps[i].update(kw)
        _job["steps"] = steps
        _job["updated"] = time.time()


def _same_drive(a, b) -> bool:
    try:
        if os.name == "nt":
            return os.path.splitdrive(os.path.abspath(a))[0].lower() == os.path.splitdrive(os.path.abspath(b))[0].lower()
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _inside(path: Path, root: Path) -> bool:
    """path (existing or not) lies inside root once symbolic links are resolved: the check before any file is written."""
    try:
        p, r = os.path.realpath(path), os.path.realpath(root)
        return os.path.commonpath([p, r]) == r
    except ValueError:
        return False


def _candidates(folder: str, size: int, skip: Path) -> list[Path]:
    """Files of the models folder with exactly this size (another size's folder, another model's): link candidates."""
    out = []
    for p in M.walk(folder, 20000):
        try:
            if os.path.getsize(p) == size and os.path.normcase(os.path.abspath(p)) != os.path.normcase(os.path.abspath(skip)):
                out.append(Path(p))
        except OSError:
            continue
    return out


def plan_of(entry: dict, variant: dict, folder: str) -> dict:
    """What the download does: per file its destination, the work (done / hash / link? / download) and the bytes still to fetch."""
    vdir = variant_dir(folder, entry, variant)
    rt_ready = M.mtp_ready(M.ROOT / "mtp" / "rt")
    rt_dir = M.ROOT / "mtp" / "rt"
    rt_partial = (not rt_ready) and any((rt_dir / n).exists() for n in M.MTP_FILES + ("dense.txt",))
    files, problems = [], []
    for f in variant["files"]:
        dest, root = dest_of(f, vdir, folder)
        item = {"file": f, "dest": dest, "root": root, "name": dest.name, "size": f["size"], "role": f["role"]}
        if f["role"] == "runtime":
            if rt_ready:
                item["work"] = "skip"
                item["why"] = msg("the engine already has a complete MTP runtime (mtp/rt)", "il motore ha già un runtime MTP completo (mtp/rt)")
            elif rt_partial:
                item["work"] = "skip"
                item["why"] = msg("mtp/rt exists but is incomplete: left as it is (Prepare builds it)",
                                  "mtp/rt esiste ma è incompleto: lasciato com'è («Prepara» lo costruisce)")
        st = file_state(f, dest)
        item.setdefault("work", "done" if st["state"] == "complete" and st["verified"] else "download")
        item["state"] = st
        if item["work"] == "download":
            part = dest.with_name(dest.name + ".part")
            try:
                have = part.stat().st_size if part.is_file() else 0
            except OSError:
                have = 0
            item["remaining"] = max(0, f["size"] - (have if have <= f["size"] else 0))
            if st["state"] == "complete":                  # whole, mark without this file's hash: hashed, not fetched
                item["remaining"] = 0
                item["work"] = "hash"
            elif st["state"] == "partial" and dest.is_file():
                item["remaining"] = f["size"]              # a file of the wrong size or without a mark is replaced
        else:
            item["remaining"] = 0
        files.append(item)
    for it in files:
        if it["work"] == "download" and it["role"] != "runtime" and it["remaining"] and _candidates(folder, it["size"], it["dest"]):
            it["maybe_link"] = True
    return {"vdir": vdir, "files": files, "problems": problems}


def preflight(plan: dict, folder: str, disk_free: dict | None = None) -> list[dict]:
    """Why the download must not start now: the disk (what is still to fetch plus 2 GiB, in the models folder; the runtime in
    the engine's folder).  A file the folder holds a same-size twin of is not counted (it is linked if the hash agrees; the
    download of each file checks its space again)."""
    problems = []
    need_models = sum(i["remaining"] for i in plan["files"] if i["role"] != "runtime" and not i.get("maybe_link"))
    need_rt = sum(i["remaining"] for i in plan["files"] if i["role"] == "runtime")
    free_m = (disk_free or {}).get("models")
    free_r = (disk_free or {}).get("engine")
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        if free_m is None:
            free_m = shutil.disk_usage(folder).free
        if free_r is None:
            free_r = shutil.disk_usage(M.ROOT).free
    except OSError:
        pass
    same = _same_drive(folder, M.ROOT)
    checks = [(folder, free_m, need_models + (need_rt if same else 0))]
    if not same and need_rt:
        checks.append((str(M.ROOT), free_r, need_rt))
    for where, free, need in checks:
        if free is not None and need and free < need + M.DISK_MARGIN:
            problems.append(msg(
                f"disk: {need / M.GIB:.1f} GiB still to download (with 2 GiB to spare) in {where}, {free / M.GIB:.1f} GiB are free",
                f"disco: restano da scaricare {need / M.GIB:.1f} GiB (con 2 GiB di margine) in {where}, ne sono liberi {free / M.GIB:.1f}"))
    return problems


def start(entry_id, variant_id, *, disk_free: dict | None = None, on_done=None) -> tuple[int, dict]:
    """POST /loader/download {action: start}: checks, then the files on a thread (one download at a time)."""
    with _job_lock:
        if _job.get("phase") == "running":
            return 409, {"error": {"type": "busy", "message": "a download is already running", "message_it": "un download è già in corso"}}
    entry = entry_of(entry_id) if isinstance(entry_id, str) else None
    variant = variant_of(entry, variant_id) if entry and isinstance(variant_id, str) else None
    if entry is None or (variant is None and not entry.get("setup_only")):
        return 404, {"error": {"type": "not_found", "message": "no such model or size in the catalog", "message_it": "nessun modello o misura così nel catalogo"}}
    ok, why = availability(entry)
    if entry.get("setup_only"):
        return 409, {"error": {"type": "setup_only", "message": why["en"], "message_it": why["it"]}, "setup_only": entry["setup_only"]}
    if not ok:
        return 403, {"error": {"type": "gated", "message": why["en"], "message_it": why["it"]}}
    folder = M.models_dir()
    if not folder:
        return 400, {"error": {"type": "no_models_dir", "message": "choose the models folder first", "message_it": "scegli prima la cartella dei modelli"}}
    ck, err = M.check_dir(folder)
    if err:
        return 400, {"error": {"type": "no_models_dir", "message": err["en"], "message_it": err["it"]}}
    plan = plan_of(entry, variant, ck)
    problems = plan["problems"] + preflight(plan, ck, disk_free)
    if problems:
        return 409, {"error": {"type": "preflight", "message": "; ".join(p["en"] for p in problems),
                               "message_it": "; ".join(p["it"] for p in problems)}, "problems": problems}
    log_file = M.data_dir() / f"download-{entry['id']}-{variant['id']}.log"
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} {entry['id']}/{variant['id']} -> {plan['vdir']}\n", encoding="utf-8")
    except OSError:
        log_file = None
    total = sum(i["size"] for i in plan["files"] if i["work"] != "skip")
    with _job_lock:
        if _job.get("phase") == "running":
            return 409, {"error": {"type": "busy", "message": "a download is already running", "message_it": "un download è già in corso"}}
        _cancel.clear()
        _job.clear()
        _job.update(
            phase="running", id=entry["id"], variant=variant["id"], name=f"{entry['title']['en']} {variant['quant']}",
            started=time.time(), finished=None, dir=str(plan["vdir"]), cancel=False, bytes_total=total, bytes_done=0,
            files_total=sum(1 for i in plan["files"] if i["work"] != "skip"), files_done=0, speed_bps=0.0, eta_s=None,
            current=None,
            steps=[{"id": i["name"], "role": i["role"], "size": i["size"], "state": "skipped" if i["work"] == "skip" else "todo",
                    "bytes": 0, "action": i["work"], "label": msg(i["name"], i["name"])} for i in plan["files"]],
            step=0, total=len(plan["files"]), log=collections.deque(maxlen=LOG_LINES),
            log_file=str(log_file) if log_file else None, message=msg("downloading", "download in corso"), updated=time.time())
    threading.Thread(target=_run, args=(entry, variant, ck, plan, on_done), daemon=True, name="strata-catalog-download").start()
    return 202, {"status": "downloading", "files": len(plan["files"]), "bytes": sum(i["remaining"] for i in plan["files"])}


def cancel() -> tuple[int, dict]:
    with _job_lock:
        if _job.get("phase") != "running":
            return 409, {"error": {"type": "idle", "message": "no download is running", "message_it": "nessun download in corso"}}
        _job["cancel"] = True
    _cancel.set()
    return 202, {"status": "cancelling"}


# ------------------------------------------------------------------------------------------------ doing the files
class _Progress:
    """The job's byte counter: a finished file adds its size, a file in flight adds what it has so far; speed over a window."""

    def __init__(self):
        self.base = 0                         # bytes of the files finished or skipped so far
        self.cur = 0
        self.win = collections.deque(maxlen=64)
        self.last_emit = 0.0

    def emit(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last_emit < 0.2:
            return
        self.last_emit = now
        done = self.base + self.cur
        self.win.append((now, done))
        while len(self.win) > 2 and now - self.win[0][0] > 6.0:
            self.win.popleft()
        bps = 0.0
        if len(self.win) >= 2 and self.win[-1][0] > self.win[0][0]:
            bps = max(0.0, (self.win[-1][1] - self.win[0][1]) / (self.win[-1][0] - self.win[0][0]))
        with _job_lock:
            left = _job.get("bytes_total", 0) - done
            _job.update(bytes_done=done, speed_bps=bps, eta_s=round(left / bps) if bps > 1 and left > 0 else None, updated=now)


def sha256_of(path: Path, progress=None) -> str:
    """The file's SHA-256, cancellable (a cancel raises Cancelled between two reads)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if _cancel.is_set():
                raise Cancelled
            b = fh.read(CHUNK * 16)
            if not b:
                break
            h.update(b)
            if progress:
                progress(len(b))
    return h.hexdigest()


def _mark(dest: Path, sha: str) -> None:
    dest.with_name(dest.name + ".done").write_text(f"sha256 {sha}", encoding="utf-8")


def _drop(dest: Path) -> None:
    dest.unlink(missing_ok=True)
    dest.with_name(dest.name + ".done").unlink(missing_ok=True)


def _http_error(e: urllib.error.HTTPError, entry: dict, name: str) -> DownloadError | None:
    """The message for an HTTP status that retrying does not help; None for one that may pass (rate limit, server error)."""
    if e.code in (401, 403):
        return DownloadError(msg(f"{name}: the Hub refused the request ({e.code}). A gated repository needs your Hugging Face "
                                 f"token and the terms accepted on {entry['url']} while signed in; then try again",
                                 f"{name}: l'Hub ha rifiutato la richiesta ({e.code}). Un repository ad accesso controllato "
                                 f"vuole il tuo token Hugging Face e i termini accettati su {entry['url']} dopo l'accesso; poi "
                                 "riprova"), "gated")
    if e.code in (404, 410):
        return DownloadError(msg(f"{name} is not at the pinned revision any more ({e.code})", f"{name} non è più alla revisione fissata ({e.code})"), "missing")
    if e.code in (408, 425, 429) or e.code >= 500:
        return None
    return DownloadError(msg(f"{name}: HTTP {e.code}", f"{name}: HTTP {e.code}"))


def fetch(url: str, part: Path, size: int, entry: dict, name: str, token: str | None, pr: _Progress, opener=None) -> None:
    """Download `url` into `part` (resuming it with a Range request) until it holds `size` bytes.  Retries with a growing wait
    while it makes no progress; a cancel returns control at the next read and keeps the .part."""
    opener = opener or _opener()
    have = part.stat().st_size if part.is_file() else 0
    if have > size:
        part.unlink()
        have = 0
    stalls = 0
    pr.cur = have
    pr.emit(True)
    while have < size:
        if _cancel.is_set():
            raise Cancelled
        headers = {"User-Agent": "strata-model-catalog", "Range": f"bytes={have}-", "Accept-Encoding": "identity"}
        if token and _origin(url) in TOKEN_ORIGINS:
            headers["Authorization"] = f"Bearer {token}"
        before = have
        try:
            with opener.open(urllib.request.Request(url, headers=headers), timeout=IO_TIMEOUT) as r:
                status = r.status
                if status == 206:
                    m = re.match(r"bytes (\d+)-", r.headers.get("Content-Range", ""))
                    if not m or int(m.group(1)) != have:
                        raise OSError("the server answered another range than asked")
                    mode = "ab"
                elif status == 200:
                    have, mode = 0, "wb"                  # the server ignored the range: start over
                else:
                    raise OSError(f"HTTP {status}")
                with open(part, mode) as out:
                    while True:
                        if _cancel.is_set():
                            raise Cancelled
                        b = r.read(CHUNK)
                        if not b:
                            break
                        if have + len(b) > size:
                            raise DownloadError(msg(f"{name}: the server sent more than the {size:,} bytes the catalog says",
                                                    f"{name}: il server ha mandato più dei {size:,} byte del catalogo"))
                        out.write(b)
                        have += len(b)
                        pr.cur = have
                        pr.emit()
        except Cancelled:
            raise
        except DownloadError:
            part.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as e:
            if e.code == 416 and have >= size:
                break
            if e.code == 416:                              # nothing at that offset: start the file again
                part.unlink(missing_ok=True)
                have = 0
                pr.cur = 0
            else:
                fatal = _http_error(e, entry, name)
                if fatal:
                    raise fatal from None
        except (OSError, urllib.error.URLError, TimeoutError, ConnectionError) as e:
            _log(f"# {name}: {type(e).__name__}: {e}"[:300])
        pr.cur = have
        pr.emit(True)
        if have < size:
            stalls = 0 if have > before else stalls + 1
            if stalls >= len(BACKOFF):
                raise DownloadError(msg(f"{name}: the download stopped at {have:,} of {size:,} bytes and did not go on after "
                                        f"{len(BACKOFF)} tries; it resumes where it stopped when you start it again",
                                        f"{name}: il download si è fermato a {have:,} di {size:,} byte e non è ripartito dopo "
                                        f"{len(BACKOFF)} tentativi; riprende da dove si è fermato quando lo riavvii"))
            wait = BACKOFF[min(stalls, len(BACKOFF) - 1)]
            _log(f"# {name}: {have:,} of {size:,} bytes; trying again in {wait} s")
            end = time.time() + wait
            while time.time() < end:
                if _cancel.is_set():
                    raise Cancelled
                _sleep(min(0.5, max(0.0, end - time.time())))
    if part.stat().st_size != size:
        raise DownloadError(msg(f"{name}: {part.stat().st_size:,} bytes on the disk, the catalog says {size:,}",
                                f"{name}: {part.stat().st_size:,} byte sul disco, il catalogo dice {size:,}"))


def _hash_step(i: int, dest: Path, size: int, pr: _Progress, label_en: str, label_it: str) -> str:
    _set(current={"file": dest.name, "phase": "hash", "bytes": 0, "size": size})
    _step(i, state="now", label=msg(label_en, label_it))
    seen = [0]

    def prog(n: int) -> None:
        seen[0] += n
        _set(current={"file": dest.name, "phase": "hash", "bytes": seen[0], "size": size})
    return sha256_of(dest, prog)


def _do_file(i: int, it: dict, entry: dict, variant: dict, folder: str, pr: _Progress) -> None:
    f, dest, size, sha, name = it["file"], it["dest"], it["size"], it["file"]["sha256"], it["name"]
    if not _inside(dest.parent, it["root"]):        # before anything is created: a link in the path may lead out of the folder
        raise DownloadError(msg(f"{name}: its place is outside {it['root']}; nothing is written", f"{name}: il suo posto è fuori da {it['root']}; non scrivo nulla"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    _set(current={"file": name, "phase": "check", "bytes": 0, "size": size})
    st = file_state(f, dest)
    if st["state"] == "complete" and st["verified"]:
        _log(f"{name}: already downloaded")
        _step(i, state="done", bytes=size, action="done")
        pr.base += size
        pr.cur = 0
        return
    if dest.is_file() and dest.stat().st_size == size:       # whole but not verified (a mark without this hash, or none): hashed
        got = _hash_step(i, dest, size, pr, f"checking {name}", f"controllo {name}")
        if got == sha:
            _mark(dest, sha)
            _log(f"{name}: already here, SHA-256 checked")
            _step(i, state="done", bytes=size, action="done")
            pr.base += size
            pr.cur = 0
            return
        _log(f"{name}: wrong SHA-256, deleted")
        _drop(dest)
    elif dest.is_file():
        _log(f"{name}: {dest.stat().st_size:,} bytes, not {size:,}: replaced")
        _drop(dest)
    # the same bytes already in the models folder (another size's folder): linked, never copied
    if it["role"] != "runtime":
        for cand in _candidates(folder, size, dest):
            if _cancel.is_set():
                raise Cancelled
            cs = _mark_sha(cand)
            if cs is None:
                cs = _hash_step(i, cand, size, pr, f"checking {cand.name} (could be the same file as {name})",
                                f"controllo {cand.name} (potrebbe essere lo stesso file di {name})")
            if cs != sha:
                continue
            try:
                os.link(cand, dest)
            except OSError as e:
                _log(f"{name}: the same file as {cand} but it cannot be linked ({e.strerror or e}); downloaded instead")
                break
            _mark(dest, sha)
            _log(f"{name}: the same file as {cand} (linked, not downloaded again)")
            _step(i, state="done", bytes=size, action="link")
            pr.base += size
            pr.cur = 0
            return
    # the download
    try:
        free = shutil.disk_usage(dest.parent).free
    except OSError:
        free = None
    part = dest.with_name(dest.name + ".part")
    left = size - (part.stat().st_size if part.is_file() and part.stat().st_size <= size else 0)
    if free is not None and free < left + M.DISK_MARGIN:
        raise DownloadError(msg(f"disk: {name} needs {left / M.GIB:.1f} GiB more (with 2 GiB to spare), {free / M.GIB:.1f} GiB are free",
                                f"disco: {name} richiede altri {left / M.GIB:.1f} GiB (con 2 GiB di margine), ne sono liberi {free / M.GIB:.1f}"), "disk")
    url = file_url(variant, f)
    token = hf_token() if entry["gated"] else None
    _step(i, state="now", label=msg(f"downloading {name}", f"scarico {name}"))
    _set(current={"file": name, "phase": "download", "bytes": 0, "size": size}, message=msg(f"downloading {name}", f"scarico {name}"))
    _log(f"{name}: {size:,} bytes")
    fetch(url, part, size, entry, name, token, pr, _OPENER[0])
    got = _hash_step(i, part, size, pr, f"checking {name}", f"controllo {name}")
    if got != sha:
        part.unlink(missing_ok=True)
        _drop(dest)
        raise DownloadError(msg(f"{name} has the wrong SHA-256 ({got[:12]}..., the catalog has {sha[:12]}...): deleted; start the download again",
                                f"{name} ha lo SHA-256 sbagliato ({got[:12]}..., il catalogo ha {sha[:12]}...): cancellato; riavvia il download"), "sha")
    part.replace(dest)
    _mark(dest, sha)
    _log(f"{name}: downloaded and checked")
    _step(i, state="done", bytes=size, action="download")
    pr.base += size
    pr.cur = 0


_OPENER: list = [None]                              # tests: an opener that reaches their fake Hub


def _run(entry: dict, variant: dict, folder: str, plan: dict, on_done) -> None:
    pr = _Progress()
    try:
        done_files = 0
        for i, it in enumerate(plan["files"]):
            if _cancel.is_set():
                raise Cancelled
            _set(step=i + 1)
            if it["work"] == "skip":
                _log(f"{it['name']}: skipped ({it['why']['en']})")
                continue
            try:
                _do_file(i, it, entry, variant, folder, pr)
            except DownloadError:
                _step(i, state="error")
                raise
            done_files += 1
            _set(files_done=done_files)
            pr.emit(True)
        M.invalidate()
        _set(phase="done", finished=time.time(), current=None, bytes_done=_job.get("bytes_total", 0), eta_s=0, speed_bps=0.0,
             message=msg("downloaded: the files are in the models folder", "scaricato: i file sono nella cartella dei modelli"))
        _log("# done")
        if on_done:
            try:
                on_done()
            except Exception:  # noqa: BLE001 - a hook must not fail the download
                pass
    except Cancelled:
        _set(phase="cancelled", finished=time.time(), current=None, message=msg("cancelled (the partial files are kept)", "annullato (i file parziali restano)"))
        _log("# cancelled")
        M.invalidate()
    except DownloadError as e:
        _set(phase="error", finished=time.time(), current=None, error_kind=e.kind, message=e.text)
        _log(f"# error: {e.text['en']}")
        M.invalidate()
    except Exception as e:  # noqa: BLE001 - said on the page
        _set(phase="error", finished=time.time(), current=None, error_kind="error",
             message=msg(f"the download stopped: {type(e).__name__}: {e}", f"il download si è fermato: {type(e).__name__}: {e}"))
        _log(f"# error: {type(e).__name__}: {e}")
        M.invalidate()
