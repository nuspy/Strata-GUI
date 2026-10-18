"""tools/ui_downloads_check.py - a browser check of the Loader's "Download models" card, the (i) notes of the model
picker and the "runs with setup" status, with NOTHING downloaded from the internet.

It starts, by itself, a fake Hugging Face (serve/test_model_catalog.py's Hub, on 127.0.0.1) holding small synthetic
files, a catalog file that points at them (STRATA_MODEL_CATALOG), and the mock-engine server (HF_ENDPOINT = the fake
Hub, STRATA_LOADER_DATA = a scratch folder, STRATA_LOADER_SNAPSHOT / STRATA_FAKE_* = a fixed PC, STRATA_PREPARE_DRY=1).
Then, at 360, 390 and 1280 px (Edge, through Playwright), in Italian and English: no horizontal scroll; the card is
collapsed and opens; the sizes are radios the arrow keys move; the details; the buttons' sizes and the gaps between
neighbours; a gated model without a token; a model only setup installs; a download with its progress bar, a reload that
shows the job again, Cancel, a resume that finishes, a wrong checksum; the finished model in the picker with its (i)
note (toggled by keyboard) and its Prepare button (dry run), and a "runs with setup" model that has no load radio.
Screenshots go to --out.

    python tools/ui_downloads_check.py --out <folder> [--port 7298] [--lang it]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from playwright.sync_api import sync_playwright  # noqa: E402

from serve import model_catalog as MC  # noqa: E402
from serve import test_model_catalog as T  # noqa: E402
from serve import test_models as TM  # noqa: E402
from serve import test_models_q36 as TQ  # noqa: E402

SIZES = [(360, 640), (390, 844), (1280, 900)]
LAUNCH = """
import os, runpy, sys
from serve import model_catalog as MC
MC.TOKEN_ORIGINS.add(os.environ["HF_ENDPOINT"])        # the fake Hub plays huggingface.co: a gated model asks for a token
sys.argv = ["serve.server", "--engine", "mock", "--config", os.environ["UI_CONFIG"], "--port", os.environ["UI_PORT"]]
runpy.run_module("serve.server", run_name="__main__")
"""


def t(s):
    return {"en": s, "it": s + " (it)"}


def no_hscroll(page, where, width):
    w = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    if w[0] > width + 1 or w[1] > width + 1:
        wide = page.evaluate("""() => [...document.querySelectorAll('body *')].filter(e => { const r = e.getBoundingClientRect();
            return r.width && r.right > innerWidth + 1 && !e.closest('.ld-bar'); }).slice(0, 6).map(e => e.tagName + '#' + ((e.closest('[id]') || {}).id) + ' ' + Math.round(e.getBoundingClientRect().right) + 'x' + Math.round(e.getBoundingClientRect().width))""")
        raise AssertionError(f"{where}: horizontal scroll ({w} at {width} px); wider than the screen: {wide}")


def context(browser, w, h, lang):
    return browser.new_context(viewport={"width": w, "height": h}, locale="it-IT" if lang == "it" else "en-US", device_scale_factor=1,
                               has_touch=w < 500, is_mobile=w < 500)


def variant(vid, files, tested="header", ram=(48, 32, 24), size=None):
    model = [f for f in files if f["role"] == "model"]
    return {"id": vid, "quant": vid, "repo": "own/repo", "revision": T.REV, "files": files,
            "model_bytes": sum(f["size"] for f in model), "total_bytes": sum(f["size"] for f in files), "needs_compat_bf16": False,
            "compat_tensors": 0, "tested": tested, "experts_gib": 1.0, "bits_per_weight": 2.0,
            "ram": {"gb": ram[0], "min_gb": ram[1], "min_vram_gb": ram[2], "source": t("docs/MODELS.md, Pick by RAM")},
            "tip": {"en": f"{vid}: a tip written for this size, short enough to read at a glance.",
                    "it": f"{vid}: un suggerimento scritto per questa misura, abbastanza breve da leggere al volo."},
            "about": {"en": f"{vid} in full. " + "The routed experts hold most of the weights and are stored at about two bits per weight. " * 3,
                      "it": f"{vid} per intero. " + "Gli esperti instradati contengono la maggior parte dei pesi e sono memorizzati a circa due bit per peso. " * 3}}


def entry(eid, title, arch, kind, variants, gated=False, tip=None):
    return {"id": eid, "arch": arch, "kind": kind, "title": t(title), "by": "acme", "repo": f"acme/{eid}", "url": f"https://huggingface.co/acme/{eid}",
            "gated": gated, "tip": tip or {"en": f"{title}: what it is, in one line.", "it": f"{title}: cos'è, in una riga."},
            "about": {"en": f"About {title}. " + "A model for the checks of the page. " * 6, "it": f"Su {title}. " + "Un modello per i controlli della pagina. " * 6},
            "licenses": {"repo": {"label": "apache-2.0", "url": f"https://huggingface.co/acme/{eid}"},
                         "base": {"label": "Qwen Community License 1.0", "url": "https://huggingface.co/Qwen/Qwen3.8-Flash-Next"}},
            "variants": variants}


class Throttled:
    """A file object that hands its bytes to the socket 64 KB at a time with a pause, so a download stays visible for a while."""

    def __init__(self, inner):
        self.inner = inner

    def write(self, data):
        for i in range(0, len(data), 65536):
            self.inner.write(data[i:i + 65536])
            time.sleep(0.05)

    closed = False

    def flush(self):
        self.inner.flush()

    def close(self):
        pass


class SlowHub(T.Hub):
    """The fake Hub; the files named in cfg["throttle"] come slowly until the check sets cfg["throttle"] to an empty set."""

    def do_GET(self):
        if any(self.path.endswith("/" + n) for n in self.server.cfg.get("throttle", ())):
            self.wfile = Throttled(self.wfile)
        super().do_GET()


class Rig:
    """The fake Hub, the catalog file and the server."""

    def __init__(self, port: int):
        self.port = port
        self.tmp = Path(tempfile.mkdtemp(prefix="strata-ui-dl-"))
        self.models = self.tmp / "models"
        self.models.mkdir()
        (self.tmp / "data").mkdir()
        # the files the fake Hub serves: a synthetic Flash-Next model (the scanner says "to prepare"), a synthetic
        # Qwen3.6 file (it says "runs with setup"), a blob for the slow / cancelled / wrong-checksum downloads
        fx = self.tmp / "fx"
        fx.mkdir()
        TM.write_qwen(fx / "flash.gguf", range(48))
        TQ.write_q36(fx / "q36.gguf")
        files = {"flash.gguf": (fx / "flash.gguf").read_bytes(), "q36.gguf": (fx / "q36.gguf").read_bytes(),
                 "slow-1.bin": (b"strata-slow-file-" * 4_000_000)[:60_000_000], "slow-2.bin": T.blob(12, 600_000), "slow-3.bin": T.blob(13, 90_000),
                 "bad.bin": T.blob(14, 40_000), "gate.gguf": T.blob(15, 10_000), "wide.bin": T.blob(16, 10_000)}
        self.files = files

        def f(name, role="model"):
            return {"path": name, "size": len(files[name]), "sha256": T.sha(files[name]), "role": role}
        real = json.loads(MC.CATALOG_FILE.read_text(encoding="utf-8"))
        nvfp4 = next(e for e in real["entries"] if e["id"] == "nvfp4")
        cat = {"version": 1, "entries": [
            entry("fake-flash", "Fake Flash-Next", "qwen4exp", "original", [variant("Q2_0", [f("flash.gguf")], tested="run"),
                                                                           variant("IQ3_XXS", [f("flash.gguf")], ram=(96, 32, 24)),
                                                                           variant("Q8_0", [f("flash.gguf")], ram=(200, 160, 48))]),
            entry("fake-slow", "Fake Slow Model", "qwen4exp", "uncensored", [variant("IQ2_XS", [f("slow-1.bin"), f("slow-2.bin"), f("slow-3.bin")])]),
            entry("fake-bad", "Fake Wrong Checksum", "qwen4exp", "finetune", [variant("Q2_0", [f("bad.bin")])]),
            entry("fake-gated", "Fake Gated Model", "qwen4exp", "uncensored", [variant("IQ3_XXS", [f("gate.gguf")])], gated=True),
            nvfp4,
            entry("fake-q36", "Fake Qwen3.6-35B-A3B", "qwen35moe", "quant", [variant("UD-Q4_K_XL", [f("q36.gguf")], tested="run", ram=(24, 16, 8))]),
        ]}
        assert MC.validate(cat) == [], MC.validate(cat)
        (self.tmp / "catalog.json").write_text(json.dumps(cat), encoding="utf-8")
        wrong = {"bad.bin": T.blob(99, len(files["bad.bin"]))}
        self.hub = ThreadingHTTPServer(("127.0.0.1", 0), SlowHub)
        self.hub.cfg = {"files": files, "seen": [], "held": threading.Event(), "release": threading.Event(), "wrong": wrong,
                        "throttle": {"slow-1.bin"}}
        threading.Thread(target=self.hub.serve_forever, daemon=True).start()
        self.hub_url = f"http://127.0.0.1:{self.hub.server_address[1]}"
        cfg = json.loads((ROOT / "strata-orca-iq3_xxs.json").read_text(encoding="utf-8"))
        cfg.update(log=str(self.tmp / "engine.log"), port=port)
        (self.tmp / "run.json").write_text(json.dumps(cfg), encoding="utf-8")
        (self.tmp / "pc.json").write_text(json.dumps({"vram_total_mib": 24576, "vram_free_mib": 22000, "loaded": False, "mem": {
            "total_phys": 64 << 30, "avail_phys": 48 << 30, "commit_limit": 72 << 30, "commit_avail": 56 << 30}}), encoding="utf-8")
        home = self.tmp / "home"
        home.mkdir()
        env = {**os.environ, "HF_ENDPOINT": self.hub_url, "STRATA_MODEL_CATALOG": str(self.tmp / "catalog.json"),
               "STRATA_LOADER_DATA": str(self.tmp / "data"), "STRATA_LOADER_SNAPSHOT": str(self.tmp / "pc.json"),
               "STRATA_PREPARE_DRY": "1", "STRATA_FAKE_OK": "1", "HOME": str(home), "USERPROFILE": str(home), "HF_HOME": str(home / "hf"),
               "STRATA_FAKE_SYSTEM": json.dumps({"ram_total_gb": 64, "ram_available_gb": 48}),
               "STRATA_FAKE_GPU": json.dumps([{"name": "Fake 24 GB", "cc": [12, 0], "vram_total_mib": 24576, "vram_free_mib": 22000, "display_active": False}]),
               "UI_CONFIG": str(self.tmp / "run.json"), "UI_PORT": str(port), "PYTHONUTF8": "1"}
        for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_TOKEN_PATH"):
            env.pop(k, None)
        self.log = open(self.tmp / "server.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-c", LAUNCH], cwd=str(ROOT), env=env, stdout=self.log, stderr=subprocess.STDOUT)
        self.url = f"http://127.0.0.1:{port}/"
        end = time.time() + 40
        while time.time() < end:
            try:
                urllib.request.urlopen(self.url + "loader/catalog", timeout=2).read()
                break
            except Exception:  # noqa: BLE001
                if self.proc.poll() is not None:
                    raise RuntimeError("the server died:\n" + (self.tmp / "server.log").read_text(encoding="utf-8", errors="replace")[-3000:])
                time.sleep(0.5)
        else:
            raise RuntimeError("the server did not start")

    def post(self, path, body):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        for attempt in range(4):                       # this PC drops some localhost connections (WinError 10054 / 10060)
            try:
                return json.loads(urllib.request.urlopen(req, timeout=20).read())
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(1)

    def close(self):
        self.hub.cfg["throttle"] = set()
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.hub.shutdown()
        self.log.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


TARGETS = """() => {
  const sel = '#ld-dl button, #ld-dl summary, #ld-dl .dl-chip, #ld-dl a, #ld-mod-list label.ld-mcard__pick, #ld-mod-list .ld-info, #ld-mod-list [data-prep]';
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    if (!r.width || !r.height || cs.visibility === 'hidden' || el.closest('[hidden]')) continue;
    const d = el.closest('details:not([open])');
    if (d && el.parentElement !== d) continue;           // the inside of a closed disclosure is not on the screen
    out.push({k: (el.id || el.className || el.tagName) + '|' + (el.textContent || '').trim().slice(0, 24), x: r.x, y: r.y, w: r.width, h: r.height});
  }
  return out;
}"""


def snap(page, selector, path):
    """A screenshot of one element; the page redraws its lists when a job ends, so an element can vanish under the shot."""
    vp = page.viewport_size
    page.set_viewport_size({"width": vp["width"], "height": 7000})       # the Loader scrolls inside its view: show all of the element
    try:
        for attempt in range(4):
            try:
                loc = page.locator(selector).first
                loc.scroll_into_view_if_needed()
                box = loc.bounding_box()
                page.screenshot(path=path, clip={"x": box["x"], "y": box["y"], "width": box["width"], "height": box["height"]})
                return
            except Exception:  # noqa: BLE001
                if attempt == 3:
                    raise
                page.wait_for_timeout(600)
    finally:
        page.set_viewport_size(vp)


def ready(page):
    """Wait for the card's button; a page whose files did not come (some localhost connections time out) is loaded again."""
    for _ in range(3):
        try:
            page.wait_for_selector("#ld-dl-open", state="visible", timeout=12000)
            page.wait_for_timeout(500)
            return
        except Exception:  # noqa: BLE001
            page.reload()
    page.wait_for_selector("#ld-dl-open", state="visible", timeout=12000)


def open_card(page):
    """Open the card; a request that timed out (this PC drops some localhost connections) shows "Try again": press it."""
    ready(page)
    page.click("#ld-dl-open")
    for _ in range(4):
        try:
            page.wait_for_selector("#ld-dl-list .dl-model", timeout=5000)
            return
        except Exception:  # noqa: BLE001
            if page.is_visible("#ld-dl-retry"):
                page.click("#ld-dl-retry")
    page.wait_for_selector("#ld-dl-list .dl-model", timeout=5000)


CONTRAST = """() => {
  const parse = (c) => { const m = c.match(/rgba?\(([^)]+)\)/); const p = m[1].split(',').map(Number); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; };
  const lum = ({r, g, b}) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const bgOf = (el) => { let base = {r: 255, g: 255, b: 255}; const layers = [];
    for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c.a > 0) layers.push(c); if (c.a === 1) break; }
    for (const c of layers.reverse()) base = {r: c.r * c.a + base.r * (1 - c.a), g: c.g * c.a + base.g * (1 - c.a), b: c.b * c.a + base.b * (1 - c.a)};
    return base; };
  const out = [];
  for (const el of document.querySelectorAll('#ld-dl *, #ld-mod-list *')) {
    if (el.closest('[hidden]') || el.closest('details:not([open])') && el.tagName !== 'SUMMARY' && !el.closest('summary')) continue;
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own || el.disabled || el.closest('button:disabled')) continue;
    const cs = getComputedStyle(el), fg = parse(cs.color), bg = bgOf(el);
    const mix = {r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a)};
    const L1 = lum(mix), L2 = lum(bg), ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const px = parseFloat(cs.fontSize), bold = parseInt(cs.fontWeight) >= 700;
    if (ratio < 4.5) out.push([el.className || el.tagName, el.textContent.trim().slice(0, 30), Math.round(ratio * 100) / 100, px]);
  }
  return out;
}"""


def check_contrast(page, where):
    bad = page.evaluate(CONTRAST)
    assert not bad, f"{where}: text under 4.5:1: {bad[:8]}"


def check_targets(page, where):
    """Every tap target is at least 44 x 44 px and no two are closer than 8 px (neighbours that touch are one control)."""
    ts = page.evaluate(TARGETS)
    small = [(x["k"], round(x["w"]), round(x["h"])) for x in ts if x["w"] < 43.5 or x["h"] < 43.5]
    assert not small, f"{where}: targets under 44 px: {small}"
    close = []
    for i, a in enumerate(ts):
        for b in ts[i + 1:]:
            dx = max(b["x"] - (a["x"] + a["w"]), a["x"] - (b["x"] + b["w"]), 0)
            dy = max(b["y"] - (a["y"] + a["h"]), a["y"] - (b["y"] + b["h"]), 0)
            if max(dx, dy) < 7.5 and not (dx == 0 and dy == 0 and (a["k"].split("|")[0] == b["k"].split("|")[0])):
                close.append((a["k"], b["k"], round(dx), round(dy), [round(a[n]) for n in "xywh"], [round(b[n]) for n in "xywh"]))
    if close:
        page.screenshot(path=str(Path(tempfile.gettempdir()) / "ui_downloads_fail.png"), full_page=False)
        info = page.evaluate("""() => [...document.querySelectorAll('#ld-mod-list .ld-mcard')].map(c => { const r = c.getBoundingClientRect(); return [c.className, Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; })""")
        raise AssertionError(f"{where}: targets closer than 8 px: {close[:6]}; cards {info}; scroll {page.evaluate('[scrollX, scrollY, innerWidth]')}")
    return len(ts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--port", type=int, default=7298)
    ap.add_argument("--lang", default="it", choices=["it", "en"])
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(a.port)
    res = {}
    try:
        rig.post("lang", {"lang": a.lang})
        rig.post("loader/models", {"action": "set_dir", "path": str(rig.models)})
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            lang = a.lang
            # 1. collapsed, opened, details, targets - at every width
            for w, h in SIZES:
                ctx = context(browser, w, h, lang)
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(rig.url + "#loader")
                ready(page)
                assert page.get_attribute("#ld-dl-open", "aria-expanded") == "false" and page.is_hidden("#ld-dl-body")
                no_hscroll(page, f"collapsed {w}", w)
                snap(page, "#ld-dl", str(out / f"card-collapsed-{lang}-{w}.png"))
                open_card(page)
                assert page.get_attribute("#ld-dl-open", "aria-expanded") == "true"
                page.wait_for_timeout(300)
                no_hscroll(page, f"opened {w}", w)
                groups = page.eval_on_selector_all(".dl-group__title", "e => e.map(x => x.textContent)")
                names = page.eval_on_selector_all(".dl-model__name", "e => e.map(x => x.textContent)")
                snap(page, "#ld-dl", str(out / f"card-open-{lang}-{w}.png"))
                n = check_targets(page, f"open {w}")
                # a gated model without a token: Download is off and says why
                gated = page.locator("[data-dl-entry=fake-gated]")
                assert gated.locator("[data-dl-start]").is_disabled()
                why = gated.locator(".dl-why").inner_text()
                assert "HF_TOKEN" in why, why
                # a model only setup installs: no Download, the command
                so = page.locator("[data-dl-entry=nvfp4]")
                assert so.locator("[data-dl-start]").count() == 0 and "START-HERE" in so.inner_text()
                # the sizes are radios the arrow keys move; the choice survives the redraw; the details open by keyboard
                ent = page.locator("[data-dl-entry=fake-flash]")
                ent.scroll_into_view_if_needed()
                ent.locator(".dl-chip input").first.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(150)
                assert ent.locator(".dl-chip input").nth(1).is_checked()
                assert page.evaluate("document.activeElement.value") == "IQ3_XXS", "focus stays on the radio"
                assert "tight" in ent.locator(".dl-sel").inner_text().lower() or "limite" in ent.locator(".dl-sel").inner_text().lower()
                # focus order inside a model: the size (one stop for the group), Details, Download
                page.keyboard.press("Tab")
                assert page.evaluate("document.activeElement.dataset.dlk") == "d:fake-flash", page.evaluate("document.activeElement.outerHTML.slice(0, 120)")
                page.keyboard.press("Tab")
                assert page.evaluate("document.activeElement.dataset.dlk") == "b:fake-flash"
                ent.locator("summary").focus()
                page.keyboard.press("Enter")
                page.wait_for_timeout(200)
                assert ent.locator("details.dl-details").evaluate("d => d.open")
                txt = ent.locator("details.dl-details").inner_text()
                assert "apache-2.0" in txt and "Qwen Community License 1.0" in txt and "IQ3_XXS in full" in txt or "IQ3_XXS per intero" in txt, txt
                ent.scroll_into_view_if_needed()
                page.wait_for_timeout(200)
                snap(page, "[data-dl-entry=fake-flash]", str(out / f"model-details-{lang}-{w}.png"))
                no_hscroll(page, f"details {w}", w)
                check_targets(page, f"details {w}")
                if w == 390:
                    for theme in ("light", "dark"):
                        page.add_style_tag(content="*, *::before, *::after { transition: none !important; }")   # no colour is measured half-way
                        page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
                        page.wait_for_timeout(400)
                        check_contrast(page, f"contrast {theme}")
                        snap(page, "#ld-dl", str(out / f"card-open-{theme}-{lang}-390.png"))
                    page.evaluate("delete document.documentElement.dataset.theme")
                ent.locator(".dl-chip input").first.check()
                res.setdefault("open", []).append({"w": w, "groups": groups, "names": names, "targets": n, "gated_why": why[:80], "errors": errors})
                assert not errors, errors
                ctx.close()

            # 2. a download: progress, a reload, cancel, resume, finish (390 px, a phone)
            ctx = context(browser, 390, 844, lang)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(rig.url + "#loader")
            open_card(page)
            page.once("dialog", lambda d: d.dismiss())
            page.locator("[data-dl-entry=fake-slow] [data-dl-start]").click()   # refused in the confirm: nothing starts
            page.wait_for_timeout(300)
            assert page.is_hidden("#ld-dl-job")
            page.once("dialog", lambda d: d.accept())
            page.locator("[data-dl-entry=fake-slow] [data-dl-start]").click()
            page.wait_for_selector("#ld-dl-job:not([hidden])", timeout=3000)            # feedback at once
            page.wait_for_function("+document.querySelector('#ld-dl-bar').getAttribute('aria-valuenow') > 0", timeout=60000)
            page.wait_for_timeout(1200)
            bar = page.locator("#ld-dl-bar")
            assert bar.get_attribute("role") == "progressbar" and bar.get_attribute("aria-valuemax") == "100"
            now = int(bar.get_attribute("aria-valuenow"))
            nums = page.inner_text("#ld-dl-job-nums")
            fileline = page.inner_text("#ld-dl-job-file")
            assert "slow-1.bin" in fileline and "1" in fileline, (fileline, page.evaluate("JSON.stringify(LD.dl.job).slice(0, 700)"))
            assert page.is_disabled("[data-dl-entry=fake-flash] [data-dl-start]") and page.is_visible("#ld-dl-cancel")
            assert page.inner_text("[data-dl-entry=fake-flash] .dl-why").strip() != ""
            no_hscroll(page, "running 390", 390)
            page.locator("#ld-dl-job").scroll_into_view_if_needed()
            snap(page, "#ld-dl", str(out / f"download-running-{lang}-390.png"))
            check_targets(page, "running 390")
            res["running"] = {"valuenow": now, "nums": nums, "file": fileline, "live": page.inner_text("#ld-dl-live")}
            # a reload: the job is on the server, the page shows it again
            page.reload()
            page.wait_for_selector("#ld-dl-job:not([hidden])", timeout=15000)
            assert page.get_attribute("#ld-dl-open", "aria-expanded") == "false"
            page.wait_for_timeout(1500)
            assert int(page.get_attribute("#ld-dl-bar", "aria-valuenow")) >= now
            snap(page, "#ld-dl", str(out / f"download-after-reload-{lang}-390.png"))
            # cancel
            page.click("#ld-dl-cancel")
            rig.hub.cfg["throttle"] = set()                                    # the resume is quick
            page.wait_for_function("document.querySelector('#ld-dl-job').dataset.phase === 'cancelled'", timeout=30000)
            page.wait_for_timeout(500)
            res["cancelled"] = page.inner_text("#ld-dl-job-title")
            open_card(page)
            part = page.locator("[data-dl-entry=fake-slow] .dl-sel").inner_text()
            btn = page.locator("[data-dl-entry=fake-slow] [data-dl-start]").inner_text()
            res["partial"] = {"sel": part, "button": btn}
            snap(page, "[data-dl-entry=fake-slow]", str(out / f"download-cancelled-{lang}-390.png"))
            # resume to the end
            page.once("dialog", lambda d: d.accept())
            page.locator("[data-dl-entry=fake-slow] [data-dl-start]").click()
            page.wait_for_function("document.querySelector('#ld-dl-job').dataset.phase === 'done'", timeout=30000)
            page.wait_for_timeout(800)
            assert int(page.get_attribute("#ld-dl-bar", "aria-valuenow")) == 100
            res["done"] = page.inner_text("#ld-dl-job-title") + " | " + page.inner_text("#ld-dl-after")
            snap(page, "#ld-dl", str(out / f"download-done-notamodel-{lang}-390.png"))
            # a wrong checksum: the error is in the card
            page.once("dialog", lambda d: d.accept())
            page.locator("[data-dl-entry=fake-bad] [data-dl-start]").click()
            page.wait_for_function("document.querySelector('#ld-dl-job').dataset.phase === 'error'", timeout=30000)
            page.wait_for_timeout(500)
            err = page.inner_text("#ld-dl-job-msg")
            assert err.strip() and page.get_attribute("#ld-dl-job-msg", "role") == "alert"
            res["error"] = {"title": page.inner_text("#ld-dl-job-title"), "msg": err}
            snap(page, "#ld-dl", str(out / f"download-error-{lang}-390.png"))
            no_hscroll(page, "error 390", 390)
            assert not errors, errors
            ctx.close()

            # 3. a model that becomes a picker entry: to prepare (its (i) note, Prepare), and one that runs with setup
            ctx = context(browser, 1280, 900, lang)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(rig.url + "#loader")
            open_card(page)
            page.once("dialog", lambda d: d.accept())
            page.locator("[data-dl-entry=fake-flash] [data-dl-start]").click()
            page.wait_for_function("document.querySelector('#ld-dl-job').dataset.phase === 'done'", timeout=60000)
            page.wait_for_selector("#ld-dl-prep:not([hidden])", timeout=15000)
            res["flash_done"] = page.inner_text("#ld-dl-after")
            snap(page, "#ld-dl", str(out / f"download-done-prepare-{lang}-1280.png"))
            page.once("dialog", lambda d: d.accept())
            page.click("#ld-dl-prep")
            page.wait_for_selector("#ld-prep:not([hidden])", timeout=10000)
            page.wait_for_function("document.querySelector('#ld-prep-title').textContent.length > 0")
            page.once("dialog", lambda d: d.accept())
            page.locator("[data-dl-entry=fake-q36] [data-dl-start]").click()
            page.wait_for_function("document.querySelector('#ld-dl-job').dataset.phase === 'done' && document.querySelector('#ld-dl-job-title').textContent.includes('Qwen3.6')", timeout=60000)
            page.wait_for_timeout(1500)
            res["q36_done"] = page.inner_text("#ld-dl-after")
            ctx.close()

            for w, h in SIZES:
                ctx = context(browser, w, h, lang)
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(rig.url + "#loader")
                page.wait_for_selector("#ld-mod-open", timeout=20000)
                page.wait_for_timeout(1500)
                page.click("#ld-mod-open")
                page.wait_for_selector("#ld-mod-list .ld-mcard", timeout=10000)
                page.wait_for_selector("#ld-mod-list .ld-info", timeout=10000)
                cards = page.eval_on_selector_all(".ld-mcard", "c => c.map(x => [x.dataset.status, x.querySelector('.ld-mcard__name').textContent, !!x.querySelector('input[type=radio]'), !!x.querySelector('.ld-info')])")
                assert any(c[0] == "setup" and not c[2] for c in cards), cards          # runs with setup: no load radio
                assert {c[1] for c in cards if c[3]} == {"flash", "q36"} and not [c for c in cards if c[1] not in ("flash", "q36") and c[3]], cards   # none for a model the catalog does not know
                info = page.locator("#ld-mod-list .ld-info").first
                tip_id = info.get_attribute("aria-controls")
                assert info.get_attribute("aria-label") and info.get_attribute("title") and info.get_attribute("aria-expanded") == "false"
                assert page.is_hidden(f"#{tip_id}")
                info.focus()
                page.keyboard.press("Enter")
                page.wait_for_timeout(150)
                assert info.get_attribute("aria-expanded") == "true" and page.is_visible(f"#{tip_id}")
                tip = page.inner_text(f"#{tip_id}")
                assert "tip" in tip.lower() or "suggerimento" in tip.lower() or "what it is" in tip.lower() or "cos'è" in tip.lower(), tip
                no_hscroll(page, f"picker {w}", w)
                check_targets(page, f"picker {w}")
                snap(page, "#ld-topcard", str(out / f"picker-info-{lang}-{w}.png"))
                info.focus()
                page.keyboard.press("Space")
                page.wait_for_timeout(150)
                assert info.get_attribute("aria-expanded") == "false"
                # the "selected model" box shows the note of the current model (choose the prepare one)
                page.locator("#ld-mod-list .ld-mcard", has=page.locator(".ld-mcard__name:text-is(\"flash\")")).locator("input").check()
                page.wait_for_timeout(800)
                sel = page.inner_text("#ld-mod-sel")
                res.setdefault("picker", []).append({"w": w, "cards": cards, "selected_box": sel[:160], "tip_shown": tip, "errors": errors})
                assert ("tip" in sel.lower() or "suggerimento" in sel.lower()), sel
                assert not errors, errors
                ctx.close()
            browser.close()
    finally:
        rig.close()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
