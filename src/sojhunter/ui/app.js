"use strict";

// ---------------------------------------------------------------- translations
// /api/i18n gives the active language and its texts; T() fills {placeholders}.
let STRINGS = {};
let LANG = "es";
function T(key, params) {
  let text = STRINGS[key];
  if (text === undefined) return key;
  if (params) for (const [k, v] of Object.entries(params)) text = text.split("{" + k + "}").join(String(v));
  return text;
}
const locale = () => (LANG === "en" ? "en-US" : "es-ES");

async function loadI18n() {
  try {
    const r = await fetch("/api/i18n", { cache: "no-store" });
    const d = await r.json();
    STRINGS = d.strings || {};
    LANG = d.lang || LANG;
  } catch (e) { /* keep the Spanish text of the page */ }
  document.documentElement.lang = LANG;
  if (!Object.keys(STRINGS).length) return;
  for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = T(el.dataset.i18n);
  for (const attr of ["placeholder", "aria-label", "title", "alt"]) {
    for (const el of document.querySelectorAll(`[data-i18n-${attr}]`)) el.setAttribute(attr, T(el.getAttribute(`data-i18n-${attr}`)));
  }
}

const $ = (id) => document.getElementById(id);
let state = null;
let formLoaded = false;
let busy = false;

async function api(path, body) {
  const opts = body === undefined ? { method: "POST" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, opts);
  let data = {};
  try { data = await r.json(); } catch (e) { /* empty */ }
  return { ok: r.ok, ...data };
}

function fmtNum(n) {
  return Number(n).toLocaleString(locale());
}

function fmtDec(x, digits) {
  return x === null || x === undefined ? "—" : Number(x).toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: false });
}

// ---------------------------------------------------------------- render
function render(s) {
  state = s;
  $("total").textContent = fmtNum(s.encounters);
  $("rate").textContent = s.rate;
  renderOdds(s);
  const phase = $("phase");
  if (s.running) {
    const cal = s.calibration ? T("ui.calibrating", { done: s.calibration[0], total: s.calibration[1] }) : "";
    phase.textContent = cal + T(STRINGS["phase." + s.phase] ? "phase." + s.phase : "phase.starting");
    phase.classList.add("on");
  } else {
    phase.textContent = T("phase.stopped");
    phase.classList.remove("on");
  }
  $("startBtn").hidden = s.running;
  $("stopBtn").hidden = !s.running;
  $("startBtn").disabled = busy;

  const pad = s.pad || { level: "checking", text: "" };
  const lvl = { ok: "ok", warn: "warn", bad: "bad" }[pad.level] || "";
  $("dotPad").className = "dot " + lvl;
  $("padDot").className = "dot " + lvl;
  $("padText").textContent = pad.text;
  $("padText").closest(".pad-status").className = "pad-status " + lvl;
  $("checkPad").disabled = s.running || pad.level === "checking";
  $("dotCap").className = "dot " + (s.capture_ok ? "ok" : "bad");

  const tag = $("screenTag");
  tag.hidden = !s.running || !s.screen;
  tag.textContent = s.screen ? T("ui.screen", { screen: s.screen }) : "";

  const msg = $("videoMsg");
  if (!s.capture_ok) {
    msg.hidden = false;
    $("videoText").textContent = s.capture_error
      ? T("ui.cap_busy")
      : T("ui.cap_opening");
    $("retryCap").hidden = !s.capture_error;
  } else {
    msg.hidden = true;
    ensureStream();
  }

  const b = s.last_stop;
  const banner = $("banner");
  if (b && !s.running) {
    banner.hidden = false;
    banner.className = "banner " + (b.kind === "shiny" || b.kind === "check" ? "" : b.kind);
    $("bannerTitle").textContent = `${T(STRINGS["stop_title." + b.kind] ? "stop_title." + b.kind : "stop_title.user")} · ${b.time}`;
    $("bannerText").textContent = b.reason;
    $("bannerClip").textContent = b.clip ? T("ui.clip_saved", { path: b.clip }) : "";
  } else {
    banner.hidden = true;
  }

  const rows = $("rows");
  rows.replaceChildren();
  if (!s.recent.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 5;
    td.className = "empty";
    td.textContent = T("ui.no_encounters");
    tr.append(td);
    rows.append(tr);
  }
  for (const r of s.recent) {
    const tr = document.createElement("tr");
    const cells = [
      fmtNum(r.n),
      r.time,
      r.flee ? T("ui.result_normal") : T("ui.result_odd", { reasons: (r.reasons || []).join("; ") }),
      fmtDec(r.sparkle, 1),
      r.gap === null ? "—" : fmtDec(r.gap, 2) + " s",
    ];
    cells.forEach((text, i) => {
      const td = document.createElement("td");
      td.textContent = text;
      if (i === 2) td.className = r.flee ? "ok" : "warn";
      tr.append(td);
    });
    rows.append(tr);
  }

  const padOff = s.running || padBusy;
  document.querySelectorAll("#pad .pk").forEach((b) => { b.disabled = padOff; });
  $("padNote").textContent = T(s.running ? "ui.pad_stop_first" : "ui.pad_only_stopped");

  if (!formLoaded) fillForm(s.settings);
  for (const id of ["port", "capture"]) $(id).disabled = s.running;
  $("lanNote").hidden = !s.settings.lan;
  $("lanNote").textContent = s.lan_url
    ? T("ui.lan_url", { url: s.lan_url })
    : T("ui.lan_note");
}

function fillForm(cfg) {
  formLoaded = true;
  setSelect("port", cfg.port);
  setSelect("capture", cfg.capture);
  $("max_encounters").value = cfg.max_encounters || "";
  $("discord_every").value = cfg.discord_every || "";
  for (const k of ["beep", "save_clip", "switch_capture", "lan"]) $(k).checked = !!cfg[k];
  $("discord_webhook").placeholder = cfg.discord_set
    ? T("ui.webhook_set", { hint: cfg.discord_hint })
    : "https://discord.com/api/webhooks/…";
}

function setSelect(id, value, options) {
  const el = $(id);
  const list = options || [...el.options].map((o) => ({ value: o.value, label: o.textContent }));
  if (value && !list.some((o) => o.value === value)) list.unshift({ value, label: value });
  el.replaceChildren(...list.map((o) => {
    const opt = document.createElement("option");
    opt.value = o.value;
    opt.textContent = o.label;
    return opt;
  }));
  if (value) el.value = value;
}

async function loadOptions() {
  try {
    const r = await fetch("/api/options");
    const o = await r.json();
    const cfg = state ? state.settings : {};
    setSelect("port", cfg.port, o.ports.map((p) => ({ value: p.device, label: p.label })));
    setSelect("capture", cfg.capture, o.captures.map((c) => ({ value: c, label: c })));
  } catch (e) { /* server restarting */ }
}

// ---------------------------------------------------------------- shiny odds
// Design option 2 ("panel con curva"). Full odds 1/4096; the Shiny Charm adds two
// rerolls, 3/4096. Each encounter is independent: P(seen by n) = 1 - (1 - p)^n.
const ODDS = [
  { key: "charm", name: () => T("odds.charm_short"), p: 3 / 4096, colour: "var(--charm)" },
  { key: "plain", name: () => T("odds.plain_short"), p: 1 / 4096, colour: "var(--plain)" },
];
const DEFAULT_PACE = 27.5;   // seconds per encounter measured on this setup
const SVG_NS = "http://www.w3.org/2000/svg";
let oddsKey = "";

const cumOdds = (p, n) => 1 - Math.pow(1 - p, n);
const needFor = (p, q) => Math.ceil(Math.log(1 - q) / Math.log(1 - p));
const fmtPct = (x) => T("odds.pct", {
  value: (x * 100).toLocaleString(locale(), { minimumFractionDigits: 1, maximumFractionDigits: 1 }),
});

function fmtLeft(target, n, pace) {
  if (n >= target) return T("odds.left_past");
  const h = (target - n) * pace / 3600;
  if (h < 1) return T("odds.left_min", { n: Math.max(1, Math.round(h * 60)) });
  if (h < 48) return T("odds.left_hours", { n: fmtNum(Math.round(h)) });
  return T("odds.left_days", { n: fmtNum(Math.round(h / 24)) });
}

function renderOdds(s) {
  const n = s.encounters || 0;
  const measured = parseFloat(String(s.rate).replace(",", "."));
  const pace = measured > 0 ? measured : DEFAULT_PACE;
  $("oddsNote").textContent = T(measured > 0 ? "odds.note" : "odds.note_estimated", { n: fmtNum(n), pace: fmtDec(pace, 1) });
  for (const o of ODDS) {
    $(o.key + "Now").textContent = fmtPct(cumOdds(o.p, n));
    for (const q of [0.5, 0.9]) {
      const k = needFor(o.p, q);
      $(o.key + q * 100).textContent = T("odds.at", { k: fmtNum(k), left: fmtLeft(k, n, pace) });
    }
  }
  const width = $("oddsChart").clientWidth;
  const key = `${n}|${width}`;
  if (key !== oddsKey && width > 0) {
    oddsKey = key;
    drawOdds(n, width);
  }
}

function svgEl(tag, attrs, parent) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (parent) parent.append(el);
  return el;
}

function drawOdds(n, width) {
  const box = $("oddsChart");
  const H = 240, L = 48, R = width - 16, T = 12, B = H - 30;
  const step = 2500;
  const maxN = Math.max(10000, Math.ceil(n * 1.15 / step) * step);
  const X = (k) => L + (R - L) * k / maxN;
  const Y = (q) => B - (B - T) * q;
  const svg = svgEl("svg", { width, height: H, viewBox: `0 0 ${width} ${H}`, role: "img",
    "aria-label": T("odds.chart_aria") });

  // Recessive grid: baseline, 50 % and 90 % guides, top.
  for (const [q, label, dash] of [[0, "0 %", ""], [0.5, "50 %", "3 4"], [0.9, "90 %", "3 4"], [1, "100 %", ""]]) {
    svgEl("line", { x1: L, x2: R, y1: Y(q), y2: Y(q), stroke: q === 0 ? "var(--field-line)" : "var(--line)",
      "stroke-width": 1, "stroke-dasharray": dash }, svg);
    svgEl("text", { x: L - 8, y: Y(q) + 4, "text-anchor": "end" }, svg).textContent = label;
  }
  for (let k = 0; k <= maxN; k += step) {
    const t = svgEl("text", { x: X(k), y: H - 10, "text-anchor": k === 0 ? "start" : k === maxN ? "end" : "middle" }, svg);
    t.textContent = k === maxN ? T("odds.encounters", { n: fmtNum(k) }) : fmtNum(k);
  }

  // Curves (the plain one first so the charm one sits on top), then the "now" marker.
  for (const o of [...ODDS].reverse()) {
    const pts = [];
    for (let i = 0; i <= 200; i++) {
      const k = maxN * i / 200;
      pts.push(`${X(k).toFixed(1)},${Y(cumOdds(o.p, k)).toFixed(1)}`);
    }
    svgEl("path", { d: "M" + pts.join(" L"), fill: "none", stroke: o.colour, "stroke-width": 2,
      "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
  }
  svgEl("line", { x1: X(n), x2: X(n), y1: T, y2: B, stroke: "var(--text)", "stroke-width": 1, opacity: 0.55 }, svg);
  svgEl("text", { x: X(n) + 6, y: B - 6, style: "fill: var(--text)" }, svg).textContent = T("odds.now", { n: fmtNum(n) });

  // Direct labels where the curves are well apart, just under each curve.
  for (const [o, at] of [[ODDS[0], 0.18], [ODDS[1], 0.52]]) {
    const k = maxN * at;
    svgEl("text", { class: "series-label", x: X(k) + 10, y: Y(cumOdds(o.p, k)) + 16 }, svg).textContent = o.name();
  }
  // 50 % / 90 % crossings, ringed with the panel colour so they read over the lines.
  for (const o of ODDS) {
    for (const q of [0.5, 0.9]) {
      const k = needFor(o.p, q);
      if (k <= maxN) {
        svgEl("circle", { cx: X(k), cy: Y(q), r: 4.5, fill: o.colour, stroke: "var(--panel)", "stroke-width": 2 }, svg);
      }
    }
  }

  // Hover: crosshair + tooltip with both series at that encounter count.
  const cross = svgEl("line", { y1: T, y2: B, stroke: "var(--muted)", "stroke-width": 1, visibility: "hidden" }, svg);
  const dots = ODDS.map((o) => svgEl("circle", { r: 4.5, fill: o.colour, stroke: "var(--panel)",
    "stroke-width": 2, visibility: "hidden" }, svg));
  const hit = svgEl("rect", { x: L, y: T, width: R - L, height: B - T, fill: "transparent" }, svg);
  const tip = document.createElement("div");
  tip.className = "odds-tip";
  tip.hidden = true;
  const hide = () => {
    tip.hidden = true;
    cross.setAttribute("visibility", "hidden");
    dots.forEach((d) => d.setAttribute("visibility", "hidden"));
  };
  hit.addEventListener("pointermove", (e) => {
    const rect = svg.getBoundingClientRect();
    const x = Math.min(R, Math.max(L, e.clientX - rect.left));
    const k = Math.round((x - L) / (R - L) * maxN);
    cross.setAttribute("x1", X(k));
    cross.setAttribute("x2", X(k));
    cross.setAttribute("visibility", "visible");
    tip.replaceChildren();
    const head = document.createElement("div");
    head.textContent = T("odds.encounters", { n: fmtNum(k) });
    tip.append(head);
    ODDS.forEach((o, i) => {
      const q = cumOdds(o.p, k);
      dots[i].setAttribute("cx", X(k));
      dots[i].setAttribute("cy", Y(q));
      dots[i].setAttribute("visibility", "visible");
      const row = document.createElement("div");
      const sw = document.createElement("i");
      sw.style.background = o.colour;
      row.append(sw, `${o.name()}: ${fmtPct(q)}`);
      tip.append(row);
    });
    tip.hidden = false;
    const left = X(k) + 12 + tip.offsetWidth > width ? X(k) - 12 - tip.offsetWidth : X(k) + 12;
    tip.style.left = `${left}px`;
    tip.style.top = `${T + 4}px`;
  });
  hit.addEventListener("pointerleave", hide);
  box.replaceChildren(svg, tip);
}
window.addEventListener("resize", () => { if (state) renderOdds(state); });

// ---------------------------------------------------------------- live view
let streamOk = false;
function ensureStream() {
  if (streamOk) return;
  streamOk = true;
  $("live").src = "/stream.mjpg?t=" + Date.now();
}
$("live").addEventListener("error", () => {
  streamOk = false;
  setTimeout(ensureStream, 1500);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    $("live").removeAttribute("src");
    streamOk = false;
  } else if (state && state.capture_ok) {
    ensureStream();
  }
});

// ---------------------------------------------------------------- actions
$("startBtn").addEventListener("click", async () => {
  busy = true;
  $("startBtn").disabled = true;
  $("controlMsg").className = "hint";
  $("controlMsg").textContent = T("ui.connecting");
  const r = await api("/api/start");
  busy = false;
  if (!r.ok) {
    $("controlMsg").className = "hint error";
    $("controlMsg").textContent = r.message || T("ui.start_failed");
  } else {
    $("controlMsg").className = "hint";
    $("controlMsg").textContent = T("ui.stop_hint");
  }
  poll();
});

$("stopBtn").addEventListener("click", async () => {
  await api("/api/stop");
  poll();
});

$("retryCap").addEventListener("click", async () => {
  $("videoText").textContent = T("ui.cap_opening");
  await api("/api/retry-capture");
  poll();
});

$("checkPad").addEventListener("click", async () => {
  $("checkPad").disabled = true;
  $("padText").textContent = T("ui.checking");
  await api("/api/check-pad");
  setTimeout(poll, 300);
});

// ---------------------------------------------------------------- manual pad
let padBusy = false;
document.querySelectorAll("#pad .pk").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const key = btn.dataset.key;
    const last = state && state.last_stop;
    if (key === "FLEE" && last && last.kind === "shiny" &&
        !confirm(T("ui.confirm_flee"))) return;
    padBusy = true;
    document.querySelectorAll("#pad .pk").forEach((b) => { b.disabled = true; });
    const m = $("padMsg");
    m.className = "hint";
    m.textContent = T(key === "FLEE" ? "ui.to_run" : "ui.sending");
    const r = await api("/api/press", { key });
    padBusy = false;
    m.className = "hint " + (r.ok ? "good" : "error");
    m.textContent = r.message || T(r.ok ? "ui.sent" : "ui.send_failed");
    if (r.ok) {
      btn.classList.add("sent");
      setTimeout(() => btn.classList.remove("sent"), 400);
    }
    poll();
  });
});

$("testDiscord").addEventListener("click", async () => {
  const m = $("discordMsg");
  m.className = "hint";
  m.textContent = T("ui.sending");
  const r = await api("/api/test-discord");
  m.className = "hint " + (r.ok ? "good" : "error");
  m.textContent = r.ok ? T("ui.discord_ok") : T("ui.discord_fail", { message: r.message || T("ui.no_answer") });
});

async function saveSetting(name, value) {
  const r = await api("/api/settings", { [name]: value });
  if (!r.ok && name === "discord_webhook") {
    $("discordMsg").className = "hint error";
    $("discordMsg").textContent = r.message || T("ui.save_failed");
  }
  return r;
}

for (const id of ["port", "capture"]) {
  $(id).addEventListener("change", (e) => saveSetting(id, e.target.value));
  $(id).addEventListener("focus", loadOptions);
}
for (const id of ["beep", "save_clip", "switch_capture", "lan"]) {
  $(id).addEventListener("change", (e) => saveSetting(id, e.target.checked));
}
for (const id of ["max_encounters", "discord_every"]) {
  $(id).addEventListener("change", (e) => saveSetting(id, e.target.value));
}
$("discord_webhook").addEventListener("change", async (e) => {
  const v = e.target.value.trim();
  if (!v) return;
  const r = await saveSetting("discord_webhook", v);
  if (r.ok) {
    e.target.value = "";
    formLoaded = false;
    $("discordMsg").className = "hint good";
    $("discordMsg").textContent = T("ui.webhook_saved");
  }
});

// ---------------------------------------------------------------- loop
async function poll() {
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    render(await r.json());
  } catch (e) {
    $("phase").textContent = T("ui.offline");
  }
}

// Closing the window lets the app finish (it stops a running hunt safely).
window.addEventListener("pagehide", () => navigator.sendBeacon("/api/bye"));

loadI18n().then(poll).then(loadOptions);
setInterval(poll, 1000);
