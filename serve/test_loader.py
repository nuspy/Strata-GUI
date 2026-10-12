"""serve/test_loader.py - the Loader view (serve/loader.py, serve/loader_api.py): the form's checks, the run config it
writes (with a .bak), the VRAM / RAM / commit plan and its refusals under the owner's 15% rules, the speed model with
the measurements of 2026-10-12, the saved profiles and presets, and the endpoints' guards (API key, this PC only,
JSON from Strata's own page), against the mock engine.

    python -m unittest serve.test_loader
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from serve import loader as L
from serve import loader_api
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, MockEngine, Service, serve

ROOT = Path(__file__).resolve().parents[1]
GIB = 1 << 30
CFG = {"exe": "engine/strata.exe", "model_name": "orca-test", "port": 7299, "api_key": "",
       "args": ["--pack", "packs/orca", "--native", "C:/models/orca.gguf", "--expert-profile", "data/p.bin",
                "--expert-cache", "auto", "--prefill", "auto", "--spec", "4", "--spec-min-p", "0.5", "--mtp",
                "mtp/rt-orca", "--max-context", "262144", "--kv", "q4_0", "--ple-ram", "auto", "--pool-workers", "15",
                "--vram-reserve-mib", "6144"],
       "sampling": {"temperature": 0.6}, "mcp_servers": {"x": {"command": "npx"}}}
# this PC on 2026-10-12, with the engine loaded (OrcaRouter IQ3_XXS, the safe set): 32 GB card with 6,157 MiB free,
# 127.6 GiB of RAM with 43.9 available, a 143.6 GiB commit limit with 22.3 available; the engine held 77.7 GiB
# private (51.3 working set) and its expert cache 17,294 MiB
MEM = {"total_phys": int(127.6 * GIB), "avail_phys": int(43.9 * GIB), "commit_limit": int(143.6 * GIB),
       "commit_avail": int(22.3 * GIB)}
PROF = {**L.DEFAULT_PROFILE, "sources": {}}


def snap_today(loaded=True, **kw):
    fixed = sum(L.fixed_vram_mib(L.validate({**L.SAFE_DEFAULTS, "mtp_path": "mtp/rt-orca"}), PROF).values())
    s = {"vram_total_mib": 32607, "vram_free_mib": 6157, "mem": dict(MEM), "loaded": loaded,
         "engine_vram_mib": 17294 + fixed, "engine_private": int(77.7 * GIB), "engine_working_set": int(51.3 * GIB)}
    s.update(kw)
    return s


def safe_form(**kw):
    return L.validate({**L.SAFE_DEFAULTS, "mtp_path": "mtp/rt-orca", **kw})


class Form(unittest.TestCase):
    def test_round_trip_keeps_the_args_and_every_other_key(self):
        f = L.form_from_config(CFG)
        self.assertEqual((f["kv"], f["max_context"], f["prefill"], f["spec"], f["expert_cache"], f["ple_ram"],
                          f["pool_workers"], f["vram_reserve_mib"], f["mtp"], f["parallel"]),
                         ("q4_0", 262144, "auto", 4, "auto", "auto", 15, 6144, True, 1))
        new, changed = L.apply_form(CFG, L.validate(f))
        self.assertEqual((new["args"], changed), (CFG["args"], []))
        for k in ("exe", "sampling", "mcp_servers", "api_key", "port"):
            self.assertEqual(new[k], CFG[k])

    def test_changes_go_to_the_args(self):
        f = L.validate({**L.form_from_config(CFG), "kv": "int8", "max_context": 65536, "kv_resident": 32768,
                        "prefill": "2048", "mtp": False, "expert_cache": 4000, "ple_ram": "8GiB", "parallel": 2,
                        "pool_workers": 0})
        new, changed = L.apply_form(CFG, f)
        a = new["args"]
        self.assertEqual(a[a.index("--kv") + 1], "int8")
        self.assertEqual(a[a.index("--max-context") + 1], "65536")
        self.assertEqual(a[a.index("--kv-resident") + 1], "32768")
        self.assertEqual(a[a.index("--prefill") + 1], "2048")
        self.assertEqual(a[a.index("--expert-cache") + 1], "4000")
        self.assertEqual(a[a.index("--ple-ram") + 1], "8GiB")
        for gone in ("--mtp", "--spec", "--spec-min-p", "--pool-workers"):
            self.assertNotIn(gone, a)
        self.assertEqual(new["parallel"], 2)
        self.assertIn("--kv", changed)
        self.assertIn("parallel", changed)
        self.assertEqual(a[:6], CFG["args"][:6])                     # the model's own flags stay where they were

    def test_refused_values(self):
        base = L.form_from_config(CFG)
        for k, v in (("kv", "q8"), ("max_context", 300000), ("max_context", 1000), ("max_context", "lots"),
                     ("kv_resident", 1000), ("prefill", "fast"), ("prefill", "64"), ("prefill", "99999"),
                     ("spec", 0), ("spec", 9), ("spec_min_p", 1.5), ("expert_cache", -1), ("expert_cache", "big"),
                     ("vram_reserve_mib", -1), ("ple_ram", "lots"), ("pool_workers", 99999), ("parallel", 9),
                     ("parallel", 0.5), ("mtp", "yes"), ("vision", "on")):
            with self.subTest(field=k, value=v), self.assertRaises(L.LoaderError) as cm:
                L.validate({**base, k: v})
            self.assertEqual(cm.exception.field, k)
            self.assertTrue(cm.exception.it)                        # an Italian message too
        with self.assertRaises(L.LoaderError):
            L.validate(None)

    def test_vision_needs_the_encoder(self):
        f = L.validate({**L.form_from_config(CFG), "vision": True, "mmproj": "C:/m/mmproj.gguf"})
        with self.assertRaises(L.LoaderError) as cm:                # strata-vision.exe is not built
            L.apply_form({**CFG, "exe": str(Path(tempfile.gettempdir()) / "nowhere" / "strata.exe")}, f)
        self.assertEqual(cm.exception.field, "vision")


class Log(unittest.TestCase):
    LOG = """[strata] 2026-10-12 04:34:12 engine started: strata.exe --serve ...
strata generate: 1416 MiB of weights loaded from packs/orca-iq3_xxs in 1.3 s (303 canonical tensors skipped)
strata generate: 301 native projection matrices, 1234.77 MiB of weights, in 1.7 s
strata generate: profile data/expert-profile.bin: 24576 ranked pairs, built for 24576 slots
strata generate: PLE on, table 320001536 rows of C:/m.gguf
strata mtp: draft layer loaded, 978 MiB of VRAM (experts 675, dense 111), files read in 0.62 s (1275 MiB/s)
strata generate: experimental native Q5_K head, 437043200 bytes, in 0.5 s
strata generate: loaded 49.80 GiB at 5.97 GiB/s
strata generate: expert cache auto: 23.83 GiB free, 6144 MiB reserved (+184 MiB for the draft head) -> 8710 slots
strata generate: expert cache 8334 slots, 16.89 GiB of VRAM; policy is
strata verify: window up to 6 tokens, 68.4 MiB of device buffers
strata serve: PCIe share: the CPU pool takes 80 us per missed expert (27.1 GB/s of expert bytes)
strata serve: PCIe share: the CPU pool takes 91 us per missed expert (23.9 GB/s of expert bytes)
"""

    def test_the_engine_s_own_figures(self):
        p = L.parse_start_log("old start: expert cache 10 slots, 1.00 GiB of VRAM\n" + self.LOG)
        self.assertAlmostEqual(p["dense_mib"], 1416 + 1234.77 + 437043200 / (1 << 20), places=2)
        self.assertEqual((p["mtp_mib"], p["draft_head_mib"], p["verify_mib"]), (978, 184, 68.4))
        self.assertAlmostEqual(p["slot_mib"], 16.89 * 1024 / 8334, places=4)   # the last start's, not the old one
        self.assertEqual((p["expert_pairs"], p["ple_rows"], p["miss_us"]), (24576, 320001536, 80))
        self.assertAlmostEqual(p["arena_mib"], 49.8 * 1024)


class Plan(unittest.TestCase):
    def test_today_s_safe_set_on_this_pc(self):
        """The engine's figures come back: 8,3xx expert slots (8,334 measured), ~1.9 GB of q4_0 KV at 262K, the
        RAM fits; --ple-ram auto keeps 15% of the commit limit free too (ple_ram.cpp since 8a00fe31), so the n-gram
        cache shrinks to what the commit leaves and the plan fits; a fixed 8 GiB cache would not."""
        p = L.plan(safe_form(), PROF, snap_today())
        self.assertTrue(p["vram"]["ok"])
        self.assertAlmostEqual(p["vram"]["expert_slots"], 8334, delta=20)
        self.assertAlmostEqual(p["vram"]["parts"]["kv"], 262144 * 13 * 576 / (1 << 20) + 262144 * 266 / (1 << 20),
                               delta=1)
        self.assertTrue(p["ram"]["ok"])
        self.assertTrue(p["commit"]["ok"], p["problems"])
        self.assertTrue(p["fits"])
        self.assertLessEqual(p["ple"]["mib"], 1024)
        r = L.plan(safe_form(ple_ram="8GiB"), PROF, snap_today())     # asked for 8 GiB: lowered by the engine
        self.assertTrue(r["ple"]["lowered"])
        q = L.plan(safe_form(ple_ram="off"), PROF, snap_today())      # without the PLE tier it fits
        self.assertTrue(q["fits"], q["problems"])

    def test_kv_format_and_context_move_vram_to_the_experts(self):
        s = snap_today()
        q4 = L.plan(safe_form(ple_ram="off"), PROF, s)["vram"]
        i8 = L.plan(safe_form(ple_ram="off", kv="int8"), PROF, s)["vram"]
        short = L.plan(safe_form(ple_ram="off", max_context=32768), PROF, s)["vram"]
        self.assertGreater(i8["parts"]["kv"], q4["parts"]["kv"] * 1.8)
        self.assertLess(i8["expert_slots"], q4["expert_slots"])
        self.assertGreater(short["expert_slots"], q4["expert_slots"])

    def test_kv_streaming_moves_the_kv_to_ram(self):
        p = L.plan(safe_form(ple_ram="off", kv="int8", kv_resident=32768), PROF, snap_today())
        self.assertAlmostEqual(p["ram"]["parts"]["kv_host"], 262144 * 13 * 1056 / (1 << 20), delta=1)
        self.assertAlmostEqual(p["vram"]["parts"]["kv"], (32768 * 13 * 1056 + 262144 * 266) / (1 << 20), delta=1)

    def test_refusals(self):
        # RAM: another program took 40 GiB while the engine is unloaded
        s = snap_today(loaded=False, mem={**MEM, "avail_phys": int(30 * GIB), "commit_avail": int(80 * GIB)},
                       vram_free_mib=30000)
        p = L.plan(safe_form(ple_ram="off"), PROF, s)
        self.assertFalse(p["ram"]["ok"])
        self.assertTrue(any("RAM" in x["en"] for x in p["problems"]))
        # VRAM: a fixed expert cache bigger than the card
        p = L.plan(safe_form(ple_ram="off", expert_cache=20000), PROF, snap_today())
        self.assertFalse(p["vram"]["ok"])
        self.assertIn("VRAM", p["problems"][0]["it"])
        # a bigger VRAM reserve lowers the commit (Windows charges VRAM to it)
        a = L.plan(safe_form(ple_ram="off"), PROF, snap_today())["commit"]["needed_mib"]
        b = L.plan(safe_form(ple_ram="off", vram_reserve_mib=10240), PROF, snap_today())["commit"]["needed_mib"]
        self.assertLess(b, a - 3000)

    def test_ple_choice_is_the_engine_s(self):
        full = 320001536 * 90
        self.assertEqual(L.ple_choice("auto", full, 30 * GIB), ("full", full, False))
        self.assertEqual(L.ple_choice("auto", full, 9 * GIB), ("cache", 8 * GIB, False))
        self.assertEqual(L.ple_choice("auto", full, 0.1 * GIB), ("off", 0, False))
        self.assertEqual(L.ple_choice("8GiB", full, 5 * GIB), ("cache", 4 * GIB, True))
        self.assertEqual(L.ple_choice("off", full, 99 * GIB), ("off", 0, False))


class Speed(unittest.TestCase):
    def test_the_seed_reproduces_today(self):
        f = safe_form(ple_ram="off", prefill="512")
        p = L.plan(f, PROF, snap_today())
        p["vram"]["expert_slots"] = 8334
        s = L.predict_speed(f, p, PROF, None)
        self.assertAlmostEqual(s["decode"], 188, delta=0.5)
        self.assertAlmostEqual(s["decode_reasoning"], 128, delta=0.5)
        self.assertAlmostEqual(s["prefill"], 892, delta=0.5)
        self.assertAlmostEqual(s["hit_rate"], 0.984, delta=0.001)
        self.assertEqual(s["confidence"], "low")
        self.assertIn("stima dalle misure di oggi", s["basis"]["it"])

    def test_fewer_experts_and_no_mtp_are_slower(self):
        f = safe_form(ple_ram="off")
        p = L.plan(f, PROF, snap_today())
        base = L.predict_speed(f, p, PROF, None)["decode"]
        p_small = json.loads(json.dumps(p))
        p_small["vram"]["expert_slots"] = 4000
        self.assertLess(L.predict_speed(f, p_small, PROF, None)["decode"], base * 0.8)
        self.assertLess(L.predict_speed(safe_form(ple_ram="off", mtp=False), p, PROF, None)["decode"], base * 0.75)
        self.assertGreater(L.hit_rate_for(24576, PROF, 8334, 0.984), 0.999)

    def test_a_calibration_wins_and_says_its_date(self):
        f = safe_form(ple_ram="off")
        p = L.plan(f, PROF, snap_today())
        cal = {**L.SEED_CALIBRATION, "source": "calibration", "date": "2026-10-13 10:00", "decode_plain": 150.0,
               "fingerprint": "abc", "form": f, "expert_slots": p["vram"]["expert_slots"]}
        s = L.predict_speed(f, p, PROF, cal, "abc")
        self.assertAlmostEqual(s["decode"], 150, delta=0.5)
        self.assertEqual(s["confidence"], "high")
        self.assertIn("calibrazione del 2026-10-13 10:00", s["basis"]["it"])


class Safe(unittest.TestCase):
    """"Valori sicuri" computed from the PC and the model; SAFE_DEFAULTS is what they came to on the example PC."""

    def test_the_example_pc_gives_the_documented_values(self):
        form, why = L.safe_values(PROF, snap_today(), (8, 16), "mtp/rt-orca", "C:/models/orca.gguf",
                                  model_name="orca")
        self.assertEqual({k: form[k] for k in L.SAFE_DEFAULTS}, L.SAFE_DEFAULTS)
        self.assertIn("32 GiB", why["vram_reserve_mib"]["en"])
        self.assertIn("8 performance cores", why["pool_workers"]["en"].replace("the 8", "8"))
        self.assertIn("262,144", why["max_context"]["en"])

    def test_a_smaller_pc_and_a_model_without_mtp(self):
        small = {"vram_total_mib": 8192, "vram_free_mib": 7000, "loaded": False,
                 "mem": {"total_phys": 96 * GIB, "avail_phys": 80 * GIB, "commit_limit": 110 * GIB,
                         "commit_avail": 90 * GIB}}
        form, why = L.safe_values(PROF, small, None, "", "C:/m.gguf")
        self.assertEqual((form["vram_reserve_mib"], form["pool_workers"], form["mtp"]), (1536, 0, False))
        self.assertEqual(form["max_context"], 16384)                     # an 8 GB card: 1 GiB of experts left at 16K
        self.assertTrue(L.plan(form, PROF, small)["fits"])
        self.assertIn("would not", why["max_context"]["en"])
        self.assertIn("Prepare", why["mtp"]["en"])
        tiny = {**small, "mem": {**small["mem"], "avail_phys": 30 * GIB}}
        form, why = L.safe_values(PROF, tiny, None, "", "C:/m.gguf")
        self.assertEqual(form["max_context"], 8192)
        self.assertIn("do not fit", why["max_context"]["en"])
        no_gpu = {**small, "vram_total_mib": None, "vram_free_mib": None}
        form, why = L.safe_values(PROF, no_gpu, None, "", "C:/m.gguf")
        self.assertEqual(form["vram_reserve_mib"], 1536)
        self.assertIn("could not be read", why["vram_reserve_mib"]["en"])

    def test_reserve_rule_and_warnings(self):
        self.assertEqual([L.vram_reserve_for(x) for x in (32607, 24564, 12282, 8192, 4096, 81920, None)],
                         [6144, 4608, 2048, 1536, 1024, 6144, 1536])
        f = safe_form(vram_reserve_mib=512)
        self.assertIn("below 1 GiB", L.reserve_warnings(f, [])[0]["en"])
        procs = [{"pid": 1, "name": "dwm.exe", "mib": None}]
        self.assertIn("dwm.exe", L.reserve_warnings(safe_form(vram_reserve_mib=1024), procs)[0]["en"])
        self.assertEqual(L.reserve_warnings(safe_form(vram_reserve_mib=2048), procs), [])
        form, _ = L.safe_values(PROF, {**snap_today(), "vram_total_mib": 4096, "gpu_processes": procs}, None, "", "")
        self.assertEqual(form["vram_reserve_mib"], 1536)                 # other programs on the GPU


class Stores(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.dir.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def test_profiles_save_rename_delete_import(self):
        form = dict(safe_form())
        items = L.store_action("profiles", {"action": "save", "name": " Lungo  contesto ", "data": {
            "form": form, "summary": {"vram_gib": 25.5, "decode": 180}}})
        self.assertEqual(items[0]["name"], "Lungo contesto")
        pid = items[0]["id"]
        items = L.store_action("profiles", {"action": "rename", "id": pid, "name": "Veloce"})
        self.assertEqual(items[0]["name"], "Veloce")
        items = L.store_action("profiles", {"action": "import", "items": [{"name": "Altro", "data": {"form": form}}]})
        self.assertEqual(len(items), 2)
        safe = L.safe_profile(form)
        for req in ({"action": "delete", "id": L.SAFE_PROFILE_ID}, {"action": "rename", "id": L.SAFE_PROFILE_ID,
                                                                   "name": "x"},
                    {"action": "save", "name": "bad", "data": {"form": {**form, "kv": "q9"}}},
                    {"action": "save", "name": "", "data": {"form": form}}, {"action": "fly"}):
            with self.subTest(req=req), self.assertRaises(L.LoaderError):
                L.store_action("profiles", req, [safe])
        items = L.store_action("profiles", {"action": "delete", "id": pid})
        self.assertEqual([x["name"] for x in items], ["Altro"])
        self.assertTrue((Path(self.dir.name) / "profiles.json").is_file())

    def test_presets(self):
        items = L.store_action("presets", {"action": "save", "name": "JSON", "data": {
            "temperature": 0.7, "response_format": {"type": "json_object"}, "stop": ["END"]}})
        self.assertEqual(items[0]["data"]["response_format"], {"type": "json_object"})
        with self.assertRaises(L.LoaderError):
            L.store_action("presets", {"action": "save", "name": "x", "data": {"nested": {"a": 1}}})

    def test_calibrations(self):
        L.save_calibration({"fingerprint": "a", "time": 1, "decode_plain": 100}, "m")
        L.save_calibration({"fingerprint": "b", "time": 2, "decode_plain": 120}, "m")
        data = L.load_calibrations()
        self.assertEqual(L.best_calibration(data, "m", "a")["decode_plain"], 100)
        self.assertEqual(L.best_calibration(data, "m", "zzz")["decode_plain"], 120)   # the newest of the model
        self.assertIsNone(L.best_calibration(data, "other", "a"))


class Cli(unittest.TestCase):
    """serve/loader_cli.py, what Avvia-Strata.ps1 asks: a profile by name (or the default), the port override, the
    same checks as the page, and the derived run config next to the base one."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.dir.name})
        self.env.start()
        self.base = Path(self.dir.name) / "strata-orca.json"
        self.base.write_text(json.dumps({**CFG, "log": str(Path(self.dir.name) / "strata-orca.log")}), encoding="utf-8")
        from serve import loader_cli
        self.cli = loader_cli
        roomy = {"vram_total_mib": 32607, "vram_free_mib": 30000, "loaded": False,
                 "mem": {**MEM, "avail_phys": int(100 * GIB), "commit_avail": int(110 * GIB)}}
        self.snap = mock.patch.object(loader_cli, "snapshot_now", lambda gpu=0: roomy)
        self.snap.start()

    def tearDown(self):
        self.snap.stop()
        self.env.stop()
        self.dir.cleanup()

    def test_default_named_port_and_unknown(self):
        code, out = self.cli.resolve(self.base, None, None, False)
        self.assertEqual((code, out["profile"], out["port"]), (0, "Valori sicuri", 7232))
        self.assertTrue(Path(out["config"]).name.endswith(".run-7232.json"))
        items = L.store_action("profiles", {"action": "save", "name": "Corto", "data": {"form": {
            **L.form_from_config(CFG), "max_context": 32768, "port": 7300, "ple_ram": "off"}}})
        L.store_action("profiles", {"action": "set_default", "id": items[0]["id"]}, [L.safe_profile({})])
        code, out = self.cli.resolve(self.base, None, None, False)       # the default chosen in the page
        self.assertEqual((code, out["profile"], out["port"]), (0, "Corto", 7300))
        cfg = json.loads(Path(out["config"]).read_text(encoding="utf-8"))
        self.assertEqual(cfg["args"][cfg["args"].index("--max-context") + 1], "32768")
        self.assertTrue(cfg["log"].endswith("strata-orca-7300.log"))      # two servers, two engine logs
        code, out = self.cli.resolve(self.base, "corto", 7400, True)        # names ignore case; --port wins
        self.assertEqual((code, out["port"]), (0, 7400))
        self.assertNotIn("config", out)                                     # --check-only writes nothing
        code, out = self.cli.resolve(self.base, "Nessuno", None, False)
        self.assertEqual(code, 1)
        self.assertIn("Profili disponibili: Valori sicuri, Corto", out["error_it"])

    def test_does_not_fit(self):
        with mock.patch.object(self.cli, "snapshot_now", lambda gpu=0: snap_today(loaded=False, vram_free_mib=3000)):
            code, out = self.cli.resolve(self.base, None, None, False)
            self.assertEqual(code, 2)
            self.assertTrue(any("VRAM" in x for x in out["problems_it"]))
            self.assertNotIn("config", out)
            # the app's server (-perApp): the run config is written anyway, its Loader shows the problem and fixes it
            code, out = self.cli.resolve(self.base, None, None, False, write_tight=True)
        self.assertEqual(code, 2)
        self.assertTrue(Path(out["config"]).is_file())


class Http(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": self.dir.name})
        self.env.start()
        self.path = Path(self.dir.name) / "strata-orca.json"
        self.path.write_text(json.dumps(CFG, indent=1), encoding="utf-8")
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "ok", max_context=4096), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        self.svc.config_path = str(self.path)
        self.svc.loader_snapshot = lambda cfg, prof: snap_today(loaded=False, vram_free_mib=30000,
                                                                mem={**MEM, "avail_phys": int(100 * GIB),
                                                                     "commit_avail": int(110 * GIB)})
        self.svc.loader_mock_load_s = 0.05
        self.httpd = serve(self.svc, port=0)
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"
        self.own = {"Origin": f"http://{self.host}"}

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        self.dir.cleanup()

    def call(self, method, path, body=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(f"http://{self.host}{path}", method=method, headers=h,
                                     data=None if body is None else (body if isinstance(body, bytes)
                                                                     else json.dumps(body).encode()))
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def wait_job(self, until=("ready", "error"), timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            _, s = self.call("GET", "/loader/status")
            if s["job"].get("phase") in until:
                return s["job"]
            time.sleep(0.05)
        self.fail("the job did not finish")

    def test_view_predict_and_apply_with_a_bak(self):
        status, v = self.call("GET", "/loader")
        self.assertEqual(status, 200, v)
        self.assertEqual(v["saved"]["kv"], "q4_0")
        self.assertEqual(v["safe_defaults"]["vram_reserve_mib"], 6144)
        self.assertIn("vram", v["plan"])
        self.assertFalse(v["vision"]["built"])
        form = {**v["saved"], "max_context": 65536, "ple_ram": "off"}
        status, p = self.call("POST", "/loader/predict", {"form": form}, self.own)
        self.assertEqual(status, 200, p)
        self.assertTrue(p["plan"]["fits"], p["plan"]["problems"])
        with contextlib.redirect_stdout(io.StringIO()):
            status, r = self.call("POST", "/loader/apply", {"form": form}, self.own)
            self.assertEqual(status, 202, r)
            job = self.wait_job()
        self.assertEqual(job["phase"], "ready", job)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["args"][saved["args"].index("--max-context") + 1], "65536")
        self.assertEqual(saved["mcp_servers"], CFG["mcp_servers"])
        self.assertEqual(json.loads((self.path.parent / "strata-orca.json.bak").read_text(encoding="utf-8")), CFG)
        self.assertEqual(self.svc.engine.max_context, 65536)          # the mock "reloaded" with the new context

    def test_a_plan_that_does_not_fit_is_refused_and_nothing_is_written(self):
        before = self.path.read_bytes()
        self.svc.loader_snapshot = lambda cfg, prof: snap_today(loaded=False, vram_free_mib=4000)
        status, r = self.call("POST", "/loader/apply", {"form": L.form_from_config(CFG)}, self.own)
        self.assertEqual(status, 409, r)
        self.assertEqual(r["error"]["type"], "does_not_fit")
        self.assertIn("VRAM", r["error"]["message_it"])
        status, r = self.call("POST", "/loader/apply", {"form": {**L.form_from_config(CFG), "kv": "q9"}}, self.own)
        self.assertEqual((status, r["error"]["field"]), (400, "kv"))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse((self.path.parent / "strata-orca.json.bak").exists())

    def test_guards(self):
        form = {"form": L.form_from_config(CFG)}
        self.assertEqual(self.call("POST", "/loader/apply", form, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/loader/apply", json.dumps(form).encode(),
                                   {"Content-Type": "text/plain"})[0], 415)
        self.svc.api_key = "secret"
        self.assertEqual(self.call("GET", "/loader")[0], 401)
        self.assertEqual(self.call("POST", "/loader/predict", form)[0], 401)
        self.assertEqual(self.call("GET", "/loader", headers={"Authorization": "Bearer secret"})[0], 200)
        self.svc.api_key = ""
        with mock.patch("ipaddress.IPv4Address.is_loopback", new=False):     # a client on another PC
            self.assertEqual(self.call("GET", "/loader")[0], 403)
            status, r = self.call("POST", "/loader/apply", form, self.own)
            self.assertEqual(status, 403)
            self.assertIn("solo da questo PC", r["error"]["message_it"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), json.dumps(CFG, indent=1))

    def test_profiles_and_presets_endpoints(self):
        status, r = self.call("GET", "/loader/profiles")
        self.assertEqual((status, r["items"][0]["id"]), (200, L.SAFE_PROFILE_ID))
        status, r = self.call("POST", "/loader/profiles", {"action": "delete", "id": L.SAFE_PROFILE_ID}, self.own)
        self.assertEqual(status, 400)
        status, r = self.call("POST", "/loader/profiles", {"action": "save", "name": "Corto", "data": {
            "form": {**L.form_from_config(CFG), "max_context": 32768}}}, self.own)
        self.assertEqual((status, [x["name"] for x in r["items"]]), (200, ["Valori sicuri", "Corto"]))
        status, r = self.call("POST", "/presets", {"action": "save", "name": "Preciso", "data": {"temperature": 0}},
                              self.own)
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", "/presets")[1]["items"][0]["name"], "Preciso")
        self.assertEqual(self.call("POST", "/presets", {"action": "save", "name": "x", "data": {}},
                                   {"Origin": "https://evil.example"})[0], 403)

    def test_calibration_with_a_mocked_engine_clock(self):
        replies = iter([
            {"usage": {"completion_tokens": 512}, "timings": {"predicted_per_second": 180.0, "draft_n": 100,
                                                               "draft_n_accepted": 60}},
            {"usage": {"completion_tokens": 900}, "choices": [{"message": {"content": "four sheep"}}],
             "timings": {"predicted_per_second": 120.0, "predicted_ms": 7500.0}},
            {"usage": {"prompt_tokens": 8000}, "timings": {"prompt_per_second": 2100.0, "prompt_n": 8000}}])
        sent = []
        self.svc.loader_post = lambda body: (sent.append(body), next(replies))[1]
        with contextlib.redirect_stdout(io.StringIO()):
            status, _ = self.call("POST", "/loader/calibrate", {}, self.own)
            self.assertEqual(status, 202)
            job = self.wait_job()
        self.assertEqual(job["phase"], "ready", job)
        self.assertEqual([b["reasoning_effort"] for b in sent], ["none", "medium", "none"])
        self.assertEqual(sent[0]["max_tokens"], 512)
        cal = job["calibration"]
        self.assertEqual((cal["decode_plain"], cal["decode_reasoning"], cal["prefill"], cal["accept_rate"]),
                         (180.0, 120.0, 2100.0, 0.6))
        self.assertIsNotNone(cal["decode_reasoning_visible"])
        status, v = self.call("GET", "/loader")
        self.assertEqual(v["calibration"]["decode_plain"], 180.0)
        self.assertEqual(v["speed"]["confidence"], "high")


if __name__ == "__main__":
    unittest.main()
