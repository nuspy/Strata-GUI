// serve/web/loader.js - the Loader tab: the engine settings of the run config, the VRAM / RAM / commit they need next
// to what this PC has (the owner's rule: 15% of the RAM and of the commit limit stay free), the speed they should
// give, saved load profiles, and the reload. Also the "Reload with other settings" card in About.
// The plan and the speed model are computed by the server (serve/loader.py): this file only shows them.
"use strict";

const LD = {view: null, form: null, pred: null, profiles: [], defaultId: null, timer: null, seq: 0, job: null,
            built: false, poll: null, selected: null};

async function ldFetch(path, body) {
  const r = await fetch(path, body === undefined ? {headers: headers()} :
                        {method: "POST", headers: headers(true), body: JSON.stringify(body)});
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (!r.ok) {
    const e = new Error(j.error ? (LANG === "it" && j.error.message_it) || j.error.message : `HTTP ${r.status}`);
    e.status = r.status; e.body = j;
    throw e;
  }
  return j;
}
const gib = (mib, d = 1) => (mib == null ? "–" : fmt(mib / 1024, d));
const ctxLabel = (n) => (n >= 1024 ? `${fmt(n / 1024)}K` : fmt(n));

// ------------------------------------------------------------------ the form's fields
const KV_HINT = {fp16: "24 KB/tok", int8: "12.9 KB/tok", k8v4: "9.8 KB/tok", q4_0: "6.9 KB/tok"};
function field(id, labelKey, control, hintKey) {
  return `<div class="st-field ld-field" data-field="${id}"><label class="st-label" for="ld-${id}"><span>${esc(t(labelKey))}</span>` +
    `<output id="ld-o-${id}"></output></label>${control}` +
    (hintKey ? `<span class="muted small ld-hint" id="ld-h-${id}">${esc(t(hintKey))}</span>` : "") +
    `<span class="ld-err" id="ld-e-${id}" role="alert"></span></div>`;
}
const num = (id, min, max, step) => `<input class="st-input" id="ld-${id}" type="number" inputmode="numeric" min="${min}" max="${max}" step="${step}">`;
const sel = (id, opts) => `<select class="st-input" id="ld-${id}">${opts.map(([v, k]) => `<option value="${esc(v)}">${esc(t(k))}</option>`).join("")}</select>`;
const toggle = (id, labelKey) => `<button type="button" class="st-toggle" id="ld-${id}" role="switch" aria-checked="false" aria-label="${esc(t(labelKey))}"></button>`;

function buildLoader() {
  const root = $("loader-root");
  root.innerHTML = `
  <div class="st-card ld-top">
    <div class="ld-head">
      <div><h2 class="ld-title">${esc(t("ld.title"))}</h2>
        <p class="muted small ld-model" id="ld-model"></p></div>
      <span class="st-badge" id="ld-state"></span>
    </div>
    <div class="ld-profile">
      <label class="st-label" for="ld-profile">${esc(t("ld.profile"))}</label>
      <select class="st-input" id="ld-profile"></select>
      <div class="ld-profile-actions">
        <button type="button" class="st-btn st-btn--secondary" id="ld-p-save">${esc(t("ld.p.save"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-p-default">${esc(t("ld.p.default"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-p-rename">${esc(t("ld.p.rename"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-p-delete">${esc(t("ld.p.delete"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-p-export">${esc(t("ld.p.export"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-p-import">${esc(t("ld.p.import"))}</button>
        <input type="file" id="ld-p-file" accept="application/json,.json" hidden>
      </div>
      <p class="muted small" id="ld-p-note"></p>
    </div>
  </div>
  <div class="ld-grid">
    <form class="ld-form" id="ld-form" novalidate>
      <fieldset class="st-card"><legend>${esc(t("ld.g.context"))}</legend>
        ${field("max_context", "ld.f.max_context", `${num("max_context", 4096, 262144, 1024)}
          <div class="ld-chips" role="group" aria-label="${esc(t("ld.f.max_context"))}">
            ${[32768, 65536, 131072, 262144].map((n) => `<button type="button" class="chip-btn" data-ctx="${n}">${ctxLabel(n)}</button>`).join("")}</div>`, "ld.h.max_context")}
        ${field("kv", "ld.f.kv", `<div class="seg seg--4" id="ld-kv" role="radiogroup" aria-label="${esc(t("ld.f.kv"))}">` +
          ["fp16", "int8", "k8v4", "q4_0"].map((v) => `<button type="button" role="radio" data-v="${v}"><span>${v}</span><small>${KV_HINT[v]}</small></button>`).join("") + `</div>`, "ld.h.kv")}
        ${field("kv_resident", "ld.f.kv_resident", sel("kv_resident", [["0", "ld.o.kv_all"], ["20480", "ld.o.kv_20k"], ["32768", "ld.o.kv_32k"], ["65536", "ld.o.kv_64k"]]), "ld.h.kv_resident")}
        ${field("prefill", "ld.f.prefill", `${sel("prefill", [["auto", "ld.o.pf_auto"], ["auto:16384", "ld.o.pf_16k"], ["auto:32768", "ld.o.pf_32k"], ["fixed", "ld.o.pf_fixed"], ["off", "ld.o.pf_off"]])}
          <input class="st-input" id="ld-prefill_n" type="number" min="128" max="32768" step="128" aria-label="${esc(t("ld.f.prefill_n"))}" hidden>`, "ld.h.prefill")}
      </fieldset>
      <fieldset class="st-card"><legend>${esc(t("ld.g.speed"))}</legend>
        <div class="toggle-row ld-toggle"><span><span id="ld-l-mtp">${esc(t("ld.f.mtp"))}</span><br><span class="muted small">${esc(t("ld.h.mtp"))}</span></span>${toggle("mtp", "ld.f.mtp")}</div>
        ${field("spec", "ld.f.spec", num("spec", 1, 8, 1), "ld.h.spec")}
        ${field("spec_min_p", "ld.f.spec_min_p", `<input class="st-slider" type="range" id="ld-spec_min_p" min="0" max="1" step="0.05">`, "ld.h.spec_min_p")}
        ${field("expert_cache", "ld.f.expert_cache", `${sel("expert_cache", [["auto", "ld.o.ec_auto"], ["fixed", "ld.o.ec_fixed"], ["0", "ld.o.ec_off"]])}
          <input class="st-input" id="ld-expert_gib" type="number" min="0.5" max="64" step="0.5" aria-label="${esc(t("ld.f.expert_gib"))}" hidden>`, "ld.h.expert_cache")}
        ${field("pool_workers", "ld.f.pool_workers", num("pool_workers", 0, 256, 1), "ld.h.pool_workers")}
        ${field("parallel", "ld.f.parallel", num("parallel", 1, 8, 1), "ld.h.parallel")}
      </fieldset>
      <fieldset class="st-card"><legend>${esc(t("ld.g.memory"))}</legend>
        ${field("vram_reserve_mib", "ld.f.vram_reserve_mib", num("vram_reserve_mib", 0, 65536, 256), "ld.h.vram_reserve_mib")}
        ${field("ple_ram", "ld.f.ple_ram", `${sel("ple_ram", [["off", "ld.o.ple_off"], ["auto", "ld.o.ple_auto"], ["full", "ld.o.ple_full"], ["size", "ld.o.ple_size"]])}
          <input class="st-input" id="ld-ple_gib" type="number" min="0.5" max="64" step="0.5" aria-label="${esc(t("ld.f.ple_gib"))}" hidden>`, "ld.h.ple_ram")}
        ${field("port", "ld.f.port", num("port", 1, 65535, 1), "ld.h.port")}
      </fieldset>
      <fieldset class="st-card"><legend>${esc(t("ld.g.vision"))}</legend>
        <div class="toggle-row ld-toggle"><span>${esc(t("ld.f.vision"))}<br><span class="muted small" id="ld-vision-state"></span></span>${toggle("vision", "ld.f.vision")}</div>
        ${field("mmproj", "ld.f.mmproj", `<input class="st-input" id="ld-mmproj" type="text" autocomplete="off" spellcheck="false">`)}
        <p class="ld-note" id="ld-vision-note"></p>
      </fieldset>
    </form>
    <div class="ld-side">
      <section class="st-card ld-pred" aria-labelledby="ld-pred-title">
        <div class="req-head"><h3 class="card-title" id="ld-pred-title">${esc(t("ld.pred"))}</h3><span class="muted small" id="ld-pred-when"></span></div>
        <div id="ld-meters" class="ld-meters"></div>
        <ul class="ld-issues" id="ld-problems"></ul>
      </section>
      <section class="st-card ld-speed" aria-labelledby="ld-speed-title">
        <div class="req-head"><h3 class="card-title" id="ld-speed-title">${esc(t("ld.speed"))}</h3><span class="st-badge" id="ld-conf"></span></div>
        <div class="ld-speeds" id="ld-speeds"></div>
        <p class="muted small ld-basis" id="ld-basis"></p>
        <details class="st-collapse"><summary>${esc(t("ld.speed.notes"))}${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
          <div class="st-collapse__body"><ul class="ld-notes" id="ld-notes"></ul></div></details>
        <button type="button" class="st-btn st-btn--secondary" id="ld-calibrate">${icon("gauge", "st-icon st-icon--sm")}${esc(t("ld.calibrate"))}</button>
      </section>
      <section class="st-card ld-actions" aria-labelledby="ld-act-title">
        <h3 class="card-title" id="ld-act-title">${esc(t("ld.load"))}</h3>
        <div class="ld-buttons">
          <button type="button" class="st-btn st-btn--secondary" id="ld-safe">${esc(t("ld.safe"))}</button>
          <button type="button" class="st-btn st-btn--primary" id="ld-apply" aria-describedby="ld-why">${esc(t("ld.apply"))}</button>
        </div>
        <p class="ld-why" id="ld-why" role="status" aria-live="polite"></p>
        <div class="ld-progress" id="ld-progress" hidden>
          <ol class="ld-steps" id="ld-steps"></ol>
          <pre class="ld-log" id="ld-log" aria-label="${esc(t("ld.log"))}"></pre>
        </div>
        <details class="st-collapse" id="ld-safe-why"><summary>${esc(t("ld.safe.why"))}${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
          <div class="st-collapse__body"><dl class="facts ld-safe-list" id="ld-safe-list"></dl></div></details>
        <details class="st-collapse"><summary>${esc(t("ld.agents"))}${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
          <div class="st-collapse__body"><p>${esc(t("ld.agents.text"))}</p><div class="ld-cmd"><code id="ld-cmd"></code>
          <button type="button" class="st-btn st-btn--icon" id="ld-cmd-copy" aria-label="${esc(t("copy"))}">${icon("copy")}</button></div></div></details>
      </section>
    </div>
  </div>`;
  LD.built = true;
  const f = $("ld-form");
  f.addEventListener("input", onFormInput);
  f.addEventListener("change", onFormInput);
  f.addEventListener("submit", (e) => e.preventDefault());
  for (const b of $("ld-kv").children) b.onclick = () => { setSeg("ld-kv", b.dataset.v); onFormInput(); };
  for (const b of root.querySelectorAll("[data-ctx]")) b.onclick = () => { $("ld-max_context").value = b.dataset.ctx; onFormInput(); };
  for (const id of ["mtp", "vision"]) $(`ld-${id}`).onclick = () => {
    const el = $(`ld-${id}`);
    if (el.getAttribute("aria-disabled") === "true") return;
    el.setAttribute("aria-checked", String(el.getAttribute("aria-checked") !== "true"));
    onFormInput();
  };
  $("ld-profile").onchange = () => pickProfile($("ld-profile").value);
  $("ld-p-save").onclick = saveProfile;
  $("ld-p-rename").onclick = renameProfile;
  $("ld-p-delete").onclick = deleteProfile;
  $("ld-p-default").onclick = defaultProfile;
  $("ld-p-export").onclick = exportProfiles;
  $("ld-p-import").onclick = () => $("ld-p-file").click();
  $("ld-p-file").onchange = importProfiles;
  $("ld-safe").onclick = restoreSafe;
  $("ld-apply").onclick = () => applyForm(readForm(), $("ld-why"));
  $("ld-calibrate").onclick = calibrate;
  $("ld-cmd-copy").onclick = (e) => copyText($("ld-cmd").textContent, e.currentTarget);
}

function setSeg(id, v) { for (const b of $(id).children) b.setAttribute("aria-checked", String(b.dataset.v === v)); }
const segValue = (id) => { const b = [...$(id).children].find((x) => x.getAttribute("aria-checked") === "true"); return b ? b.dataset.v : null; };
const isOn = (id) => $(id).getAttribute("aria-checked") === "true";

function writeForm(f) {
  if (!f) return;
  $("ld-max_context").value = f.max_context;
  setSeg("ld-kv", f.kv);
  $("ld-kv_resident").value = String(f.kv_resident || 0);
  if (![...$("ld-kv_resident").options].some((o) => o.value === String(f.kv_resident || 0))) {
    $("ld-kv_resident").add(new Option(`${fmt(f.kv_resident)}`, String(f.kv_resident)));
    $("ld-kv_resident").value = String(f.kv_resident);
  }
  const pf = String(f.prefill || "auto");
  const fixed = /^\d+$/.test(pf);
  $("ld-prefill").value = fixed ? "fixed" : pf;
  $("ld-prefill_n").value = fixed ? pf : 2048;
  $("ld-mtp").setAttribute("aria-checked", String(!!f.mtp));
  LD.mtpPath = f.mtp_path || LD.mtpPath || "";
  $("ld-spec").value = f.spec || 4;
  $("ld-spec_min_p").value = f.spec_min_p ?? 0.5;
  const ec = f.expert_cache;
  $("ld-expert_cache").value = ec === "auto" ? "auto" : (ec ? "fixed" : "0");
  $("ld-expert_gib").value = ec && ec !== "auto" ? (ec * (LD.slotMib || 2.075) / 1024).toFixed(1) : 16;
  $("ld-pool_workers").value = f.pool_workers || 0;
  $("ld-parallel").value = f.parallel || 1;
  $("ld-vram_reserve_mib").value = f.vram_reserve_mib;
  const ple = String(f.ple_ram || "off").toLowerCase();
  const sized = !["off", "auto", "full"].includes(ple);
  $("ld-ple_ram").value = sized ? "size" : ple;
  $("ld-ple_gib").value = sized ? parseFloat(ple) || 4 : 4;
  $("ld-port").value = f.port || 7232;
  $("ld-vision").setAttribute("aria-checked", String(!!f.vision));
  $("ld-mmproj").value = f.mmproj || "";
  LD.convCache = f.conversation_cache_mib || 0;
  syncControls();
}

function readForm() {
  const n = (id) => Number($(`ld-${id}`).value);
  const pf = $("ld-prefill").value;
  const ec = $("ld-expert_cache").value;
  const ple = $("ld-ple_ram").value;
  return {
    max_context: n("max_context"), kv: segValue("ld-kv"), kv_resident: n("kv_resident"),
    prefill: pf === "fixed" ? String(n("prefill_n")) : pf,
    mtp: isOn("ld-mtp"), mtp_path: LD.mtpPath, spec: n("spec"), spec_min_p: n("spec_min_p"),
    expert_cache: ec === "auto" ? "auto" : ec === "0" ? 0 : Math.max(1, Math.round(n("expert_gib") * 1024 / (LD.slotMib || 2.075))),
    pool_workers: n("pool_workers"), parallel: n("parallel"), vram_reserve_mib: n("vram_reserve_mib"),
    ple_ram: ple === "size" ? `${n("ple_gib")}GiB` : ple, port: n("port"),
    vision: isOn("ld-vision"), mmproj: $("ld-mmproj").value.trim(), conversation_cache_mib: LD.convCache || 0,
  };
}

function syncControls() {
  $("ld-prefill_n").hidden = $("ld-prefill").value !== "fixed";
  $("ld-expert_gib").hidden = $("ld-expert_cache").value !== "fixed";
  $("ld-ple_gib").hidden = $("ld-ple_ram").value !== "size";
  const mtp = isOn("ld-mtp");
  $("ld-spec").disabled = !mtp;
  $("ld-spec_min_p").disabled = !mtp;
  $("ld-o-spec_min_p").textContent = Number($("ld-spec_min_p").value).toFixed(2);
  $("ld-o-max_context").textContent = `${ctxLabel(Number($("ld-max_context").value) || 0)} ${t("tokens")}`;
  $("ld-o-vram_reserve_mib").textContent = `${gib(Number($("ld-vram_reserve_mib").value))} GiB`;
  const ec = $("ld-expert_cache").value;
  $("ld-o-expert_cache").textContent = ec === "fixed" ? `≈ ${fmt(Math.round(Number($("ld-expert_gib").value) * 1024 / (LD.slotMib || 2.075)))} ${t("experts")}` : "";
  $("ld-o-pool_workers").textContent = Number($("ld-pool_workers").value) ? "" : t("auto");
  for (const b of document.querySelectorAll("#loader-root [data-ctx]")) b.setAttribute("aria-pressed", String(b.dataset.ctx === $("ld-max_context").value));
  const v = LD.view && LD.view.vision;
  const vt = $("ld-vision");
  if (v && !v.built) {
    vt.setAttribute("aria-disabled", "true"); vt.setAttribute("aria-checked", "false"); vt.disabled = true;
    $("ld-mmproj").disabled = true;
    $("ld-vision-state").textContent = t("ld.vision.missing");
    $("ld-vision-note").textContent = tr(v.build_hint);
  } else if (v) {
    vt.removeAttribute("aria-disabled"); vt.disabled = false; $("ld-mmproj").disabled = !isOn("ld-vision");
    $("ld-vision-state").textContent = t("ld.vision.ready");
    $("ld-vision-note").textContent = t("ld.vision.restart");
  }
  const name = (LD.profiles.find((p) => p.id === LD.selected) || {}).name || "Valori sicuri";
  $("ld-cmd").textContent = `pwsh -File Avvia-Strata.ps1 --config "${name}" --port ${Number($("ld-port").value) || 7232} -Sfondo -SenzaBrowser`;
}

function onFormInput() {
  syncControls();
  clearTimeout(LD.timer);
  LD.timer = setTimeout(() => predict(readForm()), 250);
}

// ------------------------------------------------------------------ prediction
async function predict(form) {
  const seq = ++LD.seq;
  for (const el of document.querySelectorAll("#loader-root .ld-err")) el.textContent = "";
  try {
    const p = await ldFetch("loader/predict", {form});
    if (seq !== LD.seq) return;
    LD.pred = p;
    LD.formError = null;
    renderPrediction(p);
  } catch (e) {
    if (seq !== LD.seq) return;
    LD.formError = e.message;
    const fieldName = e.body && e.body.error && e.body.error.field;
    const el = fieldName && $(`ld-e-${fieldName}`);
    if (el) el.textContent = e.message;
    renderWhy();
  }
}

const PART_KEYS = {dense: "ld.part.dense", mtp: "ld.part.mtp", kv: "ld.part.kv", buffers: "ld.part.buffers",
                   vision: "ld.part.vision", experts: "ld.part.experts", arena: "ld.part.arena", host: "ld.part.host",
                   kv_host: "ld.part.kv_host", conversation_cache: "ld.part.conv", ple: "ld.part.ple", vram: "ld.part.vram"};
function meter(name, total, available, reserve, parts, ok, reserveLabel) {
  // one budget bar: what other programs hold, the plan's parts, then what stays free; the band that must stay
  // free (15% or the VRAM reserve) is drawn hatched at the end, so a plan that reaches into it is plain to see
  if (!total) return `<div class="ld-meter"><div class="ld-meter__head"><strong>${esc(name)}</strong><span class="muted small">${esc(t("ld.unknown"))}</span></div></div>`;
  const others = Math.max(0, total - (available ?? total));
  const used = parts.reduce((s, [, v]) => s + (v || 0), 0);
  const pct = (v) => `${Math.max(0, Math.min(100, (100 * v) / total)).toFixed(2)}%`;
  const segs = [`<span class="ld-seg ld-seg--others" style="width:${pct(others)}" title="${esc(t("ld.part.others"))}"></span>`,
    ...parts.filter(([, v]) => v > 0).map(([k, v], i) => `<span class="ld-seg ld-seg--${i % 6}" style="width:${pct(v)}" title="${esc(t(PART_KEYS[k] || k))}"></span>`)];
  const legend = [[t("ld.part.others"), others, "others"], ...parts.filter(([, v]) => v > 0).map(([k, v], i) => [t(PART_KEYS[k] || k), v, i % 6])]
    .map(([label, v, cls]) => `<div><dt><span class="ld-sw ld-seg--${cls}" aria-hidden="true"></span>${esc(label)}</dt><dd>${gib(v)} GiB</dd></div>`).join("");
  const verdict = ok ? `${icon("check", "st-icon st-icon--sm")}${esc(t("ld.fits"))}` : `${icon("error", "st-icon st-icon--sm")}${esc(t("ld.nofit"))}`;
  const aria = t("ld.meter.aria", {name, used: gib(used), total: gib(total), free: gib(Math.max(0, (available ?? 0) - used))});
  return `<div class="ld-meter" data-ok="${ok}">
    <div class="ld-meter__head"><strong>${esc(name)}</strong><span class="ld-verdict">${verdict}</span></div>
    <div class="ld-meter__nums"><span><b>${gib(used)}</b> GiB ${esc(t("ld.needed"))}</span><span class="muted">${esc(t("ld.of"))} ${gib(Math.max(0, (available ?? 0) - reserve))} GiB ${esc(t("ld.usable"))} · ${gib(total, 0)} GiB</span></div>
    <div class="ld-bar" role="img" aria-label="${esc(aria)}">${segs.join("")}
      <span class="ld-keep" style="width:${pct(reserve)}"><span>${esc(reserveLabel)}</span></span></div>
    <dl class="ld-legend">${legend}</dl></div>`;
}

function renderPrediction(p) {
  const pl = p.plan, sp = p.speed;
  if (!pl) return;
  const v = pl.vram, r = pl.ram, c = pl.commit;
  const vParts = Object.entries(v.parts).concat([["experts", v.expert_cache_mib]]);
  $("ld-meters").innerHTML =
    meter("VRAM", v.total_mib, v.available_mib, v.reserve_mib, vParts, v.ok, t("ld.keep.vram", {g: gib(v.reserve_mib)})) +
    meter("RAM", r.total_mib, r.available_mib, r.total_mib ? r.total_mib * 0.15 : 0, Object.entries(r.parts), r.ok, t("ld.keep.15")) +
    meter(t("ld.commit"), c.limit_mib, c.available_mib, c.limit_mib ? c.limit_mib * 0.15 : 0, Object.entries(c.parts), c.ok, t("ld.keep.15"));
  const issues = [...pl.problems.map((x) => ["error", tr(x)]), ...pl.warnings.map((x) => ["warning", tr(x)])];
  $("ld-problems").innerHTML = issues.map(([k, s]) => `<li class="ld-issue ld-issue--${k}">${icon(k, "st-icon st-icon--sm")}<span>${esc(s)}</span></li>`).join("");
  $("ld-pred-when").textContent = pl.basis.loaded ? t("ld.basis.loaded") : t("ld.basis.unloaded");
  // speed
  const tile = (label, val, sub) => `<div class="ld-tile"><span class="ld-tile__label">${esc(label)}</span>` +
    `<span class="ld-tile__value">${val == null ? "–" : `~${fmt(val, val < 100 ? 1 : 0)}`}<small>tok/s</small></span>${sub ? `<span class="muted small">${esc(sub)}</span>` : ""}</div>`;
  $("ld-speeds").innerHTML = tile(t("ld.s.plain"), sp.decode, t("ld.s.hit", {p: fmt(sp.hit_rate * 100, 1)})) +
    tile(t("ld.s.reason"), sp.decode_reasoning, sp.decode_reasoning_visible ? t("ld.s.visible", {v: fmt(sp.decode_reasoning_visible, 0)}) : t("ld.s.all")) +
    tile(t("ld.s.prefill"), sp.prefill, t("ld.s.prefill.sub"));
  const conf = {high: ["st-badge--generating", "ld.c.high"], medium: ["st-badge--reading", "ld.c.medium"], low: ["st-badge--queued", "ld.c.low"]}[sp.confidence];
  $("ld-conf").className = `st-badge ${conf[0]}`;
  $("ld-conf").textContent = t(conf[1]);
  $("ld-basis").textContent = tr(sp.basis);
  $("ld-notes").innerHTML = sp.notes.map((x) => `<li>${esc(tr(x))}</li>`).join("");
  renderWhy();
  renderQuick();
}

function renderWhy() {
  const btn = $("ld-apply"), why = $("ld-why");
  const busy = LD.job && ["saving", "unloading", "loading", "calibrating"].includes(LD.job.phase);
  let reason = "";
  if (busy) reason = t("ld.why.busy");
  else if (LD.formError) reason = t("ld.why.form", {e: LD.formError});
  else if (LD.view && !LD.view.reloadable) reason = t("ld.why.replicas");
  else if (LD.pred && !LD.pred.plan.fits) reason = t("ld.why.nofit", {p: LD.pred.plan.problems.map(tr).join(" · ")});
  btn.disabled = !!reason || !LD.pred;
  why.textContent = reason || (LD.pred ? t("ld.why.ok") : "");
  why.dataset.tone = reason ? "danger" : "ok";
}

// ------------------------------------------------------------------ load, status, calibration
const STEPS = ["saving", "unloading", "loading", "ready"];
function renderJob(job) {
  LD.job = job;
  const box = $("ld-progress");
  if (!job || job.phase === "idle") { box.hidden = true; renderWhy(); return; }
  box.hidden = false;
  const at = STEPS.indexOf(job.phase === "error" ? "loading" : job.phase);
  $("ld-steps").innerHTML = (job.phase === "calibrating" ? [] : STEPS).map((s, i) => {
    const state = job.phase === "error" && i === at ? "error" : i < at || job.phase === "ready" ? "done" : i === at ? "now" : "todo";
    return `<li data-state="${state}"${state === "now" ? ' aria-current="step"' : ""}>${icon(state === "done" ? "check" : state === "error" ? "error" : "info", "st-icon st-icon--sm")}${esc(t(`ld.step.${s}`))}</li>`;
  }).join("") + (job.phase === "calibrating" ? `<li data-state="now" aria-current="step">${icon("gauge", "st-icon st-icon--sm")}${esc(t("ld.step.calibrating", {i: job.step || 0, n: job.steps || 3}))}: ${esc(tr(job.message))}</li>` : "");
  $("ld-log").textContent = [tr(job.message), ...(job.log || [])].filter(Boolean).join("\n");
  renderWhy();
}

async function pollJob(onDone) {
  clearTimeout(LD.poll);
  try {
    const s = await ldFetch("loader/status");
    renderJob(s.job);
    if (["ready", "error", "idle"].includes(s.job.phase)) {
      if (onDone) onDone(s.job);
      return;
    }
  } catch (e) { /* the server is busy loading: ask again */ }
  LD.poll = setTimeout(() => pollJob(onDone), 1000);
}

async function applyForm(form, msgEl) {
  try {
    const r = await ldFetch("loader/apply", {form});
    if (r.status === "saved") {
      toast("success", t("ld.saved"), r.restart_needed ? t("ld.saved.restart") : "", 7000);
      loadLoader();
      return;
    }
    toast("info", t("ld.loading"), t("ld.loading.sub"), 5000);
    pollJob((job) => {
      if (job.phase === "ready") toast("success", t("ld.loaded"), tr(job.message), 6000);
      else if (job.phase === "error") toast("error", t("ld.failed"), tr(job.message), 12000);
      loadLoader();
      loadHealth();
    });
  } catch (e) {
    if (msgEl) { msgEl.textContent = e.message; msgEl.dataset.tone = "danger"; }
    toast("error", t("ld.notloaded"), e.message, 9000);
  }
}

async function calibrate() {
  try {
    await ldFetch("loader/calibrate", {});
    toast("info", t("ld.calibrating"), t("ld.calibrating.sub"), 6000);
    pollJob((job) => {
      if (job.phase === "ready") toast("success", t("ld.calibrated"), "", 5000);
      else toast("error", t("ld.failed"), tr(job.message), 10000);
      loadLoader();
    });
  } catch (e) { toast("error", t("ld.failed"), e.message, 8000); }
}

function restoreSafe() {
  if (!LD.view) return;
  writeForm(LD.view.safe_defaults);
  selectProfileOption("builtin:safe");
  const list = $("ld-safe-list");
  list.innerHTML = Object.entries(LD.view.safe_why).map(([k, w]) =>
    `<dt>${esc(t(`ld.f.${k}`))}</dt><dd>${esc(tr(w))}</dd>`).join("");
  $("ld-safe-why").open = true;
  toast("info", t("ld.safe.done"), t("ld.safe.done.sub"), 5000);
  predict(readForm());
}

// ------------------------------------------------------------------ load profiles
function profileSummary(p) {
  const f = (p.data && p.data.form) || {}, s = (p.data && p.data.summary) || {};
  const bits = [f.max_context ? ctxLabel(f.max_context) : null, f.kv, f.mtp ? `spec ${f.spec}` : t("ld.nomtp"),
                s.vram_gib ? `VRAM ~${fmt(s.vram_gib, 1)} GB` : null, s.decode ? `~${fmt(s.decode)} tok/s` : null,
                f.port && f.port !== 7232 ? `:${f.port}` : null];
  return bits.filter(Boolean).join(" · ");
}
function selectProfileOption(id) {
  LD.selected = id;
  for (const s of [$("ld-profile"), $("qr-profile")]) if (s && [...s.options].some((o) => o.value === id)) s.value = id;
  const p = LD.profiles.find((x) => x.id === id);
  $("ld-p-rename").disabled = $("ld-p-delete").disabled = !p || !!p.builtin;
  $("ld-p-default").disabled = !p || id === LD.defaultId;
  $("ld-p-note").textContent = p ? (id === LD.defaultId ? t("ld.p.isdefault") : t("ld.p.notdefault")) : "";
  syncControls();
}
function fillProfileSelect(s) {
  if (!s) return;
  s.innerHTML = LD.profiles.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}${p.id === LD.defaultId ? ` ★ ${esc(t("ld.p.def"))}` : ""} — ${esc(profileSummary(p))}</option>`).join("") +
    `<option value="">${esc(t("ld.p.custom"))}</option>`;
}
async function loadProfiles() {
  try {
    const r = await ldFetch("loader/profiles");
    LD.profiles = r.items || [];
    LD.defaultId = r.default;
  } catch (e) { LD.profiles = []; }
  fillProfileSelect($("ld-profile"));
  fillProfileSelect($("qr-profile"));
  selectProfileOption(LD.selected === null ? "" : LD.selected);
}
function pickProfile(id) {
  const p = LD.profiles.find((x) => x.id === id);
  if (p) writeForm({...LD.view.saved, ...p.data.form, mtp_path: p.data.form.mtp_path || LD.mtpPath});
  selectProfileOption(id);
  predict(readForm());
}
async function profileAction(body, ok) {
  try {
    const r = await ldFetch("loader/profiles", body);
    LD.profiles = r.items; LD.defaultId = r.default;
    fillProfileSelect($("ld-profile")); fillProfileSelect($("qr-profile"));
    toast("success", ok, "", 3000);
    return r;
  } catch (e) { toast("error", t("ld.p.failed"), e.message, 8000); return null; }
}
async function saveProfile() {
  const cur = LD.profiles.find((x) => x.id === LD.selected);
  const name = prompt(t("ld.p.name"), cur && !cur.builtin ? cur.name : "");
  if (!name) return;
  const pl = LD.pred && LD.pred.plan, sp = LD.pred && LD.pred.speed;
  const summary = pl ? {vram_gib: Math.round(((pl.vram.needed_mib || 0) / 1024) * 10) / 10, decode: sp && sp.decode, fits: pl.fits} : {};
  const r = await profileAction({action: "save", name, data: {form: readForm(), summary}}, t("ld.p.saved", {n: name}));
  if (r) { const p = r.items.find((x) => x.name === name.trim().replace(/\s+/g, " ")); if (p) selectProfileOption(p.id); }
}
async function renameProfile() {
  const p = LD.profiles.find((x) => x.id === LD.selected);
  if (!p || p.builtin) return;
  const name = prompt(t("ld.p.newname"), p.name);
  if (name && name !== p.name && await profileAction({action: "rename", id: p.id, name}, t("ld.p.renamed"))) selectProfileOption(p.id);
}
async function deleteProfile() {
  const p = LD.profiles.find((x) => x.id === LD.selected);
  if (!p || p.builtin || !confirm(t("ld.p.confirmdel", {n: p.name}))) return;
  if (await profileAction({action: "delete", id: p.id}, t("ld.p.deleted"))) selectProfileOption("");
}
async function defaultProfile() {
  const p = LD.profiles.find((x) => x.id === LD.selected);
  if (p && await profileAction({action: "set_default", id: p.id}, t("ld.p.defaultset", {n: p.name}))) selectProfileOption(p.id);
}
function exportProfiles() {
  const items = LD.profiles.filter((p) => !p.builtin).map(({name, data}) => ({name, data}));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify({kind: "strata-load-profiles", version: 1, items}, null, 1)], {type: "application/json"}));
  a.download = "strata-load-profiles.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
async function importProfiles() {
  const file = $("ld-p-file").files[0];
  $("ld-p-file").value = "";
  if (!file) return;
  try {
    const doc = JSON.parse(await file.text());
    const items = Array.isArray(doc) ? doc : doc.items;
    await profileAction({action: "import", items}, t("ld.p.imported", {n: (items || []).length}));
  } catch (e) { toast("error", t("ld.p.failed"), e.message, 8000); }
}

// ------------------------------------------------------------------ the view
async function loadLoader() {
  if (!LD.built) buildLoader();
  let v;
  try { v = await ldFetch("loader"); } catch (e) {
    $("ld-model").textContent = e.status === 403 ? t("ld.onlyhere") : e.status === 404 ? t("ld.noconfig") : e.message;
    return;
  }
  LD.view = v;
  LD.slotMib = v.slot_mib;
  $("ld-model").textContent = `${v.model} · ${v.file}${v.engine.version ? ` · Strata ${v.engine.version}` : ""}`;
  const st = $("ld-state");
  st.className = `st-badge ${v.loaded ? "st-badge--generating" : ""}`;
  st.textContent = v.loaded ? t("ld.state.loaded") : t("ld.state.unloaded");
  writeForm(v.form || v.safe_defaults);
  await loadProfiles();
  if (v.plan) { LD.pred = {plan: v.plan, speed: v.speed}; renderPrediction(LD.pred); }
  else predict(readForm());
  renderJob(v.job);
  if (v.job && ["saving", "unloading", "loading", "calibrating"].includes(v.job.phase)) pollJob(() => loadLoader());
}

// ------------------------------------------------------------------ About: reload with other settings
async function renderQuick() {
  const box = $("qr-card");
  if (!box || !LD.view) return;
  box.hidden = false;
  if (!$("qr-profile").options.length) { fillProfileSelect($("qr-profile")); selectProfileOption(LD.selected || ""); }
  const p = LD.pred && LD.pred.plan, s = LD.pred && LD.pred.speed;
  $("qr-summary").textContent = p ? t("qr.summary", {
    vram: gib(p.vram.needed_mib), ram: gib(p.ram.needed_mib), commit: gib(p.commit.needed_mib),
    tps: s && s.decode ? fmt(s.decode) : "–", fit: p.fits ? t("ld.fits") : t("ld.nofit")}) : "";
  $("qr-why").textContent = p && !p.fits ? p.problems.map(tr).join(" · ") : "";
  $("qr-apply").disabled = !p || !p.fits || (LD.job && ["saving", "unloading", "loading", "calibrating"].includes(LD.job.phase));
}
function initQuick() {
  if (!$("qr-card")) return;
  $("qr-profile").onchange = () => pickProfile($("qr-profile").value);
  $("qr-apply").onclick = () => applyForm(readForm(), $("qr-why"));
  $("qr-edit").onclick = () => showTab("loader");
}
