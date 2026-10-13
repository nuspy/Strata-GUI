"""serve/test_model_list.py - GET /v1/models lists the served model (and its aliases) and the models folder's other
ready models (serve/model_list.py), in the OpenAI and the Anthropic shapes; a request that names an unloaded listed
model is refused with a 404 while every other name is served as before; the Loader's load-profile summaries are
planned with the running engine's memory given back.  Against the mock engine, on ports the OS picks.

    python -m unittest serve.test_model_list
"""
from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from serve import loader as L
from serve import model_list
from serve import models as M
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, MockEngine, Service, serve
from serve.test_loader import CFG, snap_today

ROOT = Path(__file__).resolve().parents[1]
SERVED = "orcarouter-iq3_xxs"


def other(mid, name=None, ctx=262144, vision=False, path=None, arg=None):
    """One folder model as model_list.folder_models() gives it."""
    path = path or f"C:/models/{mid}/{mid}-00001-of-00002.gguf"
    return {"id": mid, "name": name or mid, "path": path, "arg": arg or mid, "created": 1760000000,
            "context_length": ctx, "vision": vision, "quant": "IQ3_XXS", "size_bytes": 1, "publisher": None,
            "names": {mid.casefold(), Path(path).name.casefold(), model_list._norm(path)}}


class Http(unittest.TestCase):
    def setUp(self):
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "</think>\n\nok", max_context=8192), tok,
                           ChatTemplate(ROOT / "serve/chat_template.jinja"), model_name=SERVED)
        self.svc.set_aliases(["qwen", "local-model"])
        self.svc.served_model_path = "C:/models/orca/OrcaRouter-IQ3_XXS-00001-of-00002.gguf"
        self.items = [other("qwen3.8-flash-next-iq4_nl", "Qwen3.8-Flash-Next-IQ4_NL", vision=True),
                      other("coder-iq3_xxs", ctx=None),
                      other(SERVED, "OrcaRouter-IQ3_XXS", path=self.svc.served_model_path)]   # the served file
        self.svc.model_catalog = model_list.Catalog(lambda: list(self.items))
        self.svc.model_catalog.refresh()
        self.httpd = serve(self.svc, port=0)
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            h = dict(headers or {})
            if body is not None:
                h.setdefault("Content-Type", "application/json")
            c.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=h)
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"null")
        finally:
            c.close()

    def test_openai_list(self):
        code, body = self.req("GET", "/v1/models")
        self.assertEqual(code, 200)
        data = body["data"]
        self.assertEqual([m["id"] for m in data], [SERVED, "qwen", "local-model", "coder-iq3_xxs",
                                                   "qwen3.8-flash-next-iq4_nl"])
        self.assertEqual([m["status"]["value"] for m in data], ["loaded"] * 3 + ["unloaded"] * 2)
        self.assertEqual(data[0]["aliases"], ["qwen", "local-model"])        # #297 as before
        self.assertEqual(data[1]["alias_of"], SERVED)
        self.assertEqual((data[0]["meta"]["n_ctx"], data[0]["owned_by"]), (8192, "strata"))
        self.assertEqual(data[0]["path"], self.svc.served_model_path)        # bound to 127.0.0.1: the paths
        iq4 = data[4]
        self.assertEqual((iq4["context_length"], iq4["meta"], iq4["display_name"]),
                         (262144, {"n_ctx_train": 262144}, "Qwen3.8-Flash-Next-IQ4_NL"))
        self.assertEqual(iq4["architecture"]["input_modalities"], ["text", "image"])
        self.assertNotIn("context_length", data[3])
        # strata_bench reads the served context from any entry's meta.n_ctx: only the served model has one
        self.assertEqual({(m.get("meta") or {}).get("n_ctx") for m in data}, {8192, None})
        self.assertEqual(self.req("GET", "/models")[1], body)

    def test_anthropic_list(self):
        for headers in ({"anthropic-version": "2023-06-01"}, {"x-api-key": "k"}):
            with self.subTest(headers=headers):
                code, body = self.req("GET", "/v1/models", headers=headers)
                self.assertEqual(code, 200)
                self.assertEqual(set(body), {"data", "has_more", "first_id", "last_id"})
                self.assertEqual(body["data"][0], {"type": "model", "id": SERVED, "display_name": SERVED,
                                                   "created_at": body["data"][0]["created_at"]})
                self.assertEqual(body["data"][-1]["created_at"], "2025-10-09T08:53:20Z")
                self.assertEqual((body["has_more"], body["first_id"], body["last_id"]),
                                 (False, SERVED, "qwen3.8-flash-next-iq4_nl"))
        code, body = self.req("GET", "/v1/models", headers={"x-api-key": "k", "Authorization": "Bearer k"})
        self.assertEqual(body["object"], "list")

    def test_one_model(self):
        code, m = self.req("GET", "/v1/models/" + SERVED)
        self.assertEqual((code, m["status"]["value"]), (200, "loaded"))
        code, m = self.req("GET", "/v1/models/local-model")
        self.assertEqual((code, m["alias_of"]), (200, SERVED))
        code, m = self.req("GET", "/v1/models/" + quote("Coder-IQ3_XXS"))
        self.assertEqual((code, m["id"], m["status"]["value"]), (200, "coder-iq3_xxs", "unloaded"))
        code, m = self.req("GET", "/v1/models/coder-iq3_xxs", headers={"anthropic-version": "2023-06-01"})
        self.assertEqual((code, m["type"], m["id"]), (200, "model", "coder-iq3_xxs"))
        code, e = self.req("GET", "/v1/models/nope")
        self.assertEqual((code, e["error"]["code"]), (404, "model_not_found"))
        code, e = self.req("GET", "/v1/models/nope", headers={"anthropic-version": "2023-06-01"})
        self.assertEqual((code, e["error"]["type"]), (404, "not_found_error"))

    def test_paths_only_on_a_loopback_server(self):
        self.assertTrue(model_list.is_loopback("127.0.0.1") and model_list.is_loopback("::1"))
        self.assertFalse(model_list.is_loopback("0.0.0.0") or model_list.is_loopback("10.0.0.2"))
        self.assertFalse(any("path" in m for m in model_list.listing(self.svc, local=False)))
        message = model_list.refusal(self.svc, "coder-iq3_xxs", local=False)
        self.assertNotIn("C:/models", message)
        self.assertIn("Avvia-Strata.ps1 --model coder-iq3_xxs", message)
        self.items.append(other("dup-x", path="C:/models/b/dup.gguf", arg="C:/models/b/dup.gguf"))
        self.svc.model_catalog.refresh()
        self.assertIn('--model "<the path of dup.gguf>"', model_list.refusal(self.svc, "dup-x", local=False))
        self.assertIn('--model "C:/models/b/dup.gguf"', model_list.refusal(self.svc, "dup-x", local=True))

    def test_an_unloaded_model_is_refused(self):
        msgs = [{"role": "user", "content": "hi"}]
        for asked in ("coder-iq3_xxs", "CODER-IQ3_XXS", "coder-iq3_xxs-00001-of-00002.gguf",
                      "C:/models/coder-iq3_xxs/coder-iq3_xxs-00001-of-00002.gguf"):
            with self.subTest(asked=asked):
                code, e = self.req("POST", "/v1/chat/completions", {"model": asked, "messages": msgs, "max_tokens": 4})
                self.assertEqual((code, e["error"]["code"]), (404, "model_not_found"))
                self.assertIn("not loaded", e["error"]["message"])
                self.assertIn("Loader", e["error"]["message"])
                self.assertIn(".\\Avvia-Strata.ps1 --model coder-iq3_xxs", e["error"]["message"])
        code, e = self.req("POST", "/v1/messages", {"model": "coder-iq3_xxs", "messages": msgs, "max_tokens": 4})
        self.assertEqual((code, e["type"], e["error"]["type"]), (404, "error", "not_found_error"))
        code, e = self.req("POST", "/v1/responses", {"model": "coder-iq3_xxs", "input": "hi", "max_output_tokens": 4})
        self.assertEqual((code, e["error"]["code"]), (404, "model_not_found"))

    def test_other_names_are_served_as_before(self):
        msgs = [{"role": "user", "content": "hi"}]
        for asked, want in ((SERVED, SERVED), ("qwen", "qwen"), ("local-model", "local-model"), ("x", SERVED),
                            ("default", SERVED), ("", SERVED), (None, SERVED), ("something-else", SERVED),
                            ("OrcaRouter-IQ3_XXS", SERVED)):              # the served file's own name
            with self.subTest(asked=asked):
                body = {"messages": msgs, "max_tokens": 4}
                if asked is not None:
                    body["model"] = asked
                code, out = self.req("POST", "/v1/chat/completions", body)
                self.assertEqual((code, out.get("model")), (200, want), out)
                code, out = self.req("POST", "/v1/messages", body)
                self.assertEqual(code, 200, out)

    def test_before_the_first_scan_nothing_is_refused_and_nothing_waits(self):
        gate = threading.Event()

        def slow():
            gate.wait(10)
            return list(self.items)
        self.svc.model_catalog = model_list.Catalog(slow)
        try:
            t0 = time.monotonic()
            code, _ = self.req("POST", "/v1/chat/completions", {"model": "coder-iq3_xxs", "max_tokens": 4,
                                                                 "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(code, 200)
            self.assertLess(time.monotonic() - t0, 5)
        finally:
            gate.set()

    def test_lazy_server_lists_everything_unloaded(self):
        self.svc.engine.unloaded = True                    # --lazy: loads on the first request
        self.svc.loaded = lambda: False
        try:
            data = self.req("GET", "/v1/models")[1]["data"]
            self.assertEqual({m["status"]["value"] for m in data}, {"unloaded"})
            self.assertEqual(data[0]["id"], SERVED)
        finally:
            del self.svc.loaded
            del self.svc.engine.unloaded

    def test_without_a_catalog_only_the_served_model(self):
        del self.svc.model_catalog
        self.assertEqual([m["id"] for m in self.req("GET", "/v1/models")[1]["data"]], [SERVED, "qwen", "local-model"])


class Folder(unittest.TestCase):
    """folder_models(): the Loader's listing, its ready models only, with the slugs --model takes."""

    def test_ready_models_with_slugs(self):
        recs = [{"id": "C:/m/a/Orca-IQ3_XXS-00001-of-00002.gguf", "slug": "orca-iq3_xxs", "name": "Orca-IQ3_XXS",
                 "file": "Orca-IQ3_XXS-00001-of-00002.gguf", "status": "ready", "kind": "model",
                 "context_length": 262144, "projectors": ["C:/m/a/mmproj.gguf"], "quant": "IQ3_XXS", "size_bytes": 9},
                {"id": "C:/m/b/Orca-IQ3_XXS-00001-of-00002.gguf", "slug": "orca-iq3_xxs", "name": "Orca-IQ3_XXS",
                 "file": "Orca-IQ3_XXS-00001-of-00002.gguf", "status": "ready", "kind": "model", "projectors": []},
                {"id": "C:/m/c/Other.gguf", "slug": "other", "name": "Other", "file": "Other.gguf",
                 "status": "prepare", "kind": "model"}]
        with mock.patch.object(M, "listing", return_value={"models": recs}) as listing:
            got = model_list.folder_models("C:/m/a/Orca-IQ3_XXS-00001-of-00002.gguf")
        listing.assert_called_once_with("C:/m/a/Orca-IQ3_XXS-00001-of-00002.gguf")
        self.assertEqual(len(got), 2)                                       # "prepare" is not servable yet
        self.assertTrue(all(e["id"].startswith("orca-iq3_xxs-") for e in got))   # the same slug: told apart
        self.assertEqual(got[0]["arg"], recs[0]["id"])                       # --model takes the path then
        self.assertEqual((got[0]["context_length"], got[0]["vision"], got[1]["vision"]), (262144, True, False))
        self.assertIn("orca-iq3_xxs", got[0]["names"])


class ProfileSummaries(unittest.TestCase):
    """The Loader's load-profile summaries: planned now, with the running engine's memory given back (as the Loader's
    own plan), not the summary saved with the profile nor the little the running engine leaves free."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.dir.name})
        self.env.start()
        self.path = Path(self.dir.name) / "strata-orca.json"
        self.path.write_text(json.dumps(CFG, indent=1), encoding="utf-8")
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "ok", max_context=4096), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        self.svc.config_path = str(self.path)
        self.svc.loader_snapshot = lambda cfg, prof: snap_today(loaded=True)    # the model loaded, 6 GB free
        self.httpd = serve(self.svc, port=0)
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        self.dir.cleanup()

    def call(self, method, path, body=None):
        c = http.client.HTTPConnection(self.host, timeout=30)
        try:
            c.request(method, path, body=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json", "Origin": f"http://{self.host}"})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def test_summaries_are_the_loaders_plan(self):
        form = {**L.form_from_config(CFG), "max_context": 131072}
        stale = {"vram_gib": 5.0, "decode": 15, "fits": False, "model_name": "OrcaRouter"}
        status, r = self.call("POST", "/loader/profiles", {"action": "save", "name": "Machine Default",
                                                           "data": {"form": form, "summary": stale}})
        self.assertEqual(status, 200, r)
        status, r = self.call("GET", "/loader/profiles")
        self.assertEqual(status, 200)
        mine = next(x for x in r["items"] if x["name"] == "Machine Default")["data"]["summary"]
        status, p = self.call("POST", "/loader/predict", {"form": form})
        self.assertEqual(status, 200, p)
        self.assertEqual(mine["vram_gib"], round(p["plan"]["vram"]["needed_mib"] / 1024, 1))
        self.assertEqual((mine["decode"], mine["fits"], mine["model_name"]), (p["speed"]["decode"], True, "OrcaRouter"))
        self.assertGreater(mine["decode"], 15)
        # what the plan would say if the running engine's memory counted as used by others
        held = snap_today(loaded=False)
        prof = {**L.DEFAULT_PROFILE, "sources": {}}
        naive = L.plan(L.validate(form), prof, held)
        self.assertGreater(mine["vram_gib"], round(naive["vram"]["needed_mib"] / 1024, 1))
        safe = r["items"][0]
        self.assertEqual(safe["id"], L.SAFE_PROFILE_ID)
        self.assertTrue(safe["data"]["summary"]["vram_gib"] and safe["data"]["summary"]["decode"])
        self.assertTrue(safe["data"]["summary"]["fits"])
        # the store keeps what was saved: the live figures are only in the answer
        self.assertEqual(L.load_store("profiles")[0]["data"]["summary"], stale)


if __name__ == "__main__":
    unittest.main()
