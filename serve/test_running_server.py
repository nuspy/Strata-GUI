"""serve/test_running_server.py - `Avvia-Strata.ps1 -server` when a Strata server already runs: the load settings
asked for (resolved as a fresh start: without --config the current default profile) are compared with the running
server's (serve/loader_cli.py compare); the same settings attach silently, different ones ask "reuse / restart"
(-riusa / -riavvia answer in advance; with no desktop and no answer, or no answer in time, the server is reused).

The compare cases run in Python; the script cases run Avvia-Strata.ps1 with the mock engine on port 7294 and a fake
PC (PowerShell 7 and the venv needed, else skipped).  Never the real model, never port 7232.

    python -m unittest serve.test_running_server
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from serve import loader as L
from serve.test_loader import CFG, MEM

ROOT = Path(__file__).resolve().parents[1]
GIB = 1 << 30
ROOMY = {"vram_total_mib": 32607, "vram_free_mib": 30000, "loaded": False,
         "mem": {**MEM, "avail_phys": int(100 * GIB), "commit_avail": int(110 * GIB)}}


class Compare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.tmp.name})
        self.env.start()
        self.base = Path(self.tmp.name) / "strata-orca.json"
        self.base.write_text(json.dumps({**CFG, "log": str(Path(self.tmp.name) / "x.log")}), encoding="utf-8")
        from serve import loader_cli
        self.cli = loader_cli
        self.snap = mock.patch.object(loader_cli, "snapshot_now", lambda gpu=0: ROOMY)
        self.snap.start()

    def tearDown(self):
        self.snap.stop()
        self.env.stop()
        self.tmp.cleanup()

    def requested(self, profile=None, model=None):
        return self.cli.resolve(self.base, profile, None, True, model)[1]["form"]

    def run_compare(self, running, profile=None, model=None):
        with mock.patch.object(self.cli, "running_form", lambda port, key="": dict(running)):
            return self.cli.compare(self.base, profile, model, None, 7294)

    def test_the_same_settings(self):
        code, out = self.run_compare(self.requested())
        self.assertEqual((code, out["same"], out["differences"]), (0, True, []))

    def test_another_model(self):
        running = {**self.requested(), "model": "C:/models/other-model-00001-of-00002.gguf"}
        code, out = self.run_compare(running)
        self.assertEqual(code, 5)
        self.assertEqual([d["field"] for d in out["differences"]], ["model"])
        self.assertEqual(out["differences"][0]["running"], "other-model")

    def test_another_field(self):
        code, out = self.run_compare({**self.requested(), "spec": 6, "kv": "int8"})
        self.assertEqual(code, 5)
        self.assertEqual({d["field"] for d in out["differences"]}, {"spec", "kv"})
        self.assertTrue(all(d["name_it"] for d in out["differences"]))

    def test_valori_sicuri_does_not_compare_what_the_free_memory_sizes(self):
        # computed from the memory free now, which the running server holds: its context and caches are not compared
        code, out = self.run_compare({**self.requested(), "max_context": 65536, "ple_ram": "off"})
        self.assertEqual(code, 0, out)
        self.assertIn("max_context", out["skipped"])

    def test_no_config_means_the_current_default_profile(self):
        items = L.store_action("profiles", {"action": "save", "name": "Corto", "data": {"form": {
            **L.form_from_config(CFG), "max_context": 32768, "kv": "int8", "ple_ram": "off"}}})
        corto = self.requested("Corto")
        code, out = self.run_compare(corto)                       # the default is still "Valori sicuri"
        self.assertEqual(code, 5)
        L.store_action("profiles", {"action": "set_default", "id": items[0]["id"]}, [L.safe_profile({})])
        code, out = self.run_compare(corto)                       # now "Corto" is the default: the same
        self.assertEqual((code, out["profile"]), (0, "Corto"))
        code, out = self.run_compare(corto, profile="Valori sicuri")   # named explicitly: different (kv)
        self.assertEqual(code, 5)
        self.assertEqual([d["field"] for d in out["differences"]], ["kv"])

    def test_a_server_that_cannot_be_read(self):
        with mock.patch.object(self.cli, "running_form", lambda port, key="": None):
            code, out = self.cli.compare(self.base, None, None, None, 7294)
        self.assertEqual((code, out["same"]), (3, None))


class Script(unittest.TestCase):
    """Avvia-Strata.ps1 -server against a mock server it started on port 7294."""
    PORT = 7294

    @classmethod
    def setUpClass(cls):
        cls.pwsh = shutil.which("pwsh")
        if not cls.pwsh or not (ROOT / ".venv" / "Scripts" / "python.exe").is_file():
            raise unittest.SkipTest("PowerShell 7 or the venv is missing")
        try:                                       # a real server on 7232 would be seen as "already running": never
            urllib.request.urlopen("http://127.0.0.1:7232/health", timeout=2)
            raise unittest.SkipTest("a server answers on 7232: these tests run only while it is off")
        except OSError:
            pass
        cls.tmp = tempfile.TemporaryDirectory()
        with mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": cls.tmp.name}):
            # a load profile that differs from "Valori sicuri" in what is compared (kv, spec)
            L.store_action("profiles", {"action": "save", "name": "Corto", "data": {"form": {
                **L.SAFE_DEFAULTS, "mtp_path": "mtp/rt-orca", "kv": "int8", "spec": 6, "max_context": 32768,
                "port": cls.PORT}}})

    @classmethod
    def tearDownClass(cls):
        cls.ps(cls, "--port", str(cls.PORT), script="Ferma-Strata.ps1")
        cls.tmp.cleanup()

    def ps(self, *args, script="Avvia-Strata.ps1", **env):
        e = {**os.environ, "STRATA_LOADER_DATA": self.tmp.name, "STRATA_ENGINE": "mock", "STRATA_FAKE_OK": "1",
             "STRATA_FAKE_SYSTEM": json.dumps({"ram_total_gb": 128, "ram_available_gb": 110, "commit_limit_gb": 144,
                                               "commit_available_gb": 125}),
             "STRATA_FAKE_GPU": json.dumps([{"name": "NVIDIA GeForce RTX 5090", "cc": [12, 0], "vram_total_mib": 32607,
                                             "vram_free_mib": 31000}]),
             "STRATA_LANG": "en", "STRATA_NO_DESKTOP": "1", **env}
        out = subprocess.run([self.pwsh, "-NoProfile", "-File", str(ROOT / script), *args], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", env=e, timeout=240,
                             stdin=subprocess.DEVNULL)
        return out.returncode, out.stdout + out.stderr

    def running_kv(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.PORT}/loader", timeout=10) as r:
            return json.loads(r.read())["running"]["kv"]

    def test_the_question(self):
        code, out = self.ps("-server", "--config", "Corto")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.running_kv(), "int8")
        # the same settings: attached without a question
        code, out = self.ps("-server", "--config", "Corto")
        self.assertEqual(code, 0, out)
        self.assertIn("the same load settings: attaching to it", out)
        # other settings ("Valori sicuri", the default) with no desktop and no answer: reused, said so
        code, out = self.ps("-server")
        self.assertEqual(code, 0, out)
        self.assertIn("decided: reuse the running server (no desktop and no answer", out)
        self.assertEqual(self.running_kv(), "int8")
        # answered in advance
        code, out = self.ps("-server", "-riusa")
        self.assertIn("decided: reuse the running server (-riusa)", out)
        code, out = self.ps("-prova", "-server", "--riavvia")
        self.assertIn("would be stopped", out)
        self.assertEqual(self.running_kv(), "int8")
        # a window that nobody answers: reused after the timeout (2 s here)
        code, out = self.ps("-server", STRATA_NO_DESKTOP="", STRATA_DIALOG_TIMEOUT_S="2")
        self.assertEqual(code, 0, out)
        self.assertIn("decided: reuse the running server (no answer in 2 s)", out)
        # restart with the asked settings: only that server is stopped, then the new one starts on the asked port
        code, out = self.ps("-server", "-riavvia", "--port", str(self.PORT))
        self.assertEqual(code, 0, out)
        self.assertIn("decided: restart with the new settings (-riavvia)", out)
        self.assertEqual(self.running_kv(), "q4_0")
        # Italian on request
        code, out = self.ps("-server", "-riusa", "--lang", "it", "--config", "Corto")
        self.assertIn("deciso: riuso il server avviato (-riusa)", out)


if __name__ == "__main__":
    unittest.main()
