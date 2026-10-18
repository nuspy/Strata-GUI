// serve/web/loader.js - the Loader tab: the engine settings of the run config, the VRAM / RAM / commit they need next
// to what this PC has (the owner's rule: 15% of the RAM and of the commit limit stay free), the speed they should
// give, saved load profiles and the default one, the wizard, and the reload. Every value decided when the model loads
// is here only; About > Settings shows what runs now ("Loading parameters", with a button that opens this tab on the
// profile it matches) and holds the app's own choices (models folder, default server model, the share left free).
// The plan and the speed model are computed by the server (serve/loader.py): this file only shows them.
"use strict";

const LD = {view: null, form: null, pred: null, profiles: [], defaultId: null, timer: null, seq: 0, job: null,
            built: false, poll: null, selected: null, pendingForm: null};
// inside StrataGUI.exe (WebView2): the native folder picker, and the app restarts the server for another model
const IN_APP = !!(window.chrome && window.chrome.webview);
const MACHINE_ID = "machine-default";             // serve/loader.py MACHINE_ID: the wizard's profile and preset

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
  <section class="st-card ld-dirprompt" id="ld-dirprompt" aria-labelledby="ld-dir-title" hidden>
    <h2 class="ld-title" id="ld-dir-title">${esc(t("md.ask.title"))}</h2>
    <p class="ld-dir-text">${esc(t("md.ask.text"))}</p>
    <div class="st-field">
      <label class="st-label" for="ld-dir"><span>${esc(t("md.dir"))}</span></label>
      <input class="st-input" id="ld-dir" type="text" autocomplete="off" spellcheck="false" inputmode="url" aria-describedby="ld-dir-err ld-dir-hint">
      <span class="muted small" id="ld-dir-hint">${esc(t("md.dir.hint"))}</span>
      <span class="ld-err" id="ld-dir-err" role="alert"></span>
    </div>
    <div class="ld-chips" id="ld-dir-sugg" role="group" aria-label="${esc(t("md.sugg"))}"></div>
    <div class="ld-buttons"><button type="button" class="st-btn st-btn--secondary" id="ld-dir-browse"${IN_APP ? "" : " hidden"}>${esc(t("md.dir.browse"))}</button>
      <button type="button" class="st-btn st-btn--primary" id="ld-dir-save">${esc(t("md.dir.save"))}</button>
      <button type="button" class="st-btn st-btn--secondary" id="ld-dir-cancel" hidden>${esc(t("md.dir.cancel"))}</button></div>
  </section>
  <div class="st-card ld-top" id="ld-topcard">
    <div class="ld-head">
      <div><h2 class="ld-title">${esc(t("ld.title"))}</h2>
        <p class="muted small ld-model" id="ld-model"></p></div>
      <span class="st-badge" id="ld-state"></span>
    </div>
    <section class="ld-mod" aria-labelledby="ld-mod-title">
      <div class="ld-mod__head">
        <h3 class="card-title" id="ld-mod-title">${esc(t("md.title"))}</h3>
        <span class="muted small ld-mod__dir" id="ld-mod-dir"></span>
      </div>
      <div id="ld-mod-sel" class="ld-mod__sel" aria-live="polite"></div>
      <div class="ld-mod__actions">
        <button type="button" class="st-btn st-btn--secondary" id="ld-mod-open" aria-expanded="false" aria-controls="ld-mod-list-wrap">${esc(t("md.choose"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-mod-rescan">${esc(t("md.rescan"))}</button>
        <button type="button" class="st-btn st-btn--secondary" id="ld-mod-dirbtn">${esc(t("md.dir.insettings"))}</button>
      </div>
      <p class="muted small" id="ld-mod-defnote"></p>
      <div id="ld-mod-list-wrap" class="ld-mod__wrap" hidden>
        <fieldset class="ld-mlist" id="ld-mod-list"><legend class="sr-only">${esc(t("md.title"))}</legend></fieldset>
        <details class="st-collapse" id="ld-mod-bad"><summary><span id="ld-mod-bad-title"></span>${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
          <div class="st-collapse__body"><ul class="ld-mbad" id="ld-mod-bad-list"></ul></div></details>
      </div>
      <div class="ld-prep" id="ld-prep" hidden>
        <h4 class="ld-prep__title" id="ld-prep-title"></h4>
        <ol class="ld-steps" id="ld-prep-steps"></ol>
        <pre class="ld-log" id="ld-prep-log" aria-label="${esc(t("md.prep.log"))}"></pre>
        <div class="ld-buttons"><button type="button" class="st-btn st-btn--secondary" id="ld-prep-cancel">${esc(t("md.prep.cancel"))}</button></div>
      </div>
    </section>
    <section class="ld-dl" id="ld-dl" aria-label="${esc(t("dl.title"))}">
      <div class="ld-dl__job" id="ld-dl-job" hidden>
        <h4 class="ld-prep__title" id="ld-dl-job-title"></h4>
        <p class="ld-dl__file" id="ld-dl-job-file"></p>
        <div class="ld-dl__bar" id="ld-dl-bar" role="progressbar" aria-label="${esc(t("dl.bar"))}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span id="ld-dl-bar-fill"></span></div>
        <p class="ld-dl__nums" id="ld-dl-job-nums"></p>
        <p class="sr-only" id="ld-dl-live" role="status" aria-live="polite"></p>
        <p class="ld-why" id="ld-dl-job-msg"></p>
        <p class="ld-why" id="ld-dl-after" role="status"></p>
        <details class="st-collapse" id="ld-dl-files"><summary><span id="ld-dl-files-title"></span>${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
          <div class="st-collapse__body"><ol class="ld-steps" id="ld-dl-steps"></ol><pre class="ld-log" id="ld-dl-log" aria-label="${esc(t("dl.log"))}"></pre></div></details>
        <div class="ld-buttons"><button type="button" class="st-btn st-btn--secondary" id="ld-dl-cancel" hidden>${esc(t("dl.cancel"))}</button>
          <button type="button" class="st-btn st-btn--primary" id="ld-dl-prep" hidden>${icon("layers", "st-icon st-icon--sm")}${esc(t("md.prep"))}</button></div>
      </div>
      <div class="ld-err ld-dl__err" id="ld-dl-err" role="alert" hidden></div>
      <button type="button" class="st-btn st-btn--secondary ld-dl__open" id="ld-dl-open" aria-expanded="false" aria-controls="ld-dl-body">${icon("download", "st-icon st-icon--sm")}<span>${esc(t("dl.title"))}</span>${icon("chevron", "st-icon st-icon--sm st-chev")}</button>
      <div class="ld-dl__body" id="ld-dl-body" hidden>
        <p class="muted small ld-dl__intro">${esc(t("dl.sub"))} <span id="ld-dl-folder"></span></p>
        <div id="ld-dl-list"></div>
      </div>
    </section>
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
    <div class="ld-wiz-hint" id="ld-wiz-hint" hidden>
      <p>${esc(t("wz.hint"))}</p>
      <button type="button" class="st-btn st-btn--primary" id="ld-wiz-open2">${esc(t("wz.open"))}</button>
    </div>
  </div>
  <section class="st-card ld-wiz" id="ld-wiz" aria-labelledby="ld-wiz-title" hidden>
    <div class="ld-head"><h2 class="ld-title" id="ld-wiz-title" tabindex="-1">${esc(t("wz.title"))}</h2>
      <button type="button" class="st-btn st-btn--secondary" id="ld-wiz-close">${esc(t("wz.close"))}</button></div>
    <p class="muted">${esc(t("wz.intro"))}</p>
    <ol class="ld-wiz__steps">
      <li><h3 class="card-title">${esc(t("wz.s1"))}</h3>
        <dl class="facts" id="wz-hw"></dl>
        <fieldset class="ld-wiz__q"><legend id="wz-disp-q"></legend>
          <p class="muted small" id="wz-detect" role="status"></p>
          <div class="ld-wiz__radios" id="wz-disp">
            ${["primary", "secondary", "none"].map((v) => `<label class="ld-radio"><input type="radio" name="wz-disp" value="${v}"><span>${esc(t(`wz.d.${v}`))}</span></label>`).join("")}
          </div></fieldset></li>
      <li><h3 class="card-title">${esc(t("wz.s2"))}</h3>
        <div class="st-field"><label class="st-label" for="wz-share"><span>${esc(t("wz.share"))}</span><output id="wz-share-o"></output></label>
          <input class="st-input" id="wz-share" type="number" inputmode="numeric" min="10" max="50" step="1" aria-describedby="wz-share-h">
          <span class="muted small" id="wz-share-h">${esc(t("wz.share.h"))}</span></div>
        <div class="st-field"><label class="st-label" for="wz-vram"><span>${esc(t("vr.title"))}</span><output>GB</output></label>
          <input class="st-input" id="wz-vram" type="number" inputmode="decimal" min="0" max="64" step="0.25" aria-describedby="wz-vram-h">
          <span class="muted small" id="wz-vram-h"></span></div></li>
      <li><h3 class="card-title">${esc(t("wz.s3"))}</h3><p id="wz-model"></p><p class="muted small" id="wz-sampling"></p></li>
      <li><h3 class="card-title">${esc(t("wz.s4"))}</h3>
        <p class="ld-why" id="wz-fit" role="status" aria-live="polite"></p>
        <dl class="facts ld-safe-list" id="wz-values"></dl></li>
      <li><h3 class="card-title">${esc(t("wz.s5"))}</h3>
        <p class="muted small" id="wz-measure-h"></p>
        <div class="ld-buttons"><button type="button" class="st-btn st-btn--secondary" id="wz-measure">${esc(t("wz.measure"))}</button></div>
        <p class="ld-why" id="wz-measure-msg" role="status" aria-live="polite"></p>
        <div class="table-wrap" id="wz-results-wrap" hidden><table class="st-table"><thead><tr><th>spec</th><th class="num">${esc(t("wz.r.ctx"))}</th>
          <th class="num">${esc(t("wz.r.plain"))}</th><th class="num">${esc(t("wz.r.reason"))}</th><th class="num">${esc(t("wz.r.hit"))}</th><th class="num">${esc(t("wz.r.commit"))}</th></tr></thead>
          <tbody id="wz-results"></tbody></table></div></li>
      <li><h3 class="card-title">${esc(t("wz.s6"))}</h3>
        <div class="ld-buttons"><button type="button" class="st-btn st-btn--primary" id="wz-save">${esc(t("wz.save"))}</button></div>
        <p class="ld-why" id="wz-saved" role="status" aria-live="polite"></p></li>
    </ol>
  </section>
  <div class="ld-grid">
    <form class="ld-form" id="ld-form" novalidate>
      <fieldset class="st-card ld-vram" aria-describedby="ld-vram-live"><legend>${esc(t("vr.title"))}</legend>
        <p class="muted small ld-hint">${esc(t("vr.hint"))}</p>
        <div class="ld-vram__ctl">
          <input class="st-slider ld-vram__slider" type="range" id="ld-vram_slider" min="0.5" max="16" step="0.25" aria-label="${esc(t("vr.title"))}">
          <label class="ld-vram__num"><input class="st-input" id="ld-vram_gb" type="number" inputmode="decimal" min="0" max="64" step="0.25" aria-label="${esc(t("vr.gb"))}"><span>GB</span></label>
        </div>
        <input type="hidden" id="ld-vram_reserve_mib">
        <dl class="ld-vram__live" id="ld-vram-live" aria-live="polite"></dl>
        <ul class="ld-issues" id="ld-vram-warn"></ul>
        <p class="muted small" id="ld-gpu-procs"></p>
      </fieldset>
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
          <button type="button" class="st-btn st-btn--secondary" id="ld-md" hidden>${esc(t("wz.restore"))}</button>
          <button type="button" class="st-btn st-btn--secondary" id="ld-wiz-open">${icon("gauge", "st-icon st-icon--sm")}${esc(t("wz.open"))}</button>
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
  initDownloads();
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
  // the VRAM left free: the slider and the number are one value (GB), the hidden field holds the MiB the form sends
  $("ld-vram_slider").addEventListener("input", () => setVram(Number($("ld-vram_slider").value), "slider"));
  $("ld-vram_gb").addEventListener("input", () => setVram(Number($("ld-vram_gb").value), "num"));
  // the models folder and the model
  $("ld-dir-save").onclick = () => saveDir($("ld-dir").value, $("ld-dir-err"));
  $("ld-dir").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveDir($("ld-dir").value, $("ld-dir-err")); } });
  $("ld-mod-open").onclick = () => toggleModelList();
  $("ld-mod-rescan").onclick = () => modelsAction({action: "rescan"}, t("md.rescanned"));
  $("ld-mod-dirbtn").onclick = () => openSettings("set-dir");
  $("ld-dir-cancel").onclick = hideDirPrompt;
  $("ld-prep-cancel").onclick = () => modelsAction({action: "cancel"}, t("md.prep.cancelling"));
  // the native folder picker (the app only)
  $("ld-dir-browse").onclick = () => window.chrome.webview.postMessage({type: "pickFolder", initial: $("ld-dir").value.trim()});
  // the configuration wizard and "Machine Default"
  $("ld-md").onclick = restoreMachine;
  $("ld-wiz-open").onclick = () => openWizard();
  $("ld-wiz-open2").onclick = () => openWizard();
  $("ld-wiz-close").onclick = closeWizard;
  for (const r of document.querySelectorAll("input[name=wz-disp]")) r.onchange = () => { WZ.vramTouched = false; wizCompute(); };
  $("wz-share").addEventListener("change", () => wizCompute());
  $("wz-vram").addEventListener("input", () => { WZ.vramTouched = true; clearTimeout(WZ.timer); WZ.timer = setTimeout(wizCompute, 400); });
  $("wz-measure").onclick = wizMeasure;
  $("wz-save").onclick = wizSave;
}

// ------------------------------------------------------------------ the app (WebView2): its messages
if (IN_APP) {
  window.chrome.webview.addEventListener("message", (e) => {
    const m = e.data || {};
    if (m.type === "folder" && m.path) { $("ld-dir").value = m.path; saveDir(m.path, $("ld-dir-err")); }
    if (m.type === "pendingForm" && m.form) {          // back after a restart for another model: load the rest
      LD.pendingForm = m.form;
      if (LD.view) applyPending();
    }
  });
}
function applyPending() {
  const f = LD.pendingForm;
  LD.pendingForm = null;
  if (!f || !LD.view || (LD.view.saved.model || "").toLowerCase() !== (f.model || "").toLowerCase()) return;
  writeForm(f);
  toast("info", t("ld.restarted"), t("ld.restarted.sub"), 6000);
  applyForm(readForm(), $("ld-why"));
}

// ------------------------------------------------------------------ the configuration wizard
const WZ = {view: null, out: null, vramTouched: false, timer: null, poll: null, best: null, results: null};
function showWizard(on) {
  $("ld-wiz").hidden = !on;
  $("ld-topcard").hidden = on;
  for (const el of document.querySelectorAll("#loader-root .ld-grid")) el.hidden = on;
}
async function openWizard() {
  if (!LD.built) buildLoader();
  showWizard(true);
  $("ld-wiz-title").focus();
  $("wz-fit").textContent = t("wz.reading");
  try { WZ.view = await ldFetch("loader/wizard"); } catch (e) { toast("error", t("ld.failed"), e.message, 9000); closeWizard(); return; }
  const v = WZ.view, h = v.hardware, p = v.proposal, lay = h.layout;
  const gpu = h.gpu;
  const facts = [
    [t("wz.hw.ram"), h.ram_gb == null ? t("ld.unknown") : t("wz.hw.ram.v", {t: fmt(h.ram_gb, 0), a: fmt(h.ram_available_gb, 1)})],
    [t("wz.hw.commit"), h.commit_limit_gb == null ? t("ld.unknown") : t("wz.hw.commit.v", {l: fmt(h.commit_limit_gb, 1), u: fmt((h.commit_used_frac || 0) * 100, 0), pf: fmt(h.pagefile_gb, 1)})],
    [t("wz.hw.cpu"), h.cpu.p_cores ? t("wz.hw.cpu.hybrid", {p: h.cpu.p_cores, e: h.cpu.e_cores, w: h.cpu.pool_workers}) : t("wz.hw.cpu.plain", {n: h.cpu.physical || h.cpu.logical || "?"})],
    [t("wz.hw.gpu"), gpu ? `${gpu.name} · ${fmt((gpu.vram_total_mib || 0) / 1024, 0)} GB${gpu.cc ? ` · CC ${gpu.cc.join(".")}` : ""}${gpu.vram_free_mib != null ? ` · ${t("wz.hw.free", {g: fmt(gpu.vram_free_mib / 1024, 1)})}` : ""}` : t("wz.hw.nogpu")],
    [t("wz.hw.monitors"), lay.primary_adapter ? t("wz.hw.primary", {a: lay.primary_adapter}) : t("ld.unknown")],
  ];
  $("wz-hw").innerHTML = facts.map(([k, val]) => `<div><dt>${esc(k)}</dt><dd>${esc(val)}</dd></div>`).join("");
  $("wz-disp-q").textContent = t("wz.d.q", {g: (gpu && gpu.name) || "GPU"});
  $("wz-detect").textContent = [tr(lay.why), ...p.notes.map(tr)].join(" ");
  for (const r of document.querySelectorAll("input[name=wz-disp]")) r.checked = r.value === p.display;
  $("wz-share").value = Math.round(p.free_share * 100);
  $("wz-share").min = Math.round(p.free_share_min * 100);
  $("wz-share").max = Math.round(p.free_share_max * 100);
  $("wz-vram").value = Math.round((p.vram_reserve_mib / 1024) * 100) / 100;
  WZ.vramTouched = false;
  const rec = currentModelRec();
  const sampling = (rec ? rec.sampling : v.model.sampling) || {};
  $("wz-model").textContent = rec ? rec.name : v.model.name || modelLabel(LD.model) || t("md.pick");
  const s = Object.entries(sampling).map(([k, x]) => `${k} ${x}`).join(" · ");
  $("wz-sampling").textContent = s ? t("wz.sampling", {s}) : t("wz.sampling.none");
  WZ.best = null; WZ.results = null;
  $("wz-results-wrap").hidden = true;
  $("wz-measure-msg").textContent = "";
  $("wz-saved").textContent = "";
  const sameModel = !LD.model || (LD.view && (LD.view.saved.model || "").toLowerCase() === LD.model.toLowerCase());
  $("wz-measure").disabled = !p.measure_allowed || !sameModel;
  $("wz-measure-h").textContent = !p.measure_allowed ? t("wz.measure.commit", {u: fmt((h.commit_used_frac || 0) * 100, 0)}) :
    !sameModel ? t("wz.measure.model") : t("wz.measure.h");
  await wizCompute();
}
function closeWizard() { clearTimeout(WZ.poll); showWizard(false); }
function wizAnswers() {
  const d = (document.querySelector("input[name=wz-disp]:checked") || {}).value || "primary";
  return {display: d, free_share: Number($("wz-share").value) / 100,
          vram_reserve_mib: WZ.vramTouched ? Math.round(Number($("wz-vram").value) * 1024) : null,
          model: LD.model || "", port: Number($("ld-port").value) || undefined};
}
const WZ_ROWS = [["max_context", (f) => `${ctxLabel(f.max_context)} ${t("tokens")}`], ["kv", (f) => f.kv], ["prefill", (f) => f.prefill],
  ["mtp", (f) => (f.mtp ? `MTP · spec ${f.spec} · spec-min-p ${f.spec_min_p}` : t("ld.nomtp"))], ["expert_cache", null],
  ["vram_reserve_mib", (f) => `${fmt(f.vram_reserve_mib / 1024, 2)} GB`], ["ple_ram", (f) => f.ple_ram], ["pool_workers", (f) => (f.pool_workers || t("auto"))]];
async function wizCompute() {
  try {
    const out = await ldFetch("loader/wizard", {action: "compute", ...wizAnswers()});
    WZ.out = out;
    if (!WZ.vramTouched) $("wz-vram").value = Math.round((out.answers.vram_reserve_mib / 1024) * 100) / 100;
    $("wz-vram-h").textContent = tr(out.why.vram_reserve_mib);
    $("wz-share-o").textContent = `${fmt(out.answers.free_share * 100, 0)}%`;
    const f = out.form, pl = out.plan, sp = out.speed;
    $("wz-values").innerHTML = WZ_ROWS.map(([k, val]) => {
      const shown = k === "expert_cache" ? (pl.vram.free_mib == null ? "auto" : t("wz.experts", {g: gib(pl.vram.expert_cache_mib), n: fmt(pl.vram.expert_slots)})) : val(f);
      const w = out.why[k === "mtp" ? "spec" : k] || out.why[k];
      return `<div><dt>${esc(t(k === "vram_reserve_mib" ? "vr.title" : `ld.f.${k}`))}</dt><dd><strong>${esc(String(shown))}</strong>${w ? `<br><span class="muted small">${esc(tr(w))}</span>` : ""}</dd></div>`;
    }).join("") + `<div><dt>${esc(t("ld.speed"))}</dt><dd><strong>~${fmt(sp.decode || 0, 0)} tok/s</strong> · ${esc(t("ld.s.reason"))} ~${fmt(sp.decode_reasoning || 0, 0)} · ${esc(t("ld.s.prefill"))} ~${fmt(sp.prefill || 0, 0)}<br><span class="muted small">${esc(tr(sp.basis))}</span></dd></div>`;
    const fit = $("wz-fit");
    fit.textContent = pl.fits ? t("wz.fits", {v: gib(pl.vram.needed_mib), r: gib(pl.ram.needed_mib), c: gib(pl.commit.needed_mib)}) :
      t("ld.why.nofit", {p: pl.problems.map(tr).join(" · ")});
    fit.dataset.tone = pl.fits ? "ok" : "danger";
    $("wz-save").disabled = !pl.fits;
  } catch (e) {
    $("wz-fit").textContent = e.message;
    $("wz-fit").dataset.tone = "danger";
    $("wz-save").disabled = true;
  }
}
async function wizMeasure() {
  if (!WZ.out) return;
  const msgEl = $("wz-measure-msg");
  try {
    await ldFetch("loader/wizard", {action: "measure", form: WZ.out.form, free_share: wizAnswers().free_share});
  } catch (e) { msgEl.textContent = e.message; msgEl.dataset.tone = "danger"; return; }
  $("wz-measure").disabled = true;
  const poll = async () => {
    let job = null;
    try { job = (await ldFetch("loader/status")).wizard; } catch (e) { /* busy loading: ask again */ }
    if (job) {
      msgEl.textContent = tr(job.message) + (job.steps ? ` (${job.step || 0}/${job.steps})` : "");
      msgEl.dataset.tone = job.phase === "error" ? "danger" : "ok";
      renderResults(job);
      if (job.phase === "done" || job.phase === "error") {
        $("wz-measure").disabled = false;
        if (job.phase === "done") {
          WZ.best = job.best; WZ.results = job.results;
          if (job.note) msgEl.textContent += ` ${tr(job.note)}`;
          toast("success", t("wz.measured"), "", 5000);
        }
        loadHealth();
        return;
      }
    }
    WZ.poll = setTimeout(poll, 1500);
  };
  poll();
}
function renderResults(job) {
  const rs = job.results || [];
  $("wz-results-wrap").hidden = !rs.length;
  $("wz-results").innerHTML = rs.map((r) => `<tr${job.best && job.best.spec === r.spec && job.best.max_context === r.max_context ? ' class="is-best"' : ""}><td>${r.spec}</td>` +
    `<td class="num">${ctxLabel(r.max_context)}</td><td class="num">${r.decode_plain == null ? "–" : fmt(r.decode_plain, 1)}</td>` +
    `<td class="num">${r.decode_reasoning == null ? "–" : fmt(r.decode_reasoning, 1)}</td><td class="num">${r.hit_rate == null ? "–" : `${fmt(r.hit_rate * 100, 1)}%`}</td>` +
    `<td class="num">${r.commit_real_gib == null ? "–" : `${fmt(r.commit_real_gib, 1)} / ${fmt(r.commit_plan_gib, 1)}`}</td></tr>`).join("");
}
async function wizSave() {
  if (!WZ.out) return;
  const a = wizAnswers();
  const form = WZ.best ? WZ.best.form : WZ.out.form;
  try {
    const r = await ldFetch("loader/wizard", {action: "save", form, chat: WZ.out.chat, display: a.display, free_share: a.free_share,
                                              summary: WZ.out.summary, measured: !!WZ.best, results: WZ.results || undefined});
    $("wz-saved").textContent = t("wz.saved", {c: ctxLabel(form.max_context), v: fmt(form.vram_reserve_mib / 1024, 2), s: fmt(r.free_share * 100, 0)});
    $("wz-saved").dataset.tone = "ok";
    toast("success", t("wz.saved.t"), t("wz.saved.sub"), 7000);
    await loadProfiles();
    pickProfile(MACHINE_ID);
    if (typeof initChatSettings === "function") initChatSettings();   // the Chat follows the new default preset
  } catch (e) { $("wz-saved").textContent = e.message; $("wz-saved").dataset.tone = "danger"; }
}
function restoreMachine() {
  if (!LD.profiles.some((p) => p.id === MACHINE_ID)) return;
  pickProfile(MACHINE_ID);
  toast("info", t("wz.restored"), t("ld.safe.done.sub"), 5000);
}
function renderMachine() {
  const has = LD.profiles.some((p) => p.id === MACHINE_ID);
  $("ld-md").hidden = !has;
  $("ld-wiz-hint").hidden = has;
}

function setVram(gb, from) {
  if (!Number.isFinite(gb) || gb < 0) return;
  const mib = Math.round(gb * 1024);
  $("ld-vram_reserve_mib").value = String(mib);
  if (from !== "slider") $("ld-vram_slider").value = String(gb);
  if (from !== "num") $("ld-vram_gb").value = String(Math.round(gb * 100) / 100);
  onFormInput();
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
  $("ld-vram_gb").value = String(Math.round((f.vram_reserve_mib / 1024) * 100) / 100);
  $("ld-vram_slider").value = String(f.vram_reserve_mib / 1024);
  LD.model = f.model || LD.model || "";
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
    model: LD.model || "",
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
  $("ld-cmd").textContent = `pwsh -File Avvia-Strata.ps1 -server --config "${name}" --port ${Number($("ld-port").value) || 7232}`;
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
  const frac = (pl.basis && pl.basis.reserve_frac) || 0.15;    // the RAM and commit kept free (the wizard's share)
  const vParts = Object.entries(v.parts).concat([["experts", v.expert_cache_mib]]);
  $("ld-meters").innerHTML =
    meter("VRAM", v.total_mib, v.available_mib, v.reserve_mib, vParts, v.ok, t("ld.keep.vram", {g: gib(v.reserve_mib)})) +
    meter("RAM", r.total_mib, r.available_mib, r.total_mib ? r.total_mib * frac : 0, Object.entries(r.parts), r.ok, t("ld.keep.pct", {p: fmt(frac * 100, 0)})) +
    meter(t("ld.commit"), c.limit_mib, c.available_mib, c.limit_mib ? c.limit_mib * frac : 0, Object.entries(c.parts), c.ok, t("ld.keep.pct", {p: fmt(frac * 100, 0)}));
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
  renderVram(p);
  renderWhy();
  renderRunning();
}

// the VRAM left free, live: what it leaves to the experts, how many of the model's experts fit, the hit rate, the
// speeds and the commit (more VRAM free: less commit on Windows, a little slower)
function vramLive(p) {
  const pl = p.plan, sp = p.speed, v = pl.vram;
  const items = [
    [t("vr.experts"), v.free_mib == null ? t("ld.unknown") : `${gib(v.expert_cache_mib)} GiB`],
    [t("vr.slots"), p.experts_total ? t("vr.slots.of", {n: fmt(v.expert_slots), of: fmt(p.experts_total)}) : fmt(v.expert_slots)],
    [t("vr.hit"), `~${fmt(sp.hit_rate * 100, 1)}%`],
    [t("vr.speed"), sp.decode == null ? "–" : `~${fmt(sp.decode, 0)} tok/s · ${t("vr.prompt")} ~${fmt(sp.prefill || 0, 0)} tok/s`],
    [t("vr.ple"), pl.ple.kind === "off" ? t("vr.ple.off") : `${gib(pl.ple.mib)} GiB`],
    [t("vr.commit"), `${gib(pl.commit.needed_mib)} GiB`],
  ];
  return items.map(([k, val]) => `<div><dt>${esc(k)}</dt><dd>${esc(val)}</dd></div>`).join("");
}
function renderVram(p) {
  const v = p.plan.vram;
  if (v.total_mib) {
    const max = Math.max(1, Math.min(24, Math.floor(v.total_mib / 1024 / 2)));
    $("ld-vram_slider").max = String(max);
  }
  $("ld-vram-live").innerHTML = vramLive(p);
  const warn = (p.plan.warnings || []).filter((w) => w.kind === "reserve");
  $("ld-vram-warn").innerHTML = warn.map((w) => `<li class="ld-issue ld-issue--warning">${icon("warning", "st-icon st-icon--sm")}<span>${esc(tr(w))}</span></li>`).join("");
  const procs = p.gpu_processes || [];
  $("ld-gpu-procs").textContent = procs.length ? t("vr.procs", {list: procs.slice(0, 6).map((x) => x.mib ? `${x.name} (${fmt(x.mib)} MiB)` : x.name).join(", ")}) :
    p.gpu_processes === null ? t("vr.procs.unknown") : "";
}

function renderWhy() {
  const btn = $("ld-apply"), why = $("ld-why");
  const busy = LD.job && ["saving", "unloading", "loading", "calibrating"].includes(LD.job.phase);
  let reason = "";
  if (busy) reason = t("ld.why.busy");
  else if (LD.formError) reason = t("ld.why.form", {e: LD.formError});
  else if (LD.view && !LD.view.reloadable) reason = t("ld.why.replicas");
  else if (LD.pred && LD.pred.model_ready === false) reason = t("md.why.prepare", {n: LD.pred.model_rec.name});
  else if (LD.pred && !LD.pred.plan.fits) reason = t("ld.why.nofit", {p: LD.pred.plan.problems.map(tr).join(" · ")});
  btn.disabled = !!reason || !LD.pred;
  why.textContent = reason || (LD.pred ? (LD.pred.model_changed ? t("md.why.restart") : t("ld.why.ok")) : "");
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
      if (IN_APP && r.restart_needed && (r.changed || []).includes("model")) {
        // the server reads the model's tokenizer when it starts: the app restarts it, then sends this form back
        toast("info", t("ld.restarting"), t("ld.restarting.sub"), 8000);
        window.chrome.webview.postMessage({type: "restart", model: form.model, port: form.port, form});
        return;
      }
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

async function restoreSafe() {
  // "Valori sicuri": computed by the server for this PC now and the chosen model
  if (!LD.view) return;
  let form = LD.view.safe_defaults, why = LD.view.safe_why || {};
  try {
    const r = await ldFetch("loader/safe", {model: LD.model || ""});
    form = r.form; why = r.why;
  } catch (e) { toast("error", t("ld.p.failed"), e.message, 8000); return; }
  writeForm(form);
  renderModelSel();
  selectProfileOption("builtin:safe");
  const list = $("ld-safe-list");
  list.innerHTML = Object.entries(why).map(([k, w]) =>
    `<dt>${esc(k === "model" ? t("md.title") : k === "vram_reserve_mib" ? t("vr.title") : t(`ld.f.${k}`))}</dt><dd>${esc(tr(w))}</dd>`).join("");
  $("ld-safe-why").open = true;
  toast("info", t("ld.safe.done"), t("ld.safe.done.sub"), 5000);
  predict(readForm());
}

// ------------------------------------------------------------------ load profiles
function profileSummary(p) {
  const f = (p.data && p.data.form) || {}, s = (p.data && p.data.summary) || {};
  const bits = [modelLabel(f.model) || null, f.max_context ? ctxLabel(f.max_context) : null, f.kv, f.mtp ? `spec ${f.spec}` : t("ld.nomtp"),
                s.vram_gib ? `VRAM ~${fmt(s.vram_gib, 1)} GB` : null, s.decode ? `~${fmt(s.decode)} tok/s` : null,
                f.port && f.port !== 7232 ? `:${f.port}` : null];
  return bits.filter(Boolean).join(" · ");
}
function selectProfileOption(id) {
  LD.selected = id;
  const s = $("ld-profile");
  if (s && [...s.options].some((o) => o.value === id)) s.value = id;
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
  renderMachine();
  fillProfileSelect($("ld-profile"));
  selectProfileOption(LD.selected === null ? "" : LD.selected);
  renderRunning();
}
function pickProfile(id) {
  const p = LD.profiles.find((x) => x.id === id);
  if (p) writeForm({...LD.view.saved, ...p.data.form, mtp_path: p.data.form.mtp_path || LD.mtpPath});
  renderModelSel();
  if (LD.models) renderModels(LD.models);
  selectProfileOption(id);
  predict(readForm());
}
async function profileAction(body, ok) {
  try {
    const r = await ldFetch("loader/profiles", body);
    LD.profiles = r.items; LD.defaultId = r.default;
    renderMachine();
    fillProfileSelect($("ld-profile"));
    toast("success", ok, "", 3000);
    return r;
  } catch (e) { toast("error", t("ld.p.failed"), e.message, 8000); return null; }
}
async function saveProfile() {
  const cur = LD.profiles.find((x) => x.id === LD.selected);
  const name = prompt(t("ld.p.name"), cur && !cur.builtin ? cur.name : "");
  if (!name) return;
  const pl = LD.pred && LD.pred.plan, sp = LD.pred && LD.pred.speed;
  const summary = pl ? {vram_gib: Math.round(((pl.vram.needed_mib || 0) / 1024) * 10) / 10, decode: sp && sp.decode, fits: pl.fits,
                        model_name: modelLabel(LD.model)} : {};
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

// ------------------------------------------------------------------ the models folder and the model
const modelLabel = (p) => (p ? String(p).split(/[\\/]/).pop().replace(/-\d{5}-of-\d{5}\.gguf$/i, "").replace(/\.gguf$/i, "") : "");
const STATUS = {ready: ["st-badge--generating", "md.s.ready"], prepare: ["st-badge--queued", "md.s.prepare"],
                setup: ["st-badge--reading", "md.s.setup"], incompatible: ["", "md.s.bad"]};
const badge = (s, label) => `<span class="st-badge ${STATUS[s][0]}">${esc(tr(label) || t(STATUS[s][1]))}</span>`;
const LOADABLE = (r) => r.status === "ready" || r.status === "prepare";     // "setup" runs from setup / Avvia, not from the Loader
const isAbs = (p) => /^([A-Za-z]:[\\/]|\\\\|\/|~)/.test(p.trim().replace(/^"|"$/g, ""));

function modelMeta(r) {
  return [r.publisher, r.quant + (r.experts_quant ? ` (${t("md.experts")} ${r.experts_quant})` : ""),
          r.size_gb ? `${fmt(r.size_gb, 1)} GB` : null, r.shards > 1 ? t("md.shards", {n: r.shards}) : null, r.arch,
          r.license ? t("md.license", {l: r.license}) : null].filter(Boolean).join(" · ");
}
function modelExtra(r) {
  const out = [];
  if (r.pack) out.push(`${t("md.pack")}: ${r.pack}`);
  if (r.mtp) out.push(`${t("md.mtp")}: ${r.mtp}`);
  if (r.ple) out.push(t("md.ple", {s: r.ple.shard, t: r.ple.type, g: fmt(r.ple.gib, 1)}));
  if (r.drafter) out.push(`${t("md.drafter")}: ${modelLabel(r.drafter)}`);
  for (const p of r.projectors || []) out.push(`${t("md.projector")}: ${p.split(/[\\/]/).pop()}`);
  return out;
}
const tipId = (r) => `ld-tip-${String(r.id).replace(/[^\w-]/g, "_")}`;
function infoBtn(r, tip) {                                 // the (i) button of a model that is in the catalog
  return `<button type="button" class="ld-info" data-tip="${esc(r.id)}" aria-expanded="${LD.dl.tip.has(r.id)}" aria-controls="${tipId(r)}" aria-label="${esc(t("md.info"))}" title="${esc(tip)}">${icon("info", "st-icon")}</button>`;
}
function modelCard(r) {
  const tip = infoTip(r);
  const checked = LD.model && r.id.toLowerCase() === LD.model.toLowerCase();
  const tags = [r.current ? t("md.current") : null, LD.models && LD.models.default_model && r.id.toLowerCase() === LD.models.default_model.toLowerCase() ? t("md.isdefault") : null].filter(Boolean);
  const why = r.reason ? tr(r.reason) : (r.notes || []).map(tr).join(" · ");
  const body = `<span class="ld-mcard__body"><span class="ld-mcard__top"><strong class="ld-mcard__name">${esc(r.name)}</strong>${badge(r.status, r.status_label)}</span>
        <span class="ld-mcard__meta">${esc(modelMeta(r))}</span>
        ${tags.length ? `<span class="ld-mcard__tags">${tags.map((x) => `<span class="ld-tag">${esc(x)}</span>`).join("")}</span>` : ""}
        ${why ? `<span class="ld-mcard__why">${esc(why)}</span>` : ""}
        ${r.status === "setup" ? `<span class="ld-mcard__why">${esc(t("md.setup.how"))}</span>` : ""}</span>`;
  return `<div class="ld-mcard${tip ? " has-info" : ""}" data-status="${r.status}">
    ${LOADABLE(r) ? `<label class="ld-mcard__pick"><input type="radio" name="ld-model" value="${esc(r.id)}"${checked ? " checked" : ""}>${body}</label>` : `<div class="ld-mcard__static">${body}</div>`}
    ${tip ? infoBtn(r, tip) : ""}
    ${tip ? `<p class="ld-mcard__tip" id="${tipId(r)}"${LD.dl.tip.has(r.id) ? "" : " hidden"}>${esc(tip)}</p>` : ""}
    ${r.status === "prepare" ? `<button type="button" class="st-btn st-btn--secondary ld-mcard__prep" data-prep="${esc(r.id)}">${icon("layers", "st-icon st-icon--sm")}${esc(t("md.prep"))}</button>` : ""}
  </div>`;
}
function renderModels(m) {
  if (!m) return;
  LD.models = m;
  const unset = !m.dir_set || !m.dir_ok;
  if (unset) showDirPrompt(false);
  else if (!LD.dirManual) hideDirPrompt();
  $("ld-mod-dir").textContent = m.dir ? t("md.in", {d: m.dir}) : "";
  const good = (m.models || []).filter((r) => r.status !== "incompatible");       // ready, to prepare, runs with setup
  const bad = [...(m.models || []).filter((r) => r.status === "incompatible"), ...(m.others || []).filter((o) => !o.attached)];
  $("ld-mod-list").innerHTML = `<legend class="sr-only">${esc(t("md.title"))}</legend>` +
    (good.length ? good.map(modelCard).join("") : `<p class="muted">${esc(t("md.none"))}</p>`);
  $("ld-mod-bad-title").textContent = t("md.bad", {n: bad.length});
  $("ld-mod-bad").hidden = !bad.length;
  $("ld-mod-bad-list").innerHTML = bad.map((r) => `<li><strong>${esc(r.name || r.file)}</strong>` +
    `<span class="muted small">${esc(r.kind && r.kind !== "model" ? r.file : modelMeta(r))}</span>` +
    `<span class="ld-mbad__why">${esc(tr(r.reason))}</span></li>`).join("");
  for (const inp of $("ld-mod-list").querySelectorAll("input[name=ld-model]")) inp.onchange = () => selectModel(inp.value);
  for (const b of $("ld-mod-list").querySelectorAll("[data-prep]")) b.onclick = () => prepareModel(b.dataset.prep);
  for (const b of $("ld-mod-list").querySelectorAll("[data-tip]")) b.onclick = () => {
    const p = $(b.getAttribute("aria-controls")), open = p.hidden;
    p.hidden = !open;
    b.setAttribute("aria-expanded", String(open));
    if (open) LD.dl.tip.add(b.dataset.tip); else LD.dl.tip.delete(b.dataset.tip);
  };
  if (!LD.dl.cat && !LD.dl.loading && !LD.dl.catErr && good.some((r) => r.catalog)) dlLoadCatalog();   // for the (i) notes
  renderModelSel();
  renderPrep(m.job);
  if (LD.dl.job && LD.dl.job.phase === "done") dlRenderJob(LD.dl.job);
  if (m.job && m.job.phase === "running") pollPrep();
  if ($("set-dir")) {                                   // About > Settings: the same folder
    if (document.activeElement !== $("set-dir")) $("set-dir").value = m.dir || "";
    $("set-dir-err").textContent = m.dir_set && m.dir_error ? tr(m.dir_error) : "";
    $("set-dir-sugg").innerHTML = (m.suggestions || []).map((s) => `<button type="button" class="chip-btn ld-sugg" data-dir="${esc(s.path)}">${esc(s.path)}</button>`).join("");
    for (const b of $("set-dir-sugg").querySelectorAll("[data-dir]")) b.onclick = () => { $("set-dir").value = b.dataset.dir; };
    $("set-defmodel").textContent = m.default_model ? t("md.defis", {n: modelLabel(m.default_model)}) : t("md.defnone");
    const sel = $("set-defmodel-sel"), dm = (m.default_model || "").toLowerCase();
    const ready = (m.models || []).filter(LOADABLE);
    const known = !dm || ready.some((r) => r.id.toLowerCase() === dm);
    sel.innerHTML = (dm ? "" : `<option value="">${esc(t("set.defmodel.none"))}</option>`) +
      (known ? "" : `<option value="${esc(m.default_model)}">${esc(modelLabel(m.default_model))}</option>`) +
      ready.map((r) => `<option value="${esc(r.id)}">${esc(r.name)}${r.status === "prepare" ? ` (${esc(t("md.s.prepare"))})` : ""}</option>`).join("");
    sel.value = dm ? ((ready.find((r) => r.id.toLowerCase() === dm) || {}).id || m.default_model) : "";
  }
}
function currentModelRec() {
  const ms = (LD.models && LD.models.models) || [];
  return ms.find((r) => LD.model && r.id.toLowerCase() === LD.model.toLowerCase()) || null;
}
function renderModelSel() {
  const r = currentModelRec();
  const box = $("ld-mod-sel");
  if (!box) return;
  if (!r) {
    box.innerHTML = LD.model ? `<p class="ld-mod__none"><strong>${esc(modelLabel(LD.model))}</strong> <span class="muted small">${esc(t("md.notinfolder"))}</span></p>` :
      `<p class="muted">${esc(t("md.pick"))}</p>`;
  } else {
    const extra = modelExtra(r), tip = infoTip(r);
    box.innerHTML = `<div class="ld-mod__cur" data-status="${r.status}"><div class="ld-mcard__top"><strong class="ld-mcard__name">${esc(r.name)}</strong>${badge(r.status, r.status_label)}</div>
      <span class="ld-mcard__meta">${esc(modelMeta(r))}</span>
      ${tip ? `<span class="ld-mod__tip">${esc(tip)}</span>` : ""}
      ${r.status === "setup" ? `<span class="ld-mcard__why">${esc(t("md.setup.how"))}</span>` : ""}
      ${r.reason ? `<span class="ld-mcard__why">${esc(tr(r.reason))}</span>` : ""}
      ${extra.length ? `<ul class="ld-mod__facts">${extra.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      ${r.status === "prepare" ? `<button type="button" class="st-btn st-btn--primary" data-prep="${esc(r.id)}">${esc(t("md.prep"))}</button>` : ""}</div>`;
    for (const b of box.querySelectorAll("[data-prep]")) b.onclick = () => prepareModel(b.dataset.prep);
  }
  const dm = LD.models && LD.models.default_model;
  $("ld-mod-defnote").textContent = dm ? t("md.defis", {n: modelLabel(dm)}) : t("md.defnone");
}
function toggleModelList(open) {
  const w = $("ld-mod-list-wrap"), b = $("ld-mod-open");
  const show = open === undefined ? w.hidden : open;
  w.hidden = !show;
  b.setAttribute("aria-expanded", String(show));
  if (show) { const c = w.querySelector("input:checked") || w.querySelector("input"); if (c) c.focus(); }
}
function selectModel(id) {
  LD.model = id;
  renderModelSel();
  selectProfileOption("");
  predict(readForm());
}
function showDirPrompt(manual) {
  LD.dirManual = !!manual;
  const m = LD.models || {};
  $("ld-dirprompt").hidden = false;
  $("ld-topcard").hidden = !manual;
  for (const el of document.querySelectorAll("#loader-root .ld-grid")) el.hidden = !manual;
  if (!$("ld-dir").value) $("ld-dir").value = m.dir || "";
  $("ld-dir-err").textContent = m.dir_error ? tr(m.dir_error) : "";
  $("ld-dir-sugg").innerHTML = (m.suggestions || []).map((s) => `<button type="button" class="chip-btn ld-sugg" data-dir="${esc(s.path)}">${esc(s.path)}</button>`).join("");
  for (const b of $("ld-dir-sugg").querySelectorAll("[data-dir]")) b.onclick = () => { $("ld-dir").value = b.dataset.dir; $("ld-dir").focus(); };
  $("ld-dir-cancel").hidden = !manual;
  if (manual) $("ld-dir").focus();
}
function hideDirPrompt() {
  LD.dirManual = false;
  $("ld-dirprompt").hidden = true;
  $("ld-topcard").hidden = false;
  for (const el of document.querySelectorAll("#loader-root .ld-grid")) el.hidden = false;
}
async function saveDir(path, errEl) {
  errEl.textContent = "";
  if (!path || !path.trim()) { errEl.textContent = t("md.dir.empty"); return false; }
  if (!isAbs(path)) { errEl.textContent = t("md.dir.abs"); return false; }
  try {
    const r = await ldFetch("loader/models", {action: "set_dir", path: path.trim()});
    toast("success", t("md.dir.saved"), r.dir, 4000);
    LD.dirManual = false;
    renderModels(r);
    if (!LD.model) { const first = (r.models || []).find((x) => x.status === "ready"); if (first) LD.model = first.id; }
    loadLoader();
    return true;
  } catch (e) { errEl.textContent = e.message; return false; }
}
async function modelsAction(body, ok) {
  try {
    const r = await ldFetch("loader/models", body);
    if (r.models) renderModels(r);
    if (ok) toast("success", ok, "", 3000);
    return r;
  } catch (e) { toast("error", t("ld.p.failed"), e.message, 9000); return null; }
}
async function setDefaultModel(id) {
  const r = ((LD.models && LD.models.models) || []).find((x) => x.id === id);
  if (r) await modelsAction({action: "set_default_model", id: r.id}, t("md.default.done", {n: r.name}));
}
async function prepareModel(id) {
  const r = ((LD.models && LD.models.models) || []).find((x) => x.id === id);
  if (!r || !confirm(t("md.prep.confirm", {n: r.name, s: (r.steps || []).map((s) => t(`md.step.${s}`)).join(", ")}))) return;
  try {
    await ldFetch("loader/models", {action: "prepare", id});
    toast("info", t("md.prep.started"), r.name, 4000);
    pollPrep();
  } catch (e) { toast("error", t("md.prep.refused"), e.message, 12000); }
}
function renderPrep(job) {
  const box = $("ld-prep");
  if (!box) return;
  if (!job || job.phase === "idle") { box.hidden = true; return; }
  box.hidden = false;
  $("ld-prep-title").textContent = t(`md.prep.${job.phase}`, {n: job.name || ""}) + (job.dry ? ` (${t("md.prep.dry")})` : "");
  $("ld-prep-steps").innerHTML = (job.steps || []).map((s) =>
    `<li data-state="${s.state}"${s.state === "now" ? ' aria-current="step"' : ""}>${icon(s.state === "done" ? "check" : s.state === "error" ? "error" : "info", "st-icon st-icon--sm")}${esc(tr(s.label))}</li>`).join("");
  $("ld-prep-log").textContent = [tr(job.message), ...(job.log || []).slice(-30)].filter(Boolean).join("\n");
  $("ld-prep-cancel").hidden = job.phase !== "running";
}
async function pollPrep() {
  clearTimeout(LD.prepPoll);
  try {
    const s = await ldFetch("loader/models/job");
    renderPrep(s.job);
    if (s.job.phase !== "running") {
      if (s.job.phase === "done") toast("success", t("md.prep.done", {n: s.job.name}), "", 6000);
      else if (s.job.phase === "error") toast("error", t("md.prep.error", {n: s.job.name}), tr(s.job.message), 12000);
      const m = await ldFetch("loader/models");
      renderModels(m);
      return;
    }
  } catch (e) { /* ask again */ }
  LD.prepPoll = setTimeout(pollPrep, 1000);
}

// ------------------------------------------------------------------ the model catalog: "Download models"
// GET loader/catalog (serve/model_catalog.py: the curated models, their sizes, what is on the disk, whether a size fits
// this PC), POST loader/download {action: start | cancel} and GET loader/download (the one download job: it lives on
// the server, so a reload shows it again).  The card is collapsed until asked for; the info buttons of the model
// picker use the same catalog (a scanned file carries `catalog: {id, variant}`).
LD.dl = {open: false, cat: null, catErr: null, loading: false, sel: {}, det: {}, grp: {}, job: null, poll: null, tries: 0, tip: new Set()};
const DL_ORDER = ["qwen4exp", "qwen35moe"];
const DL_FIT = {fits: ["st-badge--generating", "check"], tight: ["st-badge--queued", "warning"], too_big: ["st-badge--error", "error"],
                unknown: ["", "info"]};
const DL_STATE = {done: ["st-badge--generating", "check"], partial: ["st-badge--queued", "download"], none: ["", "disk"]};
const dlBytes = (b) => (b >= 1e9 ? `${fmt(b / 1e9, 1)} GB` : b >= 1e6 ? `${fmt(b / 1e6, 0)} MB` : `${fmt(b / 1e3, 0)} KB`);
const dlGB = (b) => fmt(b / 1e9, 1);
function dlDur(s) {
  s = Math.max(1, Math.round(s));
  if (s < 90) return t("dl.dur.s", {n: s});
  if (s < 5400) return t("dl.dur.m", {n: Math.round(s / 60)});
  return t("dl.dur.h", {h: Math.floor(s / 3600), m: String(Math.round((s % 3600) / 60)).padStart(2, "0")});
}
const dlEntry = (id) => ((LD.dl.cat && LD.dl.cat.entries) || []).find((e) => e.id === id) || null;
function dlVariant(e) {
  const vs = e.variants || [];
  return vs.find((v) => v.id === LD.dl.sel[e.id]) || vs[0] || null;
}
const dlRunning = () => !!(LD.dl.job && LD.dl.job.phase === "running");
function dlState(v) {                         // done | partial | none (what is on the disk, not counting the runtime the engine already has)
  const l = v.local || {};
  if (l.complete) return "done";
  const have = (l.files || []).reduce((a, f) => a + (f.already_in_engine ? 0 : f.bytes || 0), 0);
  return have > 0 ? "partial" : "none";
}
function dlWhy(e, v) {                        // why Download is off, or ""
  const c = LD.dl.cat;
  if (dlState(v) === "done") return t("dl.why.done");
  if (!v.available) return tr(v.unavailable_reason) || t("dl.why.unavailable");
  if (!c.models_dir_set) return t("dl.why.nodir");
  if (dlRunning()) return t(LD.dl.job.id === e.id && LD.dl.job.variant === v.id ? "dl.why.this" : "dl.why.busy");
  return "";
}
const dlBadge = (cls, ic, text) => `<span class="st-badge dl-badge ${cls}">${icon(ic, "st-icon st-icon--sm")}${esc(text)}</span>`;
const dlLink = (u, label) => (/^https:\/\//.test(u || "") ? `<a class="dl-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>` : esc(label));

function dlDetailsHtml(e, v) {
  const ram = v.ram || {};
  const ramTxt = [ram.gb ? t("dl.ram", {g: ram.gb}) : null,
                  ram.min_gb ? t("dl.ram.min", {m: ram.min_gb}) + (ram.min_vram_gb ? t("dl.ram.vram", {v: ram.min_vram_gb}) : "") : null].filter(Boolean).join(" · ");
  const l = v.local || {};
  const files = (l.files || []).map((f) => `<li><span class="dl-file__name">${esc(f.name)}</span>
      <span class="muted">${esc(t(`dl.role.${f.role}`))} · ${esc(dlBytes(f.size))} · ${esc(f.already_in_engine ? t("dl.fs.engine") : t(`dl.fs.${f.state}`))}</span></li>`).join("");
  return `<details class="st-collapse dl-details" data-dl-det="${esc(e.id)}"${LD.dl.det[e.id] ? " open" : ""}>
    <summary data-dlk="d:${esc(e.id)}">${esc(t("dl.details"))}${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
    <div class="st-collapse__body dl-details__body">
      <h6>${esc(t("dl.d.model"))}</h6><p>${esc(tr(e.about))}</p>
      <h6>${esc(t("dl.d.size", {q: v.quant}))}</h6><p>${esc(tr(v.about))}</p>
      <dl class="dl-facts">
        <dt>${esc(t("dl.d.compat"))}</dt><dd>${esc(t(v.tested === "run" ? "dl.c.run" : "dl.c.header"))}</dd>
        ${ramTxt ? `<dt>${esc(t("dl.d.ram"))}</dt><dd>${esc(ramTxt)}${ram.source ? `<br><span class="muted">${esc(t("dl.ram.src", {s: tr(ram.source)}))}</span>` : ""}</dd>` : ""}
        <dt>${esc(t("dl.d.lic"))}</dt><dd>${[["repo", "dl.lic.repo"], ["base", "dl.lic.base"]].filter(([k]) => (e.licenses || {})[k])
            .map(([k, key]) => `<span class="dl-lic">${esc(t(key))}: ${dlLink(e.licenses[k].url, e.licenses[k].label)}</span>`).join("")}</dd>
        <dt>${esc(t("dl.d.repo"))}</dt><dd>${dlLink(e.url, e.repo)}${e.by ? ` <span class="muted">· ${esc(e.by)}</span>` : ""}</dd>
        <dt>${esc(t("dl.d.files"))}</dt><dd><span>${esc(t("dl.d.total", {a: dlBytes((l.files || []).reduce((s, f) => s + (f.already_in_engine ? 0 : f.bytes || 0), 0)), b: dlBytes(v.total_bytes)}))}</span>
          <ul class="dl-files">${files}</ul>${l.dir ? `<span class="muted dl-dir">${esc(t("dl.d.where", {d: l.dir}))}</span>` : ""}</dd>
      </dl>
    </div></details>`;
}
function dlEntryHtml(e) {
  const id = esc(e.id), v = dlVariant(e);
  const badges = (e.gated ? dlBadge("", "info", t("dl.gated")) : "") + (e.kind === "uncensored" ? dlBadge("", "info", t("dl.unc")) : "") +
                 (e.setup_only ? dlBadge("st-badge--reading", "info", t("dl.setuponly")) : "");
  const head = `<div class="dl-model__top"><h5 class="dl-model__name">${esc(tr(e.title))}</h5>${badges ? `<span class="dl-model__badges">${badges}</span>` : ""}</div>
    <p class="dl-model__tip">${esc(tr(e.tip))}</p>`;
  if (e.setup_only || !v) {
    const so = e.setup_only || {};
    return `<article class="dl-model" data-dl-entry="${id}">${head}
      <p class="dl-model__how">${esc(tr(e.unavailable_reason) || t("dl.setup.how"))}</p>
      ${so.command ? `<p class="dl-model__cmd"><span class="muted">${esc(t("dl.setup.cmd"))}</span> <code>${esc(so.command)}</code></p>` : ""}
      ${e.url ? `<p class="dl-model__how">${dlLink(e.url, e.repo || e.url)}</p>` : ""}</article>`;
  }
  const chips = e.variants.map((x) => {
    const st = dlState(x);
    const mark = st === "none" ? "" : `<span class="dl-chip__mark">${icon(DL_STATE[st][1], "st-icon st-icon--sm")}<span class="sr-only">${esc(t(`dl.b.${st}`))}</span></span>`;
    return `<label class="dl-chip"><input type="radio" name="dl-v-${id}" value="${esc(x.id)}" data-dlk="v:${id}:${esc(x.id)}"${x.id === v.id ? " checked" : ""}>
      <span class="dl-chip__box"><span class="dl-chip__q">${esc(x.quant)}</span><span class="dl-chip__s">${esc(dlGB(x.total_bytes))} GB</span>${mark}</span></label>`;
  }).join("");
  const st = dlState(v), fit = (v.fits || {}).status || "unknown";
  const partBytes = (v.local.files || []).reduce((a, f) => a + (f.already_in_engine ? 0 : f.bytes || 0), 0);
  const why = dlWhy(e, v);
  const label = `${t(st === "partial" ? "dl.btn.resume" : "dl.btn")} ${tr(e.title)} ${v.quant}`;
  return `<article class="dl-model" data-dl-entry="${id}">${head}
    <fieldset class="dl-variants"><legend class="dl-legend">${esc(t("dl.sizes"))}</legend><div class="dl-chips">${chips}</div></fieldset>
    <div class="dl-sel"><div class="dl-sel__badges">${dlBadge(DL_STATE[st][0], DL_STATE[st][1], t(`dl.b.${st}`))}${dlBadge(DL_FIT[fit][0], DL_FIT[fit][1], t(`dl.f.${fit}`))}</div>
      ${st === "partial" ? `<p class="dl-sel__note">${esc(t("dl.partial", {a: dlBytes(partBytes), b: dlBytes(v.total_bytes)}))}</p>` : ""}
      <p class="dl-sel__note muted">${esc(tr((v.fits || {}).reason))}</p></div>
    ${dlDetailsHtml(e, v)}
    <div class="dl-actions"><button type="button" class="st-btn st-btn--primary" data-dl-start="${id}" data-dlk="b:${id}" aria-label="${esc(label)}" aria-describedby="dl-why-${id}"${why ? " disabled" : ""}>${icon("download", "st-icon st-icon--sm")}${esc(t(st === "partial" ? "dl.btn.resume" : "dl.btn"))}</button>
      <p class="dl-why" id="dl-why-${id}">${esc(why)}</p></div></article>`;
}
function renderDlList() {
  const box = $("ld-dl-list");
  if (!box) return;
  const c = LD.dl.cat;
  if (!c) {
    box.innerHTML = LD.dl.catErr ? `<p class="ld-err" role="alert">${esc(t("dl.loadfail", {e: LD.dl.catErr}))}</p>
      <button type="button" class="st-btn st-btn--secondary" id="ld-dl-retry">${esc(t("dl.retry"))}</button>` : `<p class="muted" role="status">${esc(t("dl.loading"))}</p>`;
    if ($("ld-dl-retry")) $("ld-dl-retry").onclick = () => dlLoadCatalog(true);
    return;
  }
  $("ld-dl-folder").textContent = c.models_dir_set
    ? (c.pc && c.pc.disk_free_gb != null ? t("dl.folder", {d: c.models_dir, g: fmt(c.pc.disk_free_gb, 0)}) : t("dl.folder.nofree", {d: c.models_dir}))
    : t("dl.folder.unset");
  const keep = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.dlk : null;
  const groups = {};
  for (const e of c.entries || []) (groups[DL_ORDER.includes(e.arch) ? e.arch : "other"] ||= []).push(e);
  box.innerHTML = [...DL_ORDER, "other"].filter((g) => groups[g]).map((g) =>
    `<details class="dl-group" data-dl-grp="${g}"${LD.dl.grp[g] === false ? "" : " open"}>
      <summary class="dl-group__sum" data-dlk="g:${g}"><h4 class="dl-group__title">${esc(t(`dl.g.${g}`))}</h4><span class="muted small">${esc(t(groups[g].length === 1 ? "dl.g.count1" : "dl.g.count", {n: groups[g].length}))}</span>${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>
      <div class="dl-group__list">${groups[g].map(dlEntryHtml).join("")}</div></details>`).join("");
  for (const d of box.querySelectorAll("[data-dl-grp]")) d.ontoggle = () => { LD.dl.grp[d.dataset.dlGrp] = d.open; };
  for (const d of box.querySelectorAll("[data-dl-det]")) d.ontoggle = () => { LD.dl.det[d.dataset.dlDet] = d.open; };
  for (const r of box.querySelectorAll(".dl-chip input")) r.onchange = () => {
    LD.dl.sel[r.name.slice(5)] = r.value;
    renderDlList();
  };
  for (const b of box.querySelectorAll("[data-dl-start]")) b.onclick = () => dlStart(b.dataset.dlStart);
  if (keep) { const el = box.querySelector(`[data-dlk="${CSS.escape(keep)}"]`); if (el) el.focus({preventScroll: true}); }
}
async function dlLoadCatalog(force) {
  if (LD.dl.loading || (LD.dl.cat && !force)) return;
  LD.dl.loading = true; LD.dl.catErr = null;
  if (!LD.dl.cat) renderDlList();
  try { LD.dl.cat = await ldFetch("loader/catalog"); } catch (e) { LD.dl.catErr = e.message; }
  LD.dl.loading = false;
  renderDlList();
  if (LD.models) renderModels(LD.models);               // the info buttons of the picker need the catalog
}
function toggleDl(open) {
  const w = $("ld-dl-body"), b = $("ld-dl-open");
  LD.dl.open = open === undefined ? w.hidden : open;
  w.hidden = !LD.dl.open;
  b.setAttribute("aria-expanded", String(LD.dl.open));
  if (LD.dl.open) { renderDlList(); dlLoadCatalog(true); }          // the disk may have changed since the last time
}
function showDlErr(err) {
  const box = $("ld-dl-err");
  if (!err) { box.hidden = true; box.innerHTML = ""; return; }
  const problems = (err.body && err.body.problems) || [];
  box.innerHTML = `<strong>${esc(t("dl.err.start"))}</strong> ${esc(problems.length ? "" : err.message)}` +
    (problems.length ? `<ul>${problems.map((p) => `<li>${esc(tr(p))}</li>`).join("")}</ul>` : "");
  box.hidden = false;
  box.scrollIntoView({block: "nearest"});
}
async function dlStart(id) {
  const e = dlEntry(id), v = e && dlVariant(e);
  if (!v) return;
  showDlErr(null);
  if (!confirm(t("dl.confirm", {n: tr(e.title), q: v.quant, s: dlGB(v.total_bytes), d: (LD.dl.cat.models_dir || "")}))) return;
  LD.dl.tries = 6;                                       // the first answers may still say "idle"
  dlApplyJob({phase: "running", starting: true, id: e.id, variant: v.id, name: `${tr(e.title)} ${v.quant}`});
  $("ld-dl-job").scrollIntoView({block: "nearest"});             // the progress is above the list
  try { await ldFetch("loader/download", {action: "start", id, variant: v.id}); } catch (err) {
    LD.dl.tries = 0;
    showDlErr(err);
    await dlRefreshJob();
    return;
  }
  pollDl();
}
async function dlCancel() {
  $("ld-dl-cancel").disabled = true;
  $("ld-dl-job-file").textContent = t("dl.cancelling");
  try { await ldFetch("loader/download", {action: "cancel"}); } catch (err) { showDlErr(err); }
  pollDl();
}
async function dlRefreshJob(again = true) {
  try {
    const s = await ldFetch("loader/download");
    await dlApplyJob(s.job);
    if (s.job.phase === "running") pollDl();
  } catch (e) { if (again && !e.status) setTimeout(() => dlRefreshJob(false), 2000); }       // an older server (an HTTP error): no download card
}
async function pollDl() {
  clearTimeout(LD.dl.poll);
  try {
    const s = await ldFetch("loader/download");
    if (s.job.phase === "idle" && LD.dl.tries-- > 0) { LD.dl.poll = setTimeout(pollDl, 400); return; }
    LD.dl.tries = 0;
    await dlApplyJob(s.job);
    if (s.job.phase !== "running") return;
  } catch (e) { /* ask again */ }
  LD.dl.poll = setTimeout(pollDl, 1000);
}
async function dlApplyJob(job) {
  const prev = LD.dl.job;
  LD.dl.job = job;
  dlRenderJob(job);
  const wasRunning = !!prev && prev.phase === "running" && !prev.starting, nowRunning = job.phase === "running";
  if (((prev && prev.phase) === "running") !== nowRunning && LD.dl.cat) renderDlList();      // the Download buttons follow the job
  if (wasRunning && !nowRunning) {                       // it just ended: the folder changed
    if (job.phase === "done") toast("success", t("dl.job.done", {n: job.name}), "", 6000);
    await modelsAction({action: "rescan"});
    await dlLoadCatalog(true);
    dlRenderJob(LD.dl.job);
  }
}
function dlRenderJob(job) {
  const box = $("ld-dl-job");
  if (!box) return;
  if (!job || job.phase === "idle") { box.hidden = true; return; }
  box.hidden = false;
  const running = job.phase === "running", name = job.name || "";
  $("ld-dl-job-title").textContent = job.starting ? t("dl.job.starting", {n: name}) : t(`dl.job.${job.phase}`, {n: name});
  box.dataset.phase = job.phase;
  const total = job.bytes_total || 0, done = Math.min(job.bytes_done || 0, total);
  const pct = job.phase === "done" ? 100 : total ? Math.floor((done / total) * 100) : 0;
  const bar = $("ld-dl-bar");
  bar.hidden = !running && job.phase !== "done" && !done;
  bar.setAttribute("aria-valuenow", String(pct));
  bar.setAttribute("aria-valuetext", t("dl.pct", {p: pct}));
  $("ld-dl-bar-fill").style.width = `${pct}%`;
  const cur = job.current;
  const cancelling = running && job.cancel;
  $("ld-dl-job-file").textContent = !running ? "" : cancelling ? t("dl.cancelling") : cur
    ? t(`dl.cur.${cur.phase}`, {f: cur.file, i: Math.min((job.files_done || 0) + 1, job.files_total || 1), n: job.files_total || 1}) : "";
  const nums = [];
  if (total) nums.push(t("dl.nums", {a: dlBytes(done), b: dlBytes(total), p: pct}));
  if (running && job.speed_bps > 0) nums.push(t("dl.speed", {s: dlBytes(job.speed_bps)}));
  if (running && job.eta_s > 0) nums.push(t("dl.eta", {d: dlDur(job.eta_s)}));
  $("ld-dl-job-nums").textContent = nums.join(" · ");
  const live = running ? t("dl.live", {i: Math.min((job.files_done || 0) + 1, job.files_total || 1), n: job.files_total || 1, p: Math.floor(pct / 10) * 10}) : t(`dl.job.${job.phase}`, {n: name});
  if ($("ld-dl-live").textContent !== live) $("ld-dl-live").textContent = live;
  const msgEl = $("ld-dl-job-msg");
  msgEl.textContent = !running && job.message ? tr(job.message) : "";
  msgEl.dataset.tone = job.phase === "error" ? "danger" : "";
  msgEl.setAttribute("role", job.phase === "error" ? "alert" : "status");
  const files = job.steps || [];
  $("ld-dl-files").hidden = !files.length;
  $("ld-dl-files-title").textContent = t("dl.files", {d: job.files_done || 0, n: job.files_total || files.length});
  $("ld-dl-steps").innerHTML = files.map((s) =>
    `<li data-state="${esc(s.state)}"${s.state === "now" ? ' aria-current="step"' : ""}>${icon(s.state === "done" ? "check" : s.state === "error" ? "error" : s.state === "now" ? "download" : "info", "st-icon st-icon--sm")}` +
    `<span>${esc(tr(s.label))} <span class="muted">· ${esc(dlBytes(s.size))}${s.state === "skipped" ? ` · ${esc(t("dl.fs.skipped"))}` : ""}</span></span></li>`).join("");
  $("ld-dl-log").textContent = (job.log || []).slice(-30).join("\n");
  $("ld-dl-cancel").hidden = !running;
  $("ld-dl-cancel").disabled = !!(cancelling || job.starting);
  // after a download: where the model is now
  const after = $("ld-dl-after"), prep = $("ld-dl-prep");
  after.textContent = ""; prep.hidden = true;
  if (job.phase === "done" && job.id) {
    const rec = ((LD.models && LD.models.models) || []).find((r) => r.catalog && r.catalog.id === job.id && r.catalog.variant === job.variant);
    after.textContent = !rec ? t("dl.after.missing") : t(`dl.after.${["ready", "prepare", "setup"].includes(rec.status) ? rec.status : "missing"}`, {n: rec.name});
    if (rec && rec.status === "prepare") { prep.hidden = false; prep.dataset.prep = rec.id; }
  }
}
function infoTip(r) {                                     // the catalog's note for a scanned file, or ""
  const c = LD.dl.cat;
  if (!r || !r.catalog || !c) return "";
  const e = dlEntry(r.catalog.id), v = e && (e.variants || []).find((x) => x.id === r.catalog.variant);
  return e ? tr(v && v.tip) || tr(e.tip) : "";
}
function initDownloads() {
  $("ld-dl-open").onclick = () => toggleDl();
  $("ld-dl-cancel").onclick = dlCancel;
  $("ld-dl-prep").onclick = () => prepareModel($("ld-dl-prep").dataset.prep);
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
  renderModels(v.models);
  dlRefreshJob();                                      // a download that runs (or ended) on the server shows again
  await loadProfiles();
  if (v.plan) { LD.pred = {plan: v.plan, speed: v.speed, experts_total: v.experts_total, gpu_processes: v.gpu_processes, model_ready: true}; renderPrediction(LD.pred); }
  else predict(readForm());
  renderJob(v.job);
  if (v.job && ["saving", "unloading", "loading", "calibrating"].includes(v.job.phase)) pollJob(() => loadLoader());
  if (LD.pendingForm) applyPending();
  // the app proposes the configuration wizard once while no "Machine Default" exists (and the models folder is set)
  let offered = false;
  try { offered = sessionStorage.getItem("strata.wizOffered") === "1"; sessionStorage.setItem("strata.wizOffered", "1"); } catch (e) { /* none */ }
  if (!wizardOffered()) offered = true;                // About > Settings: "Offer the configuration wizard at start" off
  if (IN_APP && !offered && !LD.profiles.some((p) => p.id === MACHINE_ID) && v.models && v.models.dir_ok && $("ld-wiz").hidden) openWizard();
}

// ------------------------------------------------------------------ About > Settings
// What runs now and the load profile it matches ("Open the Loader" opens the Loader on it; the form already holds the
// run config's values), the models folder, the default server model, the share of RAM and commit left free, and
// whether the configuration wizard is offered at start.  No loading value is edited here: the Loader has them all.
const FORM_KEYS = ["max_context", "kv", "kv_resident", "prefill", "mtp", "spec", "spec_min_p", "expert_cache", "pool_workers",
                   "parallel", "vram_reserve_mib", "ple_ram", "port", "vision"];
function sameForm(a, b) {
  const v = (f, k) => {
    const x = f[k];
    if (k === "kv_resident" || k === "pool_workers") return String(x || 0);
    if (k === "parallel") return String(x || 1);
    if (k === "mtp" || k === "vision") return String(!!x);
    return String(x ?? "").toLowerCase();
  };
  return FORM_KEYS.every((k) => (!a.mtp && (k === "spec" || k === "spec_min_p")) || v(a, k) === v(b, k)) &&
    (!a.model || !b.model || a.model.toLowerCase() === b.model.toLowerCase());
}
function runningProfile() {
  const f = LD.view && LD.view.form;
  if (!f) return null;
  const list = [...LD.profiles].sort((a, b) => (b.id === LD.defaultId) - (a.id === LD.defaultId));
  return list.find((p) => p.data && p.data.form && sameForm({...f, ...p.data.form, model: p.data.form.model || f.model}, f) &&
                          sameForm(f, {...f, ...p.data.form, model: p.data.form.model || f.model})) || null;
}
function renderRunning() {
  const run = $("set-run");
  if (!run || !LD.view) return;
  const f = LD.view.form || LD.view.safe_defaults || {};
  const parts = [modelLabel(f.model) || LD.view.model, f.max_context ? ctxLabel(f.max_context) : null, f.kv,
                 f.mtp ? `spec ${f.spec}` : t("ld.nomtp"), (f.parallel || 1) > 1 ? t("set.load.slots", {n: f.parallel}) : null,
                 f.vram_reserve_mib != null ? t("set.load.free", {g: fmt(f.vram_reserve_mib / 1024, f.vram_reserve_mib % 1024 ? 2 : 0)}) : null].filter(Boolean).join(" · ");
  run.textContent = LD.view.loaded ? t("set.load.running", {v: parts}) : t("set.load.next", {v: parts});
  const p = runningProfile();
  $("set-run-prof").textContent = (p ? t("set.load.profile", {n: p.name + (p.id === LD.defaultId ? ` (★ ${t("ld.p.def")})` : "")}) : t("set.load.custom")) +
    (LD.view.file ? ` · ${t("set.load.file", {f: LD.view.file})}` : "");
}
function openSettings(focusId) {
  showTab("about");
  const el = $(focusId);
  if (el) { el.scrollIntoView({block: "center"}); el.focus(); }
}
function openLoaderOnRunning() {
  const p = runningProfile();
  showTab("loader");
  if (p) selectProfileOption(p.id);
  if ($("ld-profile")) $("ld-profile").focus();
}
function wizardOffered() {
  try { return localStorage.getItem("strata.wizard.skip") !== "1"; } catch (e) { return true; }
}
async function loadPrefs() {
  try {
    const p = await ldFetch("prefs");
    const s = p.free_share || {}, el = $("set-share");
    el.min = String(Math.round((s.min ?? 0.1) * 100)); el.max = String(Math.round((s.max ?? 0.5) * 100));
    el.placeholder = String(Math.round((s.default ?? 0.15) * 100));
    if (document.activeElement !== el) el.value = String(Math.round((s.value ?? s.default ?? 0.15) * 100));
  } catch (e) { /* an older server: the field stays empty */ }
}
async function saveShare() {
  const el = $("set-share"), out = $("set-share-msg"), n = Number(el.value);
  el.removeAttribute("aria-invalid");
  out.dataset.tone = "";
  if (el.value.trim() === "" || !Number.isFinite(n) || n < Number(el.min) || n > Number(el.max)) {
    el.setAttribute("aria-invalid", "true");
    out.textContent = t("set.share.bad", {a: el.min, b: el.max}); out.dataset.tone = "danger";
    el.focus();
    return;
  }
  try {
    const p = await ldFetch("prefs", {free_share: n / 100});
    out.textContent = t("set.share.saved", {p: fmt(p.free_share.value * 100, 0)}); out.dataset.tone = "ok";
    if (LD.built && LD.view) predict(readForm());          // the Loader's plan keeps the new share free
  } catch (e) { out.textContent = e.message; out.dataset.tone = "danger"; }
}
function initQuick() {
  if (!$("set-card")) return;
  $("set-dir-save").onclick = async () => { if (!LD.built) buildLoader(); await saveDir($("set-dir").value, $("set-dir-err")); };
  $("set-dir-browse").hidden = !IN_APP;
  // the app answers with a "folder" message, which saves the folder (as the Loader's Browse… does)
  $("set-dir-browse").onclick = () => { if (!LD.built) buildLoader(); window.chrome.webview.postMessage({type: "pickFolder", initial: $("set-dir").value.trim()}); };
  $("set-defmodel-sel").onchange = () => { if ($("set-defmodel-sel").value) setDefaultModel($("set-defmodel-sel").value); };
  $("set-share-save").onclick = saveShare;
  $("set-share").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveShare(); } });
  const wiz = $("set-wizard");
  wiz.setAttribute("aria-checked", String(wizardOffered()));
  wiz.onclick = () => {
    const on = wiz.getAttribute("aria-checked") !== "true";
    wiz.setAttribute("aria-checked", String(on));
    try { localStorage.setItem("strata.wizard.skip", on ? "0" : "1"); } catch (e) { /* asked again next time */ }
  };
  $("set-open-loader").onclick = openLoaderOnRunning;
}
