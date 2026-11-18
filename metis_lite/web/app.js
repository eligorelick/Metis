// Metis Lite interface: three screens (home, progress, report) on one page. It only reads what each run saves
// and asks the local server to start, resume or cancel a run.
"use strict";

const main = document.getElementById("main");
let timer = null;      // the progress screen's refresh
let visit = 0;         // counts screen changes, so a late answer for a screen already left is thrown away
let cleanup = null;    // what the current screen must undo when leaving

const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = {
  back: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
  pdf: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9V3h12v6M6 18H4v-7h16v7h-2M7 14h10v7H7z"/></svg>',
  play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5l11 7-11 7z"/></svg>',
  stop: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
  open: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h10l4 4v12H5zM14 4v5h5M8 13h8M8 17h6"/></svg>',
};

async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Metis": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, opts);
  return r.json();
}

function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.remove("show"), 2600);
}

const minutes = (s) => (s < 60 ? `${s} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const niceDate = (d) => { const [y, m, day] = d.split("-").map(Number); return `${MONTHS[m - 1]} ${day}, ${y}`; };
const stateWord = { finished: "Finished", running: "Running", stopped: "Stopped" };

// ---------------------------------------------------------------------------------------------------- theme
function applyTheme(mode) {
  const root = document.documentElement;
  if (mode === "auto") delete root.dataset.theme; else root.dataset.theme = mode;
  document.getElementById("theme-label").textContent = { auto: "Auto", light: "Light", dark: "Dark" }[mode];
  document.getElementById("theme").setAttribute("aria-label", `Colour theme: ${mode === "auto" ? "follows this device" : mode}. Press to change.`);
  try { localStorage.setItem("metis-theme", mode); } catch (e) {}
  const frame = document.querySelector(".frame-wrap iframe");
  if (frame) themeFrame(frame);
}
function currentTheme() { return document.documentElement.dataset.theme || "auto"; }
function themeFrame(frame) {
  try {
    const root = frame.contentDocument.documentElement;
    const mode = currentTheme();
    if (mode === "auto") delete root.dataset.theme; else root.dataset.theme = mode;
  } catch (e) {}
}
document.getElementById("theme").addEventListener("click", () => {
  const order = ["auto", "light", "dark"];
  applyTheme(order[(order.indexOf(currentTheme()) + 1) % 3]);
});
applyTheme((() => { try { return localStorage.getItem("metis-theme") || "auto"; } catch (e) { return "auto"; } })());

// ---------------------------------------------------------------------------------------------------- home
async function home() {
  document.title = "Metis Lite";
  main.innerHTML = `<div class="page">
    <section id="setup"></section>
    <section class="ask" aria-labelledby="ask-title">
      <h1 id="ask-title">Which company?</h1>
      <p class="lede">Metis Lite reads a US-listed company's SEC filings and the web, checks every claim against its source, and writes a report you can trace sentence by sentence. A new report takes about half an hour.</p>
      <form id="ask" autocomplete="off" novalidate>
        <div class="field">
          <label for="q" class="sr">Ticker or company name</label>
          <input id="q" name="q" placeholder="Ticker or name, such as Costco" spellcheck="false"
                 role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="suggest">
          <ul id="suggest" class="suggest" role="listbox" hidden></ul>
        </div>
        <button class="btn primary" id="go" type="submit">Write the report</button>
        <p class="hint" id="hint"></p>
      </form>
    </section>
    <section class="reports" aria-labelledby="rep-title">
      <div class="section-head"><h2 id="rep-title">Your reports</h2><span id="rep-count"></span></div>
      <ul class="list" id="list"></ul>
    </section>
  </div>`;
  setupForm();
  renderSetup();
  renderList();
  const list = setInterval(renderList, 8000);  // a run started elsewhere shows up by itself
  cleanup = () => clearInterval(list);
}

async function renderSetup() {
  const box = document.getElementById("setup");
  if (!box) return;
  const { problems } = await api("/api/setup");
  if (!problems.length) { box.innerHTML = ""; box.className = ""; return; }
  box.className = "setup";
  box.innerHTML = `<h2>Before you can start</h2>
    <p>${problems.length === 1 ? "One thing is" : `${problems.length} things are`} missing on this PC.</p>
    <ol>${problems.map((p) => `<li><b>${esc(p.title)}</b><p>${esc(p.fix)}</p>${p.id === "contact" ? `
      <form class="contact" id="contact"><input name="name" placeholder="Your name" aria-label="Your name" required>
      <input name="email" type="email" placeholder="Your email" aria-label="Your email" required>
      <button class="btn quiet" type="submit">Save</button></form><p class="hint err" id="contact-err"></p>` : ""}</li>`).join("")}</ol>
    <button class="btn quiet again" id="again" type="button">Check again</button>`;
  document.getElementById("again").onclick = async () => { await renderSetup(); toast("Checked again"); };
  const form = document.getElementById("contact");
  if (form) form.onsubmit = async (e) => {
    e.preventDefault();
    const r = await api("/api/contact", { name: form.name.value, email: form.email.value });
    if (r.error) { document.getElementById("contact-err").textContent = r.error; return; }
    toast("Contact saved");
    renderSetup();
  };
}

async function renderList() {
  const ul = document.getElementById("list");
  if (!ul) return;
  const { runs } = await api("/api/runs");
  document.getElementById("rep-count").textContent = runs.length ? `${runs.length} report${runs.length === 1 ? "" : "s"}` : "";
  if (!runs.length) { ul.innerHTML = `<li class="empty">No reports yet. Type a company above to write the first one.</li>`; return; }
  ul.innerHTML = runs.map((r) => {
    const href = r.state === "finished" ? `#/report/${encodeURIComponent(r.id)}` : `#/run/${encodeURIComponent(r.id)}`;
    const pct = r.claims ? Math.round((100 * r.kept) / r.claims) : 0;
    const claims = r.claims ? `${r.kept} of ${r.claims} claims kept` : "No claims checked yet";
    return `<li><a class="entry" data-state="${r.state}" href="${href}" aria-label="${esc(r.name)}, ${stateWord[r.state]}">
      <span class="tick">${esc(r.ticker)}</span>
      <span class="state ${r.state}"><i></i>${stateWord[r.state]}</span>
      <span class="co">${esc(r.name)}</span>
      <span class="facts"><span>${niceDate(r.date)}</span><span>${claims}</span></span>
      <span class="keptbar" aria-hidden="true"><span style="width:${pct}%"></span></span></a></li>`;
  }).join("");
}

function setupForm() {
  const form = document.getElementById("ask"), q = document.getElementById("q"), list = document.getElementById("suggest");
  const hint = document.getElementById("hint"), go = document.getElementById("go");
  let matches = [], chosen = null, active = -1, seq = 0, debounce = null;

  const close = () => { list.hidden = true; q.setAttribute("aria-expanded", "false"); active = -1; };
  const show = () => {
    if (!matches.length) return close();
    list.innerHTML = matches.map((m, i) => `<li><button type="button" role="option" id="opt-${i}" aria-selected="${i === active}" data-i="${i}">
      <b>${esc(m.ticker)}</b><span>${esc(m.name)}</span></button></li>`).join("");
    list.hidden = false; q.setAttribute("aria-expanded", "true");
  };
  const lookup = async (text) => {
    const n = ++seq;
    const r = await api(`/api/resolve?q=${encodeURIComponent(text)}`);
    if (n !== seq) return null;
    matches = r.matches || [];
    hint.className = r.error ? "hint err" : "hint";
    hint.textContent = r.error || "";
    return r;
  };
  const pick = (m) => { chosen = m; q.value = `${m.name} (${m.ticker})`; close(); hint.className = "hint"; hint.textContent = `Ready to write a report on ${m.name}.`; };

  q.addEventListener("input", () => {
    chosen = null; hint.textContent = "";
    clearTimeout(debounce);
    const text = q.value.trim();
    if (text.length < 1) { matches = []; return close(); }
    debounce = setTimeout(async () => { if (await lookup(text)) { active = -1; show(); } }, 180);
  });
  q.addEventListener("keydown", (e) => {
    if (list.hidden || !matches.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
      show();
      q.setAttribute("aria-activedescendant", `opt-${active}`);
    } else if (e.key === "Enter" && active >= 0) { e.preventDefault(); pick(matches[active]); }
    else if (e.key === "Escape") close();
  });
  list.addEventListener("mousedown", (e) => e.preventDefault());
  list.addEventListener("click", (e) => { const b = e.target.closest("button[data-i]"); if (b) pick(matches[+b.dataset.i]); });
  q.addEventListener("blur", () => setTimeout(close, 120));

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = q.value.trim();
    clearTimeout(debounce);
    if (!chosen) {
      if (!text) { hint.className = "hint err"; hint.textContent = "Type a ticker or a company name first."; return q.focus(); }
      if (!(await lookup(text)) || q.value.trim() !== text) return;  // the box changed while the answer was on its way
      const exact = matches.find((m) => m.ticker === text.toUpperCase());
      if (exact) chosen = exact;
      else if (matches.length === 1) chosen = matches[0];
      else {
        hint.className = "hint err";
        hint.textContent = matches.length ? "Several companies match. Pick one from the list." : "No US-listed company matches that. Try the ticker.";
        active = -1; show(); return;
      }
    }
    const company = chosen;
    go.disabled = true; go.textContent = "Starting…";
    const r = await api("/api/start", { ticker: company.ticker });
    go.disabled = false; go.textContent = "Write the report";
    if (r.error) { hint.className = "hint err"; hint.textContent = r.error; renderSetup(); return; }
    location.hash = `#/run/${encodeURIComponent(r.id)}`;
  });
}

// ---------------------------------------------------------------------------------------------------- progress
async function progress(id) {
  main.innerHTML = `<div class="page"><a class="back" href="#/">${icon.back}All reports</a><div id="run" aria-live="polite"></div></div>`;
  let last = "";
  const mine = visit;
  const tick = async () => {
    const r = await api(`/api/runs/${encodeURIComponent(id)}`);
    const box = document.getElementById("run");
    if (!box || mine !== visit) return;
    if (r.error && !r.id) { box.innerHTML = `<p class="empty">${esc(r.error)}</p>`; return; }
    document.title = `${r.ticker}: ${stateWord[r.state].toLowerCase()} | Metis Lite`;
    const html = renderRun(r);
    if (html !== last) { box.innerHTML = html; last = html; bindRun(r); }
    clearTimeout(timer);
    timer = setTimeout(tick, r.state === "running" ? 2500 : 10000);
  };
  cleanup = () => clearTimeout(timer);
  await tick();
}

function renderRun(r) {
  const sub = r.state === "running" ? `Working on it. This page updates by itself.`
    : r.state === "finished" ? `Finished. Every check passed${r.checks_passed ? "" : " except some; see the report"}.`
    : `Stopped. Resume carries on from where it stopped; finished work is kept.`;
  const actions = r.state === "running" ? (r.can_cancel === false ? "" : `<button class="btn danger" id="cancel" type="button">${icon.stop}Cancel</button>`)
    : r.state === "stopped" ? `<button class="btn primary" id="resume" type="button">${icon.play}Resume</button>`
    : `<a class="btn primary" href="#/report/${encodeURIComponent(r.id)}">${icon.open}Open the report</a>`;
  const kept = r.checked ? r.kept : "—";
  const stats = `<dl class="stats">
    <div><dt>Claims found</dt><dd>${r.found}</dd></div>
    <div><dt>Claims kept</dt><dd>${kept}${r.checked ? "" : " <small>after checking</small>"}</dd></div>
    <div><dt>Time so far</dt><dd>${minutes(r.elapsed)}</dd></div>
    <div><dt>Cost so far</dt><dd>$${r.cost.toFixed(2)} <small>list price</small></dd></div></dl>`;
  const steps = `<ol class="steps">${r.steps.map((s) => `<li data-state="${s.state}"><span>${esc(s.label)}</span></li>`).join("")}</ol>`;
  const agentWord = { done: "Done", running: "Running", waiting: "Waiting", failed: "Failed" };
  const agents = `<ul class="agents">${r.agents.map((a) => `<li data-state="${a.state}">${esc(a.name)}<em>${agentWord[a.state]}</em></li>`).join("")}</ul>`;
  const activity = r.activity.length ? `<h2>Latest</h2><ul class="activity">${r.activity.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : "";
  const err = r.state === "stopped" && r.error ? `<div class="note-box"><b>Why it stopped</b><p>${esc(r.error)}</p></div>` : "";
  return `<div class="run-head"><div><h1>${esc(r.name)}</h1><p class="sub">${esc(r.ticker)}, started ${niceDate(r.date)}. ${sub}</p></div>
    <div class="run-actions">${actions}</div></div>${stats}
    <div class="run-body"><section aria-label="Steps"><h2>Steps</h2>${steps}${err}</section>
    <section aria-label="Research agents"><h2>Research agents</h2>${agents}${activity}</section></div>`;
}

function bindRun(r) {
  const c = document.getElementById("cancel"), s = document.getElementById("resume");
  if (c) c.onclick = async () => {
    if (!confirm("Cancel this report? Work finished so far is kept, and Resume carries on later.")) return;
    c.disabled = true;
    const res = await api(`/api/runs/${encodeURIComponent(r.id)}/cancel`, {});
    if (res.error) { toast(res.error); c.disabled = false; return; }
    toast("Cancelled"); route();
  };
  if (s) s.onclick = async () => {
    s.disabled = true;
    const res = await api(`/api/runs/${encodeURIComponent(r.id)}/resume`, {});
    if (res.error) { toast(res.error); s.disabled = false; return; }
    toast("Resumed"); route();
  };
}

// ---------------------------------------------------------------------------------------------------- report
async function report(id) {
  const mine = visit;
  const runs = (await api("/api/runs")).runs;
  if (mine !== visit) return;
  const r = runs.find((x) => x.id === id);
  if (!r || !r.report) { location.hash = `#/run/${encodeURIComponent(id)}`; return; }
  document.title = `${r.name} | Metis Lite`;
  main.innerHTML = `<div class="reader">
    <aside class="rail" aria-label="Report sections">
      <a class="back" href="#/">${icon.back}All reports</a>
      <h1>${esc(r.name)}</h1><p class="sub">${esc(r.ticker)}, ${niceDate(r.date)}</p>
      <div class="actions"><button class="btn primary" id="pdf" type="button">${icon.pdf}Save as PDF</button></div>
      <p class="pdf-hint">In the print window, choose Save as PDF.</p>
      <nav><ul class="toc" id="toc"></ul></nav>
    </aside>
    <div class="frame-wrap"><iframe id="frame" title="${esc(r.name)} research report" src="${esc(r.report)}"></iframe></div>
  </div>`;
  const frame = document.getElementById("frame");
  document.getElementById("pdf").onclick = () => { frame.contentWindow.focus(); frame.contentWindow.print(); };
  frame.addEventListener("load", () => {
    themeFrame(frame);
    const doc = frame.contentDocument;
    const heads = [...doc.querySelectorAll("h2[id]")];
    const toc = document.getElementById("toc");
    toc.innerHTML = heads.map((h) => `<li><a href="#" data-id="${esc(h.id)}">${esc(h.textContent)}</a></li>`).join("");
    toc.onclick = (e) => {
      const a = e.target.closest("a[data-id]");
      if (!a) return;
      e.preventDefault();
      doc.getElementById(a.dataset.id).scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
      mark(a.dataset.id);
      hold = Date.now() + 900;  // the chosen section stays marked while the page glides to it
    };
    const mark = (hid) => toc.querySelectorAll("a").forEach((a) => a.setAttribute("aria-current", String(a.dataset.id === hid)));
    let hold = 0;
    const spy = () => {
      if (Date.now() < hold) return;
      let cur = heads[0] && heads[0].id;
      for (const h of heads) if (h.getBoundingClientRect().top < frame.clientHeight * 0.4) cur = h.id;  // the section being read
      mark(cur);
    };
    frame.contentWindow.addEventListener("scroll", spy, { passive: true });
    spy();
  });
}

// ---------------------------------------------------------------------------------------------------- router
async function route() {
  visit += 1;
  if (cleanup) { cleanup(); cleanup = null; }
  clearTimeout(timer);
  const [, screen, id] = (location.hash || "#/").match(/^#\/?([^/]*)\/?(.*)$/) || [];
  const run = decodeURIComponent(id || "");
  if (screen === "run" && run) await progress(run);
  else if (screen === "report" && run) await report(run);
  else await home();
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);
route();
