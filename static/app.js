// ================= helpers =================
function $(s, r = document) { return r.querySelector(s); }
function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
function cell(v) { return v ? escapeHtml(v) : '<span class="muted-cell">—</span>'; }
function linkCell(url) {
  if (!url) return '<span class="muted-cell">—</span>';
  const label = url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "");
  return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(label)}</a>`;
}
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
async function getJSON(u) { return (await fetch(u)).json(); }

const STATUSES = ["Unattended", "Initiated", "FollowUp", "Dead"];
const STATUS_COLOR = { Unattended: "#9aa1ad", Initiated: "#1f5fd6", FollowUp: "#e08a10", Dead: "#c0392b" };

// ================= sidebar / routing =================
const app = $("#app");
const TITLES = { dashboard: "Dashboard", analytics: "Analytics", scrape: "Scrape", import: "Import", admins: "Admins" };

function setCollapsed(v) { app.classList.toggle("collapsed", v); }
// default: open on desktop, closed on mobile
setCollapsed(window.innerWidth <= 900);
$("#hamburger").addEventListener("click", () => app.classList.toggle("collapsed"));
$("#backdrop").addEventListener("click", () => setCollapsed(true));
// re-apply the sensible default only when crossing the mobile/desktop breakpoint
let _wasMobile = window.innerWidth <= 900;
window.addEventListener("resize", debounce(() => {
  const isMobile = window.innerWidth <= 900;
  if (isMobile !== _wasMobile) { setCollapsed(isMobile); _wasMobile = isMobile; }
}, 150));

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchView(btn.dataset.view);
    if (window.innerWidth <= 900) setCollapsed(true);
  });
});
function switchView(view) {
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $(`#view-${view}`).classList.remove("hidden");
  $("#topbar-title").textContent = TITLES[view];
  if (view === "dashboard") refreshDashboard();
  if (view === "analytics") loadAnalytics();
  if (view === "admins") loadAdmins();
}

// ================= session / admins =================
async function loadMe() {
  const me = await getJSON("/api/me");
  $("#user-chip").textContent = me.username ? `${me.username} · ${me.role}` : "—";
  if (me.role === "master") $("#nav-admins").classList.remove("hidden");
}

async function loadAdmins() {
  const data = await getJSON("/api/admins");
  if (data.error) return;
  $("#api-key").textContent = data.api_key || "—";
  const tbody = $("#admins-table tbody");
  tbody.innerHTML = (data.admins || []).map((a) => `
    <tr>
      <td>${cell(a.username)}</td>
      <td>${a.role === "master" ? '<span class="role-badge master">master</span>' : '<span class="role-badge">co-admin</span>'}</td>
      <td>${cell(a.created_by)}</td>
      <td>${a.role === "master" ? "" : `<button class="btn link del-admin" data-id="${a.id}" style="color:#c0392b">Remove</button>`}</td>
    </tr>`).join("");
  document.querySelectorAll(".del-admin").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Remove this co-admin?")) return;
    await fetch(`/api/admins/${b.dataset.id}/delete`, { method: "POST" });
    loadAdmins();
  }));
}

const adminForm = $("#admin-form");
if (adminForm) {
  adminForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("#admin-msg");
    const resp = await fetch("/api/admins", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: $("#a-user").value.trim(), password: $("#a-pass").value }),
    });
    const data = await resp.json();
    msg.classList.remove("hidden");
    msg.className = "scrape-status " + (resp.ok ? "success" : "error");
    msg.textContent = resp.ok ? "Co-admin added." : (data.error || "Failed to add.");
    if (resp.ok) { adminForm.reset(); loadAdmins(); }
  });
  $("#copy-key").addEventListener("click", () => {
    navigator.clipboard.writeText($("#api-key").textContent).then(() => {
      $("#copy-key").textContent = "Copied!";
      setTimeout(() => ($("#copy-key").textContent = "Copy"), 1500);
    });
  });
}

// ================= dashboard =================
const filterEls = {
  q: $("#f-search"), city: $("#f-city"), category: $("#f-category"),
  has_phone: $("#f-phone"), has_website: $("#f-website"),
  query_id: $("#f-query"), status: $("#f-status"),
};
const SELECT_FILTERS = ["query_id", "status", "city", "category", "has_phone", "has_website"];

function currentFilters() {
  return {
    q: filterEls.q.value.trim(), city: filterEls.city.value, category: filterEls.category.value,
    has_phone: filterEls.has_phone.value, has_website: filterEls.has_website.value,
    query_id: filterEls.query_id.value, status: filterEls.status.value,
  };
}

async function refreshDashboard() {
  await Promise.all([loadFilterOptions(), loadBusinesses()]);
}

async function loadFilterOptions() {
  const o = await getJSON("/api/filters");
  fillSelect(filterEls.city, o.cities, "All cities");
  fillSelect(filterEls.category, o.categories, "All categories");
  fillSelect(filterEls.status, o.statuses, "All statuses");
  const cur = filterEls.query_id.value;
  filterEls.query_id.innerHTML = `<option value="">All queries</option>` +
    (o.queries || []).map((q) => `<option value="${escapeHtml(q.id)}">${escapeHtml(q.id)} — ${escapeHtml(q.name)}</option>`).join("");
  if ((o.queries || []).some((q) => q.id === cur)) filterEls.query_id.value = cur;
}
function fillSelect(el, items, allLabel) {
  const cur = el.value;
  el.innerHTML = `<option value="">${allLabel}</option>` +
    items.map((i) => `<option value="${escapeHtml(i)}">${escapeHtml(i)}</option>`).join("");
  if (items.includes(cur)) el.value = cur;
}

async function loadBusinesses() {
  const data = await getJSON(`/api/businesses?${new URLSearchParams(currentFilters())}`);
  $("#dash-count").textContent = `${data.count} business${data.count === 1 ? "" : "es"}`;
  const tbody = $("#biz-table tbody");
  tbody.innerHTML = data.results.map((r) => `
    <tr>
      <td><span class="biz-pill">${escapeHtml(r.biz_id || "—")}</span></td>
      <td class="name-cell" title="${escapeHtml(r.name)}">${cell(r.name)}</td>
      <td>${cell(r.category)}</td>
      <td>${cell(r.city)}</td>
      <td>${cell(r.phone)}</td>
      <td>${linkCell(r.website)}</td>
      <td><span class="qid-pill" title="${escapeHtml(r.query_name || "")}">${cell(r.query_id)}</span></td>
      <td>${statusCell(r)}</td>
    </tr>`).join("");
  $("#empty").classList.toggle("hidden", data.count > 0);
  closeStatusMenu();
}

function statusCell(r) {
  const cur = r.status || "Unattended";
  return `<button type="button" class="status-pill st-${cur}" data-biz="${escapeHtml(r.biz_id)}" data-status="${cur}">
    <span class="status-dot"></span><span class="status-label">${cur}</span><span class="status-caret">▾</span></button>`;
}

// ---- custom status dropdown (menu is appended to <body> so the table's
//      overflow never clips it) ----
const statusMenu = document.createElement("div");
statusMenu.className = "status-menu hidden";
statusMenu.innerHTML = STATUSES.map((s) =>
  `<button type="button" class="status-opt st-opt-${s}" data-status="${s}"><span class="status-dot"></span>${s}</button>`
).join("");
document.body.appendChild(statusMenu);
let activePill = null;

function openStatusMenu(pill) {
  activePill = pill;
  statusMenu.querySelectorAll(".status-opt").forEach((o) =>
    o.classList.toggle("sel", o.dataset.status === pill.dataset.status));
  statusMenu.classList.remove("hidden");
  const r = pill.getBoundingClientRect();
  const mh = statusMenu.offsetHeight, mw = statusMenu.offsetWidth;
  const top = (window.innerHeight - r.bottom < mh + 12) ? r.top - mh - 6 : r.bottom + 6;
  statusMenu.style.top = `${top}px`;
  statusMenu.style.left = `${Math.min(r.left, window.innerWidth - mw - 12)}px`;
}
function closeStatusMenu() { statusMenu.classList.add("hidden"); activePill = null; }

$("#biz-table").addEventListener("click", (e) => {
  const pill = e.target.closest(".status-pill");
  if (!pill) return;
  e.stopPropagation();
  activePill === pill ? closeStatusMenu() : openStatusMenu(pill);
});
statusMenu.addEventListener("click", async (e) => {
  const opt = e.target.closest(".status-opt");
  if (!opt || !activePill) return;
  const status = opt.dataset.status, biz = activePill.dataset.biz;
  activePill.className = `status-pill st-${status}`;
  activePill.dataset.status = status;
  activePill.querySelector(".status-label").textContent = status;
  closeStatusMenu();
  markLastActioned(biz, status);
  await fetch("/api/status", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ biz_id: biz, status }),
  });
});
document.addEventListener("click", (e) => {
  if (!e.target.closest(".status-menu") && !e.target.closest(".status-pill")) closeStatusMenu();
});
window.addEventListener("scroll", closeStatusMenu, true);
window.addEventListener("resize", closeStatusMenu);

// ---- refresh (data only) + last-actioned ----
$("#refresh-btn").addEventListener("click", () => loadBusinesses());

function markLastActioned(biz, status) {
  const t = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const el = $("#last-actioned");
  el.textContent = `${biz} → ${status} · ${t}`;
  el.dataset.biz = biz;
  el.classList.add("has-action");
}
$("#last-actioned").addEventListener("click", () => {
  const biz = $("#last-actioned").dataset.biz;
  if (!biz) return;
  const pill = document.querySelector(`.status-pill[data-biz="${CSS.escape(biz)}"]`);
  if (!pill) return;
  const row = pill.closest("tr");
  row.scrollIntoView({ behavior: "smooth", block: "center" });
  row.classList.add("row-flash");
  setTimeout(() => row.classList.remove("row-flash"), 1500);
});

filterEls.q.addEventListener("input", debounce(loadBusinesses, 250));
SELECT_FILTERS.forEach((k) => filterEls[k].addEventListener("change", loadBusinesses));
$("#clear-btn").addEventListener("click", () => {
  filterEls.q.value = "";
  SELECT_FILTERS.forEach((k) => (filterEls[k].value = ""));
  loadBusinesses();
});
$("#export-btn").addEventListener("click", () => {
  window.location = `/api/export?${new URLSearchParams(currentFilters())}`;
});
$("#clear-all-btn").addEventListener("click", async () => {
  if (!confirm("Delete ALL scraped businesses? This cannot be undone.")) return;
  await fetch("/api/clear", { method: "POST" });
  refreshDashboard();
});

// ================= analytics =================
async function loadAnalytics() {
  const a = await getJSON("/api/analytics");
  const pct = (n) => (a.total ? Math.round((n / a.total) * 100) : 0);

  const topCards = [
    { val: a.total, label: "Total businesses" },
    { val: a.cities, label: "Cities" },
    { val: a.categories, label: "Categories" },
    { val: a.queries, label: "Queries run" },
  ];
  const coverageCards = [
    { val: a.with_phone, label: `With phone · ${pct(a.with_phone)}%` },
    { val: a.without_website, label: `Without website · ${pct(a.without_website)}%` },
    { val: a.phone_no_website, label: "📞 Phone & no website (leads)", accent: true },
    { val: a.attended, label: `Attended · ${pct(a.attended)}%` },
  ];

  const statusBars = STATUSES.map((s) => {
    const n = a.by_status[s] || 0;
    return barRow(s, n, pct(n), STATUS_COLOR[s]);
  }).join("");

  const cityBars = a.top_cities.map((c) =>
    barRow(c.city, c.count, pct(c.count), "#3b5bff")).join("") || emptyLine();
  const catBars = a.top_categories.map((c) =>
    barRow(c.category, c.count, pct(c.count), "#7b61ff")).join("") || emptyLine();
  const sources = Object.entries(a.by_source).map(([s, n]) =>
    barRow(s, n, pct(n), "#12a150")).join("") || emptyLine();

  $("#analytics-body").innerHTML = `
    <div class="stat-grid">${topCards.map(statCard).join("")}</div>
    <div class="stat-grid">${coverageCards.map(statCard).join("")}</div>
    <div class="card">
      <h3>Status breakdown</h3>
      <div class="status-bars">${statusBars}</div>
    </div>
    <div class="panel-row">
      <div class="card"><h3>Top cities</h3><div class="status-bars">${cityBars}</div></div>
      <div class="card"><h3>Top categories</h3><div class="status-bars">${catBars}</div></div>
    </div>
    <div class="card"><h3>By source</h3><div class="status-bars">${sources}</div></div>
  `;
}
function statCard(c) {
  return `<div class="stat ${c.accent ? "accent" : ""}"><div class="stat-val">${escapeHtml(c.val)}</div><div class="stat-label">${escapeHtml(c.label)}</div></div>`;
}
function barRow(label, val, pct, color) {
  return `<div class="bar-row">
    <div class="bar-label"><span class="dot" style="background:${color}"></span>${escapeHtml(label)}</div>
    <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${color}"></div></div>
    <div class="bar-val">${val}</div>
  </div>`;
}
function emptyLine() { return `<div class="muted-cell" style="font-size:13px">No data yet.</div>`; }

// ================= scrape =================
const scrapeForm = $("#scrape-form"), scrapeBtn = $("#scrape-btn"), scrapeStatus = $("#scrape-status");
const categorySel = $("#category"), customField = $("#custom-field"), customInput = $("#custom-query"), sourceSel = $("#source");
function isCustom() { return categorySel.value === "__custom__"; }
function syncCustomUI() {
  customField.classList.toggle("hidden", !isCustom());
  if (isCustom()) { sourceSel.value = "google"; sourceSel.disabled = true; }
  else { sourceSel.disabled = false; }
}
categorySel.addEventListener("change", syncCustomUI);

// city autocomplete
const cityInput = $("#city"), suggestBox = $("#city-suggest");
let suggestItems = [], activeIdx = -1;
const fetchCities = debounce(async () => {
  const q = cityInput.value.trim();
  if (q.length < 2) { hideSuggest(); return; }
  try { suggestItems = (await getJSON(`/api/cities?q=${encodeURIComponent(q)}`)).results || []; renderSuggest(); }
  catch { hideSuggest(); }
}, 300);
function renderSuggest() {
  if (!suggestItems.length) { hideSuggest(); return; }
  activeIdx = -1;
  suggestBox.innerHTML = suggestItems.map((s, i) => `<li data-i="${i}">${escapeHtml(s)}</li>`).join("");
  suggestBox.classList.remove("hidden");
}
function hideSuggest() { suggestBox.classList.add("hidden"); suggestItems = []; activeIdx = -1; }
function pick(i) { if (suggestItems[i]) { cityInput.value = suggestItems[i]; hideSuggest(); } }
cityInput.addEventListener("input", fetchCities);
suggestBox.addEventListener("mousedown", (e) => { const li = e.target.closest("li"); if (li) pick(Number(li.dataset.i)); });
cityInput.addEventListener("keydown", (e) => {
  if (suggestBox.classList.contains("hidden")) return;
  if (e.key === "ArrowDown") { e.preventDefault(); activeIdx = Math.min(activeIdx + 1, suggestItems.length - 1); }
  else if (e.key === "ArrowUp") { e.preventDefault(); activeIdx = Math.max(activeIdx - 1, 0); }
  else if (e.key === "Enter" && activeIdx >= 0) { e.preventDefault(); pick(activeIdx); return; }
  else if (e.key === "Escape") { hideSuggest(); return; }
  else return;
  [...suggestBox.children].forEach((li, i) => li.classList.toggle("active", i === activeIdx));
});
document.addEventListener("click", (e) => { if (!e.target.closest(".autocomplete")) hideSuggest(); });

scrapeForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const city = cityInput.value.trim();
  const custom = isCustom();
  const category = categorySel.value;
  const query = customInput.value.trim();
  const source = custom ? "google" : sourceSel.value;
  if (!city) return;
  if (custom && !query) {
    scrapeStatus.className = "scrape-status error"; scrapeStatus.textContent = "Enter at least one keyword.";
    return;
  }
  const label = custom ? query : category;
  scrapeBtn.disabled = true;
  $("#scrape-results").classList.add("hidden");
  scrapeStatus.className = "scrape-status";
  scrapeStatus.innerHTML = `<span class="spinner"></span>Scraping ${escapeHtml(label)} in ${escapeHtml(city)}…`;
  try {
    const body = custom ? { city, source, mode: "custom", query } : { city, source, mode: "category", category };
    const resp = await fetch("/api/scrape", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await resp.json();
    if (!resp.ok) { scrapeStatus.className = "scrape-status error"; scrapeStatus.textContent = data.error || "Something went wrong."; return; }
    scrapeStatus.className = "scrape-status success";
    scrapeStatus.innerHTML = `<b>${escapeHtml(data.query_id)}</b> · Found <b>${data.found}</b> in ${escapeHtml(data.city)} via ${escapeHtml(data.source)} — <b>${data.added}</b> new, ${data.duplicates} duplicates.`;
    const tbody = $("#preview-table tbody");
    tbody.innerHTML = data.results.map((r) => `
      <tr><td>${cell(r.name)}</td><td>${cell(r.address)}</td><td>${cell(r.phone)}</td><td>${linkCell(r.website)}</td><td>${cell(r.opening_hours)}</td></tr>`).join("");
    $("#scrape-results").classList.remove("hidden");
  } catch (err) {
    scrapeStatus.className = "scrape-status error"; scrapeStatus.textContent = "Network error: " + err.message;
  } finally { scrapeBtn.disabled = false; }
});

// ================= import =================
const importForm = $("#import-form");
if (importForm) {
  $("#imp-file").addEventListener("change", (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const reader = new FileReader();
    reader.onload = () => {
      $("#imp-data").value = reader.result;
      if (f.name.toLowerCase().endsWith(".csv")) $("#imp-format").value = "csv";
      else if (f.name.toLowerCase().endsWith(".json")) $("#imp-format").value = "json";
    };
    reader.readAsText(f);
  });

  importForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("#import-btn"), msg = $("#import-status");
    const data = $("#imp-data").value.trim();
    if (!data) return;
    btn.disabled = true;
    msg.className = "scrape-status";
    msg.innerHTML = `<span class="spinner"></span>Importing…`;
    try {
      const resp = await fetch("/api/manual", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          format: $("#imp-format").value, data,
          city: $("#imp-city").value.trim(), category: $("#imp-category").value.trim(),
        }),
      });
      const d = await resp.json();
      msg.className = "scrape-status " + (resp.ok ? "success" : "error");
      msg.innerHTML = resp.ok
        ? `<b>${escapeHtml(d.query_id)}</b> · Added <b>${d.added}</b> record${d.added === 1 ? "" : "s"}.`
        : (d.error || "Import failed.");
      if (resp.ok) $("#imp-data").value = "";
    } catch (err) {
      msg.className = "scrape-status error";
      msg.textContent = "Network error: " + err.message;
    } finally { btn.disabled = false; }
  });
}

// ================= boot =================
loadMe();
refreshDashboard();
