# OrcaRouter IQ3_XXS compatibility

Validated on Linux with an RTX 5090 (32 GB), Ryzen 9 9950X3D and 128 GB RAM on 2026-09-27.

The target is `orcarouter/Qwen3.8-Flash-Next-Uncensored-GGUF`, **IQ3_XXS** (two shards, 85.20 GB total).
It has Strata's Qwen4Exp geometry, but ordinary quantization also compresses the hyperconnection,
small attention and PLE projections which Strata's kernels read as BF16.

`tools/iq_pack.py --compat-bf16` expands only those projections, rounding to BF16 using nearest-even.
This adds rounding relative to the GGUF's dequantized weights; it does not recover the original BF16
checkpoint or its quality. Expert weights, native attention weights, embeddings and the 28.8 GB PLE
lookup table remain unchanged. The latter stays on disk. The pack records its conversions in
`compat-bf16.json`.

The native loader retains this pack's converted PLE key. Its existing native Q2_0 key path remains
available to the original model. Hugging Face snapshot symlinks are supported; all split shards must
finish downloading before packing. Pass the snapshot filename, not its hash-named blob target.

## Preparation

Build Strata normally using the pinned llama.cpp dependency. Python needs numpy, regex and gguf-py
from that dependency (`STRATA_GGUF_PY` can point to its `gguf-py` directory).

```sh
.venv/bin/python tools/iq_pack.py \
  --gguf /path/to/Qwen3.8-Flash-Next-Uncensored-IQ3_XXS-00001-of-00002.gguf \
  --out packs/orca-iq3_xxs --compat-bf16
```

Use this model's own tokenizer exported into the pack. Do not share another model's `dense.bin`,
and do not rename the Orca files to impersonate one of setup's GSQ-RCO models.

Strata's persistent server also uses the MTP runtime (optional: without `--mtp` it drafts by lookup only), prepared by
the existing tools:

```sh
.venv/bin/python tools/mtp_fetch.py fetch --out mtp
.venv/bin/python tools/mtp_pack.py --src mtp --experts q2_0 --out mtp/mtp-q2_0.gguf
.venv/bin/python tools/mtp_rt.py --gguf mtp/mtp-q2_0.gguf --out mtp/rt
cp data/draft_vocab.bin mtp/rt/draft_vocab.bin
```

This uses the original model's draft head, as setup does for Swift. The target model verifies its
proposals; draft acceptance and performance must be measured for this fine-tune.

## Local server

Save the following as `strata-orca-iq3_xxs.json` at the repository root, replacing both `/path/to/`
entries with the **same first shard**. Orca's PLE table is in shard 1. Start with a 32K context and
512-token prefill chunks; the expert cache sizes itself to available VRAM. The expert arena alone
needs about 49.8 GiB of available system RAM, plus draft/runtime buffers and other applications.

```json
{
  "exe": "build/strata",
  "args": [
    "--pack", "packs/orca-iq3_xxs",
    "--native", "/path/to/Qwen3.8-Flash-Next-Uncensored-IQ3_XXS-00001-of-00002.gguf",
    "--ple-gguf", "/path/to/Qwen3.8-Flash-Next-Uncensored-IQ3_XXS-00001-of-00002.gguf",
    "--expert-profile", "data/expert-profile.bin", "--expert-cache", "auto",
    "--prefill", "512", "--spec", "4", "--spec-min-p", "0.5",
    "--mtp", "mtp/rt", "--max-context", "32768", "--kv", "int8"
  ],
  "cwd": ".",
  "tokenizer": "packs/orca-iq3_xxs/tokenizer",
  "model_name": "orcarouter-qwen3.8-flash-next-uncensored-iq3_xxs",
  "log": "strata-orca-iq3_xxs.log",
  "host": "127.0.0.1",
  "port": 7232
}
```

Run from the repository root:

```sh
.venv/bin/python -m serve.server --engine strata --config strata-orca-iq3_xxs.json --port 7232
```

The web interface is at `http://127.0.0.1:7232`; API clients use `http://127.0.0.1:7232/v1`.
Vision is not configured in this text-only example. Performance of the original GSQ-RCO model
does not establish this fine-tune's speed or accuracy.

## Orca's own MTP draft (optional)

The repository's `Qwen3.8-Flash-Next-Uncensored-MTP-draft.gguf` is the original MTP block in llama.cpp form
(`blk.48.nextn.*`, Q8_0, norms stored as 1 + w). Compared tensor by tensor with the fetched BF16 originals, 28 of
its 31 tensors are bit-identical to the original quantized to Q8_0; three differ by about 2% (the abliteration of the
residual writes): `self_attn.o_proj`, `mlp.shared_expert.down_proj` and all 512 `mlp.experts.down_proj`.
`tools/mtp_overlay.py` writes a copy of the fetched directory with exactly the changed tensors replaced (dequantized,
rounded to BF16); fused tensors and norms must match the original or nothing is written:

```sh
.venv/bin/python tools/mtp_overlay.py --src mtp --gguf /path/to/Qwen3.8-Flash-Next-Uncensored-MTP-draft.gguf --out mtp/orca-src
.venv/bin/python tools/mtp_pack.py --src mtp/orca-src --experts q2_0 --out mtp/mtp-orca-q2_0.gguf
.venv/bin/python tools/mtp_rt.py --gguf mtp/mtp-orca-q2_0.gguf --out mtp/rt-orca
cp data/draft_vocab.bin mtp/rt-orca/draft_vocab.bin
```

Then pass `--mtp mtp/rt-orca`. Its draft acceptance has not been measured against `mtp/rt`.

## Windows (one PC, two PowerShell scripts)

Prepared on Windows 11 (i9-14900K, RTX 5090, 128 GB) with an engine built in `build-sm120`:

- `.venv` from the system Python with `requirements.txt` and the pinned `gguf-py`; the tools also need
  `STRATA_GGUF_PY=<build>\_deps\strata_llamacpp-src\gguf-py`.
- The pack, the MTP steps above and `strata-orca-iq3_xxs.json` at the repository root (git-ignored: it holds this
  PC's paths). Beyond the Linux example it uses absolute Windows paths, `"lib_dirs"` with the CUDA 13.1 `bin\x64`,
  `--mtp mtp/rt-orca`, `--ple-ram auto`, `--pool-workers 15` (8 P-cores + 16 E-cores: setup's rule) and
  `--vram-reserve-mib 1200`.
- `Avvia-Strata.ps1` checks the files, whether Strata already listens on the port, the physical RAM (the expert arena
  read from the pack's `native_experts.txt` + 6 GiB + 15% of the RAM), the free VRAM (6 GiB) and the commit headroom
  (arena + 6 GiB + the VRAM the expert cache will take - the free VRAM less `--vram-reserve-mib` - since WDDM charges
  device allocations to the commit; within the current commit limit: the page file is never expected to grow). It
  starts the server with `--lazy` at Normal priority, opens the browser as soon as the web server answers (the chat
  page has no loading indicator: a question waits until the model is in; the window shows the progress) and loads
  the model through `POST /load` - this is `-browser`: the server is tied to the script's window by a job object
  (closing the window or Ctrl+C ends server and engine). Without options the script now opens the app
  (StrataPannello.exe, `-gui`); `-server` starts the server detached (the old `-Sfondo`); `-prova` only checks;
  `-VerificaJob` checks the window tie with a dummy process (see [WINDOWS_APP.md](WINDOWS_APP.md)). `Ferma-Strata.ps1` unloads the model (`POST /unload`), ends the server and confirms that no
  engine is left.
- Run them with `powershell -ExecutionPolicy Bypass -File .\Avvia-Strata.ps1` or the Explorer menu "Run with
  PowerShell" (which bypasses the policy for that run); double-clicking a `.ps1` opens it in an editor.
- Images stay off: the server needs `strata-vision.exe` (`tools/vision`, built by `setup.py --vision`), which this
  build does not have. With it, a `"vision"` section like setup's (`exe`, `mmproj` = Orca's
  `mmproj-Qwen3.8-Flash-Next-Uncensored-f16.gguf`, `model` = shard 1, `gpu`, `max_tokens`) turns them on; not tested.

## Scope and validation

- IQ3_XXS is the target of this change; other Orca quantizations are not validated.
- IQ3_M additionally uses Q5_0 expert down matrices, which the native GPU expert path does not support.
- The installer model menu is unchanged. This is an explicit local packing workflow.
- Focused conversion and split-file tests: `.venv/bin/python -m unittest discover -s tools -p test_iq_pack.py`.
- All eight packing tests, 17 server tests and the GPU gated-residual parity check passed.
- The complete model packed successfully: 460 tensors converted, 1.39 GiB of converted BF16 weights;
  1.43 GiB total packed dense weights. The 48 expert layers remain IQ3_XXS gate/up and IQ4_NL down.
- Real server checks passed: arithmetic, Python code, translation, a longer explanation, multi-turn context
  reuse (25 prompt tokens reused), streaming cancellation and a subsequent correct response. The engine
  PID stayed unchanged. These are smoke tests, not a quality benchmark or a full-context stress test.
- With the configuration above, a 111-token explanation generated at 77.7 tokens/s (engine decode timing);
  total request time was 1.77 seconds. This single short measurement is not a general throughput claim.
