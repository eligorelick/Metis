// Metis Lite interface: three screens (home, progress, report) on one page. It only reads what each run saves
// and asks the local server to start, resume or cancel a run.
"use strict";

const main = document.getElementById("main");
let visit = 0;         // counts screen changes, so a late answer for a screen already left is thrown away
let cleanup = null;    // what the current screen must undo when leaving
const live = {codex: {state: "checking", models: {}}};  // the last model lists, shown while Settings checks again

const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = {
  back: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
  pdf: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9V3h12v6M6 18H4v-7h16v7h-2M7 14h10v7H7z"/></svg>',
};

const {build} = document.documentElement.dataset;  // the version of the app this page came from
async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Metis": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, { ...opts, cache: "no-store", signal: AbortSignal.timeout(20000) });
  const data = await r.json().catch(() => null);
  if (build && r.headers.get("X-Metis-Build") !== build && !(body && data?.error)) location.reload();  // another version took over, and a refused form keeps its error
  if (!data || (!r.ok && !data.error)) throw new Error("Request failed");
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

const minutes = (s) => {
  if (s == null) return "Unknown";
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
};
const dates = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric", timeZone: "UTC" });
const niceDate = (d) => dates.format(new Date(d + "T00:00:00Z"));
const allReports = `<a class="back" href="#/">${icon.back}All reports</a>`;
const runLink = (r) => `#/${r.report ? "report" : "run"}/${encodeURIComponent(r.id)}`;
const disconnected = "Disconnected from Metis Lite. Reconnecting…";

// ---------------------------------------------------------------------------------------------------- theme
const theme = document.getElementById("theme");
const deviceDark = matchMedia("(prefers-color-scheme: dark)");
function applyTheme() {
  const device = deviceDark.matches ? "dark" : "light";
  theme.querySelector('[value="auto"]').textContent = `Auto (${device})`;
  const palette = theme.value === "auto" ? device : theme.value;
  document.documentElement.dataset.theme = palette;
  const reader = document.getElementById("frame")?.contentDocument;
  if (reader?.documentElement) reader.documentElement.dataset.theme = palette;
}
try {
  const saved = localStorage.getItem("metis-workspace-theme");
  if (["light", "dark", "auto"].includes(saved)) theme.value = saved;
} catch {}
theme.addEventListener("change", () => {
  applyTheme();
  try { localStorage.setItem("metis-workspace-theme", theme.value); } catch {}
});
deviceDark.addEventListener("change", applyTheme);
applyTheme();
const titleCase = (value) => value[0].toUpperCase() + value.slice(1);

// ---------------------------------------------------------------------------------------------------- home
async function home() {
  document.title = "Metis Lite";
  main.innerHTML = `<div class="page"><div class="home-head">
    <div><h1>All reports</h1><p class="lede">Research US-listed companies using SEC filings, business scorecards, and valuation scenarios.</p></div>
    <form id="ask" autocomplete="off" novalidate>
      <div class="field"><label for="q">Company name or ticker</label><input id="q" name="q" placeholder="e.g. Costco or COST" spellcheck="false" list="suggest" aria-describedby="hint"><datalist id="suggest"></datalist></div>
      <button class="btn primary" id="go" type="submit">Start report</button>
      <p class="hint" id="hint" role="status"></p>
    </form></div><section id="setup"></section>
    <section class="reports" aria-label="Saved reports">
      <p class="hint" id="list-status" role="status"></p>
      <div class="list-head columns" aria-hidden="true"><span>Company</span><span>Ticker</span><span>Started</span><span>Status</span><span></span></div>
      <ul class="list" id="list"></ul><p id="rep-count"></p></section></div>`;
  document.getElementById("list").addEventListener("toggle", (event) => {
    if (event.target.open) updateSummary(event.target);
  }, true);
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
  main.innerHTML = '<div class="page"><h1>Settings</h1><p role="status">Loading settings…</p></div>';
  const config = await loadView("/api/settings", "Settings are unavailable. Check your connection and try again.");
  if (!config) return;
  if (!build) config.error = "An older version of Metis Lite is still running at this address. Open Metis Lite again to use the new one. Restarting the PC closes the old one.";
  if (config.error) { showRetry(config.error); return; }
  const stages = Object.keys(config.report), roles = ["reader", "checker"];
  const options = (values, selected, label = (v) => v) => values.map((value) =>
    `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(label(value))}</option>`).join("");
  const names = {claude: "Claude Code Max", codex: "OpenAI Codex"};
  const fieldset = (role, title) => `<fieldset class="stage-settings" data-role="${role}">
    <legend>${title}</legend>
    <label>Provider<select name="${role}-provider">${options(Object.keys(names), "claude", (p) => names[p])}</select></label>
    <label>Model<select name="${role}-model"></select></label>
    <label hidden>Claude model ID<input name="${role}-custom" spellcheck="false" required disabled></label>
    <label>Effort<select name="${role}-effort"></select></label>
  </fieldset>`;
  main.innerHTML = `<div class="page">
    <h1>Settings</h1>
    <section class="settings-form" aria-labelledby="connections-title">
      <h2 id="connections-title">Connections</h2>
      <p><strong>Claude Code Max</strong> · ${esc(config.sign_in)}. Uses your local Claude Code sign-in with extra usage off.</p>
      <p><strong>OpenAI Codex</strong> · <span id="codex-state" role="status"></span></p>
      <p>Signing in checks your ChatGPT connection with one short model request using included usage.</p>
      <div class="settings-actions">
        <button class="btn quiet" id="codex-connect" type="button">Continue with ChatGPT</button>
        <a class="btn primary" id="codex-link" hidden target="_blank" rel="noopener noreferrer">Open ChatGPT sign-in</a>
        <button class="btn quiet" id="codex-refresh" type="button" hidden>Refresh session</button>
        <button class="btn danger" id="codex-disconnect" type="button" hidden>Disconnect</button>
      </div>
    </section>
    <form class="settings-form" id="report-settings">
      <h2>Report defaults</h2>
      ${stages.map((role) => fieldset(role, titleCase(role))).join("")}
      <h2>SEC filing checks</h2>
      <label>SEC filing gap checks<select name="filing-reader-mode">
        ${options(["automatic", "custom", "disabled"], config.filing_reader.mode === "disabled" ? "disabled" :
          config.filing_reader.custom ? "custom" : "automatic", titleCase)}
      </select></label>
      <p id="filing-reader-policy"></p>
      ${fieldset("reader", "Filing reader")}${fieldset("checker", "Independent filing checker")}
      <h2>SEC contact</h2>
      <p>${config.contact.name ? "Saved contact takes precedence." : config.contact_configured ? "Contact configured outside Settings." : "Contact required before starting a report."}</p>
      <div class="stage-settings">
        <label>Name<input name="name" value="${esc(config.contact.name)}" autocomplete="name"></label>
        <label>Email<input name="email" type="email" value="${esc(config.contact.email)}" autocomplete="email"></label>
      </div>
      <h2>Data access</h2>
      <p>Market data source for new reports: ${esc(({yahoo: "Yahoo Finance", "filing-only": "Filing only"})[config.market_source] || "Yahoo Finance")}.</p>
      <p>To change sources, set <code>METIS_MARKET_SOURCE</code> before starting Metis Lite.</p>
      <div class="settings-actions">
        <button class="btn primary" type="submit">Save settings</button>
        <button class="btn quiet" id="restore-defaults" type="button">Restore report defaults</button>
      </div>
      <p class="hint" id="settings-status" role="status"></p>
    </form></div>`;
  const form = document.getElementById("report-settings");
  const status = document.getElementById("settings-status"), connection = document.getElementById("codex-state");
  const connect = document.getElementById("codex-connect"), loginLink = document.getElementById("codex-link");
  const refresh = document.getElementById("codex-refresh"), disconnect = document.getElementById("codex-disconnect");
  const field = (name) => form.elements.namedItem(name);
  const mode = field("filing-reader-mode");
  const details = document.getElementById("filing-reader-policy");
  const filing = config.filing_reader.custom || config.filing_reader.policy || config.filing_reader.default;
  const selection = (role) => ({
    provider: field(`${role}-provider`).value,
    model: field(`${role}-model`).value === "custom" ? field(`${role}-custom`).value : field(`${role}-model`).value,
    effort: field(`${role}-effort`).value,
  });
  function update(role, selected = selection(role), preserveEffort = true) {
    const provider = field(`${role}-provider`), model = field(`${role}-model`);
    const effort = field(`${role}-effort`), custom = field(`${role}-custom`);
    const isFiling = roles.includes(role);
    provider.value = selected.provider;
    const catalog = live.codex.models, claude = live.claude?.length ? live.claude : config.models;
    const checking = provider.value === "codex" ? live.codex.state === "checking" : !live.claude;
    const missing = checking ? "" : " (unavailable)";
    const ids = provider.value === "codex"
      ? Object.keys(catalog).filter((id) => !isFiling || catalog[id].includes("low"))
      : isFiling ? claude : [...claude, "custom"];
    const value = selected.model === "custom" ? "custom" : ids.includes(selected.model) ? selected.model
      : provider.value === "claude" && selected.model && !isFiling && !checking ? "custom" : selected.model || ids[0];
    const modelLabel = (id) => {
      if (id === "custom") return "Custom model ID";
      if (provider.value !== "claude" || (missing && !ids.includes(id))) return ids.includes(id) ? id : id + missing;
      const [, family, ...version] = id.split("-");
      return `Claude ${titleCase(family)} ${version.join(".")}`;
    };
    model.innerHTML = options(ids.includes(value) || !value ? ids : [value, ...ids], value, modelLabel);
    if (!ids.length && !value) model.innerHTML = `<option value="">${checking ? "Checking models…" : "No models available"}</option>`;
    custom.parentElement.hidden = custom.disabled = value !== "custom";
    custom.value = value === "custom" && selected.model !== "custom" ? selected.model : "";
    const efforts = isFiling ? ["low"] : provider.value === "codex" ? catalog[value] || [] : config.efforts;
    const stale = preserveEffort && selected.effort && !efforts.includes(selected.effort);
    effort.innerHTML = options(stale ? [selected.effort, ...efforts] : efforts, selected.effort,
      (level) => efforts.includes(level) ? titleCase(level) : titleCase(level) + missing);
  }
  for (const role of [...stages, ...roles]) {
    update(role, config.report[role] || {...filing[role], provider: (role === "checker" && filing.checker_provider) || filing.provider});
    field(`${role}-provider`).onchange = () => {
      update(role, {provider: field(`${role}-provider`).value});
      updateFiling();
    };
    field(`${role}-model`).onchange = () => {
      update(role, { ...selection(role), model: field(`${role}-model`).value }, false);
      updateFiling();
    };
  }
  function updateFiling() {
    for (const role of roles) {
      const group = form.querySelector(`[data-role="${role}"]`);
      group.hidden = group.disabled = mode.value !== "custom";
    }
    if (mode.value !== "automatic") {
      details.textContent = mode.value === "custom" ? "Choose two distinct models. Both use low effort." : "";
      return;
    }
    const allCodex = stages.every((role) => selection(role).provider === "codex");
    // Mirrors run_settings._claude_reader_pair: two distinct non-Fable report models unless Fable is chosen.
    const preset = config.filing_reader.default, fallback = [preset.reader.model, preset.checker.model];
    const claude = stages.map(selection).filter((s) => s.provider === "claude").map((s) => s.model);
    const pair = allCodex
      ? Object.keys(live.codex.models).filter((id) => live.codex.models[id].includes("low")).slice(0, 2)
      : !claude.length || claude.includes(fallback[1]) ? fallback
      : [...new Set([...claude, fallback[0], ...config.models])].filter((id) => config.models.includes(id) && id !== fallback[1]).slice(0, 2);
    details.textContent = pair.length === 2
      ? `${pair[0]} reads and ${pair[1]} checks. Both use low effort.`
      : live.codex.state === "checking" ? "Checking connected Codex models…"
      : "Automatic filing checks require two connected Codex models that support low effort.";
    if (allCodex) pair.forEach((id, i) => update(roles[i], {provider: "codex", model: id, effort: "low"}));
  }
  mode.onchange = updateFiling;
  updateFiling();
  say(status, config.warning || "");
  document.getElementById("restore-defaults").onclick = () => {
    for (const role of stages) update(role, config.defaults[role]);
    mode.value = "automatic";
    updateFiling();
    say(status, "Report defaults restored. Save to apply.");
  };
  let poll, reads = 0;
  cleanup = () => clearTimeout(poll);
  function showConnection(data) {
    live.codex = data;
    if (!form.isConnected) return;
    const connected = data.state === "connected", pending = data.state === "pending", checking = data.state === "checking";
    say(connection, data.error || (connected ? "Connected" : pending ? "Waiting for ChatGPT sign-in…" : checking ? "Checking connection…" : "Disconnected"));
    connect.disabled = pending || checking;
    connect.textContent = connected ? "Reconnect with ChatGPT" : "Continue with ChatGPT";
    refresh.hidden = disconnect.hidden = !connected;
    if (!pending) loginLink.hidden = true;
    refreshModels("codex");
    clearTimeout(poll);
    if (pending) poll = setTimeout(readConnection, 1500);
  }
  function refreshModels(provider) {
    for (const role of [...stages, ...roles]) {
      const selected = selection(role);  // an empty custom field stays custom
      if (selected.provider === provider) update(role, {...selected, model: selected.model || (provider === "claude" ? "custom" : "")});
    }
    updateFiling();
  }
  async function readClaude() {
    const result = await api("/api/connections/claude").catch(() => null);
    if (result?.models?.length || !live.claude) live.claude = result?.models || [];
    if (form.isConnected) refreshModels("claude");
  }
  async function readConnection() {
    const read = ++reads;  // a later read or change makes this answer stale
    const result = await api("/api/connections/codex").catch(() => null);
    if (read !== reads) return;
    const state = live.codex.state === "pending" ? "pending" : "unavailable";  // a sign-in in progress is asked again
    showConnection(result || {...live.codex, state, error: "The connection status is unavailable."});
  }
  async function changeConnection(action) {
    reads++;
    connect.disabled = refresh.disabled = disconnect.disabled = true;
    const result = await api(`/api/connections/codex/${action}`, {}).catch(() => ({error: "The connection request failed."}));
    refresh.disabled = disconnect.disabled = false;
    if (!form.isConnected) return;
    if (result.error) { connect.disabled = false; say(connection, result.error); return; }
    if (result.url) {
      loginLink.href = result.url;
      loginLink.hidden = false;
      loginLink.focus();
    }
    await readConnection();
  }
  connect.onclick = () => changeConnection("connect");
  refresh.onclick = () => changeConnection("refresh");
  disconnect.onclick = () => changeConnection("disconnect");
  showConnection(live.codex);
  readConnection();
  readClaude();
  saveSettings(form, () => {
    const {provider, ...reader} = selection("reader"), {provider: checker_provider, ...checker} = selection("checker");
    return {
      report: Object.fromEntries(stages.map((role) => [role, selection(role)])),
      filing_reader_mode: mode.value === "disabled" ? "disabled" : "automatic",
      filing_reader: mode.value === "custom" ? {provider, checker_provider, reader, checker} : null,
    };
  }, () => say(status, "Settings saved."), status);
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
    const claims = r.checked ? `${r.kept} of ${r.claims} claims kept` : "";
    return `<li class="record"><a class="entry columns" aria-label="${esc(r.name)}, ${esc(r.label)}" aria-description="${esc(r.reason || "")}" data-state="${esc(r.state)}" data-run="${esc(r.id)}" href="${runLink(r)}">
      <span class="company">${esc(r.name)}<small>${[claims, esc(r.reason || "")].filter(Boolean).join(" · ")}</small></span><span class="ticker">${esc(r.ticker)}</span>
      <span class="date">${niceDate(r.date)}</span><span class="state" data-state="${esc(r.state)}"><i></i>${esc(r.label)}</span>
      <span class="row-action">${r.report ? "Open report" : "View run"} ${icon.back}</span></a>
      <details class="row-details" name="run-preview" data-id="${esc(r.id)}"><summary aria-label="Run details for ${esc(r.name)}">${icon.back}</summary><div class="row-preview">Loading run details…</div></details></li>`;
  }).join("") : '<li class="empty"><strong>No reports yet.</strong> Enter a company name or ticker to start your first report.</li>';
  if (ul.dataset.rendered !== html) {
    const opened = ul.querySelector("details[open]")?.dataset.id || (!ul.dataset.rendered && runs.find((r) => r.state === "running")?.id);
    const focus = ul.contains(document.activeElement) ? document.activeElement.closest("[data-run], [data-id]") : null;
    ul.innerHTML = html;
    ul.dataset.rendered = html;
    if (opened) ul.querySelector(`details[data-id="${CSS.escape(opened)}"]`)?.setAttribute("open", "");
    if (focus) {
      const selector = focus.dataset.run ? `[data-run="${CSS.escape(focus.dataset.run)}"]` : `[data-id="${CSS.escape(focus.dataset.id)}"] summary`;
      (ul.querySelector(selector) || main).focus({preventScroll: true});
    }
  }
  const open = ul.querySelector("details[open]");
  if (open) updateSummary(open);
}

async function updateSummary(details) {
  if (details.dataset.loading) return;
  details.dataset.loading = "true";
  const run = await api(`/api/runs/${encodeURIComponent(details.dataset.id)}`).catch(() => null);
  delete details.dataset.loading;
  if (!details.open || !details.isConnected) return;
  const index = run?.steps?.findIndex((s) => s.state === "active" || s.state === "stopped") ?? -1;
  const panel = details.querySelector(".row-preview");
  if (!run?.id) { say(panel, "Run details are unavailable."); return; }
  const fact = (label, value) => `<div><small>${esc(label)}</small><strong>${esc(value)}</strong></div>`;
  const phase = index < 0 ? fact("Run status", run.label) : fact(`Step ${index + 1} of ${run.steps.length}`, run.steps[index].label);
  const latest = run.activity?.at(-1);
  const html = phase + fact("Elapsed", minutes(run.elapsed)) + (latest ? fact("Latest update", activityText(latest)) : "");
  if (panel.dataset.rendered !== html) { panel.innerHTML = html; panel.dataset.rendered = html; }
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
      const normalized = text.toUpperCase().replace(/\./g, "-");
      const chosen = rows.find((r) => r.ticker === normalized) || (rows.length === 1 && rows[0]);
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
      say(hint, "Connection lost before confirming the start. Check All reports or submit again to open this company's run.");
    } finally {
      go.disabled = false;
    }
  };
}

// ---------------------------------------------------------------------------------------------------- progress
function progress(id) {
  main.innerHTML = `<div class="page">${allReports}
    <div class="run-head"><div><h1></h1><p class="sub"></p></div><div class="run-actions">
      <button type="button" hidden></button><a class="btn primary" hidden>Open the report</a></div></div><p id="run-status" class="hint" role="status">Loading run…</p>
    <div id="run"></div></div>`;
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
    status.className = "hint"; say(status, disconnected + (current ? " Showing the last known status." : ""));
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
        status.className = "hint"; say(status, r.error);
        return;
      }
      current = r;
      enable(true);
      document.title = `${r.ticker} · ${r.label} | Metis Lite`;
      say(heading, r.name);
      say(subtitle, `${r.ticker} · Started ${niceDate(r.date)}`);
      const html = renderRun(r);
      if (html !== last) {
        const open = [...box.querySelectorAll("details[open]")].map((d) => d.id);
        const focused = box.contains(document.activeElement) && document.activeElement.closest("details")?.id;
        box.innerHTML = html;
        last = html;
        for (const id of open) box.querySelector(`#${id}`)?.setAttribute("open", "");
        if (focused) (box.querySelector(`#${focused} summary`) || main).focus({preventScroll: true});
      }
      const focused = document.activeElement === button;
      button.hidden = !["resume", "cancel", "starting"].includes(r.action);
      link.hidden = r.action !== "open";
      button.id = r.action || "control";
      button.className = r.action === "cancel" ? "btn danger" : "btn primary";
      say(button, { cancel: "Cancel run", resume: "Resume run", starting: "Starting…" }[r.action] || "");
      if (!link.hidden) link.href = runLink(r);
      if (focused && button.hidden) (link.hidden ? main : link).focus();

      if (lost) { message = "Reconnected. " + message; lost = false; }
      status.className = message ? "hint" : "sr"; say(status, [message, r.label].filter(Boolean).join(" ")); // the heading already shows the label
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
    status.className = "hint"; say(status, action === "cancel" ? "Cancelling…" : "Resuming…");
    try { message = (await api(`${path}/${action}`, { revision })).error || ""; }
    catch { message = "Check the current status before trying the action again."; offline(); }
    finally { busy = false; if (box.isConnected) timer = setTimeout(refresh, online ? 0 : 300); }
  };
  window.addEventListener("online", refresh);
  window.addEventListener("offline", offline);
  cleanup = () => { clearTimeout(timer); window.removeEventListener("online", refresh); window.removeEventListener("offline", offline); };
  refresh();
}

const stageLabels = {
  "Downloading the company's filings from the SEC": "SEC filings", "Researching the company": "Company research",
  "Reading rivals' annual reports": "Peer filings", "Checking every claim against its source": "Claim checks",
  "Calculating growth, margins and the value range": "Financials", "Writing the report": "Writing",
  "Reading every sentence against its sources": "Source review", "Laying out the finished report": "Layout",
};

// Keep the event's figure count and source when translating the structured-data log for readers.
const activityText = (line) => line.replace(/^SEC structured data: ([\d,]+) filed figures added$/, "$1 figures added from SEC filings");

function renderRun(r) {
  const index = r.steps.findIndex((s) => ["active", "stopped"].includes(s.state));
  const phase = index < 0 ? r.label : r.steps[index].label;
  const count = index < 0 ? `${r.steps.filter((s) => s.state === "done").length} of ${r.steps.length} steps complete` : `Step ${index + 1} of ${r.steps.length}`;
  const steps = r.steps.map((s) => `<li data-state="${esc(s.state)}"${s.state === "active" ? ' aria-current="step"' : ""}>
    <span class="station" aria-hidden="true">${s.state === "done" ? "✓" : s.state === "stopped" ? "!" : ""}</span>
    <span>${esc(stageLabels[s.label] || s.label)}<span class="sr">, ${esc(s.state)}</span></span></li>`).join("");
  const events = (r.activity || []).slice().reverse();
  const earlier = r.action === "open" ? events : events.slice(1);
  const done = r.agents.findLast((a) => a.state === "done");
  const agents = r.agents.map((a) => `<li>${esc(a.name)}<span data-state="${esc(a.state)}">${esc(titleCase(a.state))}</span></li>`).join("");
  const notice = r.permanent_stop
    ? "This run stopped permanently and cannot be resumed. Start a new report instead."
    : r.integrity === "failed"
      ? "The report failed its integrity checks and cannot be opened. Resume to retry."
      : "Resume continues with this run’s saved settings and finished work.";
  return `<div class="stage-heading"><h2>${esc(phase)}</h2><span>${count}</span></div><ol class="steps" aria-label="Report stages">${steps}</ol>
    ${r.state === "stopped" ? `<div class="note-box"><strong>Why it stopped</strong><p>${esc(r.error || r.label)}</p><p>${notice}</p></div>` : ""}
    <div class="run-body"><section class="run-evidence"><h3>Latest update</h3><p class="latest">${esc(r.action === "open" ? "The report is ready to open." : events.length ? activityText(events[0]) : done ? `${done.name} research finished.` : "No activity recorded yet.")}</p>
      ${earlier.length ? `<details id="recent-activity"><summary>Earlier activity</summary><ul class="activity">${earlier.map((a) => `<li>${esc(activityText(a))}</li>`).join("")}</ul></details>` : ""}
      <details id="research-coverage"><summary>Research coverage<span>${r.agents.filter((a) => a.state === "done").length} of ${r.agents.length} complete</span></summary><ul class="agents">${agents}</ul></details></section>
      <section><h3>Run details</h3><dl class="stats"><div><dt>Claims found</dt><dd>${r.found}</dd></div><div><dt>Claims kept</dt><dd>${r.checked ? r.kept : "Awaiting checks"}</dd></div>
      <div><dt>Elapsed</dt><dd>${minutes(r.elapsed)}</dd></div><div><dt>Cost</dt><dd${r.cost == null ? ' class="unavailable"' : ""}>${r.cost == null ? "Unknown" : `$${r.cost.toFixed(2)} <small>list price</small>`}</dd></div></dl></section></div>`;
}

async function report(id) {
  main.innerHTML = `<div class="page">${allReports}<p role="status">Loading report…</p></div>`;
  const r = await loadView(`/api/runs/${encodeURIComponent(id)}/viewer`, "Report unavailable. Check your connection and try again.");
  if (!r) return;
  if (!r.report) { location.replace(`#/run/${encodeURIComponent(id)}`); return; }
  document.title = `${r.name} | Metis Lite`;
  main.innerHTML = `<div class="reader">
    <aside class="rail" aria-label="Report sections">
      ${allReports}
      <h1>${esc(r.name)}</h1><p class="sub">${esc(r.ticker)}, ${niceDate(r.date)}</p>
      <p class="sub">${esc(r.label)}</p>${r.reason ? `<p class="sub">${esc(r.reason)}</p>` : ""}
      <div class="actions"><button class="btn primary" id="pdf" type="button" disabled>${icon.pdf}Save as PDF</button></div>
      <p class="pdf-hint">In the print window, choose Save as PDF.</p>
      <nav aria-label="Report contents"><ul class="toc" id="toc"></ul></nav>
    </aside>
    <div class="frame-wrap"><p class="page" role="status">Opening saved report…</p><iframe id="frame" title="${esc(r.name)} research report"></iframe></div>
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
      location.replace(`#/run/${encodeURIComponent(id)}`);
      return;
    }
    frame.previousElementSibling.remove();
    pdf.disabled = false;
    doc.documentElement.dataset.theme = document.documentElement.dataset.theme;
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
      const read = heads.findLast((h) => h.getBoundingClientRect().top < frame.clientHeight * 0.4);  // the section being read
      mark((read || heads[0])?.id);
    };
    frame.contentWindow.addEventListener("scroll", spy, { passive: true });
    spy();
  }, { once: true });
  frame.src = r.report + "?viewer";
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
  document.getElementById("nav-settings").setAttribute("aria-current", screen === "settings" ? "page" : "false");
  document.getElementById("nav-reports").setAttribute("aria-current", screen !== "settings" ? "page" : "false");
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
