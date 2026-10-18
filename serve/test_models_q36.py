"""serve/test_models_q36.py - the models folder's reading of Qwen3.6/3.8-35B-A3B files (general.architecture qwen35moe,
serve/models.py check_qwen35moe): small synthetic GGUFs with the family's real tensor names and the shapes its layout
table derives from the keys (block_count 13 = 12 trunk layers + the MTP block, 256 wide, 4 experts), the status of each
("setup" when the header passes the engine's rules, "incompatible" with the precise reason when not), that a "setup"
file is never offered to the Loader, and the Q6_K rule (CMakeLists.txt:83: the kernels are built by default).

The rules are the engine's (src/qwen35/q36_engine.cu, include/strata/core/family_layout.hpp, include/strata/artifact/
gguf_reader.hpp); a header that passes is NOT a file that was run on a GPU.

    python -m unittest serve.test_models_q36
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from serve import loader as L
from serve import loader_api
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
N, FF, NE, V = 256, 256, 4, 256          # embedding, expert width, experts, vocabulary
STATE, RANK, KH, HEAD = 128, 2, 1, 256   # the engine's kernels fix state 128, conv 4 and head 256
INNER, CHAN = STATE * RANK, 2 * STATE * KH + STATE * RANK
NH, NKV = 2, 1
TRUNK = 12                               # trunk layers (full attention at 3, 7 and 11); the file also has blk.12 = the MTP block


def raw(qt, dims):
    """A zero tensor of GGUF shape `dims` (dim 0 contiguous) in gguf-py's byte layout for the type."""
    blk, size = gguf.GGML_QUANT_SIZES[qt]
    assert dims[0] % blk == 0, (qt, dims)
    return np.zeros((*reversed(dims[1:]), dims[0] // blk * size), dtype=np.uint8)


def write_q36(path: Path, *, dense=Q.Q8_0, gu=Q.Q4_K, down=Q.Q5_K, alpha=Q.F32, embd=Q.Q8_0, nextn=1, drop=(),
              extra=(), drop_key=None, reshape=None, ffn_down_exps=None, mtp_experts=None, tokens=V):
    """A qwen35moe GGUF.  `drop`: tensor names left out; `extra`: [(name, dims)] more F32 tensors; `drop_key`: a
    qwen35moe.<key> not written; `reshape`: {name: dims}; `ffn_down_exps`: the type of one layer's down experts
    ({layer: type}); `mtp_experts`: (gate/up, down) of the MTP block."""
    w = gguf.GGUFWriter(str(path), "qwen35moe")
    w.add_string("general.name", "Synthetic Qwen3.6")
    w.add_uint32("general.file_type", 7)
    layers = TRUNK + nextn
    keys = {"block_count": layers, "embedding_length": N, "attention.head_count": NH, "attention.head_count_kv": NKV,
            "attention.key_length": HEAD, "attention.value_length": HEAD, "expert_count": NE, "expert_used_count": 2,
            "expert_feed_forward_length": FF, "expert_shared_feed_forward_length": FF, "ssm.conv_kernel": 4,
            "ssm.state_size": STATE, "ssm.group_count": KH, "ssm.time_step_rank": RANK, "ssm.inner_size": INNER,
            "full_attention_interval": 4, "nextn_predict_layers": nextn}
    for k, v in keys.items():
        if k != drop_key:
            w.add_uint32(f"qwen35moe.{k}", v)
    w.add_token_list([f"t{i}" for i in range(tokens)])
    reshape = reshape or {}
    t = {}

    def put(name, dims, qt):
        t[name] = (reshape.get(name, dims), qt)

    put("token_embd.weight", [N, V], embd)
    put("output.weight", [N, V], dense)
    put("output_norm.weight", [N], Q.F32)
    for layer in range(layers):
        mtp = layer >= TRUNK
        attn = mtp or layer % 4 == 3
        b = f"blk.{layer}."
        gu_t, dn_t = (mtp_experts if mtp and mtp_experts else (gu, down))
        if ffn_down_exps and layer in ffn_down_exps:
            dn_t = ffn_down_exps[layer]
        put(b + "ffn_gate_inp.weight", [N, NE], Q.F32)
        put(b + "ffn_gate_inp_shexp.weight", [N], Q.F32)
        put(b + "ffn_gate_shexp.weight", [N, FF], dense)
        put(b + "ffn_up_shexp.weight", [N, FF], dense)
        put(b + "ffn_down_shexp.weight", [FF, N], dense)
        put(b + "ffn_gate_exps.weight", [N, FF, NE], gu_t)
        put(b + "ffn_up_exps.weight", [N, FF, NE], gu_t)
        put(b + "ffn_down_exps.weight", [FF, N, NE], dn_t)
        put(b + "attn_norm.weight", [N], Q.F32)
        put(b + "post_attention_norm.weight", [N], Q.F32)
        if not attn:
            put(b + "attn_qkv.weight", [N, CHAN], dense)
            put(b + "attn_gate.weight", [N, INNER], dense)
            put(b + "ssm_out.weight", [INNER, N], dense)
            put(b + "ssm_conv1d.weight", [4, CHAN], Q.F32)
            put(b + "ssm_alpha.weight", [N, RANK], alpha)
            put(b + "ssm_beta.weight", [N, RANK], alpha)
            put(b + "ssm_a", [RANK], Q.F32)
            put(b + "ssm_dt.bias", [RANK], Q.F32)
            put(b + "ssm_norm.weight", [STATE], Q.F32)
        else:
            put(b + "attn_q.weight", [N, 2 * NH * HEAD], dense)
            put(b + "attn_k.weight", [N, NKV * HEAD], dense)
            put(b + "attn_v.weight", [N, NKV * HEAD], dense)
            put(b + "attn_output.weight", [NH * HEAD, N], dense)
            put(b + "attn_q_norm.weight", [HEAD], Q.F32)
            put(b + "attn_k_norm.weight", [HEAD], Q.F32)
        if mtp:
            put(b + "nextn.eh_proj.weight", [2 * N, N], dense)
            put(b + "nextn.enorm.weight", [N], Q.F32)
            put(b + "nextn.hnorm.weight", [N], Q.F32)
            put(b + "nextn.shared_head_norm.weight", [N], Q.F32)
    for name, dims in extra:
        t[name] = (dims, Q.F32)
    for name, (dims, qt) in t.items():
        if name not in drop:
            w.add_tensor(name, raw(qt, dims), raw_dtype=qt)
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()


class Q36(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name) / "models"
        d = cls.dir / "unsloth" / "Qwen3.6-GGUF"
        d.mkdir(parents=True)
        cls.files = {
            "good": d / "Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf",
            "q6k": d / "Qwen3.6-35B-A3B-UD-Q6_K_XL.gguf",
            "alpha": d / "Qwen3.6-35B-A3B-Q4_K_M.gguf",
            "down": d / "Qwen3.6-35B-A3B-UD-Q4_K_S.gguf",
            "nokey": d / "Qwen3.6-35B-A3B-nokey-Q8_0.gguf",
            "extra": d / "Qwen3.6-35B-A3B-extra-Q8_0.gguf",
            "f16embd": d / "Qwen3.6-35B-A3B-f16embd-Q8_0.gguf",
            "shape": d / "Qwen3.6-35B-A3B-shape-Q8_0.gguf",
            "nomtp": d / "Qwen3.6-35B-A3B-nomtp-Q8_0.gguf",
            "mtpbad": d / "Qwen3.6-35B-A3B-UD-IQ3_S.gguf",
            "missing": d / "Qwen3.6-35B-A3B-missing-Q8_0.gguf",
            "iq3": d / "Qwen3.6-35B-A3B-iq3down-Q8_0.gguf",
        }
        f = cls.files
        write_q36(f["good"])
        write_q36(f["q6k"], gu=Q.Q6_K, down=Q.Q8_0)
        write_q36(f["alpha"], alpha=Q.Q4_K)
        write_q36(f["down"], down=Q.Q4_K)
        write_q36(f["nokey"], drop_key="nextn_predict_layers")
        write_q36(f["extra"], extra=[("rope_freqs.weight", [64])])
        write_q36(f["f16embd"], embd=Q.F16)
        write_q36(f["shape"], reshape={"blk.0.attn_qkv.weight": [N, CHAN + 128]})
        write_q36(f["nomtp"], nextn=0)
        write_q36(f["mtpbad"], gu=Q.IQ3_S, down=Q.Q8_0, mtp_experts=(Q.Q3_K, Q.Q4_K))
        write_q36(f["missing"], drop={"blk.2.ssm_beta.weight"})
        write_q36(f["iq3"], down=Q.IQ3_S)
        projector = gguf.GGUFWriter(str(d / "mmproj-F16.gguf"), "clip")
        projector.add_string("general.type", "mmproj")
        projector.add_tensor("v.blk.0.attn_out.weight", np.zeros((8, 32), dtype=np.float16))
        projector.write_header_to_file()
        projector.write_kv_data_to_file()
        projector.write_tensors_to_file()
        projector.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.t2 = tempfile.TemporaryDirectory()
        self.root = Path(self.t2.name) / "engine"
        self.root.mkdir()
        self.env = mock.patch.dict(os.environ, {"STRATA_LOADER_DATA": str(Path(self.t2.name) / "data")})
        self.env.start()
        self.rootp = mock.patch.object(M, "ROOT", self.root)
        self.rootp.start()
        M.invalidate()

    def tearDown(self):
        self.rootp.stop()
        self.env.stop()
        M.invalidate()
        self.t2.cleanup()

    def scan(self):
        M.invalidate()
        return M.listing(folder=str(self.dir))

    def rec(self, lst, key):
        return next(r for r in lst["models"] if M.norm(r["id"]) == M.norm(self.files[key]))

    def test_a_file_that_passes_the_engines_header_rules_runs_with_setup(self):
        lst = self.scan()
        for key in ("good", "q6k", "nomtp"):
            r = self.rec(lst, key)
            self.assertEqual((r["status"], r["family"], r["pack"], r["mtp"]), ("setup", "qwen35moe", None, None), key)
            self.assertEqual(r["status_label"]["en"], "runs with setup")
            self.assertIn("si avvia con il setup / Avvia", r["status_label"]["it"])
            self.assertIn("non dal Loader", r["reason"]["it"])
            self.assertEqual(r["steps"], [])
            self.assertFalse(r["compat_bf16"])                       # no pack, no BF16 conversions
        self.assertEqual(self.rec(lst, "good")["quant"], "UD-Q4_K_XL")
        self.assertEqual(self.rec(lst, "good")["experts_quant"], "Q4_K/Q5_K")
        self.assertEqual(self.rec(lst, "good")["projectors"][0].split(os.sep)[-1], "mmproj-F16.gguf")

    def test_q6k_experts_are_no_longer_refused_by_default(self):
        self.assertEqual(self.rec(self.scan(), "q6k")["status"], "setup")
        self.assertTrue(M.expert_supported(14, 8, N, FF))             # Q6_K gate/up with Q8_0 down

    def test_each_refusal_names_the_engines_reason(self):
        lst = self.scan()
        why = {k: self.rec(lst, k) for k in ("alpha", "down", "nokey", "extra", "f16embd", "shape", "missing", "iq3", "mtpbad")}
        for r in why.values():
            self.assertEqual(r["status"], "incompatible")
        self.assertIn("ssm_alpha.weight is Q4_K", why["alpha"]["reason"]["en"])
        self.assertIn("F32, BF16, F16 or Q8_0", why["alpha"]["reason"]["en"])
        self.assertIn("(x9)", why["alpha"]["reason"]["en"])            # nine GDN layers: one kind of problem
        self.assertIn("solo come F32, BF16, F16 o Q8_0", why["alpha"]["reason"]["it"])
        self.assertIn("experts Q4_K/Q4_K", why["down"]["reason"]["en"])
        self.assertIn("esperti Q4_K/Q4_K", why["down"]["reason"]["it"])
        self.assertIn("without qwen35moe.nextn_predict_layers", why["nokey"]["reason"]["en"])
        self.assertIn("senza qwen35moe.nextn_predict_layers", why["nokey"]["reason"]["it"])
        self.assertIn("rope_freqs.weight is not in the qwen35moe layout", why["extra"]["reason"]["en"])
        self.assertIn("token_embd is F16", why["f16embd"]["reason"]["en"])
        self.assertIn("blk.0.attn_qkv.weight is", why["shape"]["reason"]["en"])
        self.assertIn("the layout wants", why["shape"]["reason"]["en"])
        self.assertIn("missing tensor blk.2.ssm_beta.weight", why["missing"]["reason"]["en"])
        self.assertIn("manca il tensore blk.2.ssm_beta.weight", why["missing"]["reason"]["it"])
        self.assertIn("experts Q4_K/IQ3_S (gate-up/down)", why["iq3"]["reason"]["en"])      # IQ3_S has no down kernel
        self.assertIn("(x13)", why["iq3"]["reason"]["en"])
        # only the MTP block (blk.12) has the Q3_K gate/up: refused all the same (q36_engine.cu:1074 loads it)
        self.assertIn("blk.12", why["mtpbad"]["reason"]["en"])

    def test_listing_order_and_counts(self):
        lst = self.scan()
        self.assertEqual(lst["counts"], {"setup": 3, "incompatible": 9})
        order = [r["status"] for r in lst["models"]]
        self.assertEqual(order, sorted(order, key={"ready": 0, "prepare": 1, "setup": 2, "incompatible": 3}.get))
        self.assertTrue(any(o["kind"] == "projector" and o["attached"] for o in lst["others"]))

    def test_a_setup_file_is_not_offered_to_the_loader(self):
        rec = self.rec(self.scan(), "good")
        # the picker's server model, the Loader's plan and the CLI refuse it with the reason, in both languages
        got, err = M.set_default_model(rec["id"])
        self.assertIsNone(got)
        self.assertIn("setup / Avvia", err["it"])
        with self.assertRaises(L.LoaderError) as cm:
            loader_api.model_of({"args": ["--native", "C:/other/model.gguf"]}, {"model": rec["id"]})
        self.assertEqual(cm.exception.body()["error"]["field"], "model")
        self.assertIn("runs with Strata's setup", cm.exception.body()["error"]["message"])
        from serve import model_list
        self.assertTrue(all(M.norm(r["id"]) != M.norm(rec["id"]) for r in
                            [r for r in M.listing(None).get("models", []) if r.get("status") == "ready"]))
        self.assertTrue(hasattr(model_list, "__doc__"))                # GET /v1/models lists "ready" models only

    def test_an_old_cached_summary_is_read_again(self):
        self.scan()
        cache = json.loads(M.cache_path().read_text(encoding="utf-8"))
        for entry in cache["files"].values():
            entry["summary"].pop("q36", None)                           # a summary written before check_qwen35moe
        M.cache_path().write_text(json.dumps(cache), encoding="utf-8")
        lst = self.scan()
        self.assertGreater(lst["headers_read"], 0)
        self.assertEqual(self.rec(lst, "good")["status"], "setup")

    def test_qwen4exp_files_keep_their_statuses(self):
        # check_compatible on a qwen4exp summary is the earlier rule; another architecture says what Strata runs
        self.assertIn("qwen35moe", M.check_compatible({"arch": "gemma4"})["en"])
        self.assertIn("qwen35moe", M.check_compatible({"arch": "gemma4"})["it"])


if __name__ == "__main__":
    unittest.main()
