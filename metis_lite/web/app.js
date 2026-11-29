// Metis Lite interface: three screens (home, progress, report) on one page. It only reads what each run saves
// and asks the local server to start, resume or cancel a run.
"use strict";

const main = document.getElementById("main");
let visit = 0;         // counts screen changes, so a late answer for a screen already left is thrown away
let cleanup = null;    // what the current screen must undo when leaving

const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = {
  back: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
  pdf: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9V3h12v6M6 18H4v-7h16v7h-2M7 14h10v7H7z"/></svg>',
};

async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Metis": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, { ...opts, cache: "no-store", signal: AbortSignal.timeout(20000) });
  const data = await r.json();
  if (!r.ok && !data.error) throw new Error("Request failed");
  return data;
}

function say(node, message) {
  if (node.textContent !== message) node.textContent = message;
}
function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.remove("show"), 2600);
}

const minutes = (s) => (s < 60 ? `${s} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);
const dates = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric", timeZone: "UTC" });
const niceDate = (d) => dates.format(new Date(d + "T00:00:00Z"));
const allReports = `<a class="back" href="#/">${icon.back}All reports</a>`;
const runLink = (r) => `#/${r.report ? "report" : "run"}/${encodeURIComponent(r.id)}`;
const disconnected = "Disconnected from Metis Lite. Reconnecting…";

// ---------------------------------------------------------------------------------------------------- theme
function applyTheme(mode) {
  for (const root of [document.documentElement, document.getElementById("frame")?.contentDocument?.documentElement]) {
    if (root) setTheme(root, mode);
  }
  document.getElementById("theme-label").textContent = { auto: "Auto", light: "Light", dark: "Dark" }[mode];
  document.getElementById("theme").setAttribute("aria-label", `Colour theme: ${mode === "auto" ? "follows this device" : mode}. Press to change.`);
  try { localStorage.setItem("metis-theme", mode); } catch (e) {}
}
const titleCase = (value) => value[0].toUpperCase() + value.slice(1);
function currentTheme() { return document.documentElement.dataset.theme || "auto"; }
function setTheme(root, mode) {
  if (mode === "auto") delete root.dataset.theme; else root.dataset.theme = mode;
}
document.getElementById("theme").addEventListener("click", () => {
  const order = ["auto", "light", "dark"];
  applyTheme(order[(order.indexOf(currentTheme()) + 1) % 3]);
});
applyTheme(currentTheme());

// ---------------------------------------------------------------------------------------------------- home
async function home() {
  document.title = "Metis Lite";
  main.innerHTML = `<div class="page">
    <p class="settings-link"><a class="btn quiet" href="#/settings">Settings</a></p>
    <section id="setup"></section>
    <section class="ask" aria-labelledby="ask-title">
      <h1 id="ask-title">Which company?</h1>
      <p class="lede">Research a US-listed company through its business scorecard, scenario analysis and evidence from SEC filings. A new report can take about half an hour.</p>
      <form id="ask" autocomplete="off" novalidate>
        <div class="field">
          <label for="q" class="sr">Ticker or company name</label>
          <input id="q" name="q" placeholder="Ticker or name, such as Costco" spellcheck="false"
                 list="suggest" aria-describedby="hint">
          <datalist id="suggest"></datalist>
        </div>
        <button class="btn primary" id="go" type="submit">Write the report</button>
        <p class="hint" id="hint" role="status"></p>
      </form>
    </section>
    <section class="reports" aria-labelledby="rep-title">
      <div class="section-head"><h2 id="rep-title">Your reports</h2><span id="rep-count"></span></div>
      <p class="hint" id="list-status" role="status"></p>
      <ul class="list" id="list"></ul>
    </section>
  </div>`;
  setupForm();
  renderSetup();
  const refresh = () => { renderList(); if (!document.getElementById("contact")) renderSetup(); };
  const timer = setInterval(renderList, 4000);
  renderList();
  window.addEventListener("online", refresh);
  cleanup = () => { clearInterval(timer); window.removeEventListener("online", refresh); };
}

function saveSettings(form, payload, onSave, status) {
  form.onsubmit = async (event) => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    const contact = {name: form.elements.name.value, email: form.elements.email.value};
    const result = await api("/api/settings", {...contact, ...payload()})
      .catch(() => ({error: "Connection lost. Check the saved settings or try again."}));
    button.disabled = false;
    if (form.isConnected) result.error ? say(status, result.error) : onSave();
  };
}

async function renderSetup() {
  const box = document.getElementById("setup");
  if (!box) return;
  const result = await api("/api/setup").catch(() => null);
  if (!box.isConnected || !result) return false;
  const { problems } = result;
  if (!problems.length) { box.innerHTML = ""; box.className = ""; return true; }
  box.className = "setup";
  box.innerHTML = `<h2>Before you can start</h2>
    <p>${problems.length === 1 ? "One thing is" : `${problems.length} things are`} missing on this PC.</p>
    <ol>${problems.map((p) => `<li><b>${esc(p.title)}</b><p>${esc(p.fix)}</p>${p.id === "contact" ? `
      <form class="contact" id="contact"><input name="name" placeholder="Your name" aria-label="Your name" required>
      <input name="email" type="email" placeholder="Your email" aria-label="Your email" required>
      <button class="btn quiet" type="submit">Save</button></form><p class="hint err" id="contact-err"></p>` : ""}</li>`).join("")}</ol>
    <button class="btn quiet again" id="again" type="button">Check again</button>`;
  document.getElementById("again").onclick = async () => {
    const refreshed = await renderSetup();
    if (box.isConnected) toast(refreshed ? "Setup checked" : "Could not check setup. Try again after reconnecting.");
  };
  const form = document.getElementById("contact");
  if (form) saveSettings(form, () => ({}), () => { toast("Contact saved"); renderSetup(); }, document.getElementById("contact-err"));
  return true;
}

async function loadView(path, error) {
  const current = visit;
  const result = await api(path).catch(() => null);
  if (current !== visit) return;
  if (!result) showRetry(error);
  return result;
}

async function settings() {
  document.title = "Settings | Metis Lite";
  main.innerHTML = '<div class="page"><a class="btn quiet" href="#/">Home</a><h1>Settings</h1><p role="status">Loading settings…</p></div>';
  const config = await loadView("/api/settings", "Settings are unavailable. Check your connection and try again.");
  if (!config) return;
  const stages = Object.keys(config.report);
  const options = (values, selected, label = (v) => v) => values.map((value) =>
    `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(label(value))}</option>`).join("");
  const providers = {claude: "Claude Code", codex: "ChatGPT"};
  const cases = {both: "Both signed in", claude: "Claude only", codex: "ChatGPT only"};
  const chatgpt = config.sign_in_case === "codex";
  const reasons = {
    research: "ChatGPT research is unsupported in v0.2. Use Claude for company research.",
    writing: chatgpt ? "Sol handles the two writing calls on ChatGPT sign-in." : "Fable handles the two writing calls per report.",
    checking: config.filing_reader.policy ? "The sentence checker follows the calibrated filing checker." : "The research model also checks sentences while filing reading is off.",
  };
  main.innerHTML = `<div class="page">
    <a class="btn quiet" href="#/">Home</a><h1>Settings</h1>
    <form class="settings-form" id="report-settings">
      <h2>Report defaults</h2>
      <p>Claude Code requires Claude Max with extra usage off. Codex requires included ChatGPT usage.</p>
      <ul>${Object.entries(providers).map(([key, name]) => `<li>${name} ${esc(config.sign_in[key].toLowerCase())}.</li>`).join("")}</ul>
      ${stages.map((stage) => `<fieldset class="stage-settings" data-stage="${stage}">
        <legend>${titleCase(stage)}</legend>
        <label>Provider<select name="${stage}-provider" data-default="${config.defaults[stage].provider}">
          ${options(Object.keys(providers), config.report[stage].provider, (p) => providers[p])}
        </select></label>
        <label>Model<select name="${stage}-model" data-default="${esc(config.defaults[stage].model)}">${options(config.models[config.report[stage].provider], config.report[stage].model)}</select></label>
        <label>Effort<select name="${stage}-effort" data-default="${esc(config.defaults[stage].effort)}">${options(config.efforts, config.report[stage].effort, titleCase)}</select></label>
        <p class="hint">${esc(reasons[stage])}</p>
      </fieldset>`).join("")}
      <fieldset class="stage-settings">
        <legend>Filing reader</legend>
        <label>SEC filing gap checks<select name="filing-reader-mode" data-default="automatic">
          ${options(["automatic", "disabled"], config.filing_reader.mode, titleCase)}
        </select></label>
        <p id="filing-reader-policy"></p>
        <ul>${Object.entries(config.filing_reader.alternatives).map(([name, {policy, checker}]) =>
          `<li><strong>${cases[name]}</strong> · ${policy
            ? `${esc(policy.reader.model)} reads and ${esc(policy.checker.model)} checks. It used the fewest tokens among passing pairs for these sign-ins.`
            : "Filing reader off because no pair qualified."} Sentence checker ${esc(checker)}.</li>`).join("")}</ul>
      </fieldset>
      <h2>SEC contact</h2>
      <p>${config.contact.name ? "Saved contact takes precedence." : config.contact_configured ? "Contact configured outside Settings." : "Contact required before starting a report."}</p>
      <div class="stage-settings">
        <label>Name<input name="name" value="${esc(config.contact.name)}" autocomplete="name"></label>
        <label>Email<input name="email" type="email" value="${esc(config.contact.email)}" autocomplete="email"></label>
      </div>
      <h2>Data access</h2>
      <p>Market data source for new reports: ${esc(({yahoo: "Yahoo Finance", "filing-only": "Filing only"})[config.market_source] || "Yahoo Finance")}.</p>
      <p>Yahoo Finance requires no key. To change sources, set <code>METIS_MARKET_SOURCE</code> before starting Metis Lite. Existing runs keep their saved source.</p>
      <div class="settings-actions">
        <button class="btn primary" type="submit">Save settings</button>
        <button class="btn quiet" id="restore-defaults" type="button">Restore report defaults</button>
      </div>
      <p class="hint" id="settings-status" role="status"></p>
    </form></div>`;
  const form = document.getElementById("report-settings");
  const field = (name) => form.elements.namedItem(name);
  const readerMode = field("filing-reader-mode");
  const status = document.getElementById("settings-status");
  function updateStageModels(stage) {
    const model = field(`${stage}-model`);
    const models = config.models[field(`${stage}-provider`).value];
    const selected = [model.value, config.defaults[stage].model].find((value) => models.includes(value));
    model.innerHTML = options(models, selected || models[0]);
  }
  for (const stage of stages) field(`${stage}-provider`).onchange = () => updateStageModels(stage);
  function updateFilingReader() {
    document.getElementById("filing-reader-policy").textContent = readerMode.value === "disabled"
      ? "Filing reader off in Settings."
      : config.filing_reader.policy ? cases[config.sign_in_case]
      : config.sign_in_case === "none" ? "Filing reader off until you sign in."
      : "Filing reader off because no pair qualified for the current sign-ins.";
  }
  readerMode.onchange = updateFilingReader;
  updateFilingReader();
  document.getElementById("restore-defaults").onclick = () => {
    for (const select of form.querySelectorAll("select[data-default]")) select.value = select.dataset.default;
    stages.forEach(updateStageModels);
    updateFilingReader();
    say(status, "Report defaults restored. Save to apply.");
  };
  saveSettings(form, () => ({
    report: Object.fromEntries(stages.map((stage) => [stage, {
      provider: field(`${stage}-provider`).value,
      model: field(`${stage}-model`).value, effort: field(`${stage}-effort`).value,
    }]).filter(([stage, choice]) => Object.keys(choice).some((key) => choice[key] !== config.defaults[stage][key]))),
    filing_reader_mode: readerMode.value,
  }), () => say(status, "Settings saved."), status);
}

async function renderList() {
  const ul = document.getElementById("list");
  if (!ul || ul.dataset.loading) return;
  ul.dataset.loading = "true";
  const status = document.getElementById("list-status");
  const result = await api("/api/runs").catch(() => null);
  delete ul.dataset.loading;
  if (!ul.isConnected) return;
  if (!result) { say(status, disconnected); return; }
  if (status.textContent === disconnected) say(status, "Reconnected. Saved reports are up to date.");
  const { runs } = result;
  document.getElementById("rep-count").textContent = runs.length ? `${runs.length} report${runs.length === 1 ? "" : "s"}` : "";
  const html = runs.length ? runs.map((r) => {
    const pct = r.claims ? Math.round((100 * r.kept) / r.claims) : 0;
    const claims = r.claims ? `${r.kept} of ${r.claims} claims kept` : "";
    return `<li><a class="entry" data-state="${r.state}" data-run="${esc(r.id)}" href="${runLink(r)}" aria-label="${esc(r.name)}, ${r.label}">
      <span class="tick">${esc(r.ticker)}</span>
      <span class="state ${r.state}" data-integrity="${esc(r.integrity)}"><i></i>${r.label}</span>
      <span class="co">${esc(r.name)}</span>
      <span class="facts"><span>${niceDate(r.date)}</span><span>${claims}</span></span>
      <span class="keptbar" aria-hidden="true"><span style="width:${pct}%"></span></span></a></li>`;
  }).join("") : '<li class="empty">No reports yet. Type a company above to write the first one.</li>';
  if (ul.dataset.rendered === html) return;
  const focused = ul.contains(document.activeElement) && document.activeElement.dataset.run;
  ul.innerHTML = html;
  ul.dataset.rendered = html;
  if (focused) (ul.querySelector(`[data-run="${CSS.escape(focused)}"]`) || main).focus({ preventScroll: true });
}

function setupForm() {
  const form = document.getElementById("ask"), q = form.elements.q, go = document.getElementById("go");
  const hint = document.getElementById("hint"), list = document.getElementById("suggest");
  let debounce, revision = 0;

  async function matches(text) {
    const request = ++revision;
    const data = await api(`/api/resolve?q=${encodeURIComponent(text)}`)
      .catch(() => ({error: "Company lookup is unavailable. Check your connection and try again."}));
    if (request !== revision || q.value.trim() !== text || !form.isConnected) return;
    say(hint, data.error || "");
    const rows = data.matches || [];
    list.replaceChildren(...rows.map((r) => new Option(r.name, r.ticker)));
    return data.error ? undefined : rows;
  }
  q.oninput = () => {
    clearTimeout(debounce);
    revision++;
    list.replaceChildren();
    say(hint, "");
    const text = q.value.trim();
    if (text) debounce = setTimeout(() => matches(text), 180);
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (go.disabled) return;
    clearTimeout(debounce);
    const text = q.value.trim();
    if (!text) { say(hint, "Type a ticker or a company name first."); q.focus(); return; }
    go.disabled = true;
    try {
      const rows = await matches(text);
      if (!rows) return;
      const chosen = rows.find((r) => r.ticker === text.toUpperCase()) || (rows.length === 1 && rows[0]);
      if (!chosen) {
        say(hint, rows.length ? `Several companies match. Choose a ticker: ${rows.map((r) => r.ticker).join(", ")}.` : "No US-listed company matches that. Try the ticker.");
        q.focus();
        return;
      }
      const result = await api("/api/start", { ticker: chosen.ticker });
      if (!form.isConnected) return;
      if (result.error) { say(hint, result.error); renderSetup(); }
      else location.hash = `#/run/${encodeURIComponent(result.id)}`;
    } catch {
      say(hint, "Connection lost before confirming the start. Check Your reports or submit again to open this company's run.");
    } finally {
      go.disabled = false;
    }
  };
}

// ---------------------------------------------------------------------------------------------------- progress
function progress(id) {
  main.innerHTML = `<div class="page">${allReports}
    <p id="run-status" class="hint" role="status">Loading run…</p>
    <div class="run-head"><div><h1></h1><p class="sub"></p></div><div class="run-actions">
      <button type="button" hidden></button><a class="btn primary" hidden>Open the report</a></div></div><div id="run"></div></div>`;
  const status = document.getElementById("run-status"), box = document.getElementById("run");
  const button = main.querySelector(".run-actions button"), link = main.querySelector(".run-actions a");
  const heading = main.querySelector("h1"), subtitle = main.querySelector(".sub");
  const path = `/api/runs/${encodeURIComponent(id)}`;
  let timer, current, serial = 0, busy = false, online = false, lost = false, message = "", last = "";
  function enable(connected) {
    online = connected;
    button.setAttribute("aria-disabled", String(!online || busy || current?.action === "starting"));
  }
  function offline() {
    serial++;
    lost = true;
    enable(false);
    say(status, disconnected + (current ? " Showing the last known status." : ""));
  }
  async function refresh() {
    clearTimeout(timer);
    if (busy || !box.isConnected) return;
    const read = ++serial;
    try {
      const r = await api(path);
      if (read !== serial || !box.isConnected) return;
      if (!navigator.onLine) { offline(); return; }
      if (!r.id) {
        button.hidden = link.hidden = true;
        heading.textContent = subtitle.textContent = box.textContent = last = "";
        current = null;
        enable(true);
        say(status, r.error);
        return;
      }
      current = r;
      enable(true);
      document.title = `${r.ticker} · ${r.label} | Metis Lite`;
      say(heading, r.name);
      say(subtitle, `${r.ticker} · Started ${niceDate(r.date)}`);
      const html = renderRun(r);
      if (html !== last) { box.innerHTML = html; last = html; }
      const focused = document.activeElement === button;
      button.hidden = !["resume", "cancel", "starting"].includes(r.action);
      link.hidden = r.action !== "open";
      button.id = r.action || "control";
      button.className = r.action === "cancel" ? "btn danger" : "btn primary";
      say(button, { cancel: "Cancel", resume: "Resume", starting: "Starting…" }[r.action] || "");
      if (!link.hidden) link.href = runLink(r);
      if (focused && button.hidden) (link.hidden ? main : link).focus();
      const step = r.steps.find((s) => s.state === "active");
      if (lost) { message = "Reconnected. " + message; lost = false; }
      say(status, [message, r.label + ".", step?.label].filter(Boolean).join(" "));
    } catch {
      if (box.isConnected && read === serial) offline();
    } finally {
      if (box.isConnected && !busy && (read === serial || !online)) timer = setTimeout(refresh, current?.action === "starting" ? 150 : 2500);
    }
  }
  button.onclick = async () => {
    if (!online || busy || !["cancel", "resume"].includes(current?.action)) return;
    const {action, revision} = current;
    if (action === "cancel" && !confirm("Cancel this report? Work finished so far is kept, and Resume carries on later.")) return;
    busy = true;
    serial++;
    clearTimeout(timer);
    enable(true);
    say(status, action === "cancel" ? "Cancelling…" : "Resuming…");
    try { message = (await api(`${path}/${action}`, { revision })).error || ""; }
    catch { message = "Check the current status before trying the action again."; offline(); }
    finally { busy = false; if (box.isConnected) timer = setTimeout(refresh, online ? 0 : 300); }
  };
  window.addEventListener("online", refresh);
  window.addEventListener("offline", offline);
  cleanup = () => { clearTimeout(timer); window.removeEventListener("online", refresh); window.removeEventListener("offline", offline); };
  refresh();
}

function renderRun(r) {
  const kept = r.checked ? r.kept : "—";
  const stats = `<dl class="stats">
    <div><dt>Claims found</dt><dd>${r.found}</dd></div>
    <div><dt>Claims kept</dt><dd>${kept}${r.checked ? "" : " <small>after checking</small>"}</dd></div>
    <div><dt>Time so far</dt><dd>${minutes(r.elapsed)}</dd></div>
    <div><dt>Cost so far</dt><dd>${r.cost === null ? "Unknown" : `$${r.cost.toFixed(2)} <small>list price</small>`}</dd></div></dl>`;
  const steps = `<ol class="steps">${r.steps.map((s) => `<li data-state="${s.state}"><span>${esc(s.label)}</span></li>`).join("")}</ol>`;
  const agents = `<ul class="agents">${r.agents.map((a) => `<li data-state="${a.state}">${esc(a.name)}<em>${titleCase(a.state)}</em></li>`).join("")}</ul>`;
  const activity = r.activity?.length ? `<h2>Latest</h2><ul class="activity">${r.activity.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : "";
  const err = r.state === "stopped" && r.error ? `<div class="note-box"><b>Why it stopped</b><p>${esc(r.error)}</p></div>` : "";
  const notice = r.integrity === "failed" ? "The report failed its integrity checks and cannot be opened. Resume to retry."
    : r.state === "stopped" ? "Resume continues with this run’s saved settings and finished work." : "";
  return `${notice ? `<p class="hint">${notice}</p>` : ""}${stats}
    <div class="run-body"><section aria-label="Steps"><h2>Steps</h2>${steps}${err}</section>
    <section aria-label="Research agents"><h2>Research agents</h2>${agents}${activity}</section></div>`;
}

// ---------------------------------------------------------------------------------------------------- report
async function report(id) {
  main.innerHTML = `<div class="page">${allReports}<p role="status">Loading report…</p></div>`;
  const r = await loadView(`/api/runs/${encodeURIComponent(id)}`, "Report unavailable. Check your connection and try again.");
  if (!r) return;
  if (!r.report) { location.replace(`#/run/${encodeURIComponent(id)}`); return; }
  document.title = `${r.name} | Metis Lite`;
  main.innerHTML = `<div class="reader">
    <aside class="rail" aria-label="Report sections">
      ${allReports}
      <h1>${esc(r.name)}</h1><p class="sub">${esc(r.ticker)}, ${niceDate(r.date)}</p>
      <p class="sub">${r.label}</p>
      <div class="actions"><button class="btn primary" id="pdf" type="button" disabled>${icon.pdf}Save as PDF</button></div>
      <p class="pdf-hint">In the print window, choose Save as PDF.</p>
      <nav aria-label="Report contents"><ul class="toc" id="toc"></ul></nav>
    </aside>
    <div class="frame-wrap"><iframe id="frame" title="${esc(r.name)} research report" src="${esc(r.report)}"></iframe></div>
  </div>`;
  const frame = document.getElementById("frame");
  const pdf = document.getElementById("pdf");
  pdf.onclick = () => {
    frame.contentWindow.focus();
    frame.contentWindow.print();
    pdf.focus();
  };
  frame.addEventListener("load", () => {
    if (!frame.isConnected) return;
    const doc = frame.contentDocument;
    if (!doc?.querySelector("h1")) {
      showRetry("The report could not be opened. Try again to check its current status.");
      return;
    }
    pdf.disabled = false;
    setTheme(doc.documentElement, currentTheme());
    const heads = [...doc.querySelectorAll("h2[id]")];
    const toc = document.getElementById("toc");
    toc.innerHTML = heads.map((h) => `<li><a href="#" data-id="${esc(h.id)}">${esc(h.textContent)}</a></li>`).join("");
    toc.onclick = (e) => {
      const a = e.target.closest("a[data-id]");
      if (!a) return;
      e.preventDefault();
      const heading = doc.getElementById(a.dataset.id);
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      heading.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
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

function showRetry(message) {
  main.innerHTML = `<div class="page">${allReports}
    <p role="status">${esc(message)}</p><button class="btn primary" type="button" id="retry">Try again</button></div>`;
  document.getElementById("retry").onclick = route;
  main.focus({ preventScroll: true });
}

// ---------------------------------------------------------------------------------------------------- router
async function route() {
  const mine = ++visit;
  if (cleanup) { cleanup(); cleanup = null; }
  const [, screen, id] = (location.hash || "#/").match(/^#\/?([^/]*)\/?(.*)$/) || [];
  const run = decodeURIComponent(id || "");
  if (screen === "settings") await settings();
  else if (screen === "run" && run) progress(run);
  else if (screen === "report" && run) await report(run);
  else await home();
  if (mine !== visit) return;
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);
document.querySelector(".skip").onclick = (e) => { e.preventDefault(); main.focus(); };
route();
