"""serve/test_model_catalog.py - the curated catalog (serve/model_catalog.json) and its download job (serve/model_catalog.py),
with NO network: a local server plays the Hub (Range requests, a gated repository, a redirect to a second "CDN" host,
dropped connections, a wrong file) and serves small fake files.

Covers the catalog's schema, resume, a dropped connection, a wrong SHA-256, cancel, the paths a file may be written to,
the disk preflight, a gated repository without and with a token, the token not following a redirect to another host,
reuse of a file the folder already holds (hard link, by hash), one job at a time, the MTP runtime's place, the fit rule.

    python -m unittest serve.test_model_catalog
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from serve import loader_api
from serve import model_catalog as MC
from serve import models as M

ROOT = Path(__file__).resolve().parents[1]
REV = "a" * 40
TOKEN = "hf_testtoken0123456789"


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def blob(seed: int, n: int) -> bytes:
    return bytes((seed * 31 + i * 7 + (i >> 8)) & 255 for i in range(n))


FILES = {
    "S/model-00001-of-00002.gguf": blob(1, 300_000),
    "S/model-00002-of-00002.gguf": blob(2, 200_000),
    "mmproj-x.gguf": blob(3, 50_000),
    "strata/rt/dense.bin": blob(4, 20_000),
    "strata/rt/dense.txt": blob(5, 1_880),
    "strata/rt/draft_vocab.bin": blob(6, 4_000),
    "strata/rt/experts.bin": blob(7, 60_000),
}


class Hub(BaseHTTPRequestHandler):
    """A fake Hub: GET /<owner>/<repo>/resolve/<rev>/<path> with Range, optional Bearer check, redirect, faults."""
    protocol_version = "HTTP/1.1"
    cfg: dict = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        c = self.server.cfg
        c["seen"].append({"path": self.path, "auth": self.headers.get("Authorization"), "range": self.headers.get("Range")})
        m = re.match(r"^/[^/]+/[^/]+/resolve/[0-9a-f]{40}/(.+)$", self.path)
        if c.get("redirect_to"):
            self.send_response(302)
            self.send_header("Location", c["redirect_to"] + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if c.get("need_auth") and self.headers.get("Authorization") != f"Bearer {c['need_auth']}":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not m or m.group(1) not in c["files"]:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        name = m.group(1)
        data = c.get("wrong", {}).get(name, c["files"][name])
        start = 0
        rng = self.headers.get("Range")
        if rng and not c.get("ignore_range"):
            start = int(re.match(r"bytes=(\d+)-", rng).group(1))
        if start >= len(data):
            self.send_response(416)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = data[start:]
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        drop = c.get("drop_once", {}).get(name)
        if drop and not c.setdefault("dropped", set()).__contains__(name):
            c["dropped"].add(name)
            self.wfile.write(body[:drop])
            self.wfile.flush()
            self.close_connection = True
            return
        slow = c.get("hold", {}).get(name)
        if slow:
            self.wfile.write(body[:slow])
            self.wfile.flush()
            c["held"].set()
            c["release"].wait(10)
            body = body[slow:]
        try:
            self.wfile.write(body)
        except OSError:
            self.close_connection = True


def serve(cfg: dict) -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    srv.cfg = {"files": FILES, "seen": [], "held": threading.Event(), "release": threading.Event(), **cfg}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def fake_catalog(gated=False) -> dict:
    def f(path, role="model", dest=None):
        d = {"path": path, "size": len(FILES[path]), "sha256": sha(FILES[path]), "role": role}
        if dest:
            d["dest"] = dest
        return d
    files = [f("S/model-00001-of-00002.gguf"), f("S/model-00002-of-00002.gguf"), f("mmproj-x.gguf", "projector")]
    rt = [f(f"strata/rt/{n}", "runtime", {"base": "engine", "path": f"mtp/rt/{n}"}) for n in
          ("dense.bin", "dense.txt", "draft_vocab.bin", "experts.bin")]

    def variant(vid, fs):
        return {"id": vid, "quant": vid, "repo": "own/repo", "revision": REV, "files": fs,
                "model_bytes": sum(x["size"] for x in fs if x["role"] == "model"), "total_bytes": sum(x["size"] for x in fs),
                "needs_compat_bf16": False, "compat_tensors": 0, "tested": "header", "experts_gib": 1.0, "bits_per_weight": 2.0,
                "ram": {"gb": 48, "min_gb": 32, "min_vram_gb": 24, "source": {"en": "x", "it": "x"}},
                "tip": {"en": "tip", "it": "suggerimento"}, "about": {"en": "about", "it": "informazioni"}}
    t = lambda s: {"en": s, "it": s + " (it)"}   # noqa: E731
    return {"version": 1, "entries": [{
        "id": "fake", "arch": "qwen4exp", "kind": "uncensored", "title": t("Fake"), "by": "me", "repo": "own/repo",
        "url": "https://huggingface.co/own/repo", "gated": gated, "tip": t("tip"), "about": t("about"),
        "licenses": {"repo": {"label": "apache-2.0", "url": "https://huggingface.co/own/repo"},
                     "base": {"label": "Qwen Community License 1.0", "url": "https://huggingface.co/Qwen/Qwen3.8-Flash-Next"}},
        "variants": [variant("Q2_0", files), variant("WITHRT", files + rt)]}]}


class RealCatalog(unittest.TestCase):
    def test_the_committed_catalog_is_valid(self):
        data = json.loads(MC.CATALOG_FILE.read_text(encoding="utf-8"))
        self.assertEqual(MC.validate(data), [])
        ids = [e["id"] for e in data["entries"]]
        self.assertEqual(len(ids), len(set(ids)))
        for e in data["entries"]:
            self.assertLessEqual(len(e["tip"]["en"]), 160)
            for v in e["variants"]:
                self.assertRegex(v["revision"], r"^[0-9a-f]{40}$")
                self.assertLessEqual(max(len(v["tip"]["en"]), len(v["tip"]["it"])), 160)
                self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) and f["size"] > 0 for f in v["files"]))
                self.assertIn(v["tested"], ("run", "header"))
        # nothing the survey marked incompatible or redundant, and the control vector is not a model
        self.assertNotIn("alesha", json.dumps(data).lower())
        arch = {e["id"]: e["arch"] for e in data["entries"]}
        self.assertEqual(arch["heretic-qwen36"], "qwen35moe")
        orca = next(e for e in data["entries"] if e["id"] == "orca-uncensored")
        self.assertTrue(orca["gated"])
        self.assertEqual([v["id"] for v in orca["variants"]], ["IQ3_XXS", "IQ4_XS", "Q4_K_M"])
        self.assertEqual([v["tested"] for v in orca["variants"]], ["run", "header", "header"])
        nv = next(e for e in data["entries"] if e["id"] == "nvfp4")
        self.assertEqual((nv["variants"], nv["setup_only"]["family"]), ([], "nvfp4"))

    def test_the_setup_families_match_setup_py(self):
        sys.path.insert(0, str(ROOT))
        import setup
        data = json.loads(MC.CATALOG_FILE.read_text(encoding="utf-8"))
        sh = {**setup.UNSLOTH_SHARDS, **setup.UNSLOTH_IQ4_XS_SHARDS, **setup.UNSLOTH_BIG_SHARDS}
        uns = next(e for e in data["entries"] if e["id"] == "unsloth")
        for v in uns["variants"]:
            for f in v["files"]:
                if f["role"] == "model":
                    self.assertEqual(sh[f["path"].rsplit("/", 1)[-1]], (f["size"], f["sha256"]))
            self.assertEqual(v["revision"], setup.HF_REVISIONS["unsloth/Qwen3.8-Flash-Next-GGUF"])
        q36 = next(e for e in data["entries"] if e["id"] == "qwen36")
        for v in q36["variants"]:
            for f in v["files"]:
                name = f["path"].rsplit("/", 1)[-1]
                if name in setup.QWEN36_FILES:
                    self.assertEqual(setup.QWEN36_FILES[name], (f["size"], f["sha256"]))

    def test_the_validator_refuses_what_it_should(self):
        base = fake_catalog()
        self.assertEqual(MC.validate(base), [])

        def bad(mut):
            d = json.loads(json.dumps(base))
            mut(d)
            return MC.validate(d)
        v = lambda d: d["entries"][0]["variants"][0]   # noqa: E731
        self.assertTrue(bad(lambda d: v(d)["files"][0].__setitem__("path", "../evil.gguf")))
        self.assertTrue(bad(lambda d: v(d)["files"][0].__setitem__("path", "/abs/evil.gguf")))
        self.assertTrue(bad(lambda d: v(d)["files"][0].__setitem__("path", "a\\b.gguf")))
        self.assertTrue(bad(lambda d: v(d)["files"][0].__setitem__("sha256", "zz")))
        self.assertTrue(bad(lambda d: v(d)["files"][0].__setitem__("size", 0)))
        self.assertTrue(bad(lambda d: v(d).__setitem__("revision", "main")))
        self.assertTrue(bad(lambda d: d["entries"][0]["tip"].__setitem__("en", "x" * 161)))
        self.assertTrue(bad(lambda d: d["entries"][0]["about"].pop("it")))
        self.assertTrue(bad(lambda d: v(d)["files"][0].__setitem__("dest", {"base": "engine", "path": "../../x"})))
        self.assertTrue(bad(lambda d: v(d).__setitem__("total_bytes", 1)))


class Job(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        (t / "models").mkdir()
        (t / "engine").mkdir()
        self.patches = [mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": str(t / "data")}),
                        mock.patch.object(M, "ROOT", t / "engine"), mock.patch.object(M, "DISK_MARGIN", 0),
                        mock.patch.object(MC, "BACKOFF", (0.01,) * 4), mock.patch.object(MC, "IO_TIMEOUT", 5)]
        for p in self.patches:
            p.start()
        for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_ENDPOINT", "HF_TOKEN_PATH", "HF_HOME"):
            os.environ.pop(k, None)
        os.environ["HOME"] = os.environ["USERPROFILE"] = str(t / "home")        # no Hugging Face CLI token file
        M.set_models_dir(str(t / "models"))
        self.models, self.engine = t / "models", t / "engine"
        self.servers = []
        MC._loaded.clear()
        MC._loaded.update(fake_catalog())
        MC._OPENER[0] = None
        MC._cancel.clear()
        with MC._job_lock:
            MC._job.clear()
            MC._job["phase"] = "idle"

    def tearDown(self):
        MC._cancel.set()
        self.wait(timeout=10)
        for s in self.servers:
            s.cfg["release"].set()
            s.shutdown()
            s.server_close()
        for p in reversed(self.patches):
            p.stop()
        MC._loaded.clear()
        self.tmp.cleanup()

    def hub(self, **cfg):
        srv, url = serve(cfg)
        self.servers.append(srv)
        return srv, url

    def point(self, url, gated=False):
        """The catalog's downloads go to `url` (the fake Hub), which is the only origin that may see a token."""
        os.environ["HF_ENDPOINT"] = url          # put back by setUp's patch.dict in tearDown (a nested patch.dict stopped
                                                 # after it would bring back the deleted temporary HOME)
        o = mock.patch.object(MC, "TOKEN_ORIGINS", {url})
        o.start()
        self.addCleanup(o.stop)
        if gated:
            MC._loaded.clear()
            MC._loaded.update(fake_catalog(gated=True))

    def wait(self, timeout=45.0) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            j = MC.job_state()
            if j["phase"] != "running":
                return j
            time.sleep(0.02)
        return MC.job_state()

    def vdir(self, v="Q2_0") -> Path:
        return self.models / "fake" / v

    def test_download_writes_the_files_and_marks_like_setup(self):
        srv, url = self.hub()
        self.point(url)
        code, body = MC.start("fake", "Q2_0")
        self.assertEqual(code, 202, body)
        j = self.wait()
        self.assertEqual(j["phase"], "done", j)
        for path in ("model-00001-of-00002.gguf", "model-00002-of-00002.gguf", "mmproj-x.gguf"):
            p = self.vdir() / path
            data = FILES[path if path != "model-00001-of-00002.gguf" and path != "model-00002-of-00002.gguf" else "S/" + path]
            self.assertEqual(p.read_bytes(), data)
            self.assertEqual(p.with_name(p.name + ".done").read_text(encoding="utf-8"), f"sha256 {sha(data)}")
            self.assertFalse(p.with_name(p.name + ".part").exists())
        self.assertEqual((j["files_done"], j["files_total"], j["bytes_done"], j["bytes_total"]), (3, 3, 550_000, 550_000))
        self.assertEqual(j["steps"][0]["state"], "done")
        self.assertTrue((M.data_dir() / "download-fake-Q2_0.log").is_file())
        # the view says it is complete and verified
        view = MC.view({"ram_gb": 64, "vram_gb": 12})
        loc = view["entries"][0]["variants"][0]["local"]
        self.assertTrue(loc["complete"])
        self.assertTrue(all(x["state"] == "complete" and x["verified"] for x in loc["files"]))
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)          # again: everything already here
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(sum(1 for s in srv.cfg["seen"] if "model-00001" in s["path"]), 1)

    def test_resume_from_a_part_file_with_a_range_request(self):
        srv, url = self.hub()
        self.point(url)
        self.vdir().mkdir(parents=True)
        first = self.vdir() / "model-00001-of-00002.gguf"
        first.with_name(first.name + ".part").write_bytes(FILES["S/model-00001-of-00002.gguf"][:120_000])
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(first.read_bytes(), FILES["S/model-00001-of-00002.gguf"])
        ranges = [s["range"] for s in srv.cfg["seen"] if "model-00001" in s["path"]]
        self.assertEqual(ranges, ["bytes=120000-"])

    def test_a_dropped_connection_is_retried_from_where_it_stopped(self):
        srv, url = self.hub(drop_once={"S/model-00001-of-00002.gguf": 90_000})
        self.point(url)
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        j = self.wait()
        self.assertEqual(j["phase"], "done", j)
        self.assertEqual((self.vdir() / "model-00001-of-00002.gguf").read_bytes(), FILES["S/model-00001-of-00002.gguf"])
        ranges = [s["range"] for s in srv.cfg["seen"] if "model-00001" in s["path"]]
        self.assertEqual(ranges[0], "bytes=0-")
        self.assertTrue(ranges[1].startswith("bytes=") and ranges[1] != "bytes=0-")

    def test_a_server_that_ignores_range_restarts_the_file(self):
        srv, url = self.hub(ignore_range=True)
        self.point(url)
        self.vdir().mkdir(parents=True)
        p = self.vdir() / "mmproj-x.gguf"
        p.with_name(p.name + ".part").write_bytes(b"garbage-start")
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(p.read_bytes(), FILES["mmproj-x.gguf"])

    def test_a_wrong_file_is_deleted_and_the_job_says_so(self):
        srv, url = self.hub(wrong={"mmproj-x.gguf": blob(99, 50_000)})
        self.point(url)
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        j = self.wait()
        self.assertEqual((j["phase"], j["error_kind"]), ("error", "sha"))
        self.assertIn("wrong SHA-256", j["message"]["en"])
        self.assertIn("sbagliato", j["message"]["it"])
        p = self.vdir() / "mmproj-x.gguf"
        self.assertFalse(p.exists() or p.with_name(p.name + ".part").exists() or p.with_name(p.name + ".done").exists())
        self.assertTrue((self.vdir() / "model-00001-of-00002.gguf").exists())      # the good ones stay

    def test_a_hash_mismatch_of_a_file_already_there_replaces_it(self):
        srv, url = self.hub()
        self.point(url)
        self.vdir().mkdir(parents=True)
        p = self.vdir() / "mmproj-x.gguf"
        p.write_bytes(blob(50, 50_000))                           # right size, other bytes, no mark
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(p.read_bytes(), FILES["mmproj-x.gguf"])

    def test_cancel_keeps_the_part_file_and_resume_finishes(self):
        key = "S/model-00001-of-00002.gguf"
        srv, url = self.hub(hold={key: 100_000})
        self.point(url)
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertTrue(srv.cfg["held"].wait(10))
        time.sleep(0.2)
        self.assertEqual(MC.cancel()[0], 202)
        srv.cfg["release"].set()
        j = self.wait()
        self.assertEqual(j["phase"], "cancelled", j)
        part = self.vdir() / "model-00001-of-00002.gguf.part"
        self.assertTrue(part.is_file() and part.stat().st_size > 0)
        self.assertEqual(MC.cancel()[0], 409)
        srv.cfg["hold"] = {}
        MC._cancel.clear()
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual((self.vdir() / "model-00001-of-00002.gguf").read_bytes(), FILES[key])

    def test_one_job_at_a_time(self):
        srv, url = self.hub(hold={"S/model-00001-of-00002.gguf": 1000})
        self.point(url)
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertTrue(srv.cfg["held"].wait(10))
        code, body = MC.start("fake", "WITHRT")
        self.assertEqual(code, 409)
        self.assertEqual(body["error"]["type"], "busy")
        self.assertIn("già in corso", body["error"]["message_it"])
        srv.cfg["release"].set()
        self.wait()

    def test_nothing_is_written_outside_the_models_folder(self):
        self.assertFalse(MC._inside(self.models / ".." / "x", self.models))
        self.assertTrue(MC._inside(self.models / "a" / "b", self.models))
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, self.models / "fake", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symbolic links here")
        srv, url = self.hub()
        self.point(url)
        MC.start("fake", "Q2_0")
        j = self.wait()
        self.assertEqual(j["phase"], "error")
        self.assertEqual(list(outside.iterdir()), [])

    def test_disk_preflight_in_both_languages(self):
        srv, url = self.hub()
        self.point(url)
        code, body = MC.start("fake", "Q2_0", disk_free={"models": 100_000, "engine": 10**12})
        self.assertEqual(code, 409)
        self.assertEqual(body["error"]["type"], "preflight")
        self.assertIn("disk:", body["error"]["message"])
        self.assertIn("disco:", body["error"]["message_it"])
        self.assertEqual(MC.job_state()["phase"], "idle")
        self.assertEqual(MC.start("fake", "Q2_0", disk_free={"models": 10**12, "engine": 10**12})[0], 202)
        self.wait()

    def test_models_folder_not_set_and_unknown_ids(self):
        s = M.load_settings()
        s.pop("models_dir")
        M._write_json(M.settings_path(), s)
        self.assertEqual(MC.start("fake", "Q2_0")[0], 400)
        M.set_models_dir(str(self.models))
        self.assertEqual(MC.start("nope", "Q2_0")[0], 404)
        self.assertEqual(MC.start("fake", "nope")[0], 404)

    def test_gated_without_a_token_is_listed_unavailable(self):
        self.point("https://huggingface.co", gated=True)
        os.environ["HF_ENDPOINT"] = "https://huggingface.co"
        code, body = MC.start("fake", "Q2_0")
        self.assertEqual(code, 403)
        self.assertEqual(body["error"]["type"], "gated")
        self.assertIn("HF_TOKEN", body["error"]["message"])
        self.assertIn("accetta i suoi termini", body["error"]["message_it"])
        e = MC.view({"ram_gb": 64})["entries"][0]
        self.assertFalse(e["available"])
        self.assertTrue(all(not v["available"] and v["unavailable_reason"]["it"] for v in e["variants"]))

    def test_gated_with_a_token_downloads_and_the_token_is_never_exposed(self):
        srv, url = self.hub(need_auth=TOKEN)
        self.point(url, gated=True)
        os.environ["HF_TOKEN"] = TOKEN
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        j = self.wait()
        self.assertEqual(j["phase"], "done", j)
        self.assertTrue(all(s["auth"] == f"Bearer {TOKEN}" for s in srv.cfg["seen"]))
        everything = json.dumps([MC.view({"ram_gb": 1}), MC.job_state()]) + (M.data_dir() / "download-fake-Q2_0.log").read_text(encoding="utf-8")
        self.assertNotIn(TOKEN, everything)
        self.assertNotIn(TOKEN, json.dumps(M.load_settings()))
        self.assertTrue(MC.view({"ram_gb": 1})["hf_token"])

    def test_a_401_gives_the_accept_the_terms_message(self):
        srv, url = self.hub(need_auth="some-other-token")
        self.point(url, gated=True)
        os.environ["HF_TOKEN"] = TOKEN
        MC.start("fake", "Q2_0")
        j = self.wait()
        self.assertEqual((j["phase"], j["error_kind"]), ("error", "gated"))
        self.assertIn("accepted", j["message"]["en"])

    def test_the_token_file_of_the_hugging_face_cli_is_read(self):
        f = Path(self.tmp.name) / "hftoken"
        f.write_text(TOKEN + "\n", encoding="utf-8")
        os.environ["HF_TOKEN_PATH"] = str(f)
        self.assertEqual(MC.hf_token(), TOKEN)
        f.write_text("bad token with spaces", encoding="utf-8")
        self.assertIsNone(MC.hf_token())

    def test_a_redirect_to_another_host_does_not_carry_the_token(self):
        cdn, cdn_url = self.hub()
        hub, hub_url = self.hub(need_auth=TOKEN, redirect_to=cdn_url)
        self.point(hub_url, gated=True)
        os.environ["HF_TOKEN"] = TOKEN
        hub.cfg["need_auth"] = None
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        j = self.wait()
        self.assertEqual(j["phase"], "done", j)
        self.assertTrue(hub.cfg["seen"] and all(s["auth"] == f"Bearer {TOKEN}" for s in hub.cfg["seen"]))
        self.assertTrue(cdn.cfg["seen"])
        self.assertTrue(all(s["auth"] is None for s in cdn.cfg["seen"]), cdn.cfg["seen"])

    def test_a_mirror_never_gets_the_token(self):
        self.point("http://127.0.0.1:9", gated=True)
        os.environ["HF_TOKEN"] = TOKEN
        with mock.patch.object(MC, "TOKEN_ORIGINS", {"https://huggingface.co"}):
            ok, why = MC.availability(MC.entry_of("fake"))
        self.assertFalse(ok)
        self.assertIn("mirror", why["en"])

    def test_a_file_the_folder_already_holds_is_linked_by_hash_not_downloaded(self):
        srv, url = self.hub()
        self.point(url)
        other = self.models / "other" / "Q8_0"
        other.mkdir(parents=True)
        twin = other / "renamed-shard-2.gguf"
        twin.write_bytes(FILES["S/model-00002-of-00002.gguf"])                       # the same bytes, no mark: hashed
        decoy = other / "decoy.gguf"
        decoy.write_bytes(blob(77, len(FILES["S/model-00001-of-00002.gguf"])))       # the same size, other bytes
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        j = self.wait()
        self.assertEqual(j["phase"], "done", j)
        dest = self.vdir() / "model-00002-of-00002.gguf"
        self.assertTrue(os.path.samefile(dest, twin))
        self.assertFalse(any("model-00002" in s["path"] for s in srv.cfg["seen"]))
        self.assertTrue(any("model-00001" in s["path"] for s in srv.cfg["seen"]))   # the decoy was hashed and refused
        self.assertFalse(os.path.samefile(self.vdir() / "model-00001-of-00002.gguf", decoy))
        self.assertEqual(dest.with_name(dest.name + ".done").read_text(encoding="utf-8"), f"sha256 {sha(FILES['S/model-00002-of-00002.gguf'])}")
        self.assertTrue(any("linked" in line for line in j["log"]))

    def test_the_mtp_runtime_goes_to_the_engines_mtp_rt_unless_it_is_there(self):
        srv, url = self.hub()
        self.point(url)
        self.assertEqual(MC.start("fake", "WITHRT")[0], 202)
        j = self.wait()
        self.assertEqual(j["phase"], "done", j)
        rt = self.engine / "mtp" / "rt"
        self.assertTrue(M.mtp_ready(rt))
        self.assertEqual((rt / "experts.bin").read_bytes(), FILES["strata/rt/experts.bin"])
        self.assertTrue((rt / "dense.txt").is_file())
        self.assertFalse((self.vdir("WITHRT") / "experts.bin").exists())
        # a second size now finds the runtime and fetches none of it
        n = len(srv.cfg["seen"])
        view = MC.view({"ram_gb": 64})
        loc = next(v for v in view["entries"][0]["variants"] if v["id"] == "WITHRT")["local"]
        self.assertTrue(all(x.get("already_in_engine") for x in loc["files"] if x["role"] == "runtime"))
        (self.vdir("WITHRT") / "mmproj-x.gguf").unlink()
        self.assertEqual(MC.start("fake", "WITHRT")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertFalse(any("strata/rt" in s["path"] for s in srv.cfg["seen"][n:]))

    def test_an_incomplete_mtp_rt_is_left_alone(self):
        srv, url = self.hub()
        self.point(url)
        rt = self.engine / "mtp" / "rt"
        rt.mkdir(parents=True)
        (rt / "experts.bin").write_bytes(b"mine")
        self.assertEqual(MC.start("fake", "WITHRT")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual((rt / "experts.bin").read_bytes(), b"mine")
        self.assertFalse((rt / "dense.bin").exists())

    def test_the_fit_rule(self):
        v = MC.entry_of("fake")["variants"][0]
        self.assertEqual(MC.fits(v, {"ram_gb": 64, "vram_gb": 12})["status"], "fits")
        self.assertEqual(MC.fits(v, {"ram_gb": 32, "vram_gb": 24})["status"], "tight")
        self.assertEqual(MC.fits(v, {"ram_gb": 32, "vram_gb": 12})["status"], "too_big")
        self.assertEqual(MC.fits(v, {"ram_gb": 16, "vram_gb": 24})["status"], "too_big")
        self.assertEqual(MC.fits(v, {"ram_gb": None})["status"], "unknown")
        v2 = {**v, "ram": {"gb": None}}
        self.assertEqual(MC.fits(v2, {"ram_gb": 64})["status"], "unknown")
        r = MC.fits(v, {"ram_gb": 16, "vram_gb": 24})["reason"]
        self.assertIn("servono circa 48 GB", r["it"])

    def test_a_scanned_model_is_matched_to_its_catalog_size(self):
        srv, url = self.hub()
        self.point(url)
        self.assertEqual(MC.start("fake", "Q2_0")[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        # no model of that name is a real GGUF here: the records are what the scan hands over
        rec = {"publisher": "fake", "repo": "Q2_0", "file": "whatever.gguf"}
        self.assertEqual(MC.match_model(rec), {"id": "fake", "variant": "Q2_0"})
        self.assertEqual(MC.match_model({"publisher": "x", "repo": "y", "file": "MODEL-00001-of-00002.gguf"}),
                         {"id": "fake", "variant": "Q2_0"})
        self.assertIsNone(MC.match_model({"publisher": "x", "repo": "y", "file": "other.gguf"}))
        self.assertIn("catalog", loader_api.models_listing(None)["models"][0] if loader_api.models_listing(None)["models"] else {"catalog": 1})

    def test_another_catalog_file_by_environment(self):
        small = Path(self.tmp.name) / "small.json"
        small.write_text(json.dumps(fake_catalog()), encoding="utf-8")
        MC._loaded.clear()
        with mock.patch.dict(os.environ, {MC.CATALOG_ENV: str(small)}):
            self.assertEqual([e["id"] for e in MC.load(force=True)["entries"]], ["fake"])
        bad = Path(self.tmp.name) / "bad.json"
        bad.write_text(json.dumps({"version": 1, "entries": [{"id": "x"}]}), encoding="utf-8")
        with mock.patch.dict(os.environ, {MC.CATALOG_ENV: str(bad)}):
            with self.assertRaises(ValueError):
                MC.load(force=True)

    def test_the_api_functions(self):
        srv, url = self.hub()
        self.point(url)
        code, body = loader_api.catalog_view(None)
        self.assertEqual(code, 200)
        self.assertEqual(body["entries"][0]["variants"][0]["fits"]["status"] in MC.FITS, True)
        self.assertEqual(loader_api.download_view()["job"]["phase"], "idle")
        self.assertEqual(loader_api.download_post(None, {"action": "x"})[0], 400)
        done = []

        class Svc:
            class model_catalog:
                invalidate = staticmethod(lambda: done.append(1))
        self.assertEqual(loader_api.download_post(Svc, {"action": "start", "id": "fake", "variant": "Q2_0"})[0], 202)
        self.assertEqual(self.wait()["phase"], "done")
        time.sleep(0.2)
        self.assertEqual(done, [1])


if __name__ == "__main__":
    unittest.main()
