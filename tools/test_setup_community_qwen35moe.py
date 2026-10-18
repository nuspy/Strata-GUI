"""Tests for setup.py's two community qwen35moe families (OWN_PATH_FAMILIES): empero-ai's Qwen3.8-35B-A3B Distill and
llmfan46's Heretic Qwen3.6, Q8_0 each.  Data only: the pinned revisions, the sizes and SHA-256 (the Hub's LFS pointers read
2026-10-17), that the config tags do not collide with qwen36's, that setup's table and the model catalog
(serve/model_catalog.json) agree, and one install with the same mocks as test_setup_qwen36.

    python -m unittest tools.test_setup_community_qwen35moe
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import setup  # noqa: E402
import test_setup_qwen36 as Q  # noqa: E402

NEW = {"qwen38distill": ("empero-ai/Qwen3.8-35B-A3B-Distill-GGUF", "qwen3.8-35b-a3b-distill"),
       "qwen36heretic": ("llmfan46/Qwen3.6-35B-A3B-uncensored-heretic-Native-MTP-Preserved-GGUF", "qwen3.6-35b-a3b-heretic")}


class Entries(unittest.TestCase):
    def test_pinned_hashed_and_q8_0_only(self):
        for key, (repo, name) in NEW.items():
            fam = setup.OWN_PATH_FAMILIES[key]
            self.assertEqual(fam["arch"], "qwen35moe")
            self.assertRegex(setup.HF_REVISIONS[repo], r"^[0-9a-f]{40}$")
            self.assertIn(setup.HF_REVISIONS[repo], fam["hf"])
            self.assertIn("unsloth/Qwen3.6-35B-A3B-MTP-GGUF", fam["mmproj_hf"])        # the pinned Unsloth projector
            self.assertEqual(fam["name"], name)
            self.assertEqual(list(fam["models"]), ["Q8_0"])
            self.assertEqual(fam["models"]["Q8_0"]["ram_gb"], 52)                       # the Unsloth Q8_0's (same size)
            size, sha = fam["sha256"][fam["file"].format(q="Q8_0")]
            self.assertTrue(37.7e9 < size < 37.9e9)
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
            self.assertEqual(fam["sha256"]["mmproj-F16.gguf"], setup.QWEN36_FILES["mmproj-F16.gguf"])
            self.assertIn("apache-2.0", fam["license"].lower())

    def test_tags_do_not_collide_with_qwen36(self):
        tags = [d["tag"] for d in setup.OWN_PATH_FAMILIES.values()]
        for a in tags:
            for b in tags:
                if a != b:
                    self.assertFalse(a.startswith(b), (a, b))          # choices_from_config picks a family by tag prefix

    def test_a_config_is_read_back_as_its_family(self):
        import tempfile
        for key in NEW:
            with tempfile.TemporaryDirectory() as t:
                cfg = Path(t) / f"strata-{setup.OWN_PATH_FAMILIES[key]['tag']}q8_0.json"
                cfg.write_text(json.dumps({"args": ["--max-context", "32768"], "arch": "qwen35moe"}), encoding="utf-8")
                ch = setup.choices_from_config(cfg)
                self.assertEqual((ch["family"], ch["model"], ch["context"]), (key, "Q8_0", 32768))

    def test_the_catalog_has_the_same_files(self):
        cat = json.loads((ROOT / "serve" / "model_catalog.json").read_text(encoding="utf-8"))
        by_repo = {e["repo"]: e for e in cat["entries"]}
        for key, (repo, _) in NEW.items():
            fam = setup.OWN_PATH_FAMILIES[key]
            v = next(v for v in by_repo[repo]["variants"] if v["id"] == "Q8_0")
            f = next(f for f in v["files"] if f["role"] == "model")
            self.assertEqual((f["size"], f["sha256"]), fam["sha256"][fam["file"].format(q="Q8_0")])
            self.assertEqual(v["revision"], setup.HF_REVISIONS[repo])


class Install(Q.InstallOwnPath):
    """test_setup_qwen36's harness, once for each new family."""
    def install_family(self, key):
        gpu = {"index": 0, "count": 1, "vram_gb": 16.0, "name": "Test GPU"}
        return Q.run(setup.install_own_path, Q.args(family=key, model="Q8_0", vision="no", models_dir=str(self.root / "models")),
                     key, gpu, False, [], 13, [], 8080, 64.0, None)

    def test_each_new_family_downloads_its_pinned_file(self):
        for key in NEW:
            self.calls.clear()
            rc, out = self.install_family(key)
            self.assertEqual(rc, 0, out)
            fam = setup.OWN_PATH_FAMILIES[key]
            name = fam["file"].format(q="Q8_0")
            get = [c for c in self.calls if c[0] == "get"]
            self.assertEqual(get[0][1], fam["hf"] + name)
            self.assertEqual(get[0][2], self.root / "models" / (fam["tag"] + "Q8_0") / name)
            self.assertIn(("sha", name), self.calls)
            self.assertEqual(self.cfg["arch"], "qwen35moe")

    # the inherited qwen36 tests run again through test_setup_qwen36; not repeated here
    test_installs_the_pinned_file_and_writes_the_config = None


if __name__ == "__main__":
    unittest.main()
