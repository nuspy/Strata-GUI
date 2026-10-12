"""python -m serve.loader_cli <command> - the load profiles for Avvia-Strata.ps1, Ferma-Strata.ps1 and the desktop
app (desktop/StrataApp).  Every command prints one JSON object on stdout (Italian messages under "*_it" keys).

  profiles
      the saved load profiles (data/loader/profiles.json; "Valori sicuri" built in) and the default one
  resolve --base CFG [--profile NAME] [--port N] [--check-only]
      the run config of a profile (the default one without --profile; --port overrides the profile's port): checked
      like the Loader page (the form, then VRAM / RAM / commit with 15% of the RAM and of the commit limit kept free)
      and written next to the base config as <base>.run-<port>.json.  Exit 0 fine, 1 unknown profile (the names are
      listed), 2 does not fit (why), 3 invalid values or base config
  running [--ports 7232,7300]
      the Strata servers of this folder that answer: the pid files in logs/ (strata-orca*.pid) and a /health probe on
      their ports, on the given ports and on every profile's port
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

from serve import loader as L
from serve import runconfig

ROOT = L.ROOT
LOGS = ROOT / "logs"


def pid_file(port: int) -> Path:
    """Avvia-Strata.ps1's pid file: logs/strata-orca.pid on 7232 (as before), logs/strata-orca-<port>.pid else."""
    return LOGS / ("strata-orca.pid" if port == 7232 else f"strata-orca-{port}.pid")


def profiles_doc(base_cfg: dict | None = None) -> dict:
    saved = L.form_from_config(base_cfg) if base_cfg else {}
    safe = L.safe_profile(saved)
    items = [safe, *L.load_store("profiles")]
    return {"items": [{"id": x["id"], "name": x["name"], "builtin": bool(x.get("builtin")),
                       "port": (x.get("data") or {}).get("form", {}).get("port", 7232),
                       "summary": summary(x.get("data") or {})} for x in items],
            "default": L.default_id(), "_full": items}


def summary(data: dict) -> str:
    """A profile in one line, as the page's dropdown shows it: "256K · q4_0 · spec 4 · VRAM ~25.5 GB · ~180 tok/s"."""
    f, s = data.get("form") or {}, data.get("summary") or {}
    ctx = f.get("max_context")
    bits = [f"{ctx // 1024}K" if isinstance(ctx, int) else None, f.get("kv"),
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
    return {"vram_total_mib": total, "vram_free_mib": free, "mem": L.memory_status(), "loaded": False}


def resolve(base: Path, profile: str | None, port: int | None, check_only: bool) -> tuple[int, dict]:
    try:
        cfg = runconfig.load(base)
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
    form = dict((prof.get("data") or {}).get("form") or {})
    if prof.get("builtin"):
        form.update({k: v for k, v in L.form_from_config(cfg).items() if k in ("mtp_path", "mmproj")})
    if port is not None:
        form["port"] = port
    try:
        v = L.validate(form)
        new, _ = L.apply_form(cfg, v)
    except L.LoaderError as e:
        return 3, {"ok": False, "error": str(e), "error_it": f"{e.field}: {e.it}"}
    p = L.plan(v, L.model_profile(new.get("log") or cfg.get("log")), snapshot_now(int(cfg.get("gpu") or 0)
                                                                                if str(cfg.get("gpu") or 0).isdigit() else 0))
    out = {"ok": p["fits"], "profile": prof["name"], "profile_id": prof["id"], "port": v["port"],
           "model": cfg.get("model_name"), "pid_file": str(pid_file(v["port"])),
           "problems": [x["en"] for x in p["problems"]], "problems_it": [x["it"] for x in p["problems"]],
           "warnings_it": [x["it"] for x in p["warnings"]],
           "summary_it": (f"VRAM ~{(p['vram']['needed_mib'] or 0) / 1024:.1f} GiB ({p['vram']['expert_slots']} esperti), "
                          f"RAM ~{(p['ram']['needed_mib'] or 0) / 1024:.1f} GiB, commit ~"
                          f"{(p['commit']['needed_mib'] or 0) / 1024:.1f} GiB")}
    if not p["fits"]:
        return 2, out
    if check_only:
        return 0, out
    if v["port"] != 7232 and new.get("log"):           # two servers must not write one engine log
        lp = Path(new["log"])
        new["log"] = str(lp.with_name(f"{lp.stem}-{v['port']}{lp.suffix}"))
    target = base.with_name(f"{base.stem}.run-{v['port']}.json")
    target.write_text(json.dumps(new, indent=1), encoding="utf-8")
    out["config"] = str(target)
    return 0, out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m serve.loader_cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("profiles").add_argument("--base")
    r = sub.add_parser("resolve")
    r.add_argument("--base", required=True)
    r.add_argument("--profile")
    r.add_argument("--port", type=int)
    r.add_argument("--check-only", action="store_true")
    rn = sub.add_parser("running")
    rn.add_argument("--ports", default="")
    a = ap.parse_args(argv)
    if a.cmd == "profiles":
        cfg = runconfig.load(a.base) if a.base else None
        doc = profiles_doc(cfg)
        doc.pop("_full")
        print(json.dumps(doc, ensure_ascii=False))
        return 0
    if a.cmd == "resolve":
        if a.port is not None and not 1 <= a.port <= 65535:
            print(json.dumps({"ok": False, "error": "port: 1-65535", "error_it": "porta: da 1 a 65535"}))
            return 3
        code, out = resolve(Path(a.base), a.profile, a.port, a.check_only)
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
