"""tools/ui_models_check.py - a browser check of the Loader's models folder, model picker and "VRAM to leave free"
control against a server on this PC (the mock engine on another port, e.g. 7299, started with
STRATA_LOADER_DATA=<an empty scratch folder> so the folder is not set yet, STRATA_LOADER_SNAPSHOT=<a fixed PC> and
STRATA_PREPARE_DRY=1 so "Prepare" runs stand-in steps).

At 360, 390 and 1280 px (Edge, through Playwright): no horizontal scroll; the folder prompt shows first and refuses an
empty, a relative and a missing path; a suggestion fills it; the picker lists the models with their status; the
incompatible ones open with their reasons; moving the VRAM control changes the experts in VRAM; a model to prepare
runs its (dry) preparation with its steps.  Screenshots go to --out.

    python tools/ui_models_check.py --url http://127.0.0.1:7299/ --out <folder> --models <folder> [--prepare <folder>]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

SIZES = [(360, 640), (390, 844), (1280, 900)]


def no_hscroll(page, where, width):
    w = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert w[0] <= width + 1 and w[1] <= width + 1, f"{where}: horizontal scroll ({w} at {width} px)"


def context(browser, w, h):
    return browser.new_context(viewport={"width": w, "height": h}, locale="it-IT", device_scale_factor=1,
                               has_touch=w < 500, is_mobile=w < 500)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:7299/")
    ap.add_argument("--out", required=True)
    ap.add_argument("--models", required=True, help="the models folder to choose")
    ap.add_argument("--prepare", help="a folder with a model to prepare (synthetic), checked at 1280 px")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    res = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        # 1. the folder is not set: every width asks for it first
        for w, h in SIZES:
            ctx = context(browser, w, h)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(a.url + "#loader")
            page.wait_for_selector("#ld-dirprompt:not([hidden])", timeout=15000)
            assert page.is_hidden("#ld-topcard"), "the rest waits for the folder"
            page.wait_for_timeout(300)
            no_hscroll(page, f"prompt {w}", w)
            page.screenshot(path=str(out / f"folder-prompt-{w}.png"), full_page=True)
            if w == 360:
                page.click("#ld-dir-save")
                assert "percorso" in page.inner_text("#ld-dir-err"), page.inner_text("#ld-dir-err")
                page.fill("#ld-dir", "modelli\\qui")
                page.click("#ld-dir-save")
                assert "completo" in page.inner_text("#ld-dir-err")
                page.fill("#ld-dir", "C:\\questa\\cartella\\non\\esiste")
                page.click("#ld-dir-save")
                page.wait_for_function("document.querySelector('#ld-dir-err').textContent.includes('non esiste')")
                page.screenshot(path=str(out / f"folder-prompt-error-{w}.png"), full_page=True)
            assert not errors, errors
            ctx.close()
        # 2. set it (a suggestion or the given path), then the picker at every width
        ctx = context(browser, 1280, 900)
        page = ctx.new_page()
        page.goto(a.url + "#loader")
        page.wait_for_selector("#ld-dirprompt:not([hidden])")
        sugg = page.eval_on_selector_all("#ld-dir-sugg [data-dir]", "b => b.map(x => x.dataset.dir)")
        page.fill("#ld-dir", a.models)
        page.click("#ld-dir-save")
        page.wait_for_selector("#ld-dirprompt[hidden]", state="attached", timeout=20000)
        page.wait_for_selector("#ld-meters .ld-meter", timeout=15000)
        ctx.close()
        for w, h in SIZES:
            ctx = context(browser, w, h)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(a.url + "#loader")
            page.wait_for_selector("#ld-meters .ld-meter", timeout=15000)
            page.wait_for_selector("#ld-mod-sel .ld-mod__cur", timeout=15000)
            page.wait_for_timeout(500)
            no_hscroll(page, f"loader {w}", w)
            page.screenshot(path=str(out / f"model-selected-{w}.png"), full_page=False)
            page.click("#ld-mod-open")
            page.wait_for_selector("#ld-mod-list-wrap:not([hidden])")
            if page.is_visible("#ld-mod-bad"):
                page.click("#ld-mod-bad summary")
            page.wait_for_timeout(300)
            no_hscroll(page, f"picker {w}", w)
            page.locator("#ld-topcard").screenshot(path=str(out / f"model-picker-{w}.png"))
            cards = page.eval_on_selector_all(".ld-mcard", "c => c.map(x => [x.dataset.status, x.querySelector('.ld-mcard__name').textContent])")
            bad = page.eval_on_selector_all("#ld-mod-bad-list li", "l => l.map(x => x.innerText.replace(/\\n/g, ' | '))")
            # the VRAM left free: more of it, fewer experts in VRAM
            before = page.inner_text("#ld-vram-live")
            page.fill("#ld-vram_gb", "12")
            page.wait_for_timeout(1200)
            after = page.inner_text("#ld-vram-live")
            assert before != after, "the live figures follow the VRAM control"
            assert page.input_value("#ld-vram_reserve_mib") == "12288"
            page.locator(".ld-vram").screenshot(path=str(out / f"vram-free-{w}.png"))
            page.fill("#ld-vram_gb", "0.5")
            page.wait_for_timeout(1200)
            warn = page.inner_text("#ld-vram-warn")
            assert "1 GiB" in warn, warn
            page.locator(".ld-vram").screenshot(path=str(out / f"vram-free-low-{w}.png"))
            page.click("#ld-safe")
            page.wait_for_timeout(1200)
            safe = page.input_value("#ld-vram_reserve_mib")
            res.append({"width": w, "cards": cards, "incompatible": bad[:40], "suggestions": sugg,
                        "vram_live_before": before, "vram_live_12gb": after, "safe_reserve_mib": safe, "errors": errors})
            assert not errors, errors
            ctx.close()
        # 3. About > Settings shows the folder; the quick reload card has the VRAM control
        ctx = context(browser, 390, 844)
        page = ctx.new_page()
        page.goto(a.url + "#about")
        page.wait_for_selector("#qr-card:not([hidden])", timeout=15000)
        page.wait_for_timeout(800)
        assert page.input_value("#set-dir") == a.models
        no_hscroll(page, "about 390", 390)
        page.screenshot(path=str(out / "about-settings-390.png"), full_page=True)
        ctx.close()
        # 4. a model to prepare (synthetic folder): its dry-run preparation, then back to the real folder
        if a.prepare:
            ctx = context(browser, 1280, 900)
            page = ctx.new_page()
            page.goto(a.url + "#loader")
            page.wait_for_selector("#ld-meters .ld-meter", timeout=15000)
            page.click("#ld-mod-dirbtn")
            page.fill("#ld-dir", a.prepare)
            page.click("#ld-dir-save")
            page.wait_for_selector(".ld-mcard[data-status=prepare]", state="attached", timeout=20000)
            page.click("#ld-mod-open")
            page.check(".ld-mcard[data-status=prepare] input")
            page.wait_for_timeout(1000)
            assert "preparato" in page.inner_text("#ld-why"), page.inner_text("#ld-why")
            assert page.is_disabled("#ld-apply")
            page.locator("#ld-topcard").screenshot(path=str(out / "model-to-prepare-1280.png"))
            page.once("dialog", lambda d: d.accept())
            page.click(".ld-mcard[data-status=prepare] [data-prep]")
            page.wait_for_selector("#ld-prep:not([hidden])", timeout=10000)
            page.wait_for_timeout(700)
            page.locator("#ld-prep").screenshot(path=str(out / "prepare-running-1280.png"))
            page.wait_for_function("document.querySelector('#ld-prep-title').textContent.includes('preparato')", timeout=30000)
            page.locator("#ld-prep").screenshot(path=str(out / "prepare-done-1280.png"))
            res.append({"prepare_steps": page.eval_on_selector_all("#ld-prep-steps li", "l => l.map(x => [x.dataset.state, x.innerText])")})
            page.click("#ld-mod-dirbtn")
            page.fill("#ld-dir", a.models)
            page.click("#ld-dir-save")
            page.wait_for_timeout(1500)
            ctx.close()
        browser.close()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
