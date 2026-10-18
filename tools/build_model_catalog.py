"""tools/build_model_catalog.py - writes serve/model_catalog.json, the curated catalog of models the page can download.

    python tools/build_model_catalog.py --research PATH/research.json          # writes serve/model_catalog.json
    python tools/build_model_catalog.py --research PATH/research.json --check  # only compares with the committed file

The catalog is curated, not crawled.  Its numbers come from three places, all pinned to a repository revision:
* research.json (2026-10-17): per repository and quant, the files with their sizes and LFS SHA-256, the revision the
  GGUF headers were read at, the tensor-type composition and bits per weight read from those headers, the licence the
  repository declares, and the README claims (each quote machine-checked against the saved README).  A repository
  that research.json marks incompatible or redundant is not here;
* setup.py's own constants for the Unsloth Flash-Next files (UNSLOTH_*) and the Qwen3.6 table (QWEN36_FILES), compared
  with research.json where both have a file;
* the project's docs for what they measure (docs/QUANTS.md: same top token and KL against Q8_0, docs/MODELS.md and
  docs/QWEN36.md: RAM).  A number that no doc and no README gives is "not measured" in the texts.

Level of proof ("tested"): "run" only for what setup installs and the docs measured (and Orca IQ3_XXS, docs/ORCA.md's
smoke tests); everything else is "header": the file header passes the engine's rules, nothing ran it on a GPU.

The texts are English and Italian, written here from those sources.  serve/model_catalog.py validates the result
(serve/test_model_catalog.py).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "serve" / "model_catalog.json"
GIB = 1 << 30
HF = "https://huggingface.co"

QWEN38_BASE = {"label": "Qwen Community License 1.0", "url": f"{HF}/Qwen/Qwen3.8-Flash-Next"}
QWEN36_BASE = {"label": "Apache-2.0", "url": f"{HF}/Qwen/Qwen3.6-35B-A3B"}


def t(en: str, it: str) -> dict:
    return {"en": en, "it": it}


def num(x: float, nd: int = 1, lang: str = "en") -> str:
    s = f"{x:.{nd}f}"
    return s.replace(".", ",") if lang == "it" else s


def join(items: list[str], lang: str) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + (" and " if lang == "en" else " e ") + items[-1]


# ------------------------------------------------------------------------------------------------ closeness (docs/QUANTS.md:73-81)
# {quant: (same top token as Q8_0 in % of positions, mean KL)} on the project's own 4,995-position test.  ISTA's
# IQ2_XS is not in that table.
QUANTS_MD = {"UD-Q6_K_XL": (94.61, 0.033), "UD-Q5_K_XL": (94.55, 0.038), "UD-Q4_K_XL": (93.09, 0.056),
             "UD-IQ4_XS": (88.91, 0.101), "IQ3_S": (87.69, 0.144), "IQ3_XXS": (84.46, 0.202), "Q2_0": (80.60, 0.315)}
# docs/MODELS.md "Pick by RAM" / setup.py MODELS: the RAM (GiB) the size needs, and the least RAM it is documented to run
# on (the low-RAM mode: docs/MODELS.md "A big graphics card and little RAM"; Unsloth's RAM budget, setup.py UNSLOTH_MIN_RAM_GB)
ISTA_RAM = {"Q2_0": 48, "IQ2_XS": 48, "IQ3_XXS": 60, "IQ3_S": 62, "IQ1_M": 32}
UNSLOTH_RAM = {"UD-IQ4_XS": 72, "UD-Q4_K_XL": 88, "UD-Q5_K_XL": 108, "UD-Q6_K_XL": 118, "Q8_0": 136}
QWEN36_RAM = {"UD-Q4_K_XL": 32, "UD-Q6_K_XL": 44, "Q8_0": 52}      # setup.py OWN_PATH_FAMILIES["qwen36"]["models"]


def closeness(kind: str, quant: str) -> tuple[dict, dict]:
    """(the sentence for `about`, the short phrase for `tip`) as {en, it}.  kind: "own" (the file is measured), "base"
    (the file it is made from is), "none" (nothing measured), "ref" (the reference itself)."""
    if kind == "ref":
        return (t("It is the reference of the repository's quality test: other sizes are scored against it.",
                  "È il riferimento del test di qualità del repository: le altre misure si confrontano con questo."),
                t("the quality reference", "il riferimento di qualità"))
    if kind in ("own", "base") and quant in QUANTS_MD:
        p, kl = QUANTS_MD[quant]
        if kind == "own":
            return (t(f"On the repository's own quality test (docs/QUANTS.md, 4,995 positions) it picks the same top token as "
                      f"Q8_0 in {num(p, 2)}% of positions (mean KL {num(kl, 3)}).",
                      f"Nel test di qualità del repository (docs/QUANTS.md, 4.995 posizioni) sceglie lo stesso token più "
                      f"probabile di Q8_0 nel {num(p, 2, 'it')}% delle posizioni (KL medio {num(kl, 3, 'it')})."),
                    t(f"same top token as Q8_0 in {num(p, 2)}% of positions", f"stesso token di Q8_0 nel {num(p, 2, 'it')}% dei casi"))
        return (t(f"This build is not measured; the file it is made from (ISTA's {quant}) picks the same top token as Q8_0 in "
                  f"{num(p, 2)}% of positions on the repository's own test (docs/QUANTS.md).",
                  f"Questa versione non è misurata; il file da cui deriva ({quant} di ISTA) sceglie lo stesso token più "
                  f"probabile di Q8_0 nel {num(p, 2, 'it')}% delle posizioni nel test del repository (docs/QUANTS.md)."),
                t(f"its base {quant} scores {num(p, 2)}% vs Q8_0 (not measured here)",
                  f"il {quant} di base fa {num(p, 2, 'it')}% vs Q8_0 (qui non misurato)"))
    return (t("How close it is to the full model is not measured.", "La vicinanza al modello completo non è misurata."),
            t("closeness to the full model not measured", "vicinanza al modello completo non misurata"))


# ------------------------------------------------------------------------------------------------ headers -> plain words
def top_types(types: dict, lang: str, limit: int = 3) -> str:
    items = [k for k, _ in sorted(types.items(), key=lambda kv: -kv[1]) if k not in ("F32",)] or list(types)
    return join(items[:limit], lang)


def quant_text(x: dict) -> tuple[dict, dict]:
    """(about sentence, tip phrase) from the variant's tensor-type composition and bits per weight."""
    r = x["tensor_types_by_role"]
    bpw, allb = x["bits_per_weight"]["routed_experts"], x["bits_per_weight"]["all_tensors"]
    gu = top_types(r["expert_gate"]["types"], "en")
    dn = top_types(r["expert_down"]["types"], "en")
    dense = top_types({**r["attention"]["types"]}, "en")
    head, emb = top_types(r["output_head"]["types"], "en"), top_types(r["token_embd"]["types"], "en")
    en = (f"The routed experts, which hold most of the weights, are stored at {num(bpw, 2)} bits per weight (gate and up: "
          f"{gu}; down: {dn}). The attention uses {dense}, the output head {head} and the token embedding {emb}; the whole "
          f"file averages {num(allb, 2)} bits per weight.")
    it = (f"Gli esperti instradati, che contengono la maggior parte dei pesi, sono memorizzati a {num(bpw, 2, 'it')} bit per "
          f"peso (gate e up: {top_types(r['expert_gate']['types'], 'it')}; down: {top_types(r['expert_down']['types'], 'it')}). "
          f"L'attenzione usa {top_types(r['attention']['types'], 'it')}, la testa di uscita {top_types(r['output_head']['types'], 'it')} "
          f"e l'embedding dei token {top_types(r['token_embd']['types'], 'it')}; l'intero file ha in media "
          f"{num(allb, 2, 'it')} bit per peso.")
    return t(en, it), t(f"{num(bpw, 2)} bits per weight on the experts", f"{num(bpw, 2, 'it')} bit per peso negli esperti")


def tested_text(level: str, source: str, source_it: str) -> dict:
    if level == "run":
        return t(f"Compatibility: run on a GPU by this project ({source}).",
                 f"Compatibilità: provato su una GPU da questo progetto ({source_it}).")
    return t("Compatibility: verified on the file header, not yet run on a GPU.",
             "Compatibilità: verificata sull'intestazione del file, non ancora provata su una GPU.")


def ram_text(ram: dict | None) -> dict:
    if not ram or ram.get("gb") is None:
        return t("RAM: not measured for this size.", "RAM: non misurata per questa misura.")
    en = f"RAM: about {ram['gb']} GB ({ram['source']['en']})."
    it = f"RAM: circa {ram['gb']} GB ({ram['source']['it']})."
    if ram.get("min_gb"):
        v = f" with a {ram['min_vram_gb']} GB graphics card" if ram.get("min_vram_gb") else ""
        vi = f" con una scheda grafica da {ram['min_vram_gb']} GB" if ram.get("min_vram_gb") else ""
        en += f" It is documented to run on {ram['min_gb']} GB{v}, slower, reading experts from the SSD."
        it += f" È documentato che parte con {ram['min_gb']} GB{vi}, più lento, leggendo gli esperti dall'SSD."
    return t(en, it)


# ------------------------------------------------------------------------------------------------ data access
class Research:
    def __init__(self, path: Path):
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        self.repos = d["repos"]
        self.generated = d["generated"]

    def repo(self, name: str) -> dict:
        return self.repos[name]

    def variant(self, repo: str, key: str) -> dict:
        return self.repos[repo]["variants"][key]


def file_entry(path: str, size: int, sha: str | None, role: str, repo: str | None = None, revision: str | None = None,
               dest: dict | None = None) -> dict:
    if not sha:
        raise SystemExit(f"{path}: no SHA-256 (a catalog file is checked against its hash)")
    f = {"path": path, "size": int(size), "sha256": sha, "role": role}
    if repo:
        f["repo"] = repo
    if revision:
        f["revision"] = revision
    if dest:
        f["dest"] = dest
    return f


def shards(x: dict) -> list[dict]:
    return [file_entry(f["path"], f["size"], f["sha256"], "model") for f in x["files"]]


def runtime_files(rs: Research, repo: str) -> list[dict]:
    """The repository's ready MTP runtime (strata/rt), into the engine's mtp/rt (serve/models.py find_mtp).  dense.txt has
    no LFS hash: its SHA-256 below was computed from the file at the pinned revision (1,880 bytes) and is the same as the
    local mtp/rt's (checked 2026-10-17 on this PC, together with the three LFS-hashed files)."""
    extras = {e["path"]: e for e in rs.repo(repo)["extras"]["strata_runtime"]}
    dense_txt = "8773c81ebb0986e37fe94a8a9933e87be48b1fabc6889a0106bcdab179d1c2ac"
    out = []
    for name in ("dense.bin", "dense.txt", "draft_vocab.bin", "experts.bin"):
        e = extras[f"strata/rt/{name}"]
        out.append(file_entry(e["path"], e["size"], e["sha256"] or dense_txt, "runtime",
                              dest={"base": "engine", "path": f"mtp/rt/{name}"}))
    return out


def mmproj(rs: Research, repo: str, name: str | None = None) -> dict:
    e = next(m for m in rs.repo(repo)["extras"]["mmproj"] if name is None or m["path"] == name)
    return file_entry(e["path"], e["size"], e["sha256"], "projector")


def variant_dict(vid: str, x: dict, files: list[dict], *, tested: str, tested_src: tuple[str, str], ram: dict | None,
                 entry_diff: dict, close: tuple[dict, dict], repo: str, revision: str, compat: int | None,
                 notes: list[dict] | None = None, experts_gib: float | None = None, quant: str | None = None) -> dict:
    q_about, q_tip = quant_text(x)
    model_bytes = sum(f["size"] for f in files if f["role"] == "model")
    about_en = [q_about["en"], close[0]["en"], ram_text(ram)["en"]]
    about_it = [q_about["it"], close[0]["it"], ram_text(ram)["it"]]
    if compat:
        about_en.append(f"Prepare rounds {compat} small projections that this file stores quantised to BF16 (--compat-bf16, "
                        "docs/ORCA.md).")
        about_it.append(f"«Prepara» arrotonda a BF16 {compat} piccole proiezioni che questo file memorizza quantizzate "
                        "(--compat-bf16, docs/ORCA.md).")
    for n in notes or []:
        about_en.append(n["en"])
        about_it.append(n["it"])
    tt = tested_text(tested, *tested_src)
    about_en.append(tt["en"])
    about_it.append(tt["it"])
    tip = t(f"{vid}: {entry_diff['en']}; {q_tip['en']}; {close[1]['en']}.", f"{vid}: {entry_diff['it']}; {q_tip['it']}; {close[1]['it']}.")
    return {
        "id": vid, "quant": quant or vid, "repo": repo, "revision": revision, "files": files,
        "model_bytes": model_bytes, "total_bytes": sum(f["size"] for f in files),
        "needs_compat_bf16": bool(compat), "compat_tensors": int(compat or 0), "tested": tested,
        "experts_gib": experts_gib, "bits_per_weight": x["bits_per_weight"]["routed_experts"],
        "ram": ram, "tip": tip, "about": t(" ".join(about_en), " ".join(about_it)),
    }


def ram_doc(gb, source: dict | None = None, min_gb=None, min_vram_gb=None) -> dict:
    """The RAM (GiB, as setup counts it) a size needs, where it is documented; gb None = not measured."""
    return {"gb": gb, "min_gb": min_gb, "min_vram_gb": min_vram_gb, "source": source or t("", "")}


SRC_PICK = t("docs/MODELS.md, Pick by RAM", "docs/MODELS.md, «Pick by RAM»")
SRC_SAME_SIZE = t("docs/MODELS.md: the same size of the original; this build is a few hundred MB bigger",
                  "docs/MODELS.md: la stessa misura dell'originale; questa versione è qualche centinaio di MB più grande")
SRC_SWIFT = t("docs/MODELS.md: about the RAM of the same size of the original",
              "docs/MODELS.md: circa la RAM della stessa misura dell'originale")
SRC_UNSLOTH = t("docs/MODELS.md: every expert in RAM", "docs/MODELS.md: tutti gli esperti in RAM")
SRC_Q36 = t("setup.py: the file plus room for the system", "setup.py: il file più lo spazio per il sistema")
SRC_Q36_SAME = t("docs/QWEN36.md: the same size and quantisation as Unsloth's Qwen3.6 Q8_0",
                 "docs/QWEN36.md: stessa misura e quantizzazione del Q8_0 Qwen3.6 di Unsloth")
SRC_EXPERTS10 = t("docs/MODELS.md: the experts plus about 10 GB; docs/ORCA.md gives 49.8 GiB of experts for IQ3_XXS",
                  "docs/MODELS.md: gli esperti più circa 10 GB; docs/ORCA.md indica 49,8 GiB di esperti per IQ3_XXS")


# ------------------------------------------------------------------------------------------------ the entries
def entries(rs: Research, S) -> list[dict]:
    out = []

    # ---- qwen4exp: ISTA original
    R = "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    pj = mmproj(rs, R)
    vs = []
    for q in ("Q2_0", "IQ2_XS", "IQ3_XXS", "IQ3_S"):
        x = rs.variant(R, f"{q}/Qwen3.8-Flash-Next-GSQ-RCO-{q}")
        ram = ram_doc(ISTA_RAM[q], SRC_PICK, min_gb=32 if q in ("Q2_0", "IQ2_XS") else None,
                      min_vram_gb=24 if q in ("Q2_0", "IQ2_XS") else None)
        vs.append(variant_dict(q, x, shards(x) + [pj], tested="run", tested_src=("installed by setup, measured in docs/MODELS.md",
                               "installato dal setup, misurato in docs/MODELS.md"), ram=ram,
                               entry_diff=t("The original model", "Il modello originale"),
                               close=closeness("own" if q in QUANTS_MD else "none", q), repo=R, revision=rv,
                               compat=x["strata_scanner"]["compat_tensors"], experts_gib=x["strata_scanner"]["experts_gib"]))
    out.append({
        "id": "qwen-original", "arch": "qwen4exp", "kind": "original", "title": t("Qwen3.8-Flash-Next", "Qwen3.8-Flash-Next"),
        "by": "Qwen; GSQ-RCO quantisations by ISTA-DASLab", "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN38_BASE},
        "gated": False,
        "tip": t("The original model in four sizes (2 to 3.5 bits); IQ3_S matches the full model on the published tests.",
                 "Il modello originale in quattro misure (da 2 a 3,5 bit); IQ3_S eguaglia il modello completo nei test pubblicati."),
        "about": t(
            "The original Qwen3.8-Flash-Next, unmodified, quantised by ISTA-DASLab with GSQ-RCO into four sizes: Q2_0 (2 bits), "
            "IQ2_XS, IQ3_XXS and IQ3_S (3.5 bits). All 512 experts of every layer are kept. Each size is two files: the first "
            "holds the model (its experts go to your RAM, the rest to the graphics card), the second is a 29 GB lookup table "
            "that stays on the SSD. docs/MODELS.md says IQ3_S matches the full model on the published tests. After the "
            "download, Prepare builds the pack and fetches the MTP draft layer (about 6 GB). Setup installs these same files.",
            "Qwen3.8-Flash-Next originale, non modificato, quantizzato da ISTA-DASLab con GSQ-RCO in quattro misure: Q2_0 (2 bit), "
            "IQ2_XS, IQ3_XXS e IQ3_S (3,5 bit). Tutti i 512 esperti di ogni strato sono tenuti. Ogni misura è fatta di due "
            "file: il primo contiene il modello (gli esperti vanno nella RAM, il resto sulla scheda grafica), il secondo è una "
            "tabella di consultazione da 29 GB che resta sull'SSD. docs/MODELS.md dice che IQ3_S eguaglia il modello completo "
            "nei test pubblicati. Dopo il download, «Prepara» costruisce il pack e scarica il livello di bozza MTP (circa 6 GB). "
            "Il setup installa questi stessi file."),
        "variants": vs})

    # ---- Coder
    R = "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-Coder-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    x = rs.variant(R, "IQ1_M/Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M")
    out.append({
        "id": "qwen-coder", "arch": "qwen4exp", "kind": "coder", "title": t("Qwen3.8-Flash-Next Coder", "Qwen3.8-Flash-Next Coder"),
        "by": "ISTA-DASLab", "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN38_BASE},
        "gated": False,
        "tip": t("Half the experts, kept for code, tools and images: fits 32 GB of RAM; weaker outside code and English.",
                 "Metà degli esperti, tenuti per codice, strumenti e immagini: sta in 32 GB di RAM; più debole fuori dal codice e dall'inglese."),
        "about": t(
            "ISTA-DASLab's coding version: it keeps 256 of each layer's 512 experts, chosen on code (with agentic and image) data, "
            "and drops the rest; by its authors it keeps 91% of the full model's SWE-bench Verified score and 99% of "
            "LiveCodeBench (docs/MODELS.md). One size, IQ1_M (its experts are stored like IQ3_S). Shard 1 is 29.6 GB, so it fits "
            "a PC with 32 GB of RAM, runs a 262K context on 64 GB and reads long prompts the fastest of all the sizes. With half "
            "the experts gone it is weaker outside code and in languages other than English (an issue reported Chinese answers "
            "coming out wrong or looping where English was fine). For general use, or whenever the RAM allows, take a size that "
            "keeps every expert. It shares the original's second file and image encoder, so they are not downloaded twice.",
            "La versione per il codice di ISTA-DASLab: tiene 256 dei 512 esperti di ogni strato, scelti su dati di codice (anche "
            "agentici e di immagini), e scarta gli altri; secondo i suoi autori mantiene il 91% del punteggio SWE-bench Verified "
            "del modello completo e il 99% di LiveCodeBench (docs/MODELS.md). Una sola misura, IQ1_M (i suoi esperti sono "
            "memorizzati come IQ3_S). Lo shard 1 è di 29,6 GB: sta in un PC con 32 GB di RAM, regge un contesto di 262K con 64 GB "
            "e legge i prompt lunghi più in fretta di tutte le misure. Con metà degli esperti in meno è più debole fuori dal "
            "codice e nelle lingue diverse dall'inglese (una segnalazione riferiva risposte in cinese sbagliate o in ciclo dove "
            "l'inglese andava bene). Per l'uso generale, o quando la RAM lo permette, scegli una misura che tiene tutti gli "
            "esperti. Condivide il secondo file e l'encoder delle immagini con l'originale, quindi non si scaricano due volte."),
        "variants": [variant_dict(
            "IQ1_M", x, shards(x) + [mmproj(rs, R)], tested="run", tested_src=("installed by setup, measured in docs/MODELS.md",
                                                                                "installato dal setup, misurato in docs/MODELS.md"),
            ram=ram_doc(ISTA_RAM["IQ1_M"], SRC_PICK), entry_diff=t("Half the experts, for code", "Metà esperti, per il codice"),
            close=closeness("none", "IQ1_M"), repo=R, revision=rv, compat=x["strata_scanner"]["compat_tensors"],
            experts_gib=x["strata_scanner"]["experts_gib"])]})

    # ---- Swift 1.5 (ukisai)
    R = "ukisai/Swift-1.5-Qwen3.8-Flash-Next-GSQ-RCO-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    pj = mmproj(rs, R)
    vs = []
    for q in ("IQ2_XS", "IQ3_XXS", "IQ3_S"):
        x = rs.variant(R, f"Swift-Qwen3.8-Flash-Next-GSQ-RCO-{q}")
        vs.append(variant_dict(
            q, x, shards(x) + [pj], tested="run", tested_src=("installed by setup", "installato dal setup"),
            ram=ram_doc(ISTA_RAM[q], SRC_SWIFT,
                        min_gb=32 if q == "IQ2_XS" else None, min_vram_gb=24 if q == "IQ2_XS" else None),
            entry_diff=t("Thinks shorter", "Pensa più corto"),
            close=closeness("base" if q in QUANTS_MD else "none", q), repo=R, revision=rv,
            compat=x["strata_scanner"]["compat_tensors"], experts_gib=x["strata_scanner"]["experts_gib"]))
    out.append({
        "id": "swift", "arch": "qwen4exp", "kind": "finetune", "title": t("Swift 1.5", "Swift 1.5"), "by": "UkisAI",
        "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": "Swift Open License 1.0", "url": f"{HF}/{R}"}, "base": QWEN38_BASE},
        "gated": False,
        "tip": t("A fine-tune that thinks much shorter before answering: sooner answers, about the same quality (its authors' numbers).",
                 "Un fine-tune che ragiona molto più corto prima di rispondere: risposte prima, qualità simile (numeri dei suoi autori)."),
        "about": t(
            "UkisAI's fine-tune of Qwen3.8-Flash-Next that thinks much shorter before answering, so you get the answer sooner "
            "with about the same quality: -63% thinking tokens and answers 1.8x sooner by its authors' numbers (docs/MODELS.md). "
            "Same speed per token, and about the same RAM as the same size of the original. Quantised with GSQ-RCO like the "
            "original (sizes IQ2_XS, IQ3_XXS and IQ3_S; its Q2_0 is not offered here, setup does not offer it either). The "
            "closeness numbers of docs/QUANTS.md are for the original's files; the Swift files are not measured.",
            "Il fine-tune di UkisAI di Qwen3.8-Flash-Next che ragiona molto più corto prima di rispondere: la risposta arriva "
            "prima con una qualità simile, -63% di token di ragionamento e risposte 1,8 volte più rapide secondo i numeri dei "
            "suoi autori (docs/MODELS.md). Stessa velocità per token e circa la stessa RAM della stessa misura dell'originale. "
            "Quantizzato con GSQ-RCO come l'originale (misure IQ2_XS, IQ3_XXS e IQ3_S; il suo Q2_0 qui non è offerto, nemmeno "
            "il setup lo offre). I numeri di vicinanza di docs/QUANTS.md valgono per i file dell'originale; i file Swift non "
            "sono misurati."),
        "variants": vs})

    # ---- Unsloth Flash-Next (setup.py constants)
    sh = {**S.UNSLOTH_SHARDS, **S.UNSLOTH_IQ4_XS_SHARDS, **S.UNSLOTH_BIG_SHARDS}
    R = "unsloth/Qwen3.8-Flash-Next-GGUF"
    rv = S.HF_REVISIONS[R]
    isr = "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF"
    ista_pj = mmproj(rs, isr)
    ista_pj = {**ista_pj, "repo": isr, "revision": rs.repo(isr)["revision_sha_at_survey"]}
    arena = {"UD-IQ4_XS": 55.4, "UD-Q4_K_XL": 71.7, "UD-Q5_K_XL": 91.6, "UD-Q6_K_XL": 101.7, "Q8_0": 119.5}      # docs/QUANTS.md:23-27
    spec = {"UD-IQ4_XS": ("IQ3_S gate/up experts with IQ4_NL (Q8_0 in five layers) downs", "esperti gate/up IQ3_S con down IQ4_NL (Q8_0 in cinque strati)", "about 4-bit", "circa 4 bit"),
            "UD-Q4_K_XL": ("Q4_K gate/up experts with Q5_1 (Q8_0 in five layers) downs", "esperti gate/up Q4_K con down Q5_1 (Q8_0 in cinque strati)", "4-bit", "4 bit"),
            "UD-Q5_K_XL": ("Q5_K gate/up experts with Q8_0 downs", "esperti gate/up Q5_K con down Q8_0", "5-bit", "5 bit"),
            "UD-Q6_K_XL": ("Q6_K gate/up experts with Q8_0 downs", "esperti gate/up Q6_K con down Q8_0", "6-bit", "6 bit"),
            "Q8_0": ("every expert Q8_0", "ogni esperto Q8_0", "8-bit", "8 bit")}
    vs = []
    for q, (desc_en, desc_it, cls_en, cls_it) in spec.items():
        files = []
        for name in sorted(n for n in sh if f"-{q}-0" in n):
            files.append(file_entry(f"{q}/{name}", sh[name][0], sh[name][1], "model"))
        files.append(ista_pj)
        mb = sum(f["size"] for f in files if f["role"] == "model")
        kind = "ref" if q == "Q8_0" else "own"
        close = closeness(kind, q)
        q_en = (f"Unsloth's {q}: {desc_en}; the attention, SSM and shared-expert projections are Q8_0 (docs/QUANTS.md). The "
                f"routed experts take {num(arena[q], 1)} GiB.")
        q_it = (f"{q} di Unsloth: {desc_it}; le proiezioni di attenzione, SSM ed esperto condiviso sono Q8_0 (docs/QUANTS.md). "
                f"Gli esperti instradati occupano {num(arena[q], 1, 'it')} GiB.")
        ram = ram_doc(UNSLOTH_RAM[q], SRC_UNSLOTH, min_gb=S.UNSLOTH_MIN_RAM_GB)
        tt = tested_text("run", "installed by setup, measured in docs/QUANTS.md", "installato dal setup, misurato in docs/QUANTS.md")
        vs.append({
            "id": q, "quant": q, "repo": R, "revision": rv, "files": files, "model_bytes": mb,
            "total_bytes": sum(f["size"] for f in files), "needs_compat_bf16": True, "compat_tensors": None, "tested": "run",
            "experts_gib": arena[q], "bits_per_weight": None, "ram": ram,
            "tip": t(f"Unsloth's {q} of the original, {cls_en}; {close[1]['en']}.",
                     f"{q} di Unsloth dell'originale, {cls_it}; {close[1]['it']}."),
            "about": t(f"{q_en} {close[0]['en']} {ram_text(ram)['en']} Prepare rounds the small projections that the file "
                       f"stores quantised to BF16 (setup writes --compat-bf16 for these files). {tt['en']}",
                       f"{q_it} {close[0]['it']} {ram_text(ram)['it']} «Prepara» arrotonda a BF16 le piccole proiezioni che "
                       f"il file memorizza quantizzate (il setup scrive --compat-bf16 per questi file). {tt['it']}")})
    out.append({
        "id": "unsloth", "arch": "qwen4exp", "kind": "quant", "title": t("Qwen3.8-Flash-Next (Unsloth)", "Qwen3.8-Flash-Next (Unsloth)"),
        "by": "Unsloth", "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": "other (qwen-community-1.0)", "url": f"{HF}/{R}"}, "base": QWEN38_BASE},
        "gated": False,
        "tip": t("The original at 4 to 8 bits (Unsloth Dynamic): closer to the full model than the 2-3-bit sizes, but 94 to 188 GB and more RAM.",
                 "L'originale da 4 a 8 bit (Unsloth Dynamic): più vicino al modello completo delle misure da 2-3 bit, ma da 94 a 188 GB e più RAM."),
        "about": t(
            "Unsloth's quantisations of the same model, from about 4 to 8 bits: UD-IQ4_XS, UD-Q4_K_XL, UD-Q5_K_XL, UD-Q6_K_XL "
            "and Q8_0. They keep the original's experts at more bits than the 2-3-bit sizes, so they need more RAM: setup keeps "
            "every expert in RAM where they and 16 GB more fit; with less RAM it keeps as many as fit and reads the rest from "
            "the SSD while it answers, which is much slower. Closeness is measured by the repository (docs/QUANTS.md): UD-Q6_K_XL "
            "94.61%, UD-Q5_K_XL 94.55%, UD-Q4_K_XL 93.09% and UD-IQ4_XS 88.91% of positions pick the same top token as Q8_0, the "
            "reference. UD-Q5_K_XL, UD-Q6_K_XL and Q8_0 share two of their files (the output head and the 54 GB lookup "
            "table), so a second one is downloaded much faster.",
            "Le quantizzazioni di Unsloth dello stesso modello, da circa 4 a 8 bit: UD-IQ4_XS, UD-Q4_K_XL, UD-Q5_K_XL, UD-Q6_K_XL "
            "e Q8_0. Tengono gli esperti dell'originale a più bit delle misure da 2-3 bit, quindi servono più RAM: il setup "
            "tiene tutti gli esperti in RAM dove ci stanno insieme a 16 GB in più; con meno RAM ne tiene quanti ne stanno e "
            "legge il resto dall'SSD mentre risponde, molto più lento. La vicinanza è misurata dal repository (docs/QUANTS.md): "
            "UD-Q6_K_XL 94,61%, UD-Q5_K_XL 94,55%, UD-Q4_K_XL 93,09% e UD-IQ4_XS 88,91% delle posizioni scelgono lo stesso token "
            "più probabile di Q8_0, il riferimento. UD-Q5_K_XL, UD-Q6_K_XL e Q8_0 condividono due file (la testa di uscita e la "
            "tabella da 54 GB), quindi il secondo si scarica molto più in fretta."),
        "variants": vs})

    # ---- NVFP4 (setup only: packs laid out by setup, NVIDIA only)
    out.append({
        "id": "nvfp4", "arch": "qwen4exp", "kind": "quant", "title": t("Qwen3.8-Flash-Next (NVFP4)", "Qwen3.8-Flash-Next (NVFP4)"),
        "by": "NVFP4 packs by sergqwer (strata-nvfp4)", "repo": S.NVFP4_GPTQ_REPO, "url": f"{HF}/{S.NVFP4_GPTQ_REPO}",
        "licenses": {"repo": {"label": "other (qwen-community-1.0)", "url": f"{HF}/{S.NVFP4_GPTQ_REPO}"}, "base": QWEN38_BASE},
        "gated": False,
        "tip": t("4-bit NVFP4 experts as a ready-made pack for NVIDIA cards (128 GB): install it with setup, not from this page.",
                 "Esperti NVFP4 a 4 bit come pack già pronto per schede NVIDIA (128 GB): si installa con il setup, non da questa pagina."),
        "about": t(
            "Ready-made packs of the original model with NVFP4 experts (GPTQ, by sergqwer's strata-nvfp4): 63.3 GiB of experts, "
            "a 128 GB download, about 80 GB of RAM to keep every expert in RAM. NVIDIA cards only (the AMD and Intel engines "
            "have no NVFP4 kernels); RTX 50 cards have FP4 tensor cores, other NVIDIA cards run it at 8-bit precision. The "
            "files are laid out as the engine reads them (a pack folder, a dense GGUF, the n-gram table and the embedding) "
            "and need a run config that only setup writes, so this page does not download them.",
            "Pack già pronti del modello originale con esperti NVFP4 (GPTQ, di strata-nvfp4 di sergqwer): 63,3 GiB di esperti, "
            "128 GB da scaricare, circa 80 GB di RAM per tenere tutti gli esperti in RAM. Solo schede NVIDIA (i motori AMD e "
            "Intel non hanno i kernel NVFP4); le RTX 50 hanno i tensor core FP4, le altre schede NVIDIA lo eseguono a precisione "
            "di 8 bit. I file sono disposti come li legge il motore (una cartella pack, un GGUF denso, la tabella n-gram e "
            "l'embedding) e servono una configurazione di avvio che scrive solo il setup, quindi questa pagina non li scarica."),
        "setup_only": {"command": "START-HERE.bat --setup --family nvfp4 --model NVFP4", "family": "nvfp4", "model": "NVFP4"},
        "variants": []})

    # ---- Qwen3.6 (Unsloth) + extras
    R = "unsloth/Qwen3.6-35B-A3B-MTP-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    assert rv == S.HF_REVISIONS[R]
    pj36 = file_entry("mmproj-F16.gguf", *S.QWEN36_FILES["mmproj-F16.gguf"], "projector")
    pj36 = {**pj36, "size": S.QWEN36_FILES["mmproj-F16.gguf"][0], "sha256": S.QWEN36_FILES["mmproj-F16.gguf"][1]}
    vs = []
    for q in ("UD-Q4_K_XL", "UD-Q6_K_XL", "Q8_0", "UD-Q4_K_M", "UD-Q5_K_S", "UD-Q5_K_M", "UD-Q5_K_XL", "UD-Q6_K"):
        x = rs.variant(R, f"Qwen3.6-35B-A3B-{q}")
        f = x["files"][0]
        if q in QWEN36_RAM:
            assert S.QWEN36_FILES[f["path"]] == (f["size"], f["sha256"]), f["path"]
        files = [file_entry(f["path"], f["size"], f["sha256"], "model"), pj36]
        run = q in QWEN36_RAM
        vs.append(variant_dict(
            q, x, files, tested="run" if run else "header",
            tested_src=("installed by setup, measured in docs/QWEN36.md", "installato dal setup, misurato in docs/QWEN36.md"),
            ram=ram_doc(QWEN36_RAM[q], SRC_Q36) if run else ram_doc(None),
            entry_diff=t("Unsloth's Qwen3.6 file", "File Qwen3.6 di Unsloth"), close=closeness("none", q), repo=R, revision=rv,
            compat=0, experts_gib=None))
    out.append({
        "id": "qwen36", "arch": "qwen35moe", "kind": "quant", "title": t("Qwen3.6-35B-A3B (Unsloth)", "Qwen3.6-35B-A3B (Unsloth)"),
        "by": "Qwen; GGUFs with the MTP layer by Unsloth", "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN36_BASE},
        "gated": False,
        "tip": t("A smaller cousin: 35B mixture of experts, 3B active, 22 to 38 GB; it runs on its own engine path and starts from setup.",
                 "Un cugino più piccolo: 35B a miscela di esperti, 3B attivi, da 22 a 38 GB; ha un percorso del motore proprio e parte dal setup."),
        "about": t(
            "Qwen3.6-35B-A3B (35B mixture of experts, 3B active, 256 experts with top-8), in Unsloth's GGUFs that keep the "
            "model's own MTP layer. It is a smaller cousin of Qwen3.8-Flash-Next with the same tokenizer, on an engine path of "
            "its own (src/qwen35): there is no pack and no separate draft layer, and it is started by setup's run config, not "
            "from the Loader. UD-Q4_K_XL, UD-Q6_K_XL and Q8_0 are what setup installs and docs/QWEN36.md measures. The other "
            "sizes (UD-Q4_K_M, UD-Q5_K_S, UD-Q5_K_M, UD-Q5_K_XL, UD-Q6_K) pass the engine's header rules but were not run, and "
            "no closeness number is measured for any of them. Unsloth's smaller files (UD-IQ4_XS, UD-Q4_K_S, UD-Q3_*) are not "
            "offered: the engine refuses them.",
            "Qwen3.6-35B-A3B (35B a miscela di esperti, 3B attivi, 256 esperti con top-8), nei GGUF di Unsloth che tengono il "
            "livello MTP del modello. È un cugino più piccolo di Qwen3.8-Flash-Next con lo stesso tokenizer, con un percorso "
            "del motore proprio (src/qwen35): non c'è pack né livello di bozza separato, e parte dalla configurazione del setup, "
            "non dal Loader. UD-Q4_K_XL, UD-Q6_K_XL e Q8_0 sono quelli che il setup installa e che docs/QWEN36.md misura. Le "
            "altre misure (UD-Q4_K_M, UD-Q5_K_S, UD-Q5_K_M, UD-Q5_K_XL, UD-Q6_K) passano le regole di intestazione del motore ma "
            "non sono state provate, e per nessuna c'è una misura di vicinanza. I file più piccoli di Unsloth (UD-IQ4_XS, "
            "UD-Q4_K_S, UD-Q3_*) non sono offerti: il motore li rifiuta."),
        "variants": vs})

    # ---- SC117 abliterated
    R = "SC117/Qwen3.8-Flash-Next-GSQ-RCO-abliterated-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    rt = runtime_files(rs, R)
    pj = mmproj(rs, R)
    vs = []
    for q in ("Q2_0", "IQ2_XS", "IQ3_XXS", "IQ3_S"):
        x = rs.variant(R, f"{q}/Qwen3.8-Flash-Next-GSQ-RCO-abliterated-{q}")
        vs.append(variant_dict(
            q, x, shards(x) + [pj] + rt, tested="header", tested_src=("", ""),
            ram=ram_doc(ISTA_RAM[q], SRC_SAME_SIZE,
                        min_gb=32 if q in ("Q2_0", "IQ2_XS") else None, min_vram_gb=24 if q in ("Q2_0", "IQ2_XS") else None),
            entry_diff=t("Uncensored original", "Originale senza censure"),
            close=closeness("base" if q in QUANTS_MD else "none", q), repo=R, revision=rv,
            compat=x["strata_scanner"]["compat_tensors"], experts_gib=x["strata_scanner"]["experts_gib"],
            notes=[t("It ships a ready MTP draft runtime (0.77 GB, the stock draft head, not abliterated) that is the same files "
                     "Prepare would build from a 5.5 GB download, so this page downloads it too.",
                     "Include un runtime di bozza MTP già pronto (0,77 GB, la testa di bozza di serie, non abliterata) che è "
                     "uguale ai file che «Prepara» costruirebbe da un download di 5,5 GB, quindi questa pagina lo scarica "
                     "anch'esso.")]))
    out.append({
        "id": "sc117-abliterated", "arch": "qwen4exp", "kind": "uncensored",
        "title": t("Qwen3.8-Flash-Next abliterated (SC117)", "Qwen3.8-Flash-Next abliterato (SC117)"), "by": "SC117",
        "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN38_BASE}, "gated": False,
        "tip": t("The original with its refusals removed by swapping 144 tensors; GSQ-RCO sizes, speed measured equal to the original on IQ3_S.",
                 "L'originale senza i rifiuti, sostituendo 144 tensori; taglie GSQ-RCO, velocità misurata uguale all'originale su IQ3_S."),
        "about": t(
            "An abliterated build of ISTA-DASLab's GSQ-RCO files. Method: 144 tensors that write into the residual stream "
            "(ssm_out, attn_output, ffn_down_shexp, ffn_down_exps, in all 48 layers) were replaced by the corresponding tensors "
            "of orcarouter's abliterated release; the other 1,079 tensors are byte-identical to ISTA's. Its second file (the "
            "28.8 GB lookup table) is ISTA's, so a PC that has the original skips that download. Measured by its authors on "
            "the Strata engine (IQ3_S, dual GPU): decode 104.5 -> 104.4 tokens/s and draft acceptance 66.5% -> 67.1%. What is "
            "not measured: refusal rate, KL, perplexity or any benchmark of the transplanted model (the authors ran a "
            "one-prompt spot check and say not to read it as an evaluation). The MTP draft head it ships is the stock one, "
            "not abliterated.",
            "Una versione abliterata dei file GSQ-RCO di ISTA-DASLab. Metodo: 144 tensori che scrivono nel flusso residuo "
            "(ssm_out, attn_output, ffn_down_shexp, ffn_down_exps, in tutti i 48 strati) sono stati sostituiti dai tensori "
            "corrispondenti della versione abliterata di orcarouter; gli altri 1.079 tensori sono identici byte per byte a "
            "quelli di ISTA. Il secondo file (la tabella da 28,8 GB) è quello di ISTA, quindi un PC che ha l'originale salta "
            "quel download. Misurato dagli autori sul motore Strata (IQ3_S, due GPU): decodifica 104,5 -> 104,4 token/s e "
            "accettazione della bozza 66,5% -> 67,1%. Non è misurato: tasso di rifiuto, KL, perplessità o un benchmark del "
            "modello trapiantato (gli autori hanno fatto una prova con un solo prompt e dicono di non leggerla come una "
            "valutazione). La testa di bozza MTP inclusa è quella di serie, non abliterata."),
        "variants": vs})

    # ---- SC117 Swift abliterated
    R = "SC117/Swift-1.5-Qwen3.8-Flash-Next-GSQ-RCO-abliterated-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    rt = runtime_files(rs, R)
    pj = mmproj(rs, R)
    vs = []
    for q, key in (("IQ2_XS", "IQ2_XS/Swift-Qwen3.8-Flash-Next-GSQ-RCO-abliterated-IQ2_XS"),
                   ("IQ3_XXS", "IQ3_XXS/Swift-Qwen3.8-Flash-Next-GSQ-RCO-abliterated-IQ3_XXS"),
                   ("IQ3_S", "Swift-Qwen3.8-Flash-Next-GSQ-RCO-abliterated-IQ3_S")):
        x = rs.variant(R, key)
        vs.append(variant_dict(
            q, x, shards(x) + [pj] + rt, tested="header", tested_src=("", ""),
            ram=ram_doc(ISTA_RAM[q], SRC_SWIFT,
                        min_gb=32 if q == "IQ2_XS" else None, min_vram_gb=24 if q == "IQ2_XS" else None),
            entry_diff=t("Uncensored Swift", "Swift senza censure"), close=closeness("none", q), repo=R, revision=rv,
            compat=x["strata_scanner"]["compat_tensors"], experts_gib=x["strata_scanner"]["experts_gib"],
            notes=[t("It ships a ready MTP draft runtime (0.77 GB, the stock draft head) that is the same files Prepare would "
                     "build from a 5.5 GB download, so this page downloads it too.",
                     "Include un runtime di bozza MTP già pronto (0,77 GB, la testa di bozza di serie) uguale ai file che "
                     "«Prepara» costruirebbe da un download di 5,5 GB, quindi questa pagina lo scarica anch'esso.")]))
    out.append({
        "id": "sc117-swift-abliterated", "arch": "qwen4exp", "kind": "uncensored",
        "title": t("Swift 1.5 abliterated (SC117)", "Swift 1.5 abliterato (SC117)"), "by": "SC117", "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": "Swift Open License 1.0", "url": f"{HF}/{R}"}, "base": QWEN38_BASE}, "gated": False,
        "tip": t("Swift 1.5 (short thinking) with its refusals removed by swapping 144 tensors; GSQ-RCO sizes.",
                 "Swift 1.5 (ragiona corto) senza i rifiuti, sostituendo 144 tensori; misure GSQ-RCO."),
        "about": t(
            "The same 144-tensor abliteration applied to UkisAI's Swift 1.5 GSQ-RCO files (Swift thinks much shorter than the "
            "original; see Swift 1.5). Measured by its authors on the Strata engine, paired runs: IQ2_XS decode 129.3 -> 126.4 "
            "tokens/s, MTP draft acceptance 66.8% -> 62.5%; mean thinking tokens over 3 tasks x 5 seeds 847 for the original, "
            "471 for Swift and 552 for this build, with 15/15 code tasks passing in all three. Not measured: any refusal "
            "rate. The Swift Q2_0 is not offered (setup does not offer the Swift Q2_0 either). Licence: the repository "
            "declares the Swift Open License 1.0; the base model's Qwen licence is shown separately.",
            "La stessa abliterazione di 144 tensori applicata ai file GSQ-RCO di Swift 1.5 di UkisAI (Swift ragiona molto più "
            "corto dell'originale; vedi Swift 1.5). Misurato dagli autori sul motore Strata, prove in coppia: decodifica IQ2_XS "
            "129,3 -> 126,4 token/s, accettazione della bozza MTP 66,8% -> 62,5%; token di ragionamento medi su 3 compiti x 5 "
            "semi 847 per l'originale, 471 per Swift e 552 per questa versione, con 15/15 compiti di codice superati in tutte "
            "e tre. Non è misurato: alcun tasso di rifiuto. Il Q2_0 di Swift non è offerto (nemmeno il setup lo offre). "
            "Licenza: il repository dichiara la Swift Open License 1.0; la licenza Qwen del modello di base è mostrata a "
            "parte."),
        "variants": vs})

    # ---- Orca uncensored (gated)
    R = "orcarouter/Qwen3.8-Flash-Next-Uncensored-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    pj = mmproj(rs, R)
    vs = []
    for q in ("IQ3_XXS", "IQ4_XS", "Q4_K_M"):
        x = rs.variant(R, f"Qwen3.8-Flash-Next-Uncensored-{q}")
        eg = x["strata_scanner"]["experts_gib"]
        ram = ram_doc(math.ceil(eg + 10), SRC_EXPERTS10)
        vs.append(variant_dict(
            q, x, shards(x) + [pj], tested="run" if q == "IQ3_XXS" else "header",
            tested_src=("docs/ORCA.md: smoke tests on an RTX 5090, not a quality benchmark",
                        "docs/ORCA.md: prove di fumo su una RTX 5090, non un benchmark di qualità"),
            ram=ram, entry_diff=t("Uncensored", "Senza censure"), close=closeness("none", q), repo=R, revision=rv,
            compat=x["strata_scanner"]["compat_tensors"], experts_gib=eg))
    out.append({
        "id": "orca-uncensored", "arch": "qwen4exp", "kind": "uncensored",
        "title": t("Qwen3.8-Flash-Next Uncensored (OrcaRouter)", "Qwen3.8-Flash-Next Uncensored (OrcaRouter)"), "by": "OrcaRouter",
        "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN38_BASE},
        "gated": True, "gated_kind": "auto",
        "tip": t("Weights abliterated, then llama.cpp quantisation (not GSQ-RCO): bigger than GSQ-RCO files of the same bits.",
                 "Pesi abliterati, poi quantizzazione llama.cpp (non GSQ-RCO): più grandi dei file GSQ-RCO con gli stessi bit."),
        "about": t(
            "OrcaRouter's uncensored Flash-Next. Method: weight abliteration (the refusal direction is orthogonalised out of "
            "the residual stream), then llama.cpp quantisation (K-quants and imatrix I-quants), not GSQ-RCO, so the files are "
            "bigger than GSQ-RCO files of the same bits (IQ3_XXS is 85.2 GB against 75.8 GB). Its authors report, on the "
            "BF16-derived build served with vLLM, refusals on harmful prompts falling from 64-100% to about 0-3.3%, and "
            "capability within 2 points on MMLU-Pro, GSM8K and CMMLU-style checks (no prompt count or table is given). Not "
            "measured: any quality number for the GGUF quants, KL or perplexity, and no Strata run in its README; this "
            "project's docs/ORCA.md validated IQ3_XXS only with smoke tests. The repository is gated: accept its terms on "
            "its page while signed in, and give Strata your Hugging Face token (the HF_TOKEN setting) so it can download.",
            "Il Flash-Next senza censure di OrcaRouter. Metodo: abliterazione dei pesi (la direzione di rifiuto è "
            "ortogonalizzata fuori dal flusso residuo), poi quantizzazione llama.cpp (K-quant e I-quant con imatrix), non "
            "GSQ-RCO, quindi i file sono più grandi di quelli GSQ-RCO con gli stessi bit (IQ3_XXS è 85,2 GB contro 75,8 GB). "
            "I suoi autori riportano, sulla versione derivata dal BF16 servita con vLLM, rifiuti sui prompt dannosi che "
            "scendono dal 64-100% a circa 0-3,3%, e capacità entro 2 punti su controlli tipo MMLU-Pro, GSM8K e CMMLU (non "
            "sono dati né il numero di prompt né una tabella). Non è misurato: alcun numero di qualità per i GGUF quantizzati, "
            "KL o perplessità, e nel suo README non c'è una prova su Strata; docs/ORCA.md di questo progetto ha validato "
            "IQ3_XXS solo con prove di fumo. Il repository è ad accesso controllato: accetta i suoi termini sulla sua pagina "
            "dopo aver fatto l'accesso, e dai a Strata il tuo token Hugging Face (l'impostazione HF_TOKEN) perché possa "
            "scaricare."),
        "variants": vs})

    # ---- qwen35moe: Qwen3.8-35B-A3B Distill (empero-ai) Q8_0
    R = "empero-ai/Qwen3.8-35B-A3B-Distill-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    x = rs.variant(R, "Qwen3.8-35B-A3B-Q8_0")
    ram52 = ram_doc(QWEN36_RAM["Q8_0"], SRC_Q36_SAME)
    out.append({
        "id": "qwen38-distill", "arch": "qwen35moe", "kind": "distill",
        "title": t("Qwen3.8-35B-A3B Distill (empero-ai)", "Qwen3.8-35B-A3B Distill (empero-ai)"), "by": "empero-ai",
        "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN36_BASE}, "gated": False,
        "tip": t("A community distill of Qwen3.6-35B-A3B (not an official Qwen3.8); only the 8-bit file runs on this engine.",
                 "Un distillato della comunità di Qwen3.6-35B-A3B (non un Qwen3.8 ufficiale); su questo motore va solo il file a 8 bit."),
        "about": t(
            "Not an official Qwen3.8 model: empero-ai's community distillation of Qwen3.6-35B-A3B, trained (off-policy SFT) on "
            "curated traces of the teachers 'Qwen3.8 2.4T A95B' and Qwen3.8 Flash Next. Attention and the experts were "
            "updated; the vision tower is inherited unchanged and its behaviour was not evaluated. Authors' numbers "
            "(lm-evaluation-harness, bf16): MMLU 0.838 -> 0.834, ARC-Challenge 0.548 -> 0.591, ARC-Easy 0.717 -> 0.766. The "
            "README warns that it writes noticeably shorter outputs than the base (it was trained on 8,192-token examples), "
            "that greedy decoding on long generations can fall into repetition loops, and that a v2 is in training. Not "
            "measured: any coding, maths or tool-use benchmark, and any quality number for the GGUF. Only the Q8_0 file is "
            "offered: the engine refuses the smaller ones (they store ssm_alpha and ssm_beta quantised). Its MTP block is the "
            "base model's (three sampled tensors are identical), so the draft acceptance is unknown.",
            "Non è un modello Qwen3.8 ufficiale: la distillazione della comunità di empero-ai di Qwen3.6-35B-A3B, addestrata "
            "(SFT off-policy) su tracce curate dei maestri 'Qwen3.8 2.4T A95B' e Qwen3.8 Flash Next. Sono stati aggiornati "
            "l'attenzione e gli esperti; la parte visiva è ereditata invariata e il suo comportamento non è stato valutato. "
            "Numeri degli autori (lm-evaluation-harness, bf16): MMLU 0,838 -> 0,834, ARC-Challenge 0,548 -> 0,591, ARC-Easy "
            "0,717 -> 0,766. Il README avverte che scrive risposte sensibilmente più corte del modello di base (è stato "
            "addestrato su esempi da 8.192 token), che la decodifica greedy sulle generazioni lunghe può cadere in cicli di "
            "ripetizione, e che una v2 è in addestramento. Non è misurato: alcun benchmark di codice, matematica o uso di "
            "strumenti, né un numero di qualità per il GGUF. È offerto solo il file Q8_0: il motore rifiuta quelli più piccoli "
            "(memorizzano ssm_alpha e ssm_beta quantizzati). Il suo blocco MTP è quello del modello di base (tre tensori "
            "campionati sono identici), quindi l'accettazione della bozza è sconosciuta."),
        "variants": [variant_dict("Q8_0", x, [file_entry(x["files"][0]["path"], x["files"][0]["size"], x["files"][0]["sha256"], "model"),
                                              mmproj(rs, R)],
                                  tested="header", tested_src=("", ""), ram=ram52,
                                  entry_diff=t("A community distill of Qwen3.6", "Distillato della comunità di Qwen3.6"),
                                  close=closeness("none", "Q8_0"), repo=R, revision=rv, compat=0)]})

    # ---- qwen35moe: Heretic (llmfan46)
    R = "llmfan46/Qwen3.6-35B-A3B-uncensored-heretic-Native-MTP-Preserved-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    pj = mmproj(rs, R)
    vs = []
    heretic = (t("Its authors report 10/100 refusals against 83/100 for the original and a KL of 0.0015 to it, measured on the "
                 "BF16 model; nothing is measured for this quantised file.",
                 "I suoi autori riportano 10/100 rifiuti contro 83/100 dell'originale e una KL di 0,0015 da esso, misurate "
                 "sul modello BF16; per questo file quantizzato non è misurato nulla."),
               t("10/100 refusals vs 83/100 (authors, BF16)", "10/100 rifiuti contro 83/100 (autori, BF16)"))
    for q in ("Q5_K_M", "Q6_K", "Q8_0"):
        x = rs.variant(R, f"Qwen3.6-35B-A3B-uncensored-heretic-Native-MTP-Preserved-{q}")
        f = x["files"][0]
        vs.append(variant_dict(
            q, x, [file_entry(f["path"], f["size"], f["sha256"], "model"), pj], tested="header", tested_src=("", ""),
            ram=ram52 if q == "Q8_0" else ram_doc(None), entry_diff=t("Uncensored Qwen3.6 (Heretic)", "Qwen3.6 senza censure (Heretic)"),
            close=heretic, repo=R, revision=rv, compat=0))
    out.append({
        "id": "heretic-qwen36", "arch": "qwen35moe", "kind": "uncensored",
        "title": t("Qwen3.6-35B-A3B uncensored (Heretic)", "Qwen3.6-35B-A3B senza censure (Heretic)"), "by": "llmfan46",
        "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN36_BASE}, "gated": False,
        "tip": t("Qwen3.6-35B-A3B with refusals removed (Heretic ablation), MTP layer kept; 10/100 refusals vs 83/100 by its authors.",
                 "Qwen3.6-35B-A3B senza i rifiuti (ablazione Heretic), livello MTP mantenuto; 10/100 rifiuti contro 83/100 per i suoi autori."),
        "about": t(
            "Heretic v1.3.0 directional ablation (MPOA) of Qwen3.6-35B-A3B on the attention output and MLP down projections, "
            "with the model's own MTP layer kept. Its authors report 10/100 refusals against 83/100 for the original and a KL "
            "divergence of 0.0015 to it, measured by Heretic on the BF16 model with a prompt set the README does not give. "
            "Not measured: any number for the quantised files offered here. Q4_K_M and the smaller sizes are not offered: "
            "the engine refuses them. Same engine path, same run config and same RAM as Unsloth's Qwen3.6 files of the same "
            "size where the docs measure them (Q8_0).",
            "Ablazione direzionale Heretic v1.3.0 (MPOA) di Qwen3.6-35B-A3B sulle proiezioni di uscita dell'attenzione e di "
            "discesa dell'MLP, con il livello MTP del modello mantenuto. I suoi autori riportano 10/100 rifiuti contro 83/100 "
            "dell'originale e una divergenza KL di 0,0015 da esso, misurata da Heretic sul modello BF16 con un insieme di "
            "prompt che il README non indica. Non è misurato: alcun numero per i file quantizzati offerti qui. Q4_K_M e le "
            "misure più piccole non sono offerte: il motore le rifiuta. Stesso percorso del motore, stessa configurazione "
            "di avvio e stessa RAM dei file Qwen3.6 di Unsloth della stessa misura dove la documentazione la misura (Q8_0)."),
        "variants": vs})

    # ---- qwen35moe: huihui Qwen3.6 abliterated Q8_0
    R = "huihui-ai/Huihui-Qwen3.6-35B-A3B-abliterated-MTP-GGUF"
    rv = rs.repo(R)["revision_sha_at_survey"]
    x = rs.variant(R, "Huihui-Qwen3.6-35B-A3B-abliterated-ggml-model-Q8_0")
    f = x["files"][0]
    out.append({
        "id": "huihui-qwen36", "arch": "qwen35moe", "kind": "uncensored",
        "title": t("Qwen3.6-35B-A3B abliterated (huihui-ai)", "Qwen3.6-35B-A3B abliterato (huihui-ai)"), "by": "huihui-ai",
        "repo": R, "url": f"{HF}/{R}",
        "licenses": {"repo": {"label": rs.repo(R)["license_raw"], "url": f"{HF}/{R}"}, "base": QWEN36_BASE}, "gated": False,
        "tip": t("Qwen3.6-35B-A3B abliterated, MTP block too; its README gives no number of any kind. Only the 8-bit file runs.",
                 "Qwen3.6-35B-A3B abliterato, anche il blocco MTP; il README non dà alcun numero. Va solo il file a 8 bit."),
        "about": t(
            "huihui-ai's abliteration of Qwen3.6-35B-A3B; the MTP block (blk.40) is abliterated too. Its README calls it 'a "
            "crude, proof-of-concept implementation' and 'just a test/validation' and gives no number of any kind: no "
            "refusal rate, KL, perplexity or benchmark. Only the Q8_0 file is offered: the smaller ones store ssm_alpha and "
            "ssm_beta quantised, which the engine refuses. Strata checks every file against its published SHA-256, which "
            "this repository's README suggests switching off for other series: do not.",
            "L'abliterazione di huihui-ai di Qwen3.6-35B-A3B; anche il blocco MTP (blk.40) è abliterato. Il suo README la "
            "definisce 'un'implementazione grezza, una prova di concetto' e 'solo un test/validazione' e non dà alcun numero: "
            "né tasso di rifiuto, né KL, perplessità o benchmark. È offerto solo il file Q8_0: quelli più piccoli memorizzano "
            "ssm_alpha e ssm_beta quantizzati, che il motore rifiuta. Strata controlla ogni file contro il suo SHA-256 "
            "pubblicato, che il README di questo repository suggerisce di disattivare per altre serie: non farlo."),
        "variants": [variant_dict("Q8_0", x, [file_entry(f["path"], f["size"], f["sha256"], "model"), mmproj(rs, R)],
                                  tested="header", tested_src=("", ""), ram=ram52,
                                  entry_diff=t("Abliterated Qwen3.6", "Qwen3.6 abliterato"), close=closeness("none", "Q8_0"),
                                  repo=R, revision=rv, compat=0)]})
    return out


def load_setup():
    spec = importlib.util.spec_from_file_location("strata_setup_for_catalog", ROOT / "setup.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def build(research: Path) -> dict:
    rs = Research(research)
    S = load_setup()
    return {"version": 1, "source": f"research.json {rs.generated} + setup.py constants + docs (see tools/build_model_catalog.py)",
            "entries": entries(rs, S)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--research", required=True, help="research.json (the survey of repositories and GGUF headers)")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--check", action="store_true", help="compare with the committed file instead of writing it")
    a = ap.parse_args()
    text = json.dumps(build(Path(a.research)), indent=1, ensure_ascii=False) + "\n"
    out = Path(a.out)
    if a.check:
        same = out.is_file() and out.read_text(encoding="utf-8") == text
        print("model_catalog.json is up to date" if same else "model_catalog.json differs from what the script builds")
        return 0 if same else 1
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {out} ({sum(len(e['variants']) for e in json.loads(text)['entries'])} variants)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
