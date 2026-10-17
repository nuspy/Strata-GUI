"""serve/test_defaults.py - the starting values: the sampling a model's GGUF recommends (general.sampling.*, read by
serve/models.py and reported by GET /props as "model_defaults"), the default load profile and Chat preset ("Machine
Default" after the configuration wizard, unless one was chosen by hand), and the page's rules for which Chat settings
it follows (serve/web/app.js: the default, a preset, or values edited here).

    python -m unittest serve.test_defaults
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np

from serve import loader as L
from serve import models as M
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, MockEngine, Service, serve
from serve.test_models import gguf

ROOT = Path(__file__).resolve().parents[1]


def write_sampled(path: Path, **sampling):
    """A tiny GGUF whose header carries general.sampling.<key> values (floats; top_k and penalty_last_n as ints)."""
    w = gguf.GGUFWriter(str(path), "qwen4exp")
    for k, v in sampling.items():
        if isinstance(v, int) and not isinstance(v, bool):
            w.add_int32(f"general.sampling.{k}", v)
        else:
            w.add_float32(f"general.sampling.{k}", v)
    w.add_tensor("token_embd.weight", np.zeros((8, 32), dtype=np.float16))
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()


class ModelSampling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_header_values_as_request_fields(self):
        p = self.dir / "Orca-like-IQ3_XXS-00001-of-00002.gguf"
        write_sampled(p, temp=1.0, top_p=0.95, top_k=20)               # what OrcaRouter IQ3_XXS declares
        self.assertEqual(M.model_sampling(p), {"temperature": 1.0, "top_p": 0.95, "top_k": 20})
        q = self.dir / "more.gguf"
        write_sampled(q, temp=0.7, min_p=0.05, penalty_repeat=1.1, penalty_last_n=64, presence_penalty=1.5)
        self.assertEqual(M.model_sampling(q), {"temperature": 0.7, "min_p": 0.05, "repetition_penalty": 1.1,
                                               "penalty_last_n": 64, "presence_penalty": 1.5})

    def test_nothing_declared_or_out_of_range(self):
        p = self.dir / "plain.gguf"
        write_sampled(p)
        self.assertEqual(M.model_sampling(p), {})
        bad = self.dir / "bad.gguf"
        write_sampled(bad, top_p=1.5, top_k=-3, temp=0.8)
        self.assertEqual(M.model_sampling(bad), {"temperature": 0.8})
        self.assertEqual(M.model_sampling(self.dir / "missing.gguf"), {})

    def test_props_reports_them(self):
        tok = ByteTokenizer()
        svc = Service(MockEngine(tok, "ok"), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        httpd = serve(svc, port=0)
        try:
            url = f"http://127.0.0.1:{httpd.server_address[1]}/props"
            with urllib.request.urlopen(url, timeout=5) as r:
                j = json.loads(r.read())
            self.assertEqual((j["model_defaults"], j["model_defaults_source"]), ({}, None))
            svc.model_defaults = {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
            with urllib.request.urlopen(url, timeout=5) as r:
                j = json.loads(r.read())
            self.assertEqual((j["model_defaults"]["temperature"], j["model_defaults_source"]), (1.0, "gguf"))
        finally:
            httpd.shutdown()
            httpd.server_close()


class Defaults(unittest.TestCase):
    """The default load profile and Chat preset: chosen by hand > "Machine Default" > "Valori sicuri" / the model."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.tmp.name})
        self.env.start()
        self.form = L.validate({**L.SAFE_DEFAULTS, "mtp_path": "mtp/rt-orca"})

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def save(self, kind, name, data, id_=None):
        return L.store_action(kind, {"action": "save", "name": name, "data": data, "id": id_})

    def test_profiles(self):
        safe = [L.safe_profile(self.form)]
        self.assertEqual(L.default_id(), L.SAFE_PROFILE_ID)
        items = self.save("profiles", "Predefinito", {"form": self.form})
        self.assertEqual(L.default_id(), L.SAFE_PROFILE_ID)              # saved, not chosen
        L.store_action("profiles", {"action": "set_default", "id": items[0]["id"]}, safe)
        self.assertEqual(L.default_id(), items[0]["id"])
        self.save("profiles", L.MACHINE_NAME, {"form": self.form}, L.MACHINE_ID)
        self.assertEqual(L.default_id(), items[0]["id"])                 # a default chosen by hand stays
        L.store_action("profiles", {"action": "set_default", "id": L.MACHINE_ID}, safe)   # what the wizard does
        self.assertEqual(L.default_id(), L.MACHINE_ID)
        L.store_action("profiles", {"action": "set_default", "id": L.SAFE_PROFILE_ID}, safe)
        self.assertEqual(L.default_id(), L.SAFE_PROFILE_ID)              # "Valori sicuri" chosen by hand
        L.store_action("profiles", {"action": "set_default", "id": items[0]["id"]}, safe)
        L.store_action("profiles", {"action": "delete", "id": items[0]["id"]}, safe)
        self.assertEqual(L.default_id(), L.MACHINE_ID)                   # the chosen one is gone: Machine Default

    def test_an_older_file_without_the_choice_recorded(self):
        items = self.save("profiles", "Predefinito", {"form": self.form})
        doc = {"version": 1, "items": items, "default": items[0]["id"]}   # written by an earlier version
        L.store_path("profiles").write_text(json.dumps(doc), encoding="utf-8")
        self.save("profiles", L.MACHINE_NAME, {"form": self.form}, L.MACHINE_ID)
        self.assertEqual(L.default_id(), items[0]["id"])                 # the owner's own default is kept
        doc = {"version": 1, "items": L.load_store("profiles"), "default": L.SAFE_PROFILE_ID}
        L.store_path("profiles").write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(L.default_id(), L.MACHINE_ID)                   # "Valori sicuri" there was not a choice

    def test_presets(self):
        self.assertIsNone(L.default_id("presets"))                         # the model's own values
        items = self.save("presets", "Preciso", {"temperature": 0})
        self.assertIsNone(L.default_id("presets"))
        self.save("presets", L.MACHINE_NAME, {"temperature": 1.0, "top_p": 0.95}, L.MACHINE_ID)
        self.assertEqual(L.default_id("presets"), L.MACHINE_ID)
        L.store_action("presets", {"action": "set_default", "id": items[0]["id"]})
        self.assertEqual(L.default_id("presets"), items[0]["id"])
        L.store_action("presets", {"action": "set_default", "id": ""})     # back to the model's values, by hand
        self.assertEqual(L.default_id("presets"), L.MACHINE_ID)            # ... "Machine Default" while it exists
        with self.assertRaises(L.LoaderError):
            L.store_action("presets", {"action": "set_default", "id": "nope"})


class PageRules(unittest.TestCase):
    """serve/web/app.js resolveSettings(), run in Node when it is installed (else skipped): which settings a page uses
    on opening, by what it remembers (chat_sel in its localStorage)."""

    @classmethod
    def setUpClass(cls):
        import shutil
        cls.node = shutil.which("node")
        if not cls.node:
            raise unittest.SkipTest("node is not installed")
        src = (ROOT / "serve" / "web" / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
        grab = lambda rx: re.search(rx, src, re.S).group(0)   # noqa: E731
        cls.code = "\n".join([
            grab(r"const FALLBACK_SAMPLING = .*?\n\}\n"),
            "let chatSel; let presetDefault = null; let presets = [];",
            grab(r"const MACHINE_PRESET = .*?function resolveSettings\(\) \{.*?\n\}\n"),
        ]).replace("let chatSel = store.get(\"chat_sel\", \"default\");", "").replace(
            "let presetDefault = null;             // the default preset's id (GET /presets), null = the model's values", "")

    def run_js(self, sel, presets_, default, model, custom=None):
        import subprocess
        prog = (f"const _ls = {{chat_sel: {json.dumps(sel)}, sampling: {json.dumps(custom or {})}}};\n"
                "const store = {get: (k, d) => (k in _ls ? _ls[k] : d), set: (k, v) => { _ls[k] = v; }};\n"
                + self.code +
                f"\nchatSel = _ls.chat_sel; presets = {json.dumps(presets_)}; presetDefault = {json.dumps(default)};"
                f" modelDefaults = {json.dumps(model)};\n"
                "const s = resolveSettings(); console.log(JSON.stringify({s, sel: chatSel}));")
        out = subprocess.run([self.node, "-e", prog], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_cases(self):
        md = {"id": "machine-default", "name": "Machine Default", "data": {"temperature": 0.8, "top_k": 30}}
        mine = {"id": "preset-1", "name": "Preciso", "data": {"temperature": 0.1}}
        orca = {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
        r = self.run_js("default", [], None, orca)                        # nothing chosen, no wizard: the model's
        self.assertEqual((r["s"]["temperature"], r["s"]["top_k"], r["s"]["thinking"]), (1.0, 20, "high"))
        r = self.run_js("default", [md, mine], "machine-default", orca)   # the default follows Machine Default
        self.assertEqual((r["s"]["temperature"], r["s"]["top_k"], r["s"]["top_p"]), (0.8, 30, 0.95))
        r = self.run_js("preset:preset-1", [md, mine], "machine-default", orca)   # the preset used last
        self.assertEqual((r["s"]["temperature"], r["sel"]), (0.1, "preset:preset-1"))
        r = self.run_js("preset:gone", [md], "machine-default", orca)     # deleted: back to the default
        self.assertEqual((r["s"]["temperature"], r["sel"]), (0.8, "default"))
        r = self.run_js("custom", [md], "machine-default", orca, {"temperature": 0.33})
        self.assertEqual(r["s"]["temperature"], 0.33)                      # values edited here
        r = self.run_js("default", [], None, {})                          # the model declares nothing: the card's
        self.assertEqual((r["s"]["temperature"], r["s"]["top_p"], r["s"]["top_k"]), (1.0, 0.95, 20))


class Language(unittest.TestCase):
    """The language: --lang / STRATA_LANG > the per-user setting > English (never the OS's); GET / POST /lang."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.tmp.name})
        self.env.start()
        os.environ.pop("STRATA_LANG", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_rules(self):
        self.assertEqual(L.ui_lang(), "en")                        # nothing chosen: English
        L.set_ui_lang("it")
        self.assertEqual(L.ui_lang(), "it")
        with mock.patch.dict(os.environ, {"STRATA_LANG": "en"}):
            self.assertEqual(L.ui_lang(), "en")                    # --lang / STRATA_LANG win
        L.set_ui_lang("auto")
        self.assertEqual((L.ui_lang(), L.load_settings().get("lang")), ("en", None))
        with self.assertRaises(L.LoaderError):
            L.set_ui_lang("fr")

    def test_endpoint(self):
        tok = ByteTokenizer()
        svc = Service(MockEngine(tok, "ok"), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        httpd = serve(svc, port=0)
        host = f"127.0.0.1:{httpd.server_address[1]}"

        def call(method, body=None):
            req = urllib.request.Request(f"http://{host}/lang", method=method,
                                         headers={"Content-Type": "application/json", "Origin": f"http://{host}"},
                                         data=None if body is None else json.dumps(body).encode())
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read())
        try:
            self.assertEqual(call("GET"), {"lang": "en", "saved": None})
            self.assertEqual(call("POST", {"lang": "it"}), {"lang": "it", "saved": "it"})
            self.assertEqual(L.load_settings()["lang"], "it")
            self.assertEqual(call("POST", {"lang": "auto"}), {"lang": "en", "saved": None})
        finally:
            httpd.shutdown()
            httpd.server_close()
            os.environ.pop("STRATA_LANG", None)

    def test_prefs(self):
        """GET / POST /prefs (About > Settings): the language and the share of RAM and commit every plan keeps free."""
        tok = ByteTokenizer()
        svc = Service(MockEngine(tok, "ok"), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        httpd = serve(svc, port=0)
        host = f"127.0.0.1:{httpd.server_address[1]}"

        def call(method, body=None):
            req = urllib.request.Request(f"http://{host}/prefs", method=method,
                                         headers={"Content-Type": "application/json", "Origin": f"http://{host}"},
                                         data=None if body is None else json.dumps(body).encode())
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.loads(e.read())
        try:
            code, v = call("GET")
            self.assertEqual((code, v["lang"], v["free_share"]["value"]), (200, "en", L.FREE_SHARE_DEFAULT))
            code, v = call("POST", {"free_share": 0.2})
            self.assertEqual((code, v["free_share"]["value"], v["saved"]), (200, 0.2, None))   # the language stays
            self.assertEqual(L.free_share(), 0.2)                        # every plan follows it
            for bad in (0.9, 0.05, "lots", True):
                self.assertEqual(call("POST", {"free_share": bad})[0], 400, bad)
            self.assertEqual(call("POST", {"lang": "fr", "free_share": 0.3})[0], 400)
            self.assertEqual(L.free_share(), 0.2)                        # one bad value: nothing saved
            code, v = call("POST", {"lang": "it", "free_share": 0.25})
            self.assertEqual((code, v["saved"], v["free_share"]["value"]), (200, "it", 0.25))
            with mock.patch("ipaddress.IPv4Address.is_loopback", new=False):     # another PC: not from there
                self.assertEqual(call("POST", {"free_share": 0.3})[0], 403)
        finally:
            httpd.shutdown()
            httpd.server_close()
            os.environ.pop("STRATA_LANG", None)


if __name__ == "__main__":
    unittest.main()
