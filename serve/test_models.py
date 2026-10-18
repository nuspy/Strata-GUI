"""serve/test_models.py - the models folder (serve/models.py): the GGUF header scan on small synthetic files written
with gguf-py's writer (a compatible two-shard Qwen3.8-Flash-Next with its MTP drafter and image projector, one with Q2_K
experts, another architecture, a missing shard, a truncated file), the status of each, the cache, the "folder not set"
state of the API, the preparation's steps and their orchestration (with stand-in commands), and a load profile that
carries its model through serve/loader_cli.py.

The synthetic models have Qwen3.8-Flash-Next's real geometry (48 layers, 2560 wide, 640-wide experts) with one expert
per layer, so each is ~100 MB; nothing reads their data.

    python -m unittest serve.test_models
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np

from serve import loader as L
from serve import models as M

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from _paths import add_gguf_py  # noqa: E402

try:
    import gguf  # noqa: F401
except ImportError:
    add_gguf_py()
import gguf  # noqa: E402

Q = gguf.GGMLQuantizationType
GIB = 1 << 30


def rows(qt, n_cols, n_rows, n_mat=None):
    """A zero tensor in gguf-py's byte shape for a quantized type: [n_mat,] n_rows x bytes per row."""
    blk, size = gguf.GGML_QUANT_SIZES[qt]
    shape = (n_rows, n_cols // blk * size) if n_mat is None else (n_mat, n_rows, n_cols // blk * size)
    return np.zeros(shape, dtype=np.uint8)


def write_qwen(path: Path, layers, gu=Q.IQ3_XXS, down=Q.IQ4_NL, ple=True, meta=True, split=None, compat=True):
    """A qwen4exp GGUF: the given expert layers (one expert each), the n-gram table and a few dense tensors."""
    w = gguf.GGUFWriter(str(path), "qwen4exp")
    if meta:
        w.add_string("general.name", "Synthetic Flash Next")
        w.add_uint32("general.file_type", 23)
        for k, v in (("block_count", 48), ("embedding_length", 2560), ("expert_count", 1),
                     ("expert_feed_forward_length", 640), ("hyper_connection.count", 4), ("context_length", 262144)):
            w.add_uint32(f"qwen4exp.{k}", v)
        w.add_uint32("qwen4exp.ple.ngram_size", 3)
    if split:
        w.add_uint16("split.no", split[0])
        w.add_uint16("split.count", split[1])
        w.add_int32("split.tensors.count", split[2])
    if meta:
        w.add_tensor("token_embd.weight", rows(Q.Q8_0, 2560, 16), raw_dtype=Q.Q8_0)
        if compat:
            w.add_tensor("blk.0.hc_attn_down.weight", rows(Q.Q8_0, 256, 4), raw_dtype=Q.Q8_0)   # read as BF16
    if ple:
        w.add_tensor("per_layer_token_embd.weight", rows(Q.IQ4_NL, 160, 512), raw_dtype=Q.IQ4_NL)
    for l in layers:
        w.add_tensor(f"blk.{l}.ffn_gate_exps.weight", rows(gu, 2560, 640, 1), raw_dtype=gu)
        w.add_tensor(f"blk.{l}.ffn_up_exps.weight", rows(gu, 2560, 640, 1), raw_dtype=gu)
        w.add_tensor(f"blk.{l}.ffn_down_exps.weight", rows(down, 640, 2560, 1), raw_dtype=down)
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()


def write_small(path: Path, arch: str, kind=None, nextn=False):
    w = gguf.GGUFWriter(str(path), arch)
    if kind:
        w.add_string("general.type", kind)
    if nextn:
        w.add_uint32(f"{arch}.block_count", 49)
        w.add_uint32(f"{arch}.nextn_predict_layers", 1)
        w.add_tensor("blk.48.ffn_gate_exps.weight", rows(Q.Q8_0, 256, 8, 1), raw_dtype=Q.Q8_0)
    w.add_tensor("token_embd.weight" if not kind else "v.blk.0.attn_out.weight", np.zeros((8, 32), dtype=np.float16))
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()


class Fixture:
    """The synthetic models folder, written once for the whole module (~300 MB in the temp folder)."""
    dir = None

    @classmethod
    def build(cls):
        if cls.dir:
            return cls
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name) / "models"
        cls.dir = base
        a = base / "acme" / "Flash-Next-GGUF"
        a.mkdir(parents=True)
        n_tensors = 2 + 1 + 48 * 3
        cls.s1 = a / "Flash-Next-Test-IQ3_XXS-00001-of-00002.gguf"
        cls.s2 = a / "Flash-Next-Test-IQ3_XXS-00002-of-00002.gguf"
        write_qwen(cls.s1, range(0, 24), split=(0, 2, n_tensors))
        write_qwen(cls.s2, range(24, 48), ple=False, meta=False, split=(1, 2, n_tensors))
        write_small(a / "mmproj-Flash-Next-Test-f16.gguf", "clip", kind="mmproj")
        cls.drafter = a / "Flash-Next-Test-MTP-draft.gguf"
        write_small(cls.drafter, "qwen4exp", nextn=True)
        b = base / "kq" / "Flash-Next-Q2K-GGUF"
        b.mkdir(parents=True)
        cls.q2k = b / "Flash-Next-Q2_K.gguf"
        write_qwen(cls.q2k, range(48), gu=Q.Q2_K, down=Q.Q4_0)
        c = base / "other" / "Gemma-GGUF"
        c.mkdir(parents=True)
        cls.gemma = c / "gemma-tiny-Q8_0.gguf"
        write_small(cls.gemma, "gemma4")
        write_small(c / "mmproj-gemma-tiny-f16.gguf", "clip", kind="mmproj")
        d = base / "half"
        d.mkdir()
        cls.half = d / "Half-IQ3_XXS-00001-of-00002.gguf"
        write_small(cls.half, "qwen4exp")
        e = base / "cut"
        e.mkdir()
        cls.cut = e / "cut-Q8_0.gguf"
        write_small(cls.cut, "llama")
        with open(cls.cut, "r+b") as fh:          # an interrupted download: the data stops early
            fh.truncate(cls.cut.stat().st_size - 300)
        (base / ".cache").mkdir()
        shutil.copyfile(cls.gemma, base / ".cache" / "hidden.gguf")
        return cls


def fake_root(root: Path, fx, pack=True, mtp=True) -> None:
    """An engine folder with a finished pack for the synthetic model (native_experts.txt naming its shard 1 at its
    layer 0 gate offset, the tokenizer) and the original MTP runtime."""
    (root / "tools").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "draft_vocab.bin").write_bytes(b"v")
    if pack:
        meta, tensors, start, _ = M.read_header(fx.s1)
        gate = next(start + off for name, _, _, off in tensors if name == "blk.0.ffn_gate_exps.weight")
        p = root / "packs" / "flash-test"
        (p / "tokenizer").mkdir(parents=True, exist_ok=True)
        (p / "tokenizer" / "vocab.json").write_text("{}", encoding="utf-8")
        (p / "index.txt").write_text("# index\n", encoding="utf-8")
        (p / "native_experts.txt").write_text(
            f"# strata native experts v3: ... (n_expert 1, total 1; absolute offsets in {fx.s1.name}, or in the named "
            f"shard beside it)\n0 18 20 0 2176000 {gate} 0 0\n", encoding="utf-8")
    if mtp:
        rt = root / "mtp" / "rt"
        rt.mkdir(parents=True, exist_ok=True)
        for f in M.MTP_FILES:
            (rt / f).write_bytes(b"x")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture.build()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.root = Path(self.tmp.name) / "engine"
        self.root.mkdir()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": str(self.data)})
        self.env.start()
        self.rootp = mock.patch.object(M, "ROOT", self.root)
        self.rootp.start()
        M.invalidate()

    def tearDown(self):
        self.rootp.stop()
        self.env.stop()
        M.invalidate()
        self.tmp.cleanup()

    def scan(self, **kw):
        M.invalidate()
        return M.listing(folder=str(self.fx.dir), **kw)

    def rec(self, lst, path):
        return next(r for r in lst["models"] if M.norm(r["id"]) == M.norm(path))


class Scan(Base):
    def test_header_only_and_cached(self):
        lst = self.scan()
        self.assertEqual(lst["headers_read"], lst["scanned"])
        self.assertNotIn("hidden.gguf", json.dumps(lst))                 # .cache and other hidden folders skipped
        again = self.scan()
        self.assertEqual(again["headers_read"], 0)                        # same path, size and mtime: from the cache
        os.utime(self.fx.gemma)                                           # touched: read again
        self.assertEqual(self.scan()["headers_read"], 1)

    def test_statuses(self):
        fake_root(self.root, self.fx, pack=False, mtp=False)
        lst = self.scan()
        a = self.rec(lst, self.fx.s1)
        self.assertEqual((a["status"], a["shards"], a["shards_found"], a["quant"]), ("prepare", 2, 2, "IQ3_XXS"))
        self.assertEqual(a["experts_quant"], "IQ3_XXS/IQ4_NL")
        self.assertEqual(a["ple"]["shard"], 1)
        self.assertTrue(a["compat_bf16"])                                  # a Q8_0 projection the engine reads as BF16
        self.assertEqual(M.norm(a["drafter"]), M.norm(self.fx.drafter))
        self.assertEqual(len(a["projectors"]), 1)
        self.assertAlmostEqual(a["arena_mib"], 48 * (2 * 2560 * 640 / 256 * 98 + 640 * 2560 / 32 * 18) / M.MIB, 0)
        self.assertEqual(a["publisher"], "acme")
        q2k = self.rec(lst, self.fx.q2k)
        self.assertEqual(q2k["status"], "incompatible")
        self.assertIn("esperti Q2_K", q2k["reason"]["it"])
        self.assertIn("non ha i kernel GPU", q2k["reason"]["it"])
        g = self.rec(lst, self.fx.gemma)
        self.assertIn("architettura diversa (gemma4)", g["reason"]["it"])
        h = self.rec(lst, self.fx.half)
        self.assertIn("mancano 1 shard su 2", h["reason"]["it"])
        c = self.rec(lst, Path(self.fx.dir) / "cut" / "cut-Q8_0.gguf")
        self.assertIn("più corto", c["reason"]["it"])
        kinds = {o["file"]: (o["kind"], o["attached"]) for o in lst["others"]}
        self.assertEqual(kinds["mmproj-Flash-Next-Test-f16.gguf"], ("projector", True))
        self.assertEqual(kinds["Flash-Next-Test-MTP-draft.gguf"], ("drafter", True))
        self.assertEqual(kinds["mmproj-gemma-tiny-f16.gguf"], ("projector", False))
        self.assertIn("vision projector, non un modello", [o for o in lst["others"] if o["kind"] == "projector"][0]["reason"]["it"])
        self.assertEqual(lst["models"][0]["status"], "prepare")            # compatible first
        self.assertEqual(lst["counts"], {"prepare": 1, "incompatible": 4})

    def test_ready_with_its_pack_and_mtp(self):
        fake_root(self.root, self.fx)
        a = self.rec(self.scan(), self.fx.s1)
        self.assertEqual((a["status"], a["pack"], a["mtp"], a["mtp_kind"]), ("ready", "packs/flash-test", "mtp/rt", "original"))
        self.assertTrue(any("bozza MTP del modello originale" in n["it"] for n in a["notes"]))
        # a pack of another model with the same file name (other offsets) is not this model's
        ne = self.root / "packs" / "flash-test" / "native_experts.txt"
        ne.write_text(ne.read_text(encoding="utf-8").replace("\n0 18 20 0 2176000 ", "\n0 18 20 0 2176000 9"), encoding="utf-8")
        self.assertEqual(self.rec(self.scan(), self.fx.s1)["status"], "prepare")

    def test_kernel_rules(self):
        self.assertTrue(M.expert_supported(18, 20, 2560, 640))          # IQ3_XXS / IQ4_NL (OrcaRouter)
        self.assertTrue(M.expert_supported(21, 8, 2560, 640))           # IQ3_S / Q8_0 (UD-IQ4_XS)
        self.assertFalse(M.expert_supported(10, 20, 2560, 640))         # Q2_K gate/up
        self.assertFalse(M.expert_supported(11, 20, 2560, 640))         # Q3_K
        self.assertFalse(M.expert_supported(18, 23, 2560, 640))         # IQ4_XS down: 640 is not whole 256-blocks
        self.assertTrue(M.expert_supported(14, 20, 2560, 640))          # Q6_K gate/up: CMakeLists.txt:83 builds it by default
        self.assertFalse(M.expert_supported(18, 14, 2560, 640))         # Q6_K down: 640 is not whole 256-blocks either
        self.assertTrue(M.expert_supported(14, 14, 2048, 512))          # Qwen3.6's 512-wide experts take a Q6_K down

    def test_engine_settings_and_plan_figures(self):
        fake_root(self.root, self.fx)
        a = self.rec(self.scan(), self.fx.s1)
        es = M.engine_settings(a)
        self.assertEqual((es["pack"], M.norm(es["ple_gguf"]), es["mtp"], es["model_name"]),
                         ("packs/flash-test", M.norm(self.fx.s1), "mtp/rt", "flash-next-test-iq3_xxs"))
        self.assertTrue(es["mmproj"].endswith("mmproj-Flash-Next-Test-f16.gguf"))
        prof = M.model_profile(a)
        self.assertEqual((prof["arena_mib"], prof["ple_rows"], prof["expert_pairs"]), (a["arena_mib"], 512, 48))
        self.assertEqual(prof["sources"]["arena_mib"], "header")
        cfg = {"args": ["--pack", "packs/orca", "--native", "C:/m/orca.gguf", "--ple-gguf", "C:/m/orca.gguf",
                        "--mtp", "mtp/rt-orca", "--kv", "q4_0", "--max-context", "65536"], "tokenizer": "t",
               "model_name": "orca"}
        new, changed = L.apply_form(cfg, L.validate({**L.form_from_config(cfg), "model": a["id"]}), es)
        g = lambda f: new["args"][new["args"].index(f) + 1]   # noqa: E731
        self.assertEqual((g("--pack"), M.norm(g("--native")), g("--mtp"), new["model_name"]),
                         ("packs/flash-test", M.norm(self.fx.s1), "mtp/rt", "flash-next-test-iq3_xxs"))
        self.assertIn("model", changed)
        files = M.check_files({**new, "cwd": str(self.root)})
        self.assertEqual(M.norm(files["modello, shard 2"]), M.norm(self.fx.s2))


class Settings(Base):
    def test_folder_checks(self):
        self.assertIsNone(M.models_dir())
        for bad, word in (("", "percorso"), ("relativo\\cartella", "non è un percorso completo"),
                          (str(self.fx.dir / "nope"), "non esiste"), (str(self.fx.gemma), "è un file")):
            with self.subTest(bad=bad):
                p, err = M.set_models_dir(bad)
                self.assertIsNone(p)
                self.assertIn(word, err["it"])
        p, err = M.set_models_dir(f'"{self.fx.dir}"')
        self.assertIsNone(err)
        self.assertEqual(M.models_dir(), str(self.fx.dir))
        self.assertTrue((self.data / "settings.json").is_file())
        self.assertEqual(M.listing()["dir_ok"], True)


class PerUser(Base):
    def test_suggestions_only_folders_that_exist(self):
        home = Path(self.tmp.name) / "home"
        (home / ".lmstudio" / "models").mkdir(parents=True)
        with mock.patch.object(Path, "home", lambda: home), mock.patch.dict(os.environ, {"HF_HOME": "", "HF_HUB_CACHE": "",
                                                                                      "HUGGINGFACE_HUB_CACHE": ""}):
            self.assertEqual([s["path"] for s in M.suggestions()], [str(home / ".lmstudio" / "models")])
            (home / ".cache" / "huggingface" / "hub").mkdir(parents=True)
            self.assertEqual(len(M.suggestions()), 2)

    def test_user_data_dir_outside_the_repo_and_the_old_files_copied(self):
        appdata = Path(self.tmp.name) / "appdata"
        legacy = Path(self.tmp.name) / "legacy"
        legacy.mkdir()
        (legacy / "profiles.json").write_text('{"version": 1, "items": []}', encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "STRATA_LOADER_DATA"}
        env.update(APPDATA=str(appdata), XDG_DATA_HOME=str(appdata))
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(L, "LEGACY_DATA", legacy):
            d = L.user_data_dir()
            self.assertTrue(str(d).startswith(str(appdata)))
            self.assertFalse(str(d).startswith(str(ROOT)))
            self.assertTrue((d / "profiles.json").is_file())

    def test_which_model_the_server_serves(self):
        from serve import loader_cli
        fake_root(self.root, self.fx)
        M.set_models_dir(str(self.fx.dir))
        roomy = {"vram_total_mib": 32607, "vram_free_mib": 30000, "loaded": False,
                 "mem": {"total_phys": 128 * GIB, "avail_phys": 100 * GIB, "commit_limit": 144 * GIB,
                         "commit_avail": 110 * GIB}}
        nobase = Path(self.tmp.name) / "none" / "strata-x.json"            # a fresh clone: no base run config
        with mock.patch.object(loader_cli, "snapshot_now", lambda gpu=0: roomy):
            code, out = loader_cli.resolve(nobase, None, None, True)
            self.assertEqual((code, out["status"]), (3, "no_model"))
            self.assertIn("modello predefinito per il server", out["error_it"])
            got, err = M.set_default_model("Flash-Next-Test-IQ3_XXS")      # by its name
            self.assertEqual((M.norm(got), err), (M.norm(self.fx.s1), None))
            self.assertIn("Q2_K", M.set_default_model(str(self.fx.q2k))[1]["it"])
            code, out = loader_cli.resolve(nobase, None, None, True)
            self.assertEqual((code, out["model_source"], out["profile"]), (0, "default", "Valori sicuri"), out)
            self.assertEqual(out["vram_reserve_mib"], 6144)                 # computed for this PC: a 32 GB card
            code, out = loader_cli.resolve(nobase, None, 7302, True, str(self.fx.s2), 2048)   # any shard: its model
            self.assertEqual((code, out["model_source"], out["vram_reserve_mib"]), (0, "--model", 2048))
            self.assertEqual(M.norm(out["model_file"]), M.norm(self.fx.s1))
            code, out = loader_cli.resolve(nobase, None, None, True, str(self.fx.gemma))
            self.assertEqual((code, out["status"]), (3, "incompatible"))
            self.assertIn("gemma4", out["error_it"])


class Prepare(Base):
    def test_documented_steps(self):
        fake_root(self.root, self.fx, pack=False, mtp=False)
        a = self.rec(self.scan(), self.fx.s1)
        plan = M.plan_steps(a)
        self.assertEqual([s["id"] for s in plan["steps"]],
                         ["pack", "mtp_fetch", "mtp_overlay", "mtp_pack", "mtp_rt", "draft_vocab"])
        pack = plan["steps"][0]["cmd"]
        self.assertTrue(pack[1].endswith("iq_pack.py") and "--compat-bf16" in pack)
        self.assertEqual(M.norm(pack[pack.index("--gguf") + 1]), M.norm(self.fx.s1))
        ov = plan["steps"][2]["cmd"]
        self.assertEqual(M.norm(ov[ov.index("--gguf") + 1]), M.norm(self.fx.drafter))
        self.assertEqual(plan["result"], {"pack": "packs/flash-next-test-iq3_xxs", "mtp": "mtp/rt-flash-next-test-iq3_xxs"})
        self.assertGreater(plan["disk_bytes"], 10 * GIB)
        # the original tensors already fetched: no download step
        (self.root / "mtp" / "tensors").mkdir(parents=True)
        (self.root / "mtp" / "tensors" / "a.bin").write_bytes(b"12")
        (self.root / "mtp" / "mtp-manifest.json").write_text(json.dumps([{"file": "tensors/a.bin", "bytes": 2}]))
        self.assertNotIn("mtp_fetch", [s["id"] for s in M.plan_steps(a)["steps"]])

    def test_preflight(self):
        fake_root(self.root, self.fx, pack=False, mtp=False)
        a = self.rec(self.scan(), self.fx.s1)
        plan = M.plan_steps(a)
        roomy = {"commit_limit": 100 * GIB, "commit_avail": 60 * GIB}
        self.assertEqual(M.preflight(a, plan, roomy, 500 * GIB), [])
        p = M.preflight(a, plan, {"commit_limit": 100 * GIB, "commit_avail": 20 * GIB}, 500 * GIB)
        self.assertIn("80%", p[0]["it"])
        p = M.preflight(a, plan, roomy, 3 * GIB)
        self.assertIn("disco", p[0]["it"])

    def run_job(self, steps, until=("done", "error", "cancelled"), cancel_after=None):
        fake_root(self.root, self.fx, pack=False, mtp=False)
        M.set_models_dir(str(self.fx.dir))
        a = self.rec(self.scan(), self.fx.s1)
        plan = {"steps": steps, "disk_bytes": 1, "result": {"pack": "packs/p", "mtp": "mtp/rt-p"}}
        with mock.patch.object(M, "plan_steps", lambda rec: plan):
            code, body = M.start_prepare(a["id"], mem={"commit_limit": 100, "commit_avail": 90}, disk_free=1 << 40)
            self.assertEqual(code, 202, body)
            self.assertEqual(M.start_prepare(a["id"], mem={}, disk_free=1 << 40)[0], 409)   # one at a time
            end = time.time() + 30
            while time.time() < end:
                j = M.job_state()
                if cancel_after and j["phase"] == "running" and time.time() - j["started"] > cancel_after:
                    self.assertEqual(M.cancel_prepare()[0], 202)
                    cancel_after = None
                if j["phase"] in until:
                    return j
                time.sleep(0.05)
        self.fail("the preparation did not end")

    def test_steps_run_in_order_with_a_log(self):
        out = Path(self.tmp.name) / "trace.txt"
        step = lambda i: {"id": f"s{i}", "label": M.msg(f"s{i}", f"s{i}"), "cmd": [   # noqa: E731
            sys.executable, "-c", f"open(r'{out}', 'a').write('{i}'); print('step {i} ok')"]}
        j = self.run_job([step(1), step(2), step(3)])
        self.assertEqual(j["phase"], "done", j)
        self.assertEqual(out.read_text(), "123")
        self.assertIn("step 2 ok", "\n".join(j["log"]))
        self.assertEqual([s["state"] for s in j["steps"]], ["done"] * 3)
        reg = M.load_registry()[M.norm(self.fx.s1)]
        self.assertEqual((reg["pack"], reg["mtp"]), ("packs/p", "mtp/rt-p"))
        self.assertTrue(Path(j["log_file"]).is_file())

    def test_a_failing_step_stops_the_rest(self):
        out = Path(self.tmp.name) / "trace.txt"
        steps = [{"id": "ok", "label": M.msg("a", "a"), "cmd": [sys.executable, "-c", "print('fine')"]},
                 {"id": "bad", "label": M.msg("b", "b"), "cmd": [sys.executable, "-c", "import sys; sys.exit(3)"]},
                 {"id": "never", "label": M.msg("c", "c"), "cmd": [sys.executable, "-c", f"open(r'{out}', 'w')"]}]
        j = self.run_job(steps)
        self.assertEqual(j["phase"], "error")
        self.assertIn("bad exited with code 3", j["message"]["en"])
        self.assertEqual([s["state"] for s in j["steps"]], ["done", "error", "todo"])
        self.assertFalse(out.exists())
        self.assertEqual(M.load_registry(), {})

    def test_cancel(self):
        steps = [{"id": "slow", "label": M.msg("a", "a"), "cmd": [sys.executable, "-c", "import time; time.sleep(60)"]}]
        t = time.time()
        j = self.run_job(steps, cancel_after=0.5)
        self.assertEqual(j["phase"], "cancelled")
        self.assertLess(time.time() - t, 20)


class Http(Base):
    def setUp(self):
        super().setUp()
        from serve.frontend import ChatTemplate
        from serve.server import ByteTokenizer, MockEngine, Service, serve
        fake_root(self.root, self.fx)
        self.cfg = Path(self.tmp.name) / "strata-orca.json"
        self.cfg.write_text(json.dumps({"exe": "x.exe", "model_name": "orca", "port": 7299, "args": [
            "--pack", "packs/orca", "--native", "C:/nowhere/orca-00001-of-00002.gguf", "--mtp", "mtp/rt-orca",
            "--kv", "q4_0", "--max-context", "65536", "--expert-cache", "auto", "--vram-reserve-mib", "6144",
            "--ple-ram", "off"]}), encoding="utf-8")
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "ok", max_context=4096), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        self.svc.config_path = str(self.cfg)
        self.svc.loader_snapshot = lambda cfg, prof: {"vram_total_mib": 32607, "vram_free_mib": 30000, "loaded": False,
                                                      "mem": {"total_phys": 128 * GIB, "avail_phys": 100 * GIB,
                                                              "commit_limit": 144 * GIB, "commit_avail": 110 * GIB}}
        self.httpd = serve(self.svc, port=0)
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"
        self.own = {"Origin": f"http://{self.host}"}

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, headers=None):
        req = urllib.request.Request(f"http://{self.host}{path}", method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})},
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_folder_not_set_then_set(self):
        status, r = self.call("GET", "/loader/models")
        self.assertEqual((status, r["dir_set"], r["models"]), (200, False, []))
        self.assertTrue(any(s["path"].endswith(os.path.join(".lmstudio", "models")) for s in r["suggestions"]))
        status, v = self.call("GET", "/loader")
        self.assertEqual((status, v["models"]["dir_set"]), (200, False))
        status, r = self.call("POST", "/loader/models", {"action": "set_dir", "path": "C:\\non\\esiste\\qui"}, self.own)
        self.assertEqual((status, r["error"]["field"]), (400, "path"))
        self.assertIn("non esiste", r["error"]["message_it"])
        self.assertEqual(self.call("POST", "/loader/models", {"action": "set_dir", "path": str(self.fx.dir)},
                                   {"Origin": "https://evil.example"})[0], 403)
        status, r = self.call("POST", "/loader/models", {"action": "set_dir", "path": str(self.fx.dir)}, self.own)
        self.assertEqual((status, r["dir_ok"]), (200, True), r)
        a = self.rec(r, self.fx.s1)
        self.assertEqual(a["status"], "ready")
        # another model in the form: its own figures, and Load saves it for the next start
        status, v = self.call("GET", "/loader")
        form = {**v["saved"], "model": a["id"]}
        status, p = self.call("POST", "/loader/predict", {"form": form}, self.own)
        self.assertEqual(status, 200, p)
        self.assertEqual((p["model_changed"], p["model_ready"], p["model_rec"]["status"]), (True, True, "ready"))
        self.assertAlmostEqual(p["plan"]["ram"]["parts"]["arena"], a["arena_mib"], 0)
        self.assertEqual(p["speed"]["confidence"], "low")
        status, r = self.call("POST", "/loader/predict", {"form": {**form, "model": str(self.fx.q2k)}}, self.own)
        self.assertEqual((status, r["error"]["field"]), (400, "model"))
        self.assertIn("Q2_K", r["error"]["message_it"])
        with contextlib.redirect_stdout(io.StringIO()):
            status, r = self.call("POST", "/loader/apply", {"form": form}, self.own)
        self.assertEqual((status, r.get("restart_needed")), (200, True), r)
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(M.norm(saved["args"][saved["args"].index("--native") + 1]), M.norm(self.fx.s1))
        status, r = self.call("POST", "/loader/models", {"action": "prepare", "id": a["id"]}, self.own)
        self.assertEqual((status, r["error"]["type"]), (409, "preflight"))     # ready: nothing to prepare
        self.assertEqual(self.call("GET", "/loader/models/job")[1]["job"]["phase"], "idle")


class ProfileModel(Base):
    def test_a_profile_carries_its_model(self):
        from serve import loader_cli
        fake_root(self.root, self.fx)
        M.set_models_dir(str(self.fx.dir))
        base = Path(self.tmp.name) / "strata-orca.json"
        base.write_text(json.dumps({"exe": "x.exe", "model_name": "orca", "port": 7232, "log": str(Path(self.tmp.name) / "o.log"),
                                    "args": ["--pack", "packs/orca", "--native", "C:/nowhere/orca.gguf", "--mtp",
                                             "mtp/rt-orca", "--kv", "q4_0", "--max-context", "65536",
                                             "--ple-ram", "off", "--vram-reserve-mib", "6144"]}), encoding="utf-8")
        form = {**L.form_from_config(json.loads(base.read_text())), "model": str(self.fx.s1)}
        L.store_action("profiles", {"action": "save", "name": "Sintetico", "data": {"form": form}})
        roomy = {"vram_total_mib": 32607, "vram_free_mib": 30000, "loaded": False,
                 "mem": {"total_phys": 128 * GIB, "avail_phys": 100 * GIB, "commit_limit": 144 * GIB,
                         "commit_avail": 110 * GIB}}
        with mock.patch.object(loader_cli, "snapshot_now", lambda gpu=0: roomy):
            doc = loader_cli.profiles_doc(json.loads(base.read_text()))
            p = next(x for x in doc["items"] if x["name"] == "Sintetico")
            self.assertTrue(p["summary"].startswith("Flash-Next-Test-IQ3_XXS · 64K"), p["summary"])
            code, out = loader_cli.resolve(base, "Sintetico", 7301, False)
            self.assertEqual(code, 0, out)
            cfg = json.loads(Path(out["config"]).read_text(encoding="utf-8"))
            g = lambda f: cfg["args"][cfg["args"].index(f) + 1]   # noqa: E731
            self.assertEqual((g("--pack"), M.norm(g("--native")), M.norm(g("--ple-gguf")), g("--mtp")),
                             ("packs/flash-test", M.norm(self.fx.s1), M.norm(self.fx.s1), "mtp/rt"))
            self.assertEqual(out["model_label"], "Flash-Next-Test-IQ3_XXS")
            self.assertIn("model, shard 2", out["files"])                      # English unless Italian is chosen
            # the default profile still runs the base config's model; --model of one to prepare is refused
            code, out = loader_cli.resolve(base, None, None, True)
            self.assertEqual((code, out["model"]), (0, "orca"))
            shutil.rmtree(self.root / "mtp")
            M.invalidate()
            code, out = loader_cli.resolve(base, None, None, True, str(self.fx.s1))
            self.assertEqual((code, out["status"]), (4, "prepare"))
            self.assertIn("-Prepara", out["error_it"])


if __name__ == "__main__":
    unittest.main()
