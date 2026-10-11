"""tools/mtp_overlay.py - a fine-tune's own MTP draft weights on top of the original MTP tensors (docs/ORCA.md).

Some fine-tunes ship their MTP head as a llama.cpp GGUF (`blk.<n>.nextn.*`, Q8_0, norms stored as 1 + w). Strata's
MTP tools read the original checkpoint's BF16 `mtp.*` tensors (tools/mtp_fetch.py). This writes a copy of a
`mtp_fetch.py fetch` directory in which every tensor the fine-tune CHANGED is replaced by the fine-tune's (dequantized,
rounded to BF16), and every other tensor is the original file (a hard link when possible):

    python tools/mtp_overlay.py --src mtp --gguf <...>-MTP-draft.gguf --out mtp/orca-src
    python tools/mtp_pack.py --src mtp/orca-src --experts q2_0 --out mtp/mtp-orca-q2_0.gguf
    python tools/mtp_rt.py --gguf mtp/mtp-orca-q2_0.gguf --out mtp/rt-orca

"Changed" is decided exactly: a quantized tensor is unchanged when it is bit-identical to the original quantized the
same way (Q8_0, ggml's reference rounding); an F32 tensor when it equals the original, or the original + 1 for the RMS
norms (llama.cpp's convention). The name/layout map below is checked by that same test: a fused tensor (the indexer's
q/k, the fc embedding/hidden pair, the experts' gate/up) must match the original exactly, or nothing is written - a
wrong layout there could not be told apart from a fine-tune's change. Only 1:1 tensors may be replaced. Nothing runs
a model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import add_gguf_py  # noqa: E402
add_gguf_py()
import gguf  # noqa: E402
from gguf.quants import dequantize, quantize  # noqa: E402

P = "mtp.layers.0."
# GGUF name (after "blk.<n>.") -> original name; 1:1 tensors, the only ones that may be replaced
ONE_TO_ONE = {
    "nextn.hc_head_norm.weight": "mtp.hyper_connection_mixer.hc_norm.weight",
    "nextn.hc_head_down.weight": "mtp.hyper_connection_mixer.input_mix_weight_down.weight",
    "nextn.hc_head_up.weight": "mtp.hyper_connection_mixer.input_mix_weight_up.weight",
    "hc_attn_inject.weight": P + "attn_hyper_connection.block_inject_weight.weight",
    "hc_attn_norm.weight": P + "attn_hyper_connection.hc_norm.weight",
    "hc_attn_down.weight": P + "attn_hyper_connection.input_mix_weight_down.weight",
    "hc_attn_up.weight": P + "attn_hyper_connection.input_mix_weight_up.weight",
    "hc_ffn_inject.weight": P + "mlp_hyper_connection.block_inject_weight.weight",
    "hc_ffn_norm.weight": P + "mlp_hyper_connection.hc_norm.weight",
    "hc_ffn_down.weight": P + "mlp_hyper_connection.input_mix_weight_down.weight",
    "hc_ffn_up.weight": P + "mlp_hyper_connection.input_mix_weight_up.weight",
    "ffn_gate_inp.weight": P + "mlp.gate.weight",
    "ffn_gate_inp_shexp.weight": P + "mlp.shared_expert_gate.weight",
    "ffn_gate_shexp.weight": P + "mlp.shared_expert.gate_proj.weight",
    "ffn_up_shexp.weight": P + "mlp.shared_expert.up_proj.weight",
    "ffn_down_shexp.weight": P + "mlp.shared_expert.down_proj.weight",
    "indexer.k_norm.weight": P + "self_attn.indexer.k_layernorm.weight",
    "indexer.q_norm.weight": P + "self_attn.indexer.q_layernorm.weight",
    "attn_k_norm.weight": P + "self_attn.k_norm.weight",
    "attn_q_norm.weight": P + "self_attn.q_norm.weight",
    "attn_output.weight": P + "self_attn.o_proj.weight",
    "attn_k.weight": P + "self_attn.k_proj.weight",
    "attn_q.weight": P + "self_attn.q_proj.weight",
    "attn_v.weight": P + "self_attn.v_proj.weight",
    "nextn.enorm.weight": "mtp.pre_fc_norm_embedding.weight",
    "nextn.hnorm.weight": "mtp.pre_fc_norm_hidden.weight",
    "ffn_down_exps.weight": P + "mlp.experts.down_proj",
}
# fused in the original: (original name, [GGUF parts in order], axis) - checked, never replaced
FUSED = [(P + "self_attn.indexer.index_qk_proj.weight", ["indexer.q_proj.weight", "indexer.k_proj.weight"], 0),
         ("mtp.fc_embedding.weight", ["nextn.eh_proj.weight"], None),           # eh_proj = [fc_embedding | fc_hidden]
         (P + "mlp.experts.gate_up_proj", ["ffn_gate_exps.weight", "ffn_up_exps.weight"], 1)]
IGNORED = {"token_embd.weight", "output.weight"}     # Strata's draft uses the target model's embedding and head


def bf16_to_f32(u16: np.ndarray) -> np.ndarray:
    return (np.asarray(u16).astype(np.uint32) << 16).view(np.float32)


def f32_to_bf16(x: np.ndarray) -> np.ndarray:
    """Round to nearest even (the values are finite)."""
    u = np.ascontiguousarray(x, dtype=np.float32).view(np.uint32)
    return ((u + 0x7FFF + ((u >> 16) & 1)) >> 16).astype(np.uint16)


def dq(t, index=None) -> np.ndarray:
    d = np.asarray(t.data)
    if index is not None:
        d = d[index]
    if int(t.tensor_type) == 0:
        return d.astype(np.float32)
    return dequantize(d, t.tensor_type).astype(np.float32)


def requant(t, y: np.ndarray) -> np.ndarray:
    """The original quantized as the GGUF tensor is, and back: what an unchanged tensor dequantizes to."""
    if int(t.tensor_type) == 0:
        return y
    return dequantize(quantize(np.ascontiguousarray(y, dtype=np.float32), t.tensor_type), t.tensor_type).reshape(y.shape)


def unchanged(t, x: np.ndarray, y: np.ndarray, norm: bool) -> bool:
    if int(t.tensor_type) == 0:
        return bool(np.array_equal(x, y) or (norm and np.array_equal(x, (y + 1.0).astype(np.float32))))
    return bool(np.array_equal(x, requant(t, y)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True, help="directory written by tools/mtp_fetch.py fetch")
    ap.add_argument("--gguf", required=True, help="the fine-tune's MTP draft GGUF (blk.<n>.nextn.*)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    src, out = Path(a.src), Path(a.out)
    manifest = json.loads((src / "mtp-manifest.json").read_text())
    man = {t["name"]: t for t in manifest}
    r = gguf.GGUFReader(a.gguf)
    blk = {t.name for t in r.tensors if t.name.startswith("blk.")}
    layers = {n.split(".")[1] for n in blk}
    if len(layers) != 1:
        sys.exit(f"expected the tensors of one MTP block, found blocks {sorted(layers)}")
    pre = f"blk.{layers.pop()}."
    T = {t.name[len(pre):] if t.name.startswith(pre) else t.name: t for t in r.tensors}
    unknown = set(T) - set(ONE_TO_ONE) - {p for _, parts, _ in FUSED for p in parts} - IGNORED
    if unknown:
        sys.exit(f"tensors this tool does not know: {sorted(unknown)}")

    def orig(name: str) -> np.ndarray:
        t = man[name]
        return bf16_to_f32(np.memmap(src / t["file"], dtype="<u2", mode="r")).reshape(t["shape"])

    # the fused tensors: the layout check
    for name, parts, axis in FUSED:
        shape = man[name]["shape"]
        if name == P + "mlp.experts.gate_up_proj":
            raw = np.memmap(src / man[name]["file"], dtype="<u2", mode="r", shape=tuple(shape))
            g, u = T[parts[0]], T[parts[1]]
            for e in range(shape[0]):
                x = np.concatenate([dq(g, e).reshape(shape[1] // 2, shape[2]), dq(u, e).reshape(shape[1] // 2, shape[2])])
                if not unchanged(g, x, bf16_to_f32(raw[e]).reshape(x.shape), False):
                    sys.exit(f"{name}: expert {e} differs from the original's gate/up - not handled (fused tensor)")
        elif name == "mtp.fc_embedding.weight":
            t = T[parts[0]]
            fe, fh = orig("mtp.fc_embedding.weight"), orig("mtp.fc_hidden.weight")
            if not unchanged(t, dq(t).reshape(fe.shape[0], -1), np.concatenate([fe, fh], axis=1), False):
                sys.exit("nextn.eh_proj differs from [fc_embedding | fc_hidden] - not handled (fused tensor)")
        else:
            y = orig(name)
            x = np.concatenate([dq(T[p]).reshape(-1, y.shape[1]) for p in parts], axis=axis)
            if not unchanged(T[parts[0]], x, y, False):
                sys.exit(f"{name} differs from {parts} - not handled (fused tensor)")
        print(f"same   {name}", flush=True)

    out_t = out / "tensors"
    out_t.mkdir(parents=True, exist_ok=True)
    replaced = {}
    for short, name in ONE_TO_ONE.items():
        t, shape = T[short], man[name]["shape"]
        norm = len(shape) == 1
        if name == P + "mlp.experts.down_proj":      # 512 experts, one at a time
            raw = np.memmap(src / man[name]["file"], dtype="<u2", mode="r", shape=tuple(shape))
            diff = [e for e in range(shape[0])
                    if not unchanged(t, dq(t, e).reshape(shape[1:]), bf16_to_f32(raw[e]).reshape(shape[1:]), False)]
            if diff:
                replaced[name] = (t, True, f"{len(diff)} of {shape[0]} experts")
        else:
            x = dq(t).reshape(shape)
            if not unchanged(t, x, orig(name), norm):
                if norm:
                    sys.exit(f"{name}: a norm differs from the original (and from the original + 1) - not handled")
                replaced[name] = (t, False, "")
        print(f"{'NEW' if name in replaced else 'same'}   {name}", flush=True)

    new_manifest = []
    for t in manifest:
        dst = out / t["file"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink()
        if t["name"] in replaced:
            gt, per_expert, _ = replaced[t["name"]]
            h = hashlib.sha256()
            with open(dst, "wb") as f:
                if per_expert:
                    for e in range(t["shape"][0]):
                        b = f32_to_bf16(dq(gt, e)).tobytes()
                        f.write(b)
                        h.update(b)
                else:
                    b = f32_to_bf16(dq(gt)).tobytes()
                    f.write(b)
                    h.update(b)
            t = {**t, "sha256": h.hexdigest(), "source": f"{Path(a.gguf).name} (dequantized, BF16)"}
        else:
            try:
                os.link(src / t["file"], dst)
            except OSError:
                shutil.copyfile(src / t["file"], dst)
        new_manifest.append(t)
    (out / "mtp-manifest.json").write_text(json.dumps(new_manifest, indent=1))
    print(f"{len(replaced)} tensors from {Path(a.gguf).name}, the other {len(manifest) - len(replaced)} original -> {out}")
    for name, (_, _, note) in replaced.items():
        print(f"  {name} {note}".rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
