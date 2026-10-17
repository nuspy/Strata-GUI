// serve/web/app.js - the Strata GUI web app: Chat, Monitor, About. No framework, no network beyond this server.
// The Monitor tab rebuilds PR #22's dashboard idea (code-martin) on the server's own /metrics.
"use strict";

const $ = (id) => document.getElementById(id);
const SPRITE = "web/sprite.svg";
const icon = (name, cls = "st-icon") => `<svg class="${cls}" aria-hidden="true"><use href="${SPRITE}#i-${name}"/></svg>`;
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = (n, d = 0) => (n == null || Number.isNaN(n) ? "–" : Number(n).toLocaleString(undefined, {maximumFractionDigits: d, minimumFractionDigits: d}));
const kfmt = (n) => (n == null ? "–" : n >= 1000 ? `${fmt(n / 1000, n >= 10000 ? 0 : 1)}k` : fmt(n));
// a context size: 32768 -> "32K" (powers of two), else like kfmt
const ctxfmt = (n) => (n && n % 1024 === 0 ? `${fmt(n / 1024)}K` : kfmt(n));
const gb = (b, d = 1) => (b == null ? "–" : fmt(b / 1073741824, d));   // memory: binary GB, as Windows shows it

const store = {
  get(k, d) { try { const v = localStorage.getItem("strata." + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem("strata." + k, JSON.stringify(v)); } catch (e) { /* private mode: in memory only */ } },
};

// ------------------------------------------------------------------ toasts
function toast(kind, title, text = "", ms = 3500, action = null) {
  const names = {info: "info", success: "check", warn: "warning", error: "error"};
  const el = document.createElement("div");
  el.className = `st-toast st-toast--${kind}`;
  el.innerHTML = `${icon(names[kind] || "info")}<div><div class="st-toast__title"></div><div class="t-text"></div></div>`;
  el.querySelector(".st-toast__title").textContent = title;
  el.querySelector(".t-text").textContent = text;
  if (action) {
    const b = document.createElement("button");
    b.className = "st-btn st-btn--secondary";
    b.style.height = "32px";
    b.style.marginLeft = "auto";
    b.textContent = action.label;
    b.onclick = () => { action.run(); el.remove(); };
    el.appendChild(b);
  }
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), ms);
}

async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {                                   // http on another host: no async clipboard
    const ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
  }
  if (btn) {
    const use = btn.querySelector("use");
    use.setAttribute("href", `${SPRITE}#i-check`);
    setTimeout(() => use.setAttribute("href", `${SPRITE}#i-copy`), 1500);
  }
  toast("success", "Copied to clipboard", "", 1800);
}

// ------------------------------------------------------------------ theme and tabs
// the system's theme until the user picks one (only a click is saved)
function setTheme(t, save) {
  document.documentElement.dataset.theme = t;
  if (save) try { localStorage.setItem("strata.theme", t); } catch (e) { /* ignore */ }
  $("theme-icon").setAttribute("href", `${SPRITE}#i-${t === "dark" ? "sun" : "moon"}`);
  $("dark-toggle").setAttribute("aria-checked", String(t === "dark"));
}
const flipTheme = () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark", true);
$("theme-btn").onclick = flipTheme;
$("dark-toggle").onclick = flipTheme;
setTheme(document.documentElement.dataset.theme || "light", false);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
  let saved = null;
  try { saved = localStorage.getItem("strata.theme"); } catch (err) { /* ignore */ }
  if (!saved) setTheme(e.matches ? "dark" : "light", false);
});

let tab = "chat";
const TABS = ["chat", "images", "monitor", "loader", "about", "logs"];   // "images" is hidden until the server has an image model
function showTab(name) {
  tab = TABS.includes(name) ? name : "chat";
  for (const b of document.querySelectorAll(".st-tab")) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
  for (const v of TABS) $(`view-${v}`).hidden = v !== tab;
  if (tab === "images") $("img-prompt").focus();
  if (location.hash.slice(1) !== tab) history.replaceState(null, "", tab === "chat" ? location.pathname : `#${tab}`);
  if (tab === "chat" && matchMedia("(pointer: fine)").matches) $("input").focus();   // no keyboard pop-up on phones
  if (tab === "monitor") loadMcp();
  if (tab === "about") { loadConfig(); loadLoader(); loadPrefs(); }
  if (tab === "loader") loadLoader();
  if (typeof logsTab === "function") logsTab(tab === "logs");   // web/reqlog.js: poll only while the LOGS tab is shown
  if (lastMetrics) render(lastMetrics);
}
// arrow keys move between the tabs (the tablist pattern)
$("view-chat").closest("body").querySelector(".st-tabs").addEventListener("keydown", (e) => {
  if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
  const shown = TABS.filter((v) => !document.querySelector(`.st-tab[data-tab="${v}"]`).hidden);   // not the hidden Images tab
  const i = shown.indexOf(tab) + (e.key === "ArrowRight" ? 1 : -1);
  showTab(shown[(i + shown.length) % shown.length]);
  document.querySelector(`.st-tab[data-tab="${tab}"]`).focus();
});
for (const b of document.querySelectorAll(".st-tab")) b.onclick = () => showTab(b.dataset.tab);
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

// ------------------------------------------------------------------ server access
function headers(json = false) {
  const h = {};
  const key = store.get("apikey", "");
  if (key) h.Authorization = "Bearer " + key;
  if (json) h["Content-Type"] = "application/json";
  return h;
}
$("api-key").value = store.get("apikey", "");
$("api-key").onchange = () => { store.set("apikey", $("api-key").value.trim()); toast("success", "API key saved", "Kept in this browser only."); };

let health = {model: "strata", images: false, max_context: 0};
async function loadHealth() {
  try {
    health = await (await fetch("health")).json();
    $("attach-btn").title = health.images ? "Attach a text file or a picture (or drop it here)"
                                          : "Attach a text file (or drop it here)";
    $("chat-empty-sub").textContent = `${health.model} runs on this PC. Nothing leaves it.`;
    $("tab-btn-images").hidden = !health.image_generation;
    if (location.hash === "#images" && health.image_generation) showTab("images");
  } catch (e) {
    setTimeout(loadHealth, 2000);
  }
}

// ------------------------------------------------------------------ Monitor
const METRICS = [
  {key: "speed", label: "Speed", icon: "gauge", unit: "t/s", series: "tok_s"},
  {key: "gpu", label: "GPU load", icon: "gpu", unit: "%", series: "gpu_util", max: 100},
  {key: "vram", label: "VRAM", icon: "layers", unit: "GB", series: "gpu_mem_used"},
  {key: "temp", label: "GPU temp", icon: "thermometer", unit: "°C", series: "gpu_temp", tone: "warn"},
  {key: "power", label: "Power", icon: "bolt", unit: "W", series: "gpu_power"},
  {key: "pcie", label: "PCIe", icon: "link", unit: "", series: "gpu_pcie_rx_mb", tone: "info"},
  {key: "cpu", label: "CPU", icon: "cpu", unit: "%", series: "cpu", max: 100},
  {key: "disk", label: "Disk read", icon: "disk", unit: "MB/s", series: "disk_read_mb", tone: "info"},
];
$("metrics").innerHTML = METRICS.map((m) => `
  <div class="st-card metric-card"><div class="st-metric">
    <span class="st-metric__label">${icon(m.icon, "st-icon st-icon--sm")}${esc(m.label)}</span>
    ${m.key === "speed" ? `<div class="speed-values">
      <div><span class="st-metric__value" id="mv-speed">-</span><span class="st-metric__sub" id="ms-speed">Decode</span></div>
      <div class="speed-prefill"><span class="st-metric__value" id="mv-prefill">-</span><span class="st-metric__sub" id="ms-prefill">Prefill</span></div>
    </div>` : `<span class="st-metric__value" id="mv-${m.key}">–</span>
    <span class="st-metric__sub" id="ms-${m.key}"></span>`}
    <svg class="st-metric__spark" id="sp-${m.key}" viewBox="0 0 100 32" preserveAspectRatio="none"${m.tone ? ` data-tone="${m.tone}"` : ""}>
      <path class="area" fill="currentColor" opacity=".12"/><path class="line" fill="none" stroke="currentColor"
      stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
      ${m.key === "speed" ? `<g id="sp-prefill" class="speed-prefill"><path class="area" fill="currentColor" opacity=".12"/>
        <path class="line" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"
        stroke-linecap="round" vector-effect="non-scaling-stroke"/></g>` : ""}</svg>
  </div></div>`).join("");

function spark(id, values, max) {
  const svg = $(id);
  const v = (values || []).map((x) => (x == null ? 0 : x));
  if (v.length < 2) { svg.querySelector(".line").setAttribute("d", ""); svg.querySelector(".area").setAttribute("d", ""); return; }
  const top = Math.max(max || 0, ...v, 1);
  const pts = v.map((x, i) => [(i / (v.length - 1)) * 100, 30 - (x / top) * 26]);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(2)},${p[1].toFixed(2)}`).join("");
  svg.querySelector(".line").setAttribute("d", line);
  svg.querySelector(".area").setAttribute("d", `${line}L100,32L0,32Z`);
}
function setMetric(key, value, unit, sub) {
  $(`mv-${key}`).innerHTML = value == null ? "–" : `${esc(value)}${unit ? `<small>${esc(unit)}</small>` : ""}`;
  $(`ms-${key}`).textContent = sub || "";
}

let lastMetrics = null, metricsFailures = 0, keyWarned = false, mcpTick = 0;
let reqShowAll = false;   // the Monitor's request table: the last 12, or every one the server keeps (issue #35)
async function poll() {
  try {
    const r = await fetch(reqShowAll ? "metrics?requests=all" : "metrics", {headers: headers()});
    if (r.status === 401) {
      setPill("error", "API key needed");
      if (!keyWarned) { keyWarned = true; toast("warn", "API key needed", "This server needs a key: add it under About > Settings.", 6000); }
    } else if (r.ok) {
      lastMetrics = await r.json();
      metricsFailures = 0;
      render(lastMetrics);
    } else {
      throw new Error(`HTTP ${r.status}`);
    }
  } catch (e) {
    if (++metricsFailures === 3) setPill("error", "Server not reachable");
  }
  if (tab === "monitor" && ++mcpTick % 10 === 0) loadMcp();       // server states change rarely: every 10 s
  setTimeout(poll, 1000);
}

function setPill(state, text) {
  $("pill").dataset.state = state === "error" ? "queued" : state;
  $("pill-text").textContent = text;
}

function render(m) {
  const live = m.live || {}, hw = m.hardware || {}, st = m.hardware_static || {}, eng = m.engine || {}, h = m.history || {};
  const last = (m.requests || [])[0];
  // the header pill
  if (live.state === "reading") {
    const pct = live.prompt_total ? Math.round((100 * live.prompt_read) / live.prompt_total) : null;
    setPill("reading", pct != null ? `Reading prompt · ${pct}%` : "Reading prompt");
  } else if (live.state === "generating") {
    setPill("generating", `Generating · ${fmt(live.tok_s, 1)} tok/s`);
  } else {
    setPill("idle", "Idle");
  }
  if (live.queued > 0) setPill("queued", `${live.queued} queued`);
  if (tab === "monitor") renderMonitor(live, hw, st, eng, h, last, m.requests || [], m.totals, m.requests_kept);
  if (tab === "monitor") renderConvCache(m.conversation_cache);
  if (tab === "about") renderAbout(eng, hw, st);
}

// #596: the conversation cache - the prompt's state the engine keeps between requests (always), and the whole
// conversations it parks in RAM when "--conversation-cache-mib N" is in the run config's args (opt-in)
function since(t) {
  if (!t) return "";
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 60 ? "just now" : s < 3600 ? `${fmt(s / 60)} min ago` : `${fmt(s / 3600, 1)} h ago`;
}
function renderConvCache(c) {
  $("cc-card").hidden = !c;
  if (!c) return;                                  // an older server
  const pct = (a, b) => (b ? `${Math.min(100, (100 * a) / b)}%` : "0%");
  $("cc-bars").hidden = !c.enabled;
  if (c.enabled) {
    $("cc-slots-text").textContent = `${fmt(c.parked)} / ${fmt(c.slots)}`;
    $("cc-slots-bar").style.width = pct(c.parked, c.slots);
    const budget = c.budget_mib * 1048576;
    $("cc-mem-text").textContent = `${gb(c.bytes)} / ${gb(budget)} GB`;
    $("cc-mem-bar").style.width = pct(c.bytes, budget);
  }
  $("cc-sum").textContent = c.requests ? `${fmt(c.requests_reused)} of ${fmt(c.requests)} requests reused part of their prompt` : "";
  const share = c.prompt_tokens ? ` (${fmt((100 * c.reused_tokens) / c.prompt_tokens)}% of all prompt tokens)` : "";
  const event = c.last_event ? `${c.last_event === "parked" ? "Parked" : "Restored"} ${fmt(c.last_tokens)} tokens, ${since(c.last_at)}` : null;
  facts($("cc-facts"), [
    ["Last request", c.last_prompt != null ? `${fmt(c.last_reused || 0)} of ${fmt(c.last_prompt)} prompt tokens reused` : null],
    ["Reused since start", c.requests ? `${fmt(c.reused_tokens)} tokens${share}` : null],
    ["Parked / restored", c.enabled ? `${fmt(c.parks)} / ${fmt(c.restores)}${c.evictions ? ` · ${fmt(c.evictions)} evicted` : ""}` : null],
    ["Last switch", c.enabled ? event : null],
  ]);
  $("cc-note").textContent = c.enabled
    ? "A request that continues a parked conversation gets its state back instead of reading it again; the oldest goes when the slots or the memory are full."
    : "The engine keeps the last conversation's state, so a follow-up reads only what is new. To keep several conversations (agents taking turns), add \"--conversation-cache-mib\", \"8192\" to the run config's args (docs/DETAILS.md).";
}

function renderTotals(t) {
  if (!t || !t.requests) return "";
  const since = new Date(t.since * 1000).toLocaleString([], {weekday: "short", hour: "2-digit", minute: "2-digit"});
  const read = t.prompt_tokens - t.reused;
  const pSpeed = t.prompt_ms > 0 && read > 0 ? ` at ${fmt(read / (t.prompt_ms / 1000))} tok/s` : "";
  const oSpeed = t.decode_ms > 0 && t.output_tokens > 0 ? ` at ${fmt(t.output_tokens / (t.decode_ms / 1000), 1)} tok/s` : "";
  return `Since ${since}: ${fmt(t.requests)} requests · ${fmt(read)} prompt tokens read${pSpeed} (${fmt(t.reused)} reused) · ` +
         `${fmt(t.output_tokens)} written${oSpeed}`;
}
function renderMonitor(live, hw, st, eng, h, last, requests, totals, kept) {
  // model state
  const on = live.queued > 0 ? "queued" : live.state;
  for (const b of document.querySelectorAll("#state-badges .st-badge")) b.classList.toggle("on", b.dataset.s === on || b.dataset.s === live.state);
  const prog = $("state-progress");
  let label = "Waiting for a request", detail = "", pct = 0;
  if (live.state === "reading") {
    label = "Reading prompt";
    prog.dataset.tone = "info";
    if (live.prompt_total) {
      pct = (100 * live.prompt_read) / live.prompt_total;
      detail = `${fmt(live.prompt_read)} / ${fmt(live.prompt_total)} tokens · ${fmt(pct)}%`;
    } else {
      detail = `${fmt(live.prompt_tokens)} tokens`;
    }
  } else if (live.state === "generating") {
    label = live.phase ? live.phase[0].toUpperCase() + live.phase.slice(1) : "Generating";
    delete prog.dataset.tone;
    pct = live.max_tokens ? Math.min(100, (100 * live.generated) / live.max_tokens) : 0;
    detail = `${fmt(live.generated)} tokens · ${fmt(live.tok_s, 1)} tok/s`;
  } else if (last) {
    delete prog.dataset.tone;
    detail = `last: ${fmt(last.output_tokens)} tokens${last.decode_tok_s ? ` at ${fmt(last.decode_tok_s, 1)} tok/s` : ""}`;
  }
  $("state-label").textContent = label;
  $("state-detail").textContent = detail;
  $("state-bar").style.width = `${pct}%`;

  // the eight cards
  const speed = live.state === "generating" ? live.tok_s : last ? last.decode_tok_s : null;
  setMetric("speed", speed == null ? null : fmt(speed, 1), "t/s",
            live.state === "generating" ? "Decode now" : last ? "Decode last request" : "Decode");
  const prefill = live.state !== "idle" ? live.prefill_tok_s_mean
                : last && last.prompt_ms > 0 ? Math.max(0, last.prompt_tokens - (last.reused || 0)) / (last.prompt_ms / 1000) : null;
  setMetric("prefill", prefill == null ? null : fmt(prefill), "t/s",
            live.state === "reading" ? "Prefill now" : live.state === "generating" ? "Prefill this request" : last ? "Prefill last request" : "Prefill");
  spark("sp-speed", h.tok_s);
  spark("sp-prefill", h.prefill_tok_s_mean);
  // a model split across several cards (issue #112): the cards show their total / mean / hottest, and each card's own
  const per = (f) => (hw.gpus || []).map((g) => `GPU ${g.index} ${f(g)}`).join(" · ");
  const multi = (hw.gpus || []).length > 1;
  setMetric("gpu", hw.gpu_util == null ? null : fmt(hw.gpu_util), "%",
            multi ? per((g) => (g.util == null ? "–" : `${fmt(g.util)}%`)) : st.gpu_name || (st.gpu_note ? "not available" : ""));
  spark("sp-gpu", h.gpu_util, 100);
  setMetric("vram", hw.gpu_mem_used == null ? null : gb(hw.gpu_mem_used), hw.gpu_mem_total ? `/ ${gb(hw.gpu_mem_total, 0)} GB` : "GB",
            multi ? per((g) => (g.mem_used == null ? "–" : `${gb(g.mem_used)} GB`))
                  : eng.expert_slots ? `${fmt(eng.expert_slots)} experts cached` : (st.gpu_note ? "not available on Windows AMD yet" : ""));
  spark("sp-vram", h.gpu_mem_used, hw.gpu_mem_total);
  setMetric("temp", hw.gpu_temp == null ? null : fmt(hw.gpu_temp), "°C",
            multi ? per((g) => (g.temp == null ? "–" : `${fmt(g.temp)}°`)) : "");
  spark("sp-temp", h.gpu_temp, 90);
  setMetric("power", hw.gpu_power == null ? null : fmt(hw.gpu_power), "W", hw.gpu_power_limit ? `of ${fmt(hw.gpu_power_limit)} W limit` : "");
  spark("sp-power", h.gpu_power, hw.gpu_power_limit);
  const gen = hw.gpu_pcie_gen_max || hw.gpu_pcie_gen;
  setMetric("pcie", gen ? `Gen${gen}` : null, hw.gpu_pcie_width ? `x${hw.gpu_pcie_width}` : "",
            hw.gpu_pcie_rx_mb == null ? "" : `to GPU ${fmt(hw.gpu_pcie_rx_mb, hw.gpu_pcie_rx_mb < 10 ? 1 : 0)} MB/s` +
            (hw.gpu_pcie_gen && gen && hw.gpu_pcie_gen < gen ? ` · idle Gen${hw.gpu_pcie_gen}` : ""));
  spark("sp-pcie", h.gpu_pcie_rx_mb);
  setMetric("cpu", hw.cpu == null ? null : fmt(hw.cpu), "%", st.threads ? `${st.cores ? `${st.cores} cores · ` : ""}${st.threads} threads` : "");
  spark("sp-cpu", h.cpu, 100);
  if (hw.disk_read_mb == null) {
    setMetric("disk", null, "", st.psutil ? "" : "needs psutil (setup installs it)");
  } else {
    const big = hw.disk_read_mb >= 1000;
    setMetric("disk", big ? fmt(hw.disk_read_mb / 1024, 2) : fmt(hw.disk_read_mb, hw.disk_read_mb < 10 ? 1 : 0), big ? "GB/s" : "MB/s",
              hw.disk_write_mb == null ? "" : `write ${fmt(hw.disk_write_mb, 1)} MB/s`);
  }
  spark("sp-disk", h.disk_read_mb);

  // context fill: the running request, else the last one
  const ctx = eng.max_context || 0;
  let used = 0;
  if (live.state !== "idle") used = (live.prompt_tokens || 0) + (live.generated || 0);
  else if (last) used = (last.prompt_tokens || 0) + (last.output_tokens || 0);
  const frac = ctx ? Math.min(1, used / ctx) : 0;
  $("ctx-fill").setAttribute("stroke-dasharray", `${(235.6 * frac).toFixed(1)} 314.2`);
  $("ctx-fill").style.opacity = 235.6 * frac >= 3 ? "1" : "0";         // a near-zero arc would draw just its round cap
  $("ctx-pct").textContent = `${Math.round(frac * 100)}%`;
  $("ctx-sub").textContent = ctx ? `${kfmt(used)} / ${ctxfmt(ctx)}` : "–";
  const cacheBytes = (eng.expert_cache_mib || 0) * 1048576;
  $("slots-text").textContent = eng.expert_slots ? `${fmt(eng.expert_slots)} · ${gb(cacheBytes)} GB` : "–";
  $("slots-bar").style.width = hw.gpu_mem_total ? `${Math.min(100, (100 * cacheBytes) / hw.gpu_mem_total)}%` : "0%";
  $("ram-text").textContent = hw.ram_total ? `${gb(hw.ram_used)} / ${gb(hw.ram_total, 0)} GB` : "–";
  const ramPct = hw.ram_total ? (100 * hw.ram_used) / hw.ram_total : 0;
  $("ram-bar").style.width = `${ramPct}%`;
  if (ramPct > 92) $("ram-progress").dataset.tone = "danger"; else delete $("ram-progress").dataset.tone;
  $("temp-text").textContent = hw.gpu_temp == null ? "–" : `${fmt(hw.gpu_temp)} °C`;
  $("temp-bar").style.width = hw.gpu_temp == null ? "0%" : `${Math.min(100, hw.gpu_temp)}%`;

  // recent requests
  const body = $("req-body");
  if (!requests.length) {
    body.innerHTML = `<tr><td colspan="9" class="muted">No requests yet</td></tr>`;
  } else {
    const badge = {stop: ["", "Done"], length: ["", "Max tokens"], cancel: ["st-badge--queued", "Stopped"],
                   disconnect: ["st-badge--queued", "Closed"], error: ["st-badge--error", "Error"]};
    body.innerHTML = requests.slice(0, reqShowAll ? requests.length : 12).map((r) => {
      const [cls, text] = badge[r.finish] || ["", r.finish || "–"];
      const t = new Date(r.time * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
      const proj = r.projection == null ? "" : ` <span class="st-badge${r.projection ? " st-badge--reading" : ""}" title="experimental speed projection ${r.projection ? "on" : "off"}">${r.projection ? "ESP" : "stock"}</span>`;
      // #588: the VRAM share; the PCIe share (--pcie-frac) beside it when there is one
      const hit = r.hit_rate == null ? "–" : `${(r.hit_rate * 100).toFixed(1)}%` +
        (r.pcie_share ? ` <span class="muted" title="routed experts the GPU read over PCIe (--pcie-frac) or another GPU computed">+${(r.pcie_share * 100).toFixed(1)}% PCIe</span>` : "");
      // Reused tokens are not prefetched again. Match the Monitor's existing Prefill metric.
      const fresh = r.prompt_tokens == null ? null : Math.max(0, r.prompt_tokens - (r.reused || 0));
      const prefillRate = fresh > 0 && r.prompt_ms > 0 ? fresh / (r.prompt_ms / 1000) : null;
      return `<tr><td>${esc(t)}</td><td><span class="st-badge ${cls}">${esc(text)}</span>${proj}</td><td class="num">${fmt(r.prompt_tokens)}</td>
        <td class="num">${fmt(r.reused)}</td><td class="num">${fmt(r.output_tokens)}</td><td class="num">${fmt(prefillRate)}</td><td class="num">${fmt(r.decode_tok_s, 1)}</td>
        <td class="num">${hit}</td><td class="num">${fmt(r.duration_s, 1)} s</td></tr>`;
    }).join("");
  }
  const all = $("req-all");
  kept = kept == null ? requests.length : kept;
  all.hidden = kept <= 12;
  all.textContent = reqShowAll ? "Show fewer" : `Show all (${kept})`;
  $("req-wrap").classList.toggle("all", reqShowAll);
  $("req-totals").textContent = renderTotals(totals);
}

function facts(el, rows) {
  el.innerHTML = rows.filter((r) => r[1] != null && r[1] !== "").map(([k, v, copy]) =>
    `<dt>${esc(k)}</dt><dd>${copy ? `<code>${esc(v)}</code><button class="st-btn st-btn--icon" data-copy="${esc(v)}" aria-label="Copy">${icon("copy")}</button>` : esc(v)}</dd>`).join("");
}
// INFO cvec=project:4-44[:singleL] | add:A-B | 0
function projectionText(c) {
  if (!c || c === "0" || c === 0) return null;
  const [mode, range, single] = String(c).split(":");
  const [a, b] = (range || "").split("-");
  return `${mode === "project" ? "Projection" : "Additive"} control vector on layers ${a}–${b}` +
         `${single ? ` (layer ${single.replace("single", "")}'s direction)` : ""}. Per chat in Sampling. Its package ` +
         "describes the vector as a refusal-direction projection; measure the speed yourself";
}
function renderAbout(eng, hw, st) {
  const kv = {int8: "8-bit", q4_0: "4-bit (Hadamard-rotated)", fp16: "16-bit"}[eng.kv] || eng.kv;
  facts($("facts-engine"), [
    ["Model", eng.model],
    ["Engine", eng.version ? `v${eng.version}` : "built from source"],
    ["Context", eng.max_context ? `${fmt(eng.max_context)} tokens` : null],
    ["KV cache", kv ? `${kv}${eng.kv_resident ? `, streamed: ${fmt(eng.kv_resident)} positions per layer in VRAM, the rest in RAM` : ", all in VRAM"}` : null],
    ["Experts in VRAM", eng.expert_slots ? `${fmt(eng.expert_slots)} (${gb((eng.expert_cache_mib || 0) * 1048576)} GB)` : null],
    ["Speculation", eng.spec ? `MTP drafts up to ${Math.max(0, (eng.mtp_max || eng.spec) - 1)} tokens${eng.lookup ? ", prompt lookup on" : ""}` : null],
    ["Images", eng.images ? "on" : "off"],
    ["Experimental speed projection", projectionText(eng.cvec)],
  ]);
  facts($("facts-hw"), [
    ["GPU", st.gpu_name ? `${st.gpu_name}${hw.gpu_mem_total ? `, ${gb(hw.gpu_mem_total, 0)} GB` : ""}` : (st.gpu_note || "not readable (NVML)")],
    ["CPU", st.cpu_name ? `${st.cpu_name}${st.threads ? `, ${st.threads} threads` : ""}` : null],
    ["RAM", hw.ram_total ? `${gb(hw.ram_total, 0)} GB` : null],
  ]);
  const base = location.origin;
  facts($("facts-api"), [
    ["OpenAI base URL", `${base}/v1`, true],
    ["Anthropic base URL", base, true],
    ["Model name", eng.model, true],
  ]);
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-copy]");
  if (b) copyText(b.dataset.copy, b);
});
$("req-all").addEventListener("click", () => { reqShowAll = !reqShowAll; if (lastMetrics) render(lastMetrics); });

// ------------------------------------------------------------------ MCP servers (GET /mcp)
// Tools from the MCP servers in the run config: the chat offers them to the model (opt-in per request,
// "strata_mcp": true, which only this page sends); the Monitor lists the servers and what they offer.
let mcpInfo = {servers: [], tools: 0}, mcpRetry = null;
async function loadMcp() {
  try {
    const r = await fetch("mcp", {headers: headers()});
    if (!r.ok) return;
    mcpInfo = await r.json();
  } catch (e) { return; /* an older server: no MCP */ }
  renderMcp();
  clearTimeout(mcpRetry);                          // right after the start, servers may still be starting (npx downloads)
  if ((mcpInfo.servers || []).some((s) => s.status === "starting")) mcpRetry = setTimeout(loadMcp, 3000);
}
const MCP_STATE = {ready: ["st-badge--generating", "Connected"], starting: ["st-badge--reading", "Starting"],
                   failed: ["st-badge--error", "Failed"], stopped: ["st-badge--queued", "Stopped"], idle: ["", "Waiting"]};
function renderMcp() {
  const servers = mcpInfo.servers || [];
  $("mcp-card").hidden = !servers.length;
  $("mcp-row").hidden = !servers.length;
  const ready = servers.filter((s) => s.status === "ready" || s.status === "stopped");
  $("mcp-sum").textContent = servers.length ? `${fmt(mcpInfo.tools)} tools · ${ready.length} of ${servers.length} servers connected` : "";
  $("mcp-row-sub").textContent = mcpInfo.tools ? `${fmt(mcpInfo.tools)} tools from ${ready.map((s) => s.name).join(", ")}; the model calls them when it decides to`
                                               : "no server is connected yet (see the Monitor)";
  $("mcp-list").innerHTML = servers.map((s) => {
    const [cls, text] = MCP_STATE[s.status] || ["", s.status];
    const info = s.info && s.info.name ? ` · ${s.info.name}${s.info.version ? ` ${s.info.version}` : ""}` : "";
    return `<div class="mcp-server"><div class="mcp-server__head"><span class="st-badge ${cls}">${esc(text)}</span>` +
      `<strong>${esc(s.name)}</strong><span class="muted small">${esc(s.transport)} · ${fmt(s.tools.length)} tools${esc(info)}</span></div>` +
      (s.error ? `<div class="msg-error">${esc(s.error)}</div>` : "") +
      (s.tools.length ? `<div class="mcp-server__tools">${s.tools.map((t) => `<span class="chip" title="${esc(t.description || "")}">${esc(t.tool)}</span>`).join("")}</div>` : "") +
      `</div>`;
  }).join("");
}

// ------------------------------------------------------------------ Server options and API defaults (GET / POST /config, #564)
// A few documented keys of the run config (strata-<model>.json), for every client, from the next start on.  The
// server lists them, checks every value and keeps every other key of the file as it is.  Two groups are shown here:
// the server's own options and what it does for API clients that do not say it; the keys of the "loading" group
// (VRAM to leave free, ple_ram) are loading parameters, set in the Loader only.
let cfgKeys = [];
async function loadConfig() {
  let r;
  try { r = await fetch("config", {headers: headers()}); } catch (e) { return; }
  if (!r.ok) { $("cfg-card").hidden = true; return; }       // no run config, an older server, or no key yet
  const c = await r.json();
  cfgKeys = (c.keys || []).filter((k) => (k.group || "api") !== "loading");
  $("cfg-file").textContent = c.file || "";
  const row = (k) => {
    const i = cfgKeys.indexOf(k), id = `cfg-${i}`, v = k.value;
    const help = (LANG === "it" && k.help_it) || k.help;
    let input;
    if (k.kind === "bool" || k.kind === "enum") {
      const opts = k.kind === "bool" ? [["true", "on"], ["false", "off"]] : k.choices.map((x) => [x, x]);
      const cur = v == null ? "" : String(v);
      input = `<select class="st-input" id="${id}"><option value=""${cur === "" ? " selected" : ""}>${esc(t("cfg.default"))}</option>` +
        opts.map(([val, text]) => `<option value="${esc(val)}"${cur === val ? " selected" : ""}>${esc(k.kind === "bool" ? t(`cfg.${text}`) : text)}</option>`).join("") + `</select>`;
    } else {
      const text = v == null ? "" : Array.isArray(v) ? v.join(", ") : String(v);
      input = `<input class="st-input" id="${id}" ${k.kind === "number" ? 'type="number" step="any" min="0"' : 'type="text"'} ` +
        `value="${esc(text)}" placeholder="${esc(t("cfg.default"))}" autocomplete="off">`;
    }
    return `<label for="${id}">${esc(help)}<code>${esc(k.key)}</code></label>${input}`;
  };
  $("cfg-form-server").innerHTML = cfgKeys.filter((k) => k.group === "server").map(row).join("");
  $("cfg-form").innerHTML = cfgKeys.filter((k) => (k.group || "api") === "api").map(row).join("");
  $("cfg-card").hidden = false;
}
function configValue(k, el) {
  const s = el.value.trim();
  if (s === "") return null;
  if (k.kind === "bool") return s === "true";
  if (k.kind === "number") return Number(s);
  return s;                                         // enum, or names (the server splits them at commas)
}
$("cfg-save").addEventListener("click", async () => {
  const set = {};
  cfgKeys.forEach((k, i) => {
    const v = configValue(k, $(`cfg-${i}`));
    const old = Array.isArray(k.value) ? k.value.join(", ") : k.value;
    if (JSON.stringify(v) !== JSON.stringify(old ?? null)) set[k.key] = v;
  });
  if (!Object.keys(set).length) { $("cfg-msg").textContent = t("cfg.nothing"); return; }
  try {
    const r = await fetch("config", {method: "POST", headers: headers(true), body: JSON.stringify({set})});
    const b = await r.json();
    if (!r.ok) throw new Error((b.error || {}).message || `HTTP ${r.status}`);
    $("cfg-msg").textContent = b.changed.length ? t("cfg.saved", {k: b.changed.join(", "), f: b.file}) : t("cfg.nothing");
    loadConfig();
  } catch (e) {
    $("cfg-msg").textContent = "";
    toast("error", t("cfg.notsaved"), String(e.message || e), 6000);
  }
});

// ------------------------------------------------------------------ Markdown (escaped first, then formatted)
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = esc(s)
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?![*\w])/g, "$1<em>$2</em>")
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code class="inline">${esc(codes[+i])}</code>`);
}
function codeBlock(lang, code) {
  return `<div class="st-code"><div class="st-code__head"><span>${esc(lang || "code")}</span>` +
    `<button class="st-btn st-btn--icon" data-code-copy aria-label="Copy code">${icon("copy")}</button></div>` +
    `<pre><code>${esc(code)}</code></pre></div>`;
}
function blocks(text) {
  const out = [], lines = text.split("\n");
  let para = [], list = null;
  const flushPara = () => { if (para.length) out.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; };
  const flushList = () => { if (list) out.push(`<${list.tag}>${list.items.map((i) => `<li>${inline(i)}</li>`).join("")}</${list.tag}>`); list = null; };
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    let m;
    if (!l.trim()) { flushPara(); flushList(); continue; }
    if ((m = l.match(/^(#{1,6})\s+(.*)$/))) { flushPara(); flushList(); out.push(`<${m[1].length <= 2 ? "h3" : "h4"}>${inline(m[2])}</${m[1].length <= 2 ? "h3" : "h4"}>`); continue; }
    if (/^\s*([-*_])\s*\1\s*\1[\s\1]*$/.test(l)) { flushPara(); flushList(); out.push("<hr>"); continue; }
    if ((m = l.match(/^>\s?(.*)$/))) { flushPara(); flushList(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      flushPara(); flushList();
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      let html = `<table><thead><tr>${cells(l).map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>`;
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) html += `<tr>${cells(lines[i++]).map((c) => `<td>${c}</td>`).join("")}</tr>`;
      i--;
      out.push(html + "</tbody></table>");
      continue;
    }
    if ((m = l.match(/^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$/))) {
      flushPara();
      const tag = m[1] ? "ol" : "ul";
      if (!list || list.tag !== tag) { flushList(); list = {tag, items: []}; }
      list.items.push(m[2]);
      continue;
    }
    if (list && /^\s{2,}\S/.test(l)) { list.items[list.items.length - 1] += " " + l.trim(); continue; }
    flushList();
    para.push(l);
  }
  flushPara(); flushList();
  return out.join("");
}
function markdown(text) {
  let html = "", rest = text;
  for (;;) {
    const m = rest.match(/(^|\n)```([^\n`]*)\n/);
    if (!m) { html += blocks(rest); break; }
    html += blocks(rest.slice(0, m.index));
    rest = rest.slice(m.index + m[0].length);
    const end = rest.match(/(^|\n)```[ \t]*(\n|$)/);
    if (!end) { html += codeBlock(m[2].trim(), rest); break; }         // still streaming
    html += codeBlock(m[2].trim(), rest.slice(0, end.index));
    rest = rest.slice(end.index + end[0].length);
  }
  return html;
}

// ------------------------------------------------------------------ Chat
// The sampling starts from what the model recommends (its GGUF header's general.sampling.*, GET /props
// model_defaults).  When the model declares nothing, the page shows the model card's thinking set and, untouched,
// sends NO sampling fields: the server picks the card's set for the request's thinking state (thinking 1.0 / 0.95 / 20,
// not thinking 0.7 / 0.8 / 20 with a presence penalty).  Before 0.1.45 the page sent 0.6 itself; a stored 0.6 with
// the other two values untouched counts as "not set" too.  Values the model recommends are sent as they are.
const FALLBACK_SAMPLING = {temperature: 1.0, top_p: 0.95, top_k: 20, min_p: 0, repeat: 1, presence: 0, frequency: 0};
const OLD_DEFAULT_TEMPERATURE = 0.6;
const DEFAULTS = {thinking: "high", ...FALLBACK_SAMPLING, max: "", seed: "", show: true, esp: true, mcp: true,
                  budget: "", stop: "", system: "",
                  format: "text", schema_name: "answer", schema: "", policy: "stop", threshold: 0.8, keep: 4, reserve: 4096};
const MODEL_FIELDS = {temperature: "temperature", top_p: "top_p", top_k: "top_k", min_p: "min_p",
                      repetition_penalty: "repeat", presence_penalty: "presence", frequency_penalty: "frequency"};
let modelDefaults = null;             // the model's recommended sampling ({} = it declares none; null = not read yet)
function modelBase() {
  const out = {...DEFAULTS};
  for (const [k, v] of Object.entries(modelDefaults || {})) if (MODEL_FIELDS[k]) out[MODEL_FIELDS[k]] = v;
  return out;
}
// true when the sampling is still the card's set (the model declares none): the request then sends none of it
function samplingUntouched(s) {
  if (modelDefaults && Object.keys(modelDefaults).length) return false;
  const t = +s.temperature;
  return (t === FALLBACK_SAMPLING.temperature || t === OLD_DEFAULT_TEMPERATURE) && +s.top_p === FALLBACK_SAMPLING.top_p &&
         +s.top_k === FALLBACK_SAMPLING.top_k && !(+s.min_p > 0);
}
// Which settings this page uses, kept per browser (and per app): "default" follows the current default preset
// ("Machine Default" once the configuration wizard ran, else the model's values), "preset:<id>" a saved preset,
// "custom" the values edited and applied here.  Nothing chosen yet = "default".
let chatSel = store.get("chat_sel", "default");
let presetDefault = null;             // the default preset's id (GET /presets), null = the model's values
// the start of the summary message a compaction puts in the request (serve/context_fit.py SUMMARY_PREFIX)
const SUMMARY_PREFIX = "Summary of the earlier part of this conversation (compacted to fit the context):\n\n";
let settings = chatSel === "custom" ? {...DEFAULTS, ...store.get("sampling", {})} : {...DEFAULTS};
if (samplingUntouched(settings)) settings.temperature = DEFAULTS.temperature;   // an old stored 0.6 is shown as the card's value
let messages = store.get("chat", []);
let attachments = [];                 // {name, url}
let busy = null;                      // {controller, msg}

function saveChat() {
  store.set("chat", messages.map((m) => ({...m, images: (m.images || []).map((i) => ({name: i.name})),
                                           files: (m.files || []).map((f) => ({name: f.name}))})));
}
function timeStr(t) { return new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}); }

// a compaction: the summary that replaced the middle of the chat, with its original messages one click away
function summaryEl(m, i) {
  const el = document.createElement("div");
  el.className = "st-msg st-msg--summary";
  el.dataset.i = i;
  el.innerHTML = `<details class="st-collapse summary-block"${m.open ? " open" : ""}><summary>${icon("layers", "st-icon st-icon--sm")}` +
    `<span>${esc(t("cmp.title", {n: (m.original || []).length}))}</span>${icon("chevron", "st-icon st-icon--sm st-chev")}</summary>` +
    `<div class="st-collapse__body"><div class="summary-text">${markdown(m.text || "")}</div>` +
    `<div class="summary-actions"><button type="button" class="st-btn st-btn--secondary" data-sum-orig>${esc(t(m.showOrig ? "cmp.hide" : "cmp.show"))}</button>` +
    `<button type="button" class="st-btn st-btn--secondary" data-sum-undo>${esc(t("cmp.undo"))}</button></div>` +
    (m.showOrig ? `<div class="summary-orig">${(m.original || []).map((o) =>
      `<div class="summary-orig__msg"><strong>${esc(o.role === "user" ? "You" : o.role === "summary" ? "Summary" : health.model)}</strong>` +
      `<div>${o.role === "user" ? esc(o.text || "") : markdown(o.text || o.error || "")}</div></div>`).join("")}</div>` : "") +
    `</div></details>`;
  return el;
}

function msgEl(m, i) {
  if (m.role === "summary") return summaryEl(m, i);
  const el = document.createElement("div");
  el.className = `st-msg st-msg--${m.role}`;
  el.dataset.i = i;
  if (m.role === "user") {
    if (m.files && m.files.length) {
      const wrap = document.createElement("div");
      wrap.className = "msg-images";
      for (const f of m.files) {
        const c = document.createElement("span");
        c.className = "chip";
        c.innerHTML = icon("attach", "st-icon st-icon--sm");
        c.append(f.name);
        wrap.appendChild(c);
      }
      el.appendChild(wrap);
    }
    if (m.images && m.images.length) {
      const wrap = document.createElement("div");
      wrap.className = "msg-images";
      for (const im of m.images) {
        if (im.url) { const img = document.createElement("img"); img.src = im.url; img.alt = im.name || "image"; wrap.appendChild(img); }
        else { const c = document.createElement("span"); c.className = "chip"; c.innerHTML = icon("image", "st-icon st-icon--sm"); c.append(im.name || "image"); wrap.appendChild(c); }
      }
      el.appendChild(wrap);
    }
    const b = document.createElement("div");
    b.className = "st-bubble";
    b.textContent = m.text;
    el.appendChild(b);
    const meta = document.createElement("div");
    meta.className = "st-msg__meta";
    meta.textContent = `You · ${timeStr(m.time)}`;
    el.appendChild(meta);
  } else {
    el.innerHTML = `<details class="st-collapse think" hidden><summary>${icon("thinking", "st-icon st-icon--sm")}<span class="think-title"></span>` +
      `${icon("chevron", "st-icon st-icon--sm st-chev")}</summary><div class="st-collapse__body thinking"></div></details>` +
      `<div class="st-bubble"></div><div class="st-msg__meta"><span class="meta-text"></span>` +
      `<button class="st-btn st-btn--icon" data-msg-copy aria-label="Copy the answer" title="Copy">${icon("copy")}</button></div>`;
    updateAssistant(el, m, false);
  }
  return el;
}
// One MCP tool call in the answer: a compact block (name, state, a one-line preview) that opens to the arguments and
// the result as the model read it.  Its body is built only while open: a result can be 20,000 characters.
const TOOL_STATE = {writing: ["st-badge--reading", "Writing"], running: ["st-badge--generating", "Running"], done: ["", "Done"],
                    error: ["st-badge--error", "Error"], skipped: ["st-badge--queued", "Not run"]};
function toolHtml(t, k) {
  const [cls, label] = TOOL_STATE[t.state] || ["", t.state];
  const args = t.arguments == null ? "" : JSON.stringify(t.arguments, null, 2);
  const preview = t.result != null ? t.result : args.replace(/\s+/g, " ");
  let body = "";
  if (t.open) {
    body = `<div class="tool-call__label">Arguments</div><pre class="tool-call__pre">${esc(args || "(being written)")}</pre>`;
    if (t.result != null) {
      body += `<div class="tool-call__label">${t.ok ? "Result" : "Error"}${t.chars ? ` · ${fmt(t.chars)} characters` : ""}` +
              `${t.truncated ? ", cut for the model" : ""}</div><pre class="tool-call__pre">${esc(t.result)}</pre>`;
    }
  }
  return `<details class="st-collapse tool-call" data-tool="${k}" data-state="${esc(t.state)}"${t.open ? " open" : ""}>` +
    `<summary>${icon("tool", "st-icon st-icon--sm")}<span class="tool-call__name" title="${esc(t.name || "")}">${esc(t.tool || t.name || "tool")}</span>` +
    (t.server ? `<span class="muted small">${esc(t.server)}</span>` : "") +
    `<span class="tool-call__preview muted">${esc(preview.slice(0, 200))}</span>` +
    `<span class="st-badge ${cls}">${esc(label)}</span>${t.ms != null && t.state !== "skipped" ? `<span class="muted small">${fmt(t.ms / 1000, 1)} s</span>` : ""}` +
    `${icon("chevron", "st-icon st-icon--sm st-chev")}</summary><div class="st-collapse__body">${body}</div></details>`;
}
// the answer's text with the tool blocks where the model called them
function answerHtml(m) {
  if (!m.tools || !m.tools.length) return markdown(m.text || "");
  let html = "", pos = 0;
  m.tools.forEach((t, k) => {
    const at = Math.min(Math.max(t.at || 0, pos), m.text.length);
    if (at > pos) html += markdown(m.text.slice(pos, at));
    pos = at;
    html += toolHtml(t, k);
  });
  return html + markdown(m.text.slice(pos));
}
// a tool event from the stream (the `strata_mcp` field of a chunk)
function onTool(m, x) {
  if (x.event === "limit") { m.limit = x.max_rounds; return; }
  m.tools = m.tools || [];
  let t = m.tools.find((y) => y.id === x.id);
  if (!t) { t = {id: x.id, name: x.name, at: m.text.length, rat: m.reasoning.length, state: "writing"}; m.tools.push(t); }
  if (x.event === "call") {
    Object.assign(t, {name: x.name, server: x.server, tool: x.tool, arguments: x.arguments, round: x.round, state: "running"});
  } else if (x.event === "result") {
    Object.assign(t, {result: x.text, ok: x.ok, chars: x.chars, truncated: x.truncated, ms: x.ms,
                      state: x.skipped ? "skipped" : x.ok ? "done" : "error"});
  }
}
function updateAssistant(el, m, streaming) {
  const det = el.querySelector("details.think");
  if (m.reasoning) {
    det.hidden = false;
    const thinkingNow = streaming && !m.text;
    el.querySelector(".think-title").textContent = thinkingNow ? "Thinking…" :
      m.thinkSecs != null ? `Thought for ${fmt(m.thinkSecs, 1)} s` : "Thoughts";
    const body = el.querySelector(".thinking");
    if (det.open || thinkingNow) body.textContent = m.reasoning;
    else body.dataset.pending = "1";
    // open while it streams (if wanted), closed once the answer starts - unless the user toggled it themselves
    if (thinkingNow && settings.show && !det.dataset.touched && !det.open) { det._auto = true; det.open = true; }
    if (!thinkingNow && det.open && !det.dataset.touched) { det._auto = true; det.open = false; }
  }
  const bubble = el.querySelector(".st-bubble");
  if (m.error) {
    bubble.innerHTML = `<div class="msg-error"></div>`;
    bubble.firstChild.textContent = m.error;
  } else if (!m.text && streaming && !(m.tools && m.tools.length)) {
    bubble.innerHTML = m.reasoning ? `<span class="muted cursor">Writing</span>` : `<span class="cursor"></span>`;
  } else {
    bubble.innerHTML = answerHtml(m);
    if (streaming) bubble.classList.add("cursor"); else bubble.classList.remove("cursor");
  }
  el.querySelector(".meta-text").textContent = m.meta || (streaming ? "" : m.stopped ? "Stopped" : "");
  el.querySelector("[data-msg-copy]").hidden = streaming || !m.text;
}
function renderChat() {
  const chat = $("chat");
  chat.querySelectorAll(".st-msg").forEach((e) => e.remove());
  $("chat-empty").hidden = messages.length > 0;
  messages.forEach((m, i) => chat.appendChild(msgEl(m, i)));
  scrollDown(true);
}
function nearBottom() { const s = $("chat-scroll"); return s.scrollHeight - s.scrollTop - s.clientHeight < 120; }
function scrollDown(force) { const s = $("chat-scroll"); if (force || nearBottom()) s.scrollTop = s.scrollHeight; }

$("chat").addEventListener("click", (e) => {
  const cc = e.target.closest("[data-code-copy]");
  if (cc) { copyText(cc.closest(".st-code").querySelector("pre").textContent, cc); return; }
  const mc = e.target.closest("[data-msg-copy]");
  if (mc) { const i = +mc.closest(".st-msg").dataset.i; copyText(messages[i].text, mc); return; }
  const so = e.target.closest("[data-sum-orig]");
  if (so) {
    const i = +so.closest(".st-msg").dataset.i;
    messages[i].showOrig = !messages[i].showOrig;
    messages[i].open = true;
    so.closest(".st-msg").replaceWith(msgEl(messages[i], i));
    return;
  }
  const su = e.target.closest("[data-sum-undo]");
  if (su) {
    if (busy) { toast("warn", "Still writing", "Stop the answer first."); return; }
    const i = +su.closest(".st-msg").dataset.i;
    messages.splice(i, 1, ...(messages[i].original || []));
    saveChat(); renderChat(); updateMeter();
    toast("info", t("cmp.undone"), "", 3000);
    return;
  }
  // a tool block: its open state lives in the message (the answer is rebuilt while it streams), so the click sets it
  const sum = e.target.closest(".tool-call > summary");
  if (sum) {
    e.preventDefault();
    const el = sum.closest(".st-msg"), m = messages[+el.dataset.i], t = m && m.tools && m.tools[+sum.parentElement.dataset.tool];
    if (!t) return;
    t.open = !t.open;
    updateAssistant(el, m, !!busy && busy.msg === m);
  }
});
$("chat").addEventListener("toggle", (e) => {
  const d = e.target;
  if (d.tagName !== "DETAILS" || !d.classList.contains("think")) return;
  if (d._auto) { d._auto = false; return; }          // our own open/close, not the user's
  d.dataset.touched = "1";
  const body = d.querySelector(".thinking");
  if (d.open && body.dataset.pending) { body.textContent = messages[+d.closest(".st-msg").dataset.i].reasoning; delete body.dataset.pending; }
}, true);

function apiMessages() { return apiMessagesWithIds().msgs; }
// the request's messages, and for each the index of the chat message it came from (-1: the system prompt), so a
// compaction the server makes (a range of request messages) maps back onto the chat
function apiMessagesWithIds() {
  const msgs = [], ids = [];
  if (settings.system && settings.system.trim()) { msgs.push({role: "system", content: settings.system}); ids.push(-1); }
  messages.forEach((m, i) => {
    let out;
    if (m.role === "user") {
      const imgs = (m.images || []).filter((x) => x.url);
      const text = userText(m);
      out = [{role: "user", content: imgs.length ? [{type: "text", text},
        ...imgs.map((x) => ({type: "image_url", image_url: {url: x.url}}))] : text}];
    } else if (m.role === "summary") {
      out = [{role: "assistant", content: SUMMARY_PREFIX + (m.text || "")}];
    } else if (!(busy && busy.msg === m)) {            // the answer being asked for now is not history yet
      out = assistantMessages(m);
    } else {
      out = [];
    }
    for (const x of out) { msgs.push(x); ids.push(i); }
  });
  return {msgs, ids};
}
const hasImages = (msgs) => msgs.some((m) => Array.isArray(m.content));

// ------------------------------------------------------------------ the context: meter and policies (POST /chat/fit)
let meterTimer = null, meterSeq = 0;
function fitBody(msgs, policy) {
  return {messages: msgs, policy, reserve: settings.max ? Math.min(+settings.max, 262144) : +settings.reserve || 4096,
          threshold: +settings.threshold || 0.8, keep_recent: +settings.keep || 4};
}
function showMeter(used, limit, estimated) {
  const el = $("ctx-meter");
  if (!limit) { el.hidden = true; return; }
  el.hidden = false;
  const frac = Math.min(1, used / limit);
  $("ctx-meter-fill").style.width = `${(frac * 100).toFixed(1)}%`;
  el.dataset.tone = frac >= 0.95 ? "danger" : frac >= (+settings.threshold || 0.8) ? "warn" : "ok";
  $("ctx-meter-text").textContent = `${kfmt(used)} / ${ctxfmt(limit)}${estimated ? " ~" : ""}`;
  const title = t("ctx.title", {u: fmt(used), l: fmt(limit)}) + (estimated ? ` (${t("ctx.est")})` : "");
  el.title = title;
  el.setAttribute("aria-label", title);
}
// the tokens the chat (and what is being typed) takes, counted by the server's tokenizer; a cautious estimate
// (3 characters a token) when the server cannot count
async function updateMeter() {
  const seq = ++meterSeq;
  const {msgs} = apiMessagesWithIds();
  const draft = $("input").value.trim();
  if (draft) msgs.push({role: "user", content: draft});
  const limit = health.max_context || 0;
  if (!msgs.length) { showMeter(0, limit, false); return; }
  const flat = msgs.map((m) => ({...m, content: Array.isArray(m.content) ? m.content.map((p) => p.text || "[image]").join("\n") : m.content}));
  try {
    const r = await fetch("chat/fit", {method: "POST", headers: headers(true), body: JSON.stringify(fitBody(flat, "stop"))});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const j = await r.json();
    if (seq === meterSeq) showMeter(j.tokens, j.context, false);
  } catch (e) {
    const chars = flat.reduce((s, m) => s + String(m.content || "").length + 12, 0);
    if (seq === meterSeq) showMeter(Math.ceil(chars / 3), limit, true);
  }
}
function meterSoon() { clearTimeout(meterTimer); meterTimer = setTimeout(updateMeter, 700); }

// the context policy before a request: the messages to send, or null when the chat may not be sent as it is
async function fitContext() {
  const {msgs, ids} = apiMessagesWithIds();
  if (!health.max_context) return {msgs};
  const policy = hasImages(msgs) ? "stop" : settings.policy || "stop";   // pictures are counted, never cut
  if (policy === "compact") $("composer-hint").textContent = t("cmp.working");
  let r, j;
  try {
    r = await fetch("chat/fit", {method: "POST", headers: headers(true), body: JSON.stringify(fitBody(msgs, policy))});
    j = await r.json();
  } catch (e) { return {msgs}; }                       // an older server: it checks the context itself
  if (r.status === 404 || r.status === 405) return {msgs};
  if (!r.ok) { toast("error", t("fit.failed"), (j.error && (LANG === "it" && j.error.message_it || j.error.message)) || `HTTP ${r.status}`, 9000); return null; }
  if (!j.fits) {
    toast("error", t("fit.stop"), j.error ? (LANG === "it" ? j.error.message_it : j.error.message) : "", 12000);
    showMeter(j.tokens, j.context, false);
    return null;
  }
  if (j.compacted) {
    const c = j.compacted, a = ids[c.start], b = ids[c.end - 1];
    if (a >= 0 && b >= a) {
      const original = messages.slice(a, b + 1);
      messages.splice(a, b - a + 1, {role: "summary", text: c.summary, original, time: Date.now()});
      saveChat();
      renderChat();
      toast("success", t("cmp.done"), t("cmp.title", {n: original.length}), 5000);
    }
    return {msgs: apiMessagesWithIds().msgs, tokens: j.tokens, context: j.context};
  }
  showMeter(j.tokens, j.context, false);
  return {msgs: j.messages, dropped: j.dropped || 0};
}
// An answer that used MCP tools goes back as the model wrote it: per round the text before the calls, the calls and
// their results (as the model read them), then the rest - so the next question can build on what the tools found.
function assistantMessages(m) {
  const ran = (m.tools || []).filter((t) => t.round != null && t.result != null && t.state !== "skipped");
  // #1392: a turn with no answer text (only reasoning, a stop before the first content token, or an error) still goes
  // back as an assistant turn, so the history keeps alternating and a reasoning model sees that it already answered.
  // The server leaves such a turn out of the prompt itself (serve/frontend.py, #843); reasoning_content rides along.
  if (!ran.length) {
    const msg = {role: "assistant", content: m.text || ""};
    if (!m.text && m.reasoning) msg.reasoning_content = m.reasoning;
    return [msg];
  }
  const out = [];
  let pos = 0;
  for (const r of [...new Set(ran.map((t) => t.round))]) {
    const calls = ran.filter((t) => t.round === r);
    const at = Math.min(Math.max(pos, calls[0].at || 0), m.text.length);
    out.push({role: "assistant", content: m.text.slice(pos, at).trim(),
              tool_calls: calls.map((t) => ({id: t.id, type: "function", function: {name: t.name, arguments: JSON.stringify(t.arguments || {})}}))});
    for (const t of calls) out.push({role: "tool", tool_call_id: t.id, content: t.result});
    pos = at;
  }
  const rest = m.text.slice(pos).trim();
  if (rest) out.push({role: "assistant", content: rest});
  return out;
}

function setBusy(on) {
  $("stop-btn").hidden = !on;
  $("send-btn").disabled = on;
  $("composer-hint").textContent = on ? "" : "Shift+Enter: new line";
}

async function send() {
  const text = $("input").value.trim();
  if ((!text && !attachments.length) || busy) return;
  const sentAttachments = attachments;
  messages.push({role: "user", text, images: attachments.filter((a) => a.kind !== "file"),
                 files: attachments.filter((a) => a.kind === "file"), time: Date.now()});
  attachments = [];
  renderAttachments();
  $("input").value = "";
  autosize();
  renderChat();
  const controller = new AbortController();
  busy = {controller, msg: null};                     // nothing else may be sent while the context is fitted
  setBusy(true);
  const fitted = await fitContext();
  if (!fitted) {                                      // "stop at the limit" (or a failed compaction): the question
    messages.pop();                                   // goes back into the box, nothing was sent
    attachments = sentAttachments;
    renderAttachments();
    $("input").value = text;
    autosize();
    busy = null;
    setBusy(false);
    renderChat();
    return;
  }
  const m = {role: "assistant", text: "", reasoning: "", time: Date.now()};
  if (fitted.dropped) m.dropped = fitted.dropped;
  messages.push(m);
  renderChat();
  const el = $("chat").lastElementChild;
  busy.msg = m;

  const body = {model: health.model, messages: fitted.msgs, stream: true,
                reasoning_effort: settings.thinking};
  if (!(settings.temperature > 0)) {
    body.temperature = 0;
  } else if (!samplingUntouched(settings)) {
    Object.assign(body, {temperature: +settings.temperature, top_p: +settings.top_p, top_k: +settings.top_k});
    if (+settings.min_p > 0) body.min_p = +settings.min_p;
  }
  if (+settings.repeat && +settings.repeat !== 1) body.repetition_penalty = +settings.repeat;
  if (+settings.presence) body.presence_penalty = +settings.presence;
  if (+settings.frequency) body.frequency_penalty = +settings.frequency;
  if (settings.budget !== "" && settings.budget != null && settings.thinking !== "none") body.reasoning_budget_tokens = +settings.budget;
  const stops = String(settings.stop || "").split("\n").map((s) => s.replace(/\\n/g, "\n")).filter((s) => s.length).slice(0, 4);
  if (stops.length) body.stop = stops;
  const fmtSpec = responseFormat(settings);
  if (fmtSpec) body.response_format = fmtSpec;
  if (settings.seed) body.seed = +settings.seed;
  if (settings.max) body.max_tokens = +settings.max;
  if (projectionLoaded()) body.experimental_speed_projection = !!settings.esp;
  if (settings.mcp !== false && mcpInfo.tools > 0) body.strata_mcp = true;   // this server may run MCP tools for it

  let firstAt = null, thinkStart = null, usage = null, frame = 0;
  const paint = () => { frame = 0; updateAssistant(el, m, true); scrollDown(); };
  try {
    const r = await fetch("v1/chat/completions", {method: "POST", headers: headers(true), body: JSON.stringify(body),
                                                   signal: controller.signal});
    if (!r.ok) {
      let msg = `HTTP ${r.status}`;
      try { msg = (await r.json()).error.message || msg; } catch (e) { /* not json */ }
      if (r.status === 401) msg = "This server needs an API key: add it under About > Settings.";
      throw new Error(msg);
    }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line.startsWith("data:")) continue;              // ": keep-alive" comments while a long prompt is read
        const data = line.slice(5).trim();
        if (data === "[DONE]") continue;
        let j;
        try { j = JSON.parse(data); } catch (e) { continue; }
        if (j.error) throw new Error(j.error.message || "the engine reported an error");
        if (j.usage) usage = j.usage;
        if (j.strata_structured) m.structured = j.strata_structured;
        if (j.strata_mcp) onTool(m, j.strata_mcp);
        const d = (j.choices && j.choices[0] && j.choices[0].delta) || {};
        const lastTool = m.tools && m.tools.length ? m.tools[m.tools.length - 1] : null;   // a new round after a tool
        if (d.reasoning_content) {
          if (!firstAt) firstAt = performance.now();
          if (!thinkStart) thinkStart = performance.now();
          if (lastTool && m.reasoning && lastTool.rat === m.reasoning.length) m.reasoning += "\n\n";
          m.reasoning += d.reasoning_content;
        }
        if (d.content) {
          if (!firstAt) firstAt = performance.now();
          if (thinkStart && m.thinkSecs == null) m.thinkSecs = (performance.now() - thinkStart) / 1000;
          if (lastTool && m.text && lastTool.at === m.text.length) m.text += "\n\n";
          m.text += d.content;
        }
        if (!frame) frame = requestAnimationFrame(paint);
      }
    }
  } catch (e) {
    if (e.name === "AbortError") m.stopped = true;
    else { m.error = e.message || String(e); toast("error", "The request failed", m.error, 6000); }
  }
  if (thinkStart && m.thinkSecs == null) m.thinkSecs = (performance.now() - thinkStart) / 1000;
  const n = usage ? usage.completion_tokens : null;
  if (n && firstAt) {
    const secs = (performance.now() - firstAt) / 1000;
    m.meta = `${fmt(n)} tokens${secs > 0.25 ? ` · ${fmt(n / secs, 1)} tok/s` : ""}${m.stopped ? " · stopped" : ""}` +
             (projectionLoaded() ? (settings.esp ? " · projection on" : " · projection off") : "");
  } else if (m.stopped) {
    m.meta = "Stopped";
  }
  for (const t of m.tools || []) if (t.state === "writing" || t.state === "running") { t.state = "skipped"; t.ms = null; }
  const ran = (m.tools || []).filter((t) => t.state === "done" || t.state === "error").length;
  if (ran) m.meta = `${m.meta ? `${m.meta} · ` : ""}${ran} tool call${ran > 1 ? "s" : ""}`;
  if (m.limit) m.meta = `${m.meta || ""} · stopped at the limit of ${m.limit} tool rounds (mcp.max_rounds)`;
  if (m.structured) m.meta = `${m.meta ? `${m.meta} · ` : ""}${t("cs.format.note").split(":")[0]}` +
    (m.structured.attempts > 1 ? ` (${m.structured.attempts}×)` : "");
  if (m.dropped) m.meta = `${m.meta ? `${m.meta} · ` : ""}${t("roll.note", {n: m.dropped})}`;
  busy = null;
  setBusy(false);
  if (frame) cancelAnimationFrame(frame);
  updateAssistant(el, m, false);
  saveChat();
  scrollDown();
  updateMeter();
}
// the response_format of the Chat settings, or null (text)
function responseFormat(s) {
  if (s.format === "json_object") return {type: "json_object"};
  if (s.format === "json_schema") {
    try { return {type: "json_schema", json_schema: {name: s.schema_name || "answer", strict: true, schema: JSON.parse(s.schema)}}; }
    catch (e) { return null; }
  }
  return null;
}

$("composer").onsubmit = (e) => { e.preventDefault(); send(); };
$("stop-btn").onclick = () => { if (busy) busy.controller.abort(); };
$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
});
function autosize() { const t = $("input"); t.style.height = "auto"; t.style.height = `${Math.min(t.scrollHeight, innerHeight * 0.4)}px`; }
$("input").addEventListener("input", () => { autosize(); meterSoon(); });
$("ctx-meter").onclick = () => { openDrawer(true); setTimeout(() => $("s-policy").scrollIntoView({block: "center"}), 250); };

$("new-btn").onclick = () => {
  if (busy) { toast("warn", "Still writing", "Stop the answer first."); return; }
  if (!messages.length) return;
  const backup = messages;
  messages = [];
  saveChat();
  renderChat();
  updateMeter();
  toast("info", "New chat", "The last one was cleared.", 6000, {label: "Undo", run: () => { messages = backup; saveChat(); renderChat(); updateMeter(); }});
};
$("export-btn").onclick = () => {
  if (!messages.length) { toast("info", "Nothing to save yet"); return; }
  const tools = (m) => (m.tools || []).filter((t) => t.result != null).map((t) =>
    `<details><summary>Tool ${t.server ? `${t.server} / ` : ""}${t.tool || t.name}${t.ok ? "" : " (error)"}</summary>\n\n` +
    `\`\`\`json\n${JSON.stringify(t.arguments || {}, null, 2)}\n\`\`\`\n\n\`\`\`\n${t.result}\n\`\`\`\n\n</details>\n\n`).join("");
  const md = messages.map((m) => m.role === "user" ? `## You\n\n${m.text}\n` :
    m.role === "summary" ? `## ${t("cmp.title", {n: (m.original || []).length})}\n\n${m.text}\n` :
    `## ${health.model}\n\n${m.reasoning ? `<details><summary>Thinking</summary>\n\n${m.reasoning}\n\n</details>\n\n` : ""}${tools(m)}${m.text || m.error || ""}\n`).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([md], {type: "text/markdown"}));
  a.download = `strata-chat-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};

// pictures and text files: the attach button, dropping them on the chat, or pasting a picture (issue #30)
const TEXT_EXT = /\.(txt|md|markdown|rst|tex|py|pyi|ipynb|js|mjs|cjs|ts|tsx|jsx|vue|svelte|json|jsonl|csv|tsv|log|ya?ml|toml|ini|cfg|conf|env|xml|html?|css|scss|less|c|cc|cpp|cxx|h|hh|hpp|cu|cuh|rs|go|java|kt|kts|swift|rb|php|pl|lua|r|jl|scala|sql|sh|bash|zsh|fish|ps1|psm1|bat|cmd|diff|patch|gradle|cmake|mk|dockerfile|gitignore|proto|graphql)$/i;
const MAX_TEXT_FILE = 512 * 1024;
function isTextFile(f) {
  return f.type.startsWith("text/") || /json|xml|javascript|yaml|toml|x-sh|x-python/.test(f.type) ||
         TEXT_EXT.test(f.name) || /(^|[\\/])(makefile|dockerfile|readme|license)$/i.test(f.name);
}
function addFiles(files) {
  for (const f of files) {
    if (f.type.startsWith("image/")) {
      if (!health.images) { toast("warn", "Pictures are off", "This model was set up for text only."); continue; }
      if (f.size > 20e6) { toast("warn", "Picture too large", `${f.name} is over 20 MB.`); continue; }
      const r = new FileReader();
      r.onload = () => { attachments.push({kind: "image", name: f.name || "pasted image", url: r.result}); renderAttachments(); };
      r.readAsDataURL(f);
      continue;
    }
    if (!isTextFile(f)) { toast("warn", "Not a text file", `${f.name}: attach text files (code, notes, logs, data)${health.images ? " or pictures" : ""}.`); continue; }
    if (f.size > MAX_TEXT_FILE) { toast("warn", "File too large", `${f.name} is over 512 KB.`); continue; }
    const r = new FileReader();
    r.onload = () => {
      const text = String(r.result);
      if (text.includes("\u0000")) { toast("warn", "Not a text file", `${f.name} looks like a binary file.`); return; }
      attachments.push({kind: "file", name: f.name, text});
      renderAttachments();
    };
    r.readAsText(f);
  }
}
// a file's text in the message, fenced with more backticks than it contains itself
function fileBlock(f) {
  const longest = Math.max(2, ...(f.text.match(/`+/g) || []).map((s) => s.length));
  const fence = "`".repeat(longest + 1);
  return `File: ${f.name}\n${fence}\n${f.text}\n${fence}`;
}
function userText(m) {
  const files = (m.files || []).filter((f) => f.text != null);
  return [m.text, ...files.map(fileBlock)].filter((s) => s).join("\n\n");
}
function renderAttachments() {
  const box = $("attachments");
  box.hidden = !attachments.length;
  box.innerHTML = "";
  attachments.forEach((a, i) => {
    const c = document.createElement("span");
    c.className = "chip";
    c.innerHTML = icon(a.kind === "file" ? "attach" : "image", "st-icon st-icon--sm");
    c.append(a.name);
    const x = document.createElement("button");
    x.type = "button"; x.className = "st-btn st-btn--icon"; x.setAttribute("aria-label", "Remove");
    x.innerHTML = icon("trash");
    x.onclick = () => { attachments.splice(i, 1); renderAttachments(); };
    c.appendChild(x);
    box.appendChild(c);
  });
}
$("attach-btn").onclick = () => $("file").click();
// drop files on the chat or the message box
for (const id of ["chat", "composer"]) {
  const el = $(id);
  el.addEventListener("dragover", (e) => {
    if (![...(e.dataTransfer || {}).types || []].includes("Files")) return;
    e.preventDefault();
    $("composer").classList.add("dragging");
  });
  el.addEventListener("dragleave", () => $("composer").classList.remove("dragging"));
  el.addEventListener("drop", (e) => {
    $("composer").classList.remove("dragging");
    if (!e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault();
    addFiles(e.dataTransfer.files);
    $("input").focus();
  });
}
$("file").onchange = () => { addFiles($("file").files); $("file").value = ""; };
$("input").addEventListener("paste", (e) => {
  if (!health.images) return;
  const files = [...(e.clipboardData || {}).files || []].filter((f) => f.type.startsWith("image/"));
  if (files.length) { e.preventDefault(); addFiles(files); }
});

// ------------------------------------------------------------------ the Chat settings drawer
function openDrawer(open) {
  $("drawer").dataset.open = String(open);
  $("drawer").setAttribute("aria-hidden", String(!open));
  $("scrim").hidden = !open;
  if (open) { loadDrawer(); loadShared(); loadMcp(); loadPresets().then(() => fillPresets()); setTimeout(() => $("drawer-close").focus(), 50); }
  else if (tab === "chat") $("sampling-btn").focus();
}
const segPick = (id, v) => { for (const b of $(id).children) b.setAttribute("aria-checked", String(b.dataset.v === v)); };
const segGet = (id, d) => { const b = [...$(id).children].find((x) => x.getAttribute("aria-checked") === "true"); return b ? b.dataset.v : d; };
function loadDrawer(s = settings) {
  s = {...modelBase(), ...s};
  segPick("s-thinking", s.thinking);
  $("s-temp").value = s.temperature; $("s-topp").value = s.top_p; $("s-topk").value = s.top_k;
  $("s-minp").value = s.min_p; $("s-repeat").value = s.repeat; $("s-presence").value = s.presence; $("s-frequency").value = s.frequency;
  $("s-max").value = s.max; $("s-seed").value = s.seed; $("s-budget").value = s.budget;
  $("s-stop").value = s.stop; $("s-system").value = s.system;
  $("s-format").value = s.format; $("s-schema-name").value = s.schema_name; $("s-schema").value = s.schema;
  segPick("s-policy", s.policy);
  $("s-threshold").value = s.threshold; $("s-keep").value = s.keep; $("s-reserve").value = s.reserve;
  $("s-show").setAttribute("aria-checked", String(!!s.show));
  $("s-esp").setAttribute("aria-checked", String(s.esp !== false));
  $("esp-row").hidden = !projectionLoaded();
  $("s-mcp").setAttribute("aria-checked", String(s.mcp !== false));
  $("s-share").setAttribute("aria-checked", String(sharedOn));
  outputs();
}
function readDrawer() {
  const on = (id) => $(id).getAttribute("aria-checked") === "true";
  return {thinking: segGet("s-thinking", "high"), temperature: +$("s-temp").value, top_p: +$("s-topp").value,
          top_k: +$("s-topk").value, min_p: +$("s-minp").value, repeat: +$("s-repeat").value,
          presence: +$("s-presence").value, frequency: +$("s-frequency").value,
          max: $("s-max").value.trim(), seed: $("s-seed").value.trim(), budget: $("s-budget").value.trim(),
          stop: $("s-stop").value, system: $("s-system").value,
          format: $("s-format").value, schema_name: $("s-schema-name").value.trim() || "answer", schema: $("s-schema").value,
          policy: segGet("s-policy", "stop"), threshold: +$("s-threshold").value,
          keep: Math.max(1, Math.min(64, +$("s-keep").value || 4)), reserve: Math.max(256, +$("s-reserve").value || 4096),
          show: on("s-show"), esp: on("s-esp"), mcp: on("s-mcp")};
}
// "Use for other apps too": the server keeps these settings as every client's defaults (GET/POST /settings)
let sharedOn = false;
async function loadShared() {
  try {
    const r = await fetch("settings", {headers: headers()});
    if (r.ok) sharedOn = !!(await r.json()).shared;
  } catch (e) { /* an older server: the switch just stays off */ }
  $("s-share").setAttribute("aria-checked", String(sharedOn));
}
function sharedDefaults(s) {
  const d = {reasoning_effort: s.thinking};
  if (!(+s.temperature > 0)) d.temperature = 0;
  else if (!samplingUntouched(s)) Object.assign(d, {temperature: +s.temperature, top_p: +s.top_p, top_k: +s.top_k});
  if (s.seed) d.seed = +s.seed;
  if (s.max) d.max_tokens = +s.max;
  if (s.budget !== "" && s.budget != null) d.reasoning_budget_tokens = +s.budget;
  if (projectionLoaded()) d.experimental_speed_projection = s.esp !== false;
  return d;
}
async function saveShared(on, s) {
  const r = await fetch("settings", {method: "POST", headers: headers(true),
                                      body: JSON.stringify({defaults: on ? sharedDefaults(s) : null})});
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try { msg = (await r.json()).error.message || msg; } catch (e) { /* not json */ }
    throw new Error(msg);
  }
  sharedOn = !!(await r.json()).shared;
}
// the engine was started with the experimental-speed-projection control vector (INFO cvec=...)
function projectionLoaded() {
  const c = lastMetrics && lastMetrics.engine ? lastMetrics.engine.cvec : 0;
  return !!c && c !== "0";
}
// a JSON Schema typed in the drawer: JSON, an object, and one whose root accepts only objects (the server's rule)
function schemaProblem(text) {
  let s;
  try { s = JSON.parse(text); } catch (e) { return e.message; }
  if (!s || typeof s !== "object" || Array.isArray(s)) return "the schema must be a JSON object";
  const objects = (n) => n && typeof n === "object" && (n.type === "object" ||
    ["anyOf", "oneOf"].some((k) => Array.isArray(n[k]) && n[k].length && n[k].every(objects)));
  if (!objects(s)) return 'its root must accept only objects ("type": "object")';
  return "";
}
function outputs() {
  const temp = +$("s-temp").value;
  $("o-temp").textContent = temp === 0 ? "0 · greedy" : temp.toFixed(2);
  $("o-topp").textContent = (+$("s-topp").value).toFixed(2);
  $("o-topk").textContent = $("s-topk").value;
  $("o-minp").textContent = +$("s-minp").value ? (+$("s-minp").value).toFixed(2) : "off";
  $("o-repeat").textContent = +$("s-repeat").value === 1 ? "1.00 · off" : (+$("s-repeat").value).toFixed(2);
  $("o-presence").textContent = (+$("s-presence").value).toFixed(2);
  $("o-frequency").textContent = (+$("s-frequency").value).toFixed(2);
  const think = segGet("s-thinking", null);
  $("o-thinking").textContent = think ? {none: "answers right away", low: "short", medium: "medium", high: "thorough (default)"}[think] : "";
  for (const id of ["s-topp", "s-topk", "s-minp"]) $(id).disabled = temp === 0;
  $("s-budget").disabled = think === "none";
  const fmtv = $("s-format").value;
  $("s-schema-box").hidden = fmtv !== "json_schema";
  $("s-format-note").hidden = fmtv === "text";
  if (fmtv === "json_schema") {
    const p = $("s-schema").value.trim() ? schemaProblem($("s-schema").value) : "empty";
    $("s-schema-msg").textContent = p ? t("cs.schema.bad", {e: p}) : t("cs.schema.ok");
    $("s-schema-msg").dataset.tone = p ? "danger" : "ok";
    $("s-schema").setAttribute("aria-invalid", String(!!p));
  }
  const pol = segGet("s-policy", "stop");
  $("s-policy-hint").textContent = t(`cs.pol.h.${pol}`);
  $("s-threshold-field").hidden = pol !== "compact";
  $("s-keep-field").hidden = pol === "stop";
  $("o-threshold").textContent = `${Math.round(+$("s-threshold").value * 100)}%`;
}
for (const id of ["s-thinking", "s-policy"]) for (const b of $(id).children) b.onclick = () => { segPick(id, b.dataset.v); outputs(); };
for (const id of ["s-temp", "s-topp", "s-topk", "s-minp", "s-repeat", "s-presence", "s-frequency", "s-threshold", "s-schema"]) $(id).oninput = outputs;
$("s-format").onchange = () => {
  if ($("s-format").value === "json_schema" && !$("s-schema").value.trim()) {
    $("s-schema").value = JSON.stringify({type: "object", properties: {answer: {type: "string"}}, required: ["answer"],
                                          additionalProperties: false}, null, 2);
  }
  outputs();
};
for (const id of ["s-show", "s-esp", "s-mcp", "s-share"]) $(id).onclick = () => $(id).setAttribute("aria-checked", String($(id).getAttribute("aria-checked") !== "true"));
// "Model defaults": the values the model's GGUF recommends (or the generic ones, said in the note)
$("s-reset").onclick = () => { loadDrawer(modelBase()); $("s-preset").value = ""; showActive(); };
// "Ripristina Machine Default": the preset the configuration wizard saved
$("s-md").onclick = () => {
  const p = presets.find((x) => x.id === MACHINE_PRESET);
  if (!p) return;
  loadDrawer({...modelBase(), ...p.data});
  $("s-preset").value = presetDefault === MACHINE_PRESET ? "__default__" : p.id;
  showActive();
};
$("s-apply").onclick = async () => {
  const s = readDrawer();
  if (s.format === "json_schema" && schemaProblem(s.schema)) { toast("error", t("cs.schema.bad", {e: schemaProblem(s.schema)}), "", 6000); $("s-schema").focus(); return; }
  settings = s;
  // what this page now follows: the chosen preset (or the default) while its values are unchanged, else "custom"
  const pick = $("s-preset").value;
  const same = (a) => SETTING_KEYS.every((k) => String(a[k] ?? "") === String(s[k] ?? ""));
  if (pick === "__default__" && same(defaultSettings())) chatSel = "default";
  else if (pick && pick !== "__default__" && presets.some((p) => p.id === pick && same({...modelBase(), ...p.data}))) chatSel = `preset:${pick}`;
  else chatSel = "custom";
  store.set("chat_sel", chatSel);
  store.set("sampling", settings);
  const share = $("s-share").getAttribute("aria-checked") === "true";
  openDrawer(false);
  meterSoon();
  if (share || sharedOn) {
    try {
      await saveShared(share, settings);
      toast("success", "Sampling saved", share ? "Other apps (omp, API clients) use these settings from their next request."
                                               : "Other apps use their own settings again.");
    } catch (e) {
      toast("error", "Saved here, but not for other apps", e.message, 6000);
    }
    return;
  }
  toast("success", "Sampling saved", settings.temperature === 0 ? "Greedy: the same question gives the same answer." : "");
};
$("sampling-btn").onclick = () => openDrawer(true);
$("drawer-close").onclick = () => openDrawer(false);
$("scrim").onclick = () => openDrawer(false);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("drawer").dataset.open === "true") openDrawer(false); });

// ------------------------------------------------------------------ inference presets (GET/POST /presets; this browser
// keeps a copy, used when the server cannot be reached)
let presets = [];
function presetSummary(d) {
  const think = {none: "no reasoning", low: "reasoning low", medium: "reasoning medium", high: "reasoning high"}[d.thinking] || "";
  const bits = [`temp ${(+d.temperature).toFixed(1)}`, think, d.max ? `max ${kfmt(+d.max)}` : null,
                {stop: null, rolling: t("cs.pol.rolling").toLowerCase(), compact: t("cs.pol.compact").toLowerCase()}[d.policy],
                d.format === "json_schema" ? "JSON schema" : d.format === "json_object" ? "JSON" : null,
                d.system ? "system prompt" : null];
  return bits.filter(Boolean).join(" · ");
}
const MACHINE_PRESET = "machine-default";      // serve/loader.py MACHINE_ID: the wizard's preset
const SETTING_KEYS = Object.keys(DEFAULTS);
function defaultPreset() { return presets.find((p) => p.id === presetDefault) || null; }
function defaultSettings() { const d = defaultPreset(); return d ? {...modelBase(), ...d.data} : modelBase(); }
// the settings this page follows (chatSel above): a preset that was deleted falls back to the default
function resolveSettings() {
  if (chatSel.startsWith("preset:")) {
    const p = presets.find((x) => x.id === chatSel.slice(7));
    if (p) return {...modelBase(), ...p.data};
    chatSel = "default";
    store.set("chat_sel", chatSel);
  }
  if (chatSel === "custom") return {...modelBase(), ...store.get("sampling", {})};
  return defaultSettings();
}
function selValue() { return chatSel === "default" ? "__default__" : chatSel.startsWith("preset:") ? chatSel.slice(7) : ""; }
function fillPresets(selected = selValue()) {
  const d = defaultPreset();
  $("s-preset").innerHTML = `<option value="__default__">${esc(t("cs.p.default", {n: d ? d.name : t("cs.p.modelvals")}))}</option>` +
    `<option value="">${esc(t("cs.p.none"))}</option>` +
    presets.map((p) => `<option value="${esc(p.id)}">${esc(p.name)} — ${esc(presetSummary(p.data || {}))}</option>`).join("");
  $("s-preset").value = [...$("s-preset").options].some((o) => o.value === selected) ? selected : "__default__";
  const cur = presets.find((p) => p.id === $("s-preset").value);
  $("s-p-rename").disabled = $("s-p-delete").disabled = !cur;
  $("s-p-default").disabled = !cur || cur.id === presetDefault;
  $("s-md").hidden = !presets.some((p) => p.id === MACHINE_PRESET);
  showActive();
}
// "In use": what this page follows now, and where the model's starting values come from
function showActive() {
  const v = $("s-preset").value, d = defaultPreset();
  const p = presets.find((x) => x.id === v);
  $("s-active").textContent = v === "__default__" ? t("cs.active.default", {n: d ? d.name : t("cs.p.modelvals")}) :
    p ? t("cs.active.preset", {n: p.name}) : t("cs.active.custom");
  const md = modelDefaults || {};
  const bits = ["temperature", "top_p", "top_k", "min_p", "repetition_penalty"].filter((k) => md[k] != null)
    .map((k) => `${{temperature: "temp", top_p: "top-p", top_k: "top-k", min_p: "min-p", repetition_penalty: "repeat"}[k]} ${md[k]}`);
  $("s-model-note").textContent = modelDefaults === null ? "" : bits.length ? t("cs.model.from", {v: bits.join(" · ")}) :
    t("cs.model.none", {v: `temp ${FALLBACK_SAMPLING.temperature} · top-p ${FALLBACK_SAMPLING.top_p} · top-k ${FALLBACK_SAMPLING.top_k}`});
}
async function loadPresets() {
  try {
    const r = await fetch("presets", {headers: headers()});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const j = await r.json();
    presets = j.items || [];
    presetDefault = j.default || null;
    store.set("presets", presets);
    store.set("preset_default", presetDefault);
  } catch (e) { presets = store.get("presets", []); presetDefault = store.get("preset_default", null); }
}
// the model's recommended sampling (GET /props), then the settings this page follows
async function loadModelDefaults() {
  try {
    const r = await fetch("props", {headers: headers()});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    modelDefaults = (await r.json()).model_defaults || {};
  } catch (e) { modelDefaults = modelDefaults || {}; }
}
async function initChatSettings() {
  await Promise.all([loadModelDefaults(), loadPresets()]);
  settings = resolveSettings();
  meterSoon();
}
async function presetAction(body) {
  try {
    const r = await fetch("presets", {method: "POST", headers: headers(true), body: JSON.stringify(body)});
    const j = await r.json();
    if (!r.ok) throw new Error((j.error && (LANG === "it" && j.error.message_it || j.error.message)) || `HTTP ${r.status}`);
    presets = j.items || [];
    presetDefault = j.default || null;
    store.set("presets", presets);
    return true;
  } catch (e) {
    if (e instanceof TypeError) {                      // no server: this browser's copy
      if (body.action === "save") {
        const same = presets.find((p) => p.name === body.name);
        if (same) same.data = body.data; else presets.push({id: `local-${Date.now()}`, name: body.name, data: body.data});
      } else if (body.action === "rename") { const p = presets.find((x) => x.id === body.id); if (p) p.name = body.name; }
      else if (body.action === "delete") presets = presets.filter((x) => x.id !== body.id);
      else if (body.action === "import") for (const x of body.items || []) presets.push({id: `local-${Date.now()}-${presets.length}`, ...x});
      store.set("presets", presets);
      toast("warn", t("cs.p.local"), "", 5000);
      return true;
    }
    toast("error", t("ld.p.failed"), e.message, 7000);
    return false;
  }
}
$("s-preset").onchange = () => {
  const v = $("s-preset").value;
  const p = presets.find((x) => x.id === v);
  if (p) loadDrawer({...modelBase(), ...p.data});
  else if (v === "__default__") loadDrawer(defaultSettings());
  else if (v === "") loadDrawer({...modelBase(), ...store.get("sampling", {})});
  fillPresets(v);
};
$("s-p-default").onclick = async () => {
  const cur = presets.find((x) => x.id === $("s-preset").value);
  if (cur && await presetAction({action: "set_default", id: cur.id})) {
    fillPresets("__default__");
    toast("success", t("cs.p.defaultset", {n: cur.name}), "", 3000);
  }
};
$("s-p-save").onclick = async () => {
  const cur = presets.find((x) => x.id === $("s-preset").value);
  const name = prompt(t("cs.p.name"), cur ? cur.name : "");
  if (!name || !name.trim()) return;
  if (await presetAction({action: "save", name: name.trim(), data: readDrawer()})) {
    const p = presets.find((x) => x.name === name.trim().replace(/\s+/g, " "));
    fillPresets(p ? p.id : "");
    toast("success", t("cs.p.saved"), name, 3000);
  }
};
$("s-p-rename").onclick = async () => {
  const cur = presets.find((x) => x.id === $("s-preset").value);
  if (!cur) return;
  const name = prompt(t("ld.p.newname"), cur.name);
  if (name && name.trim() && await presetAction({action: "rename", id: cur.id, name: name.trim()})) fillPresets(cur.id);
};
$("s-p-delete").onclick = async () => {
  const cur = presets.find((x) => x.id === $("s-preset").value);
  if (!cur || !confirm(t("ld.p.confirmdel", {n: cur.name}))) return;
  if (await presetAction({action: "delete", id: cur.id})) { fillPresets("__default__"); toast("info", t("cs.p.deleted"), "", 3000); }
};
$("s-p-export").onclick = () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify({kind: "strata-inference-presets", version: 1,
    items: presets.map(({name, data}) => ({name, data}))}, null, 1)], {type: "application/json"}));
  a.download = "strata-inference-presets.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};
$("s-p-import").onclick = () => $("s-p-file").click();
$("s-p-file").onchange = async () => {
  const f = $("s-p-file").files[0];
  $("s-p-file").value = "";
  if (!f) return;
  try {
    const doc = JSON.parse(await f.text());
    const items = Array.isArray(doc) ? doc : doc.items;
    if (await presetAction({action: "import", items})) { fillPresets(""); toast("success", t("ld.p.imported", {n: items.length}), "", 3000); }
  } catch (e) { toast("error", t("ld.p.failed"), e.message, 7000); }
};

// ------------------------------------------------------------------ language
// the language: one per-user setting for this page, the app and the scripts (POST /lang), English by default
$("lang-select").value = LANG_SAVED || "auto";
$("lang-select").onchange = async () => {
  const v = $("lang-select").value;
  try { localStorage.setItem("strata.lang", v); } catch (e) { /* ignore */ }
  try { await fetch("lang", {method: "POST", headers: headers(true), body: JSON.stringify({lang: v})}); } catch (e) { /* kept here */ }
  location.reload();
};
applyI18n();
initQuick();

// ------------------------------------------------------------------ start
setBusy(false);
renderChat();
const startQuestion = new URLSearchParams(location.search).get("q");   // /?q=... starts a chat (a shortcut)
if (startQuestion) history.replaceState(null, "", location.pathname + location.hash);
loadHealth().then(loadMcp).then(initChatSettings).then(() => { updateMeter(); if (startQuestion) { $("input").value = startQuestion; send(); } });
showTab(location.hash.slice(1) || "chat");
poll();

// ------------------------------------------------------------------ images (POST /v1/images/generations)
$("img-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const prompt = $("img-prompt").value.trim();
  if (!prompt) return;
  const body = {prompt, size: $("img-size").value, response_format: "b64_json"};
  if ($("img-seed").value !== "") body.seed = Number($("img-seed").value);
  $("img-go").disabled = true;
  const t0 = performance.now();
  $("img-hint").textContent = "Generating\u2026 (a minute or more on a small GPU)";
  try {
    const r = await fetch("v1/images/generations", {method: "POST", headers: headers(true), body: JSON.stringify(body)});
    const j = await r.json();
    if (!r.ok) throw new Error((j.error && j.error.message) || r.statusText);
    for (const d of j.data) {
      const fig = document.createElement("figure");
      const img = document.createElement("img");
      img.src = "data:image/png;base64," + d.b64_json;
      img.alt = prompt;
      const cap = document.createElement("figcaption");
      cap.textContent = `${j.size}, seed ${d.seed}, ${((performance.now() - t0) / 1000).toFixed(0)} s: ${prompt}`;
      fig.append(img, cap);
      $("img-results").prepend(fig);
    }
    $("img-hint").textContent = "Done. Right-click an image to save it.";
  } catch (e) {
    $("img-hint").textContent = "";
    toast("error", "No image", String(e.message || e), 8000);
  } finally {
    $("img-go").disabled = false;
  }
};
