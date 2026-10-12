"""tools/ui_loader_check.py - a browser check of the Loader tab and the Chat settings against a server on this PC
(the mock engine: python -m serve.server --engine mock --config <a copy of a run config> --port 7299, with
STRATA_LOADER_SNAPSHOT=<a fixed PC as JSON> and STRATA_LOADER_DATA=<a scratch folder>).

At 360, 390 and 1280 px wide (Edge, through Playwright): no horizontal scroll; the Loader's form, budget bars and speed
render; "Ripristina valori sicuri" fills the form; a profile is saved and shows in the dropdown; the Chat settings
drawer opens, a preset is saved and selected; the context meter shows; a compaction folds the middle of a long chat.
Screenshots go to --out.

    python tools/ui_loader_check.py --url http://127.0.0.1:7299/ --out <folder>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

SIZES = [(360, 640), (390, 844), (1280, 900)]


def no_hscroll(page, where, width):
    # on a phone the layout viewport grows to the widest element: innerWidth must stay the screen's width
    w = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert w[0] <= width + 1 and w[1] <= width + 1, f"{where}: horizontal scroll ({w} at {width} px)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:7299/")
    ap.add_argument("--out", required=True)
    ap.add_argument("--lang", default="it")
    ap.add_argument("--models", help="the models folder to set first (a fresh STRATA_LOADER_DATA has none)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        for w, h in SIZES:
            ctx = browser.new_context(viewport={"width": w, "height": h}, locale="it-IT" if a.lang == "it" else "en-US",
                                      device_scale_factor=1, has_touch=w < 500, is_mobile=w < 500)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(a.url + "#loader")
            if a.models:                          # the models folder first (the Loader asks for it until it is set)
                page.evaluate("""async (d) => fetch('loader/models', {method: 'POST', headers: {'Content-Type':
                    'application/json'}, body: JSON.stringify({action: 'set_dir', path: d})})""", a.models)
                page.reload()
            page.wait_for_selector("#ld-meters .ld-meter", timeout=15000)
            page.wait_for_timeout(500)
            no_hscroll(page, f"loader {w}", w)
            page.screenshot(path=str(out / f"loader-{w}.png"), full_page=True)
            # the safe values fill the form
            page.fill("#ld-max_context", "32768")
            page.select_option("#ld-ple_ram", "off")
            page.wait_for_timeout(600)
            page.click("#ld-safe")
            page.wait_for_timeout(800)
            assert page.input_value("#ld-max_context") == "262144", "safe values: context"
            assert page.input_value("#ld-vram_reserve_mib") == "6144", "safe values: reserve"
            assert page.input_value("#ld-ple_ram") == "auto", "safe values: ple"
            assert page.locator("#ld-kv [aria-checked=true]").get_attribute("data-v") == "q4_0", "safe values: kv"
            assert page.locator("#ld-safe-why").get_attribute("open") is not None
            why = page.inner_text("#ld-why")
            fits = "Entra" in page.inner_text("#ld-meters")
            page.screenshot(path=str(out / f"loader-safe-{w}.png"), full_page=True)
            if w == 1280:
                # a load profile: saved, listed with its summary, then the default
                page.once("dialog", lambda d: d.accept("Contesto corto"))
                page.fill("#ld-max_context", "65536")
                page.wait_for_timeout(700)
                page.click("#ld-p-save")
                page.wait_for_timeout(800)
                opts = page.eval_on_selector_all("#ld-profile option", "o => o.map(x => x.textContent)")
                assert any(o.startswith("Contesto corto") and "64K" in o for o in opts), opts
                if page.is_enabled("#ld-p-default"):     # already the default on a second run
                    page.click("#ld-p-default")
                page.wait_for_timeout(500)
                # a too-small reserve VRAM -> nothing; a huge fixed expert cache -> the Load button is disabled
                page.select_option("#ld-expert_cache", "fixed")
                page.fill("#ld-expert_gib", "60")
                page.wait_for_timeout(900)
                assert page.is_disabled("#ld-apply"), "Load must be disabled when the plan does not fit"
                assert "non entra" in page.inner_text("#ld-why").lower(), page.inner_text("#ld-why")
                page.screenshot(path=str(out / "loader-nofit-1280.png"), full_page=True)
                page.select_option("#ld-expert_cache", "auto")
                page.wait_for_timeout(900)
                if not page.is_disabled("#ld-apply"):
                    page.click("#ld-apply")
                    page.wait_for_selector("#ld-steps li[data-state=done]", timeout=15000)
                    page.wait_for_timeout(1500)
                    page.screenshot(path=str(out / "loader-loaded-1280.png"), full_page=True)
                # About: reload with other settings
                page.goto(a.url + "#about")
                page.wait_for_selector("#qr-card:not([hidden])", timeout=10000)
                page.wait_for_timeout(800)
                page.locator("#qr-card").screenshot(path=str(out / "about-reload-1280.png"))
            # the chat: settings drawer, presets, context meter
            page.goto(a.url)
            page.wait_for_timeout(600)
            page.click("#sampling-btn")
            page.wait_for_selector("#drawer[data-open=true]")
            page.wait_for_timeout(400)
            page.fill("#s-system", "Rispondi in italiano.")
            page.select_option("#s-format", "json_schema")
            page.click("#s-policy [data-v=compact]")
            page.wait_for_timeout(200)
            assert "valido" in page.inner_text("#s-schema-msg").lower()
            page.once("dialog", lambda d: d.accept(f"JSON compatto {w}"))
            page.click("#s-p-save")
            page.wait_for_timeout(700)
            opts = page.eval_on_selector_all("#s-preset option", "o => o.map(x => x.textContent)")
            assert any(f"JSON compatto {w}" in o and "JSON schema" in o for o in opts), opts
            no_hscroll(page, f"drawer {w}", w)
            page.locator("#drawer").screenshot(path=str(out / f"chat-settings-{w}.png"))
            page.click("#s-format")
            page.select_option("#s-format", "text")
            page.click("#s-apply")
            page.wait_for_timeout(300)
            page.fill("#input", "Ciao, come stai?")
            page.wait_for_timeout(1200)
            assert page.is_visible("#ctx-meter"), "the context meter shows"
            page.press("#input", "Enter")
            page.wait_for_selector(".st-msg--assistant .st-bubble >> text=Hello from the mock engine", timeout=15000)
            page.wait_for_timeout(1000)
            no_hscroll(page, f"chat {w}", w)
            page.screenshot(path=str(out / f"chat-{w}.png"))
            meter = page.inner_text("#ctx-meter-text")
            results.append({"width": w, "why": why, "fits": fits, "meter": meter, "errors": errors})
            assert not errors, errors
            ctx.close()
        # compaction: a chat long enough to pass 80% of the mock's 32K context
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="it-IT")
        page = ctx.new_page()
        page.goto(a.url)
        # the mock "reloads" with the Loader's context: back to 32K, so this chat passes the threshold
        page.evaluate("""async () => { const v = await (await fetch('loader')).json();
            await fetch('loader/apply', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                         body: JSON.stringify({form: {...v.saved, max_context: 32768, ple_ram: 'off'}})}); }""")
        page.wait_for_timeout(1500)
        long = [{"role": "user", "text": "Primo messaggio: il progetto si chiama ORCA-7.", "time": 1}]
        for i in range(30):
            long.append({"role": "assistant", "text": f"Risposta {i}: " + "parola " * 320, "reasoning": "", "time": 2})
            long.append({"role": "user", "text": f"Domanda {i + 1}: " + "testo " * 320, "time": 3})
        long.pop()
        page.evaluate("""(chat) => { localStorage.setItem('strata.chat', JSON.stringify(chat));
            localStorage.setItem('strata.sampling', JSON.stringify({policy: 'compact', threshold: 0.5, keep: 4, reserve: 1024})); }""", long)
        page.reload()
        page.wait_for_timeout(1500)
        page.fill("#input", "E adesso?")
        page.press("#input", "Enter")
        page.wait_for_selector(".st-msg--summary", timeout=20000)
        page.wait_for_selector(".st-msg--assistant .st-bubble >> text=Hello from the mock engine", timeout=20000)
        page.wait_for_timeout(800)
        page.click(".st-msg--summary summary")
        page.click("[data-sum-orig]")
        page.wait_for_timeout(300)
        first = page.inner_text(".st-msg--user >> nth=0")
        assert "ORCA-7" in first, first
        page.screenshot(path=str(out / "chat-compacted-1280.png"))
        n = page.evaluate("JSON.parse(localStorage.getItem('strata.chat')).length")
        results.append({"compacted_messages_now": n})
        ctx.close()
        browser.close()
    print(json.dumps(results, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
