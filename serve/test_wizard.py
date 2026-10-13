"""serve/test_wizard.py - the configuration wizard and "Machine Default" (serve/loader.py, serve/loader_api.py,
serve/loader_cli.py wizard) on fake PCs (STRATA_FAKE_* in serve/hardware.py): the main monitor on the compute GPU, on a
separate iGPU with the GPU driving nothing or only a secondary monitor (on, or off as NVML still sees it), a 16 GB
card, 32 and 64 GB of RAM, a GPU that is not a Blackwell, no NVML; the RAM / commit share as a per-user setting; the
endpoints, the measurement with the mock engine, the command line; and Avvia-Strata.ps1's unified options (-prova
only, when PowerShell 7 is installed).

    python -m unittest serve.test_wizard
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from serve import hardware
from serve import loader as L
from serve import loader_api
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, MockEngine, Service, serve
from serve.test_loader import CFG, PROF

ROOT = Path(__file__).resolve().parents[1]
GIB = 1 << 30
R5090 = {"name": "NVIDIA GeForce RTX 5090", "cc": [12, 0], "vram_total_mib": 32607, "vram_free_mib": 30958,
         "display_active": False, "processes": [{"pid": 11, "name": "dwm.exe", "mib": None}]}
IGPU = "Intel(R) UHD Graphics 770"
OWNER_PC = {"ram_total_gb": 127.6, "ram_available_gb": 110, "commit_limit_gb": 143.6, "commit_available_gb": 120}


def outputs(adapter, n=4, attached=(), primary=None):
    return [{"adapter": adapter, "attached": i in attached, "primary": i == primary} for i in range(n)]


class FakePC:
    """A context with STRATA_FAKE_* set (and STRATA_FAKE_OK=1)."""

    def __init__(self, system=None, gpu=None, cpu=None, displays=None):
        self.env = {"STRATA_FAKE_OK": "1"}
        for k, v in (("SYSTEM", system), ("GPU", gpu), ("CPU", cpu), ("DISPLAYS", displays)):
            if v is not None:
                self.env[f"STRATA_FAKE_{k}"] = json.dumps(v)
        self.p = mock.patch.dict(os.environ, self.env)

    def __enter__(self):
        self.p.start()
        return self

    def __exit__(self, *a):
        self.p.stop()


class Layouts(unittest.TestCase):
    def layout(self, gpu, displays):
        with FakePC(gpu=[gpu], displays=displays):
            return L.display_layout(hardware.gpus(), hardware.displays())

    def test_main_monitor_on_the_compute_gpu(self):
        lay = self.layout({**R5090, "display_active": True}, outputs(R5090["name"], attached=(0,), primary=0))
        self.assertEqual((lay["guess"], lay["basis"]), ("primary", "windows"))
        self.assertIn("monitor principale è collegato alla NVIDIA", lay["why"]["it"])
        mib, why = L.vram_proposal("primary", R5090)
        self.assertEqual(mib, 2048)                     # 0.5 + 1.5 for the desktop
        self.assertIn("monitor principale", why["it"])
        self.assertIn("altri programmi usano ora 1.6 GiB", why["it"])    # said, not added

    def test_separate_igpu_and_nothing_on_the_gpu(self):
        lay = self.layout(R5090, outputs(IGPU, attached=(0,), primary=0) + outputs(R5090["name"]))
        self.assertEqual((lay["guess"], lay["primary_adapter"]), ("none", IGPU))
        self.assertEqual(L.vram_proposal("none", R5090)[0], 512)

    def test_igpu_primary_and_a_secondary_monitor_on_the_gpu(self):
        # this PC: the main monitor on the Intel UHD 770, a secondary one on the RTX 5090 - on ...
        lay = self.layout({**R5090, "display_active": True}, outputs(IGPU, attached=(0,), primary=0) +
                          outputs(R5090["name"], attached=(1,)))
        self.assertEqual((lay["guess"], lay["secondary_off"], lay["compute_attached"]), ("secondary", False, 1))
        # ... or switched off, as it nearly always is: Windows lists nothing attached, NVML still says display active
        lay = self.layout({**R5090, "display_active": True}, outputs(IGPU, attached=(0,), primary=0) +
                          outputs(R5090["name"]))
        self.assertEqual((lay["guess"], lay["secondary_off"], lay["basis"]), ("secondary", True, "nvml"))
        self.assertIn("monitor secondario (ora spento", lay["why"]["it"])
        mib, why = L.vram_proposal("secondary", R5090)
        self.assertEqual(mib, 1024)                     # 0.5 + 0.38, up to 256 MiB
        self.assertIn("monitor secondario quando è acceso", why["it"])

    def test_no_nvml_and_not_windows(self):
        with FakePC(gpu=[], displays=outputs(IGPU, attached=(0,), primary=0)):
            self.assertIsNone(hardware.gpus())
            self.assertEqual(L.nvml_vram(), (None, None))
            lay = L.display_layout(hardware.gpus(), hardware.displays())
            self.assertIn("Nessuna GPU NVIDIA", lay["why"]["it"])
            rep = L.hardware_report()
            prop = L.wizard_proposal(rep)
            self.assertTrue(any("Nessuna GPU NVIDIA" in n["it"] for n in prop["notes"]))
            self.assertEqual(prop["vram_reserve_mib"], 512)
        lay = L.display_layout([{**R5090, "display_active": True}], None)   # Linux: NVML only
        self.assertEqual((lay["guess"], lay["basis"]), ("primary", "nvml"))


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_free_share(self):
        self.assertEqual(L.free_share(), 0.15)
        for v, want in ((0.2, 0.2), ("25%", 0.25), (12, 0.12), ("0,3", 0.3)):
            self.assertEqual(L.clean_free_share(v), want)
        for bad in (0.05, 0.6, "lots", True, None):
            with self.subTest(v=bad), self.assertRaises(L.LoaderError):
                L.clean_free_share(bad)
        L.save_settings(free_share=0.25)
        self.assertEqual(L.free_share(), 0.25)
        snap = {"vram_total_mib": 32607, "vram_free_mib": 30000, "loaded": False,
                "mem": {"total_phys": 128 * GIB, "avail_phys": 100 * GIB, "commit_limit": 144 * GIB,
                        "commit_avail": 110 * GIB}}
        f = L.validate({**L.SAFE_DEFAULTS, "mtp_path": "mtp/rt-orca"})
        p25 = L.plan(f, PROF, snap)
        p15 = L.plan(f, PROF, {**snap, "free_share": 0.15})
        self.assertEqual((p25["basis"]["reserve_frac"], p15["basis"]["reserve_frac"]), (0.25, 0.15))
        self.assertAlmostEqual(p15["commit"]["usable_mib"] - p25["commit"]["usable_mib"], 144 * 1024 * 0.10, delta=1)

    def test_the_measured_host_part_is_kept(self):
        prof = {**PROF, "sources": {}}
        self.assertEqual(loader_api.with_measured_host(prof, "orca")["host_mib"], PROF["host_mib"])
        loader_api.remember_host("orca", 5650.0)            # measured with the model loaded (~1.7 GiB above 3.9)
        loader_api.remember_host("orca", 5700.0)            # moved less than 256 MiB: not written again
        got = loader_api.with_measured_host(prof, "orca")
        self.assertEqual((got["host_mib"], got["sources"]["host_mib"]), (5650.0, "measured"))
        self.assertEqual(loader_api.with_measured_host(prof, "other")["host_mib"], PROF["host_mib"])

    def test_save_machine_default(self):
        f = L.validate({**L.SAFE_DEFAULTS, "mtp_path": "mtp/rt-orca", "vram_reserve_mib": 2560})
        out = L.save_machine_default(f, {"vram_gib": 27.8}, L.chat_preset_from({"temperature": 1.0, "top_k": 20}),
                                     {"display": "secondary", "free_share": 0.2})
        self.assertEqual((out["default_profile"], out["default_preset"], out["free_share"]),
                         (L.MACHINE_ID, L.MACHINE_ID, 0.2))
        self.assertEqual(L.machine_default()["data"]["form"]["vram_reserve_mib"], 2560)
        preset = next(x for x in L.load_store("presets") if x["id"] == L.MACHINE_ID)
        self.assertEqual(preset["data"], {"thinking": "high", "temperature": 1.0, "top_k": 20})
        self.assertEqual(L.load_settings()["machine_default"]["display"], "secondary")


class Compute(unittest.TestCase):
    """wizard_compute on fake PCs through the HTTP endpoint (the mock engine with the example run config)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.tmp.name})
        self.env.start()
        self.path = Path(self.tmp.name) / "strata-orca.json"
        self.path.write_text(json.dumps(CFG, indent=1), encoding="utf-8")
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "ok", max_context=4096), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        self.svc.config_path = str(self.path)
        self.svc.model_defaults = {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
        self.svc.loader_mock_load_s = 0.05
        self.httpd = serve(self.svc, port=0)
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        self.tmp.cleanup()

    def call(self, method, path, body=None):
        h = {"Content-Type": "application/json", "Origin": f"http://{self.host}"}
        req = urllib.request.Request(f"http://{self.host}{path}", method=method, headers=h,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def compute(self, pc: FakePC, **answers):
        with pc:
            st, view = self.call("GET", "/loader/wizard")
            self.assertEqual(st, 200, view)
            body = {"action": "compute", "display": view["proposal"]["display"],
                    "free_share": view["proposal"]["free_share"], **answers}
            st, out = self.call("POST", "/loader/wizard", body)
            self.assertEqual(st, 200, out)
            return view, out

    def test_this_pc_gives_the_tested_values(self):
        pc = FakePC(OWNER_PC, [{**R5090, "display_active": True}], {"p_cores": 8, "e_cores": 16},
                    outputs(IGPU, attached=(0,), primary=0) + outputs(R5090["name"]))
        view, out = self.compute(pc)
        self.assertEqual(view["proposal"]["display"], "secondary")
        self.assertEqual(view["model"]["sampling"]["temperature"], 1.0)
        f = out["form"]
        self.assertEqual((f["kv"], f["max_context"], f["prefill"], f["mtp"], f["spec"], f["spec_min_p"], f["ple_ram"],
                          f["pool_workers"], f["expert_cache"], f["vram_reserve_mib"]),
                         ("q4_0", 262144, "auto", True, 4, 0.5, "auto", 15, "auto", 1024))
        self.assertTrue(out["plan"]["fits"])
        self.assertEqual(out["chat"], {"thinking": "high", "temperature": 1.0, "top_p": 0.95, "top_k": 20})
        with contextlib.redirect_stdout(io.StringIO()):
            st, saved = self.call("POST", "/loader/wizard", {"action": "save", "form": f, "chat": out["chat"],
                                                              "display": "secondary", "free_share": 0.15,
                                                              "summary": out["summary"]})
        self.assertEqual((st, saved["default_profile"], saved["default_preset"]), (200, L.MACHINE_ID, L.MACHINE_ID))
        st, prof = self.call("GET", "/loader/profiles")
        self.assertEqual(prof["default"], L.MACHINE_ID)
        st, pre = self.call("GET", "/presets")
        self.assertEqual(pre["default"], L.MACHINE_ID)
        st, view = self.call("GET", "/loader/wizard")
        self.assertEqual(view["machine_default"]["id"], L.MACHINE_ID)

    def test_monitor_on_the_gpu_takes_more_vram(self):
        pc = FakePC(OWNER_PC, [{**R5090, "display_active": True}], None,
                    outputs(R5090["name"], attached=(0,), primary=0))
        view, out = self.compute(pc)
        self.assertEqual((view["proposal"]["display"], out["form"]["vram_reserve_mib"]), ("primary", 2048))
        _, out = self.compute(pc, display="none", vram_reserve_mib=1024)        # the user corrects the guess
        self.assertEqual(out["form"]["vram_reserve_mib"], 1024)
        self.assertIn("scelto nella procedura guidata", out["why"]["vram_reserve_mib"]["it"])

    def test_a_16_gb_card(self):
        card = {**R5090, "name": "NVIDIA GeForce RTX 5070 Ti", "vram_total_mib": 16303, "vram_free_mib": 15600}
        _, out = self.compute(FakePC(OWNER_PC, [card], None, outputs(card["name"], attached=(0,), primary=0)))
        self.assertTrue(out["plan"]["fits"], out["plan"]["problems"])
        self.assertGreaterEqual(out["plan"]["vram"]["expert_cache_mib"], L.MIN_EXPERT_CACHE_MIB)
        self.assertEqual(out["form"]["vram_reserve_mib"], 2048)          # 0.5 + 1.5 for the desktop

    def test_32_and_64_gb_of_ram(self):
        for ram, commit in ((32, 40), (64, 72)):
            with self.subTest(ram=ram):
                pc = FakePC({"ram_total_gb": ram, "ram_available_gb": ram * 0.85, "commit_limit_gb": commit,
                             "commit_available_gb": commit * 0.8}, [R5090], None, outputs(IGPU, attached=(0,), primary=0))
                _, out = self.compute(pc)
                # the 49.8 GiB expert arena of OrcaRouter IQ3_XXS does not fit either PC with 15% free: said, not hidden
                self.assertFalse(out["plan"]["fits"])
                self.assertTrue(any("RAM" in p["it"] or "commit" in p["it"] for p in out["plan"]["problems"]))
                self.assertEqual(out["form"]["max_context"], L.SAFE_CONTEXTS[-1])

    def test_not_blackwell(self):
        ada = {**R5090, "name": "NVIDIA GeForce RTX 4090", "cc": [8, 9], "vram_total_mib": 24564, "vram_free_mib": 23000}
        view, out = self.compute(FakePC(OWNER_PC, [ada], None, outputs(IGPU, attached=(0,), primary=0)))
        self.assertTrue(any("non è una Blackwell" in n["it"] for n in view["proposal"]["notes"]))
        self.assertTrue(out["plan"]["fits"])

    def test_measure_with_the_mock_engine(self):
        pc = FakePC(OWNER_PC, [R5090], None, outputs(IGPU, attached=(0,), primary=0))
        _, out = self.compute(pc)
        # spec 3, 4 and 6: 3 and 6 tie at 190 tok/s - the shorter window wins
        speeds = iter([190.0, 125.0, 900.0, 180.0, 120.0, 890.0, 190.04, 126.0, 880.0])

        def post(body):
            if body.get("max_tokens") == 8:
                return {"usage": {"prompt_tokens": 8000}, "timings": {"prompt_per_second": next(speeds), "prompt_n": 8000}}
            return {"usage": {"completion_tokens": 512}, "timings": {"predicted_per_second": next(speeds),
                                                                     "predicted_ms": 4000, "draft_n": 10,
                                                                     "draft_n_accepted": 6}}
        self.svc.loader_post = post
        with pc, contextlib.redirect_stdout(io.StringIO()):
            st, r = self.call("POST", "/loader/wizard", {"action": "measure", "form": out["form"], "free_share": 0.15})
            self.assertEqual(st, 202, r)
            end = time.time() + 20
            while time.time() < end:
                job = self.call("GET", "/loader/wizard")[1]["job"]
                if job.get("phase") in ("done", "error"):
                    break
                time.sleep(0.1)
        self.assertEqual(job["phase"], "done", job)
        self.assertEqual([x["spec"] for x in job["results"]], [3, 4, 6])
        self.assertEqual((job["best"]["spec"], job["best"]["decode_plain"]), (3, 190.0))
        saved = json.loads(self.path.read_text(encoding="utf-8"))          # the fastest is loaded again at the end
        self.assertEqual(saved["args"][saved["args"].index("--spec") + 1], "3")

    def test_the_loaded_engine_is_not_another_program(self):
        # with the model loaded the card's free VRAM is low: the proposal adds the engine's own back
        self.svc.engine.proc = type("Proc", (), {"pid": None})()
        self.svc.loader_snapshot = lambda cfg, prof: {"engine_vram_mib": 25000, "loaded": True}
        with mock.patch.object(self.svc, "loaded", lambda: True):
            g = loader_api._proposal_gpu(self.svc, CFG, {**R5090, "vram_free_mib": 5000})
        self.assertEqual(g["vram_free_mib"], 30000)
        mib, why = L.vram_proposal("none", g)
        self.assertEqual(mib, 512)
        self.assertIn("use 2.5 GiB", why["en"])                           # the others' 2.5, not the engine's 27.6
        self.svc.engine.proc = None

    def test_measure_refused_above_75_percent_of_the_commit(self):
        pc = FakePC({**OWNER_PC, "commit_available_gb": 20}, [R5090], None, outputs(IGPU, attached=(0,), primary=0))
        _, out = self.compute(pc)
        with pc:
            st, r = self.call("POST", "/loader/wizard", {"action": "measure", "form": out["form"]})
        self.assertEqual((st, r["error"]["type"]), (409, "commit"))
        self.assertIn("sotto il 75%", r["error"]["message_it"])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "strata-orca.json"
        self.base.write_text(json.dumps({**CFG, "log": str(Path(self.tmp.name) / "x.log")}), encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.tmp.name})
        self.env.start()
        from serve import loader_cli
        self.cli = loader_cli

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_dry_then_saved(self):
        pc = FakePC(OWNER_PC, [{**R5090, "display_active": True}], {"p_cores": 8, "e_cores": 16},
                    outputs(IGPU, attached=(0,), primary=0) + outputs(R5090["name"]))
        with pc:
            code, out = self.cli.wizard(self.base, None, "auto", None, None, None, dry=True, force=False)
            self.assertEqual((code, out["saved"], out["answers"]["display"]), (0, False, "secondary"))
            self.assertIsNone(L.machine_default())
            code, out = self.cli.wizard(self.base, None, "none", "20", 3.0, 7300, dry=False, force=False)
        self.assertEqual(code, 0, out)
        self.assertEqual((out["form"]["vram_reserve_mib"], out["form"]["port"], out["answers"]["free_share"]),
                         (3072, 7300, 0.2))
        self.assertEqual(L.default_id(), L.MACHINE_ID)
        self.assertEqual(L.free_share(), 0.2)

    def test_does_not_fit_saves_nothing(self):
        with FakePC({"ram_total_gb": 32, "ram_available_gb": 28, "commit_limit_gb": 40, "commit_available_gb": 34},
                    [R5090], None, outputs(IGPU, attached=(0,), primary=0)):
            code, out = self.cli.wizard(self.base, None, "auto", None, None, None, dry=False, force=False)
        self.assertEqual((code, out["saved"]), (2, False))
        self.assertTrue(out["problems_it"])
        self.assertIsNone(L.machine_default())


class ScriptOptions(unittest.TestCase):
    """Avvia-Strata.ps1's options with -prova (nothing starts): one or two dashes, any case, the old names, one mode."""

    @classmethod
    def setUpClass(cls):
        cls.pwsh = shutil.which("pwsh")
        if not cls.pwsh or not (ROOT / ".venv" / "Scripts" / "python.exe").is_file():
            raise unittest.SkipTest("PowerShell 7 or the venv is missing")
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_script(self, *args, **env):
        e = {**os.environ, "STRATA_LOADER_DATA": self.tmp.name, "STRATA_ENGINE": "mock", "STRATA_FAKE_OK": "1",
             "STRATA_FAKE_SYSTEM": json.dumps(OWNER_PC), "STRATA_FAKE_GPU": json.dumps([R5090]),
             "STRATA_FAKE_DISPLAYS": json.dumps(outputs(IGPU, attached=(0,), primary=0)), "STRATA_LANG": "it", **env}
        out = subprocess.run([self.pwsh, "-NoProfile", "-File", str(ROOT / "Avvia-Strata.ps1"), *args],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", env=e, timeout=180)
        return out.returncode, out.stdout + out.stderr

    def test_modes_and_aliases(self):
        code, out = self.run_script("-prova", "--port", "7293")
        self.assertEqual(code, 0, out)
        self.assertIn("modo -gui", out)
        self.assertIn("aprirei l'app", out)
        code, out = self.run_script("--PROVA", "--Server", "--port=7293", "--vram-libera", "2,5")
        self.assertEqual(code, 0, out)
        self.assertIn("modo -server", out)
        self.assertIn("VRAM libera 2.5 GB", out)
        code, out = self.run_script("-prova", "-Sfondo", "-port", "7293")
        self.assertIn("modo -server", out)
        self.assertIn("-Sfondo e' un nome vecchio", out)
        code, out = self.run_script("-prova", "-gui", "-browser")
        self.assertEqual(code, 1)
        self.assertIn("scegli un solo modo", out)
        code, out = self.run_script("-prova", "--nope")
        self.assertEqual(code, 1)
        self.assertIn("argomento sconosciuto: --nope", out)
        code, out = self.run_script("-prova", "--nope", STRATA_LANG="en")      # English unless Italian is chosen
        self.assertIn("unknown option: --nope", out)
        code, out = self.run_script("-prova", "--port", "7293", "--lang", "en")
        self.assertIn("dry run done: the app would open", out)

    def test_gui_without_the_app_falls_back_to_the_browser(self):
        code, out = self.run_script("-prova", "--port", "7293", STRATA_APP_EXE=str(Path(self.tmp.name) / "none.exe"))
        self.assertEqual(code, 0, out)
        self.assertIn("desktop\\build.ps1", out)
        self.assertIn("modo:      legato a questa finestra", out)


if __name__ == "__main__":
    unittest.main()
