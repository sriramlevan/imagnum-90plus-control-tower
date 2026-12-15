import {
  apiFetch,
  buildQuery,
  escapeHtml,
  fmtCompactCurrency,
  fmtCurrency,
  hasPerm,
  showToast,
  state,
} from "./api.js";
import {
  renderAgingBucketChart,
  renderComplianceDonut,
  renderHorizontalBars,
  renderTrendChart,
} from "./charts.js";
import {
  SECTION_HELP,
  buildHelpModalHtml,
} from "./help.js";

const VIEW_META = {
  dashboard: ["Executive Dashboard", "Real-time multi-client 90+ AR command & KPI telemetry"],
  ai_recommendations: ["AI Recommendations", "Path-to-5% intelligence, prioritized interventions & top AI leverage claims"],
  leadership: ["Leadership Dashboard", "100+ client portfolio compliance matrix & Operations Manager scorecards"],
  priority_queue: ["Priority Work Queue", "Segmented claim workqueues across 90+, 61-90, 31-60, and 0-30 aging buckets"],
  top_payers: ["Top 10 Insurance Claims", "Top 10 higher-dollar insurance payers segmented by aging bucket"],
  high_dollar: ["High Dollar Inventory", "Prioritized high-balance claims with AI recovery probability & next-best-action"],
  no_touch: ["No Touch Inventory", "Unworked & unassigned aged claims with bulk triage & auto-routing"],
  nearing_tfl: ["TFL Exceeded and Nearing TFL Dashboard", "Timely Filing Limit exceeded & countdown radar & one-click payer escalation"],
  findings: ["Findings Management", "Track systemic & claim-level audit findings linked to 90+ AR impact"],
  rcas: ["RCA Management", "5-Why Root Cause Analysis, corrective plans & preventive controls"],
  actions: ["Action Tracker", "SLA-governed corrective & appeal tasks across collectors and payers"],
  recoveries: ["Recovery Tracker", "Expected vs. realized 90+ AR recoveries by channel and collector"],
  escalations: ["Email Escalation Repository", "Logged payer/client escalations with AI-drafted outreach templates"],
  aging_upload: ["Aging Upload & Weekly Comparison", "Ingest CSV/TSV/XLSX aging files and compare closed 90+ vs <90 claims week-over-week"],
  clients: ["Client Master", "Enterprise directory supporting 100+ healthcare RCM clients & SLA thresholds"],
  users: ["User Management", "Create portal users, assign RBAC roles, and manage access"],
  audit: ["Audit Trail", "Immutable governance log of logins, uploads, claim edits, findings, RCAs & escalations"],
};

const FILTER_SELECT_IDS = [
  "client_id",
  "payer",
  "aging_bucket",
  "tfl_status",
  "location",
  "collector",
  "status_code",
  "action_code",
];

async function init() {
  bindShellEvents();
  bindLoginEvents();
  const cfgPromise = loadAuthConfig();
  if (state.token) {
    try {
      await enterAuthenticatedApp();
      await cfgPromise;
      return;
    } catch {
      state.token = "";
      state.currentView = "dashboard";
      try {
        sessionStorage.removeItem("ct_token");
        sessionStorage.removeItem("ct_view");
      } catch {}
    }
  }
  await cfgPromise;
  showLoginScreen();
}

async function loadAuthConfig() {
  try {
    const cfg = await apiFetch("/api/auth/config");
    state.envMode = cfg.env_mode || "uat";
    const demoBox = document.getElementById("login-demo-box");
    const badge = document.getElementById("login-env-badge");
    const topBadge = document.getElementById("topbar-env-badge");
    if (cfg.show_demo_logins) {
      demoBox?.classList.remove("hidden");
      if (badge) badge.innerHTML = `<span class="badge badge-warn">UAT Environment (Sample Data)</span>`;
      if (topBadge) {
        topBadge.className = "badge badge-warn";
        topBadge.textContent = "UAT • SAMPLE DATA";
      }
    } else {
      demoBox?.classList.add("hidden");
      if (badge) badge.innerHTML = `<span class="badge badge-success">Live Production Environment &bull; Authorized Users Only</span>`;
      if (topBadge) {
        topBadge.className = "badge badge-success";
        topBadge.textContent = "LIVE PRODUCTION";
      }
    }
  } catch {
    // Fallback quietly
  }
}

function showLoginScreen() {
  document.documentElement.classList.remove("auth-booting");
  document.getElementById("login-screen").classList.remove("hidden");
  document.getElementById("app-shell").classList.add("hidden");
}

function resolveRestoredView() {
  let saved = "";
  try {
    saved = sessionStorage.getItem("ct_view") || "";
  } catch {}
  if (!saved || !VIEW_META[saved]) return "dashboard";
  if (saved === "users" && !hasPerm("manage_users")) return "dashboard";
  if (saved === "audit" && !hasPerm("view_audit")) return "dashboard";
  return saved;
}

async function enterAuthenticatedApp() {
  state.filters = {};
  state.compareClientId = null;
  state.lastUploadSummary = null;
  await loadSession();
  state.currentView = resolveRestoredView();
  syncViewChrome(state.currentView);
  try {
    if (sessionStorage.getItem("ct_sidebar_hidden") === "1") {
      setSidebarHidden(true);
    }
  } catch {}
  document.getElementById("login-screen").classList.add("hidden");
  document.getElementById("app-shell").classList.remove("hidden");
  document.documentElement.classList.remove("auth-booting");
  await loadFilterOptions();
  await renderCurrentView();
}

function bindLoginEvents() {
  const form = document.getElementById("login-form");
  const errBox = document.getElementById("login-error");

  const doLogin = async (username, password) => {
    errBox.classList.add("hidden");
    try {
      const res = await apiFetch("/api/auth/login", {
        method: "POST",
        body: { username, password },
      });
      state.token = res.token;
      state.role = res.user.role;
      state.actor = res.user.full_name;
      state.permissions = res.permissions || [];
      sessionStorage.setItem("ct_token", res.token);
      await enterAuthenticatedApp();
      showToast(`Welcome, ${state.actor} (${state.role})`, "success");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  };

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const u = document.getElementById("login-username").value.trim();
    const p = document.getElementById("login-password").value;
    doLogin(u, p);
  });

  document.querySelectorAll(".demo-login-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("login-username").value = btn.dataset.user;
      document.getElementById("login-password").value = btn.dataset.pass;
      doLogin(btn.dataset.user, btn.dataset.pass);
    });
  });
}

function setSidebarHidden(hidden) {
  const shell = document.getElementById("app-shell");
  const sidebar = document.getElementById("sidebar");
  const btn = document.getElementById("mobile-menu-btn");
  if (window.innerWidth <= 860) {
    sidebar?.classList.toggle("open", !hidden);
  } else {
    shell?.classList.toggle("sidebar-hidden", hidden);
  }
  if (btn) btn.setAttribute("aria-expanded", hidden ? "false" : "true");
  try {
    sessionStorage.setItem("ct_sidebar_hidden", hidden ? "1" : "0");
  } catch {}
}

function bindShellEvents() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const view = btn.dataset.view;
      switchView(view);
      if (window.innerWidth <= 860) {
        document.getElementById("sidebar")?.classList.remove("open");
      }
    });
  });

  document.getElementById("mobile-menu-btn").addEventListener("click", () => {
    const shell = document.getElementById("app-shell");
    const sidebar = document.getElementById("sidebar");
    const currentlyHidden =
      window.innerWidth <= 860
        ? !sidebar?.classList.contains("open")
        : Boolean(shell?.classList.contains("sidebar-hidden"));
    setSidebarHidden(!currentlyHidden);
  });

  document.getElementById("logout-btn").addEventListener("click", async () => {
    await apiFetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    state.token = "";
    state.currentView = "dashboard";
    document.getElementById("app-shell")?.classList.remove("sidebar-hidden");
    document.getElementById("sidebar")?.classList.remove("open");
    try {
      sessionStorage.removeItem("ct_token");
      sessionStorage.removeItem("ct_view");
      sessionStorage.removeItem("ct_sidebar_hidden");
    } catch {}
    showLoginScreen();
    showToast("Signed out", "info");
  });

  document.getElementById("toggle-filters-btn").addEventListener("click", (e) => {
    const extras = document.querySelectorAll(".extra-filter");
    const isHidden = extras[0]?.classList.contains("hidden");
    extras.forEach((el) => el.classList.toggle("hidden", !isHidden));
    e.target.innerHTML = isHidden ? "Fewer Filters &#9652;" : "More Filters &#9662;";
  });

  document.getElementById("reset-filters-btn").addEventListener("click", () => {
    state.filters = {};
    FILTER_SELECT_IDS.forEach((k) => {
      const el = document.getElementById(`f-${k}`);
      if (el) el.value = "";
    });
    document.getElementById("filter-search").value = "";
    updateFilterBadge();
    renderCurrentView();
  });

  FILTER_SELECT_IDS.forEach((k) => {
    const el = document.getElementById(`f-${k}`);
    if (el) {
      el.addEventListener("change", () => {
        if (el.value) state.filters[k] = el.value;
        else delete state.filters[k];
        updateFilterBadge();
        renderCurrentView();
      });
    }
  });

  let searchTimer = null;
  document.getElementById("filter-search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      const val = e.target.value.trim();
      if (val) state.filters.search = val;
      else delete state.filters.search;
      updateFilterBadge();
      renderCurrentView();
    }, 260);
  });

  // Exports
  document.getElementById("export-xlsx-btn").addEventListener("click", () => downloadExport("/api/export/xlsx"));
  document.getElementById("export-csv-btn").addEventListener("click", () => downloadExport("/api/export/csv"));
  document.getElementById("export-pdf-btn").addEventListener("click", () => openPdfReport());

  // AI Copilot & Section Help
  document.getElementById("open-help-btn")?.addEventListener("click", () => openSectionHelpModal(state.currentView));
  const drawer = document.getElementById("ai-drawer");
  document.getElementById("open-ai-copilot-btn").addEventListener("click", () => drawer.classList.add("open"));
  document.getElementById("close-ai-drawer").addEventListener("click", () => drawer.classList.remove("open"));
  document.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => sendAiQuery(b.dataset.prompt));
  });
  document.getElementById("ai-chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = document.getElementById("ai-chat-input");
    const q = inp.value.trim();
    if (!q) return;
    inp.value = "";
    sendAiQuery(q);
  });

  // Modal Close
  document.getElementById("modal-close-btn").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });
}

function updateFilterBadge() {
  const cnt = Object.keys(state.filters).length;
  document.getElementById("active-filter-count").textContent = `${cnt} active`;
}

async function loadSession() {
  const sess = await apiFetch("/api/session");
  state.role = sess.role;
  state.actor = sess.actor;
  state.permissions = sess.permissions || [];
  document.getElementById("actor-display").textContent = state.actor;
  document.getElementById("role-display").textContent = state.role;
  document.getElementById("nav-audit-btn").classList.toggle("hidden", !hasPerm("view_audit"));
  document.getElementById("nav-users-btn").classList.toggle("hidden", !hasPerm("manage_users"));
}

async function loadFilterOptions() {
  const opts = await apiFetch("/api/filters/options");
  state.options = opts;
  document.getElementById("nav-client-count").textContent = opts.clients.length;

  const fillSelect = (id, items, valFn, lblFn) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const first = sel.options[0];
    sel.innerHTML = "";
    sel.appendChild(first);
    items.forEach((it) => {
      const opt = document.createElement("option");
      opt.value = valFn(it);
      opt.textContent = lblFn(it);
      sel.appendChild(opt);
    });
  };

  fillSelect("f-client_id", opts.clients, (c) => c.id, (c) => c.client_code);
  const cltFirst = document.getElementById("f-client_id")?.options?.[0];
  if (cltFirst) cltFirst.textContent = `All Clients (${opts.clients.length})`;
  fillSelect("f-payer", opts.payers, (x) => x, (x) => x);
  fillSelect("f-tfl_status", opts.tfl_statuses || [], (x) => x, (x) => x);
  fillSelect("f-location", opts.locations, (x) => x, (x) => x);
  fillSelect("f-collector", opts.collectors, (x) => x, (x) => x);
  fillSelect("f-status_code", opts.status_codes, (x) => x, (x) => x);
  fillSelect("f-action_code", opts.action_codes, (x) => x, (x) => x);

  const bucketSel = document.getElementById("f-aging_bucket");
  while (bucketSel.options.length > 2) bucketSel.remove(2);
  opts.aging_buckets.forEach((b) => {
    const o = document.createElement("option");
    o.value = b;
    o.textContent = b;
    bucketSel.appendChild(o);
  });
}

function syncViewChrome(view) {
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.view === view);
  });
  const [title, sub] = VIEW_META[view] || ["Control Tower", ""];
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = sub;
  const showFilterBar = ["dashboard", "ai_recommendations", "priority_queue", "top_payers", "high_dollar", "no_touch", "nearing_tfl"].includes(view);
  document.getElementById("global-filter-bar").classList.toggle("hidden", !showFilterBar);
}

function switchView(view) {
  state.currentView = view;
  try {
    sessionStorage.setItem("ct_view", view);
  } catch {}
  syncViewChrome(view);
  renderCurrentView();
}

async function renderCurrentView() {
  const root = document.getElementById("app-content");
  root.innerHTML = `<div class="loading-state">Loading ${escapeHtml(VIEW_META[state.currentView]?.[0] || "module")}...</div>`;
  try {
    switch (state.currentView) {
      case "dashboard":
        await renderExecutiveDashboard(root);
        break;
      case "ai_recommendations":
        await renderAiRecommendations(root);
        break;
      case "leadership":
        await renderLeadershipDashboard(root);
        break;
      case "priority_queue":
        await renderPriorityWorkQueue(root);
        break;
      case "top_payers":
        await renderTopPayerQueue(root);
        break;
      case "high_dollar":
        await renderClaimsQueue(root, "high_dollar", "High Dollar Claims Inventory");
        break;
      case "no_touch":
        await renderClaimsQueue(root, "no_touch", "No Touch (Unworked) Inventory");
        break;
      case "nearing_tfl":
        await renderClaimsQueue(root, "tfl_all", "Nearing & Exceeding Timely Filing Radar");
        break;
      case "findings":
        await renderFindings(root);
        break;
      case "rcas":
        await renderRcas(root);
        break;
      case "actions":
        await renderActions(root);
        break;
      case "recoveries":
        await renderRecoveries(root);
        break;
      case "escalations":
        await renderEscalations(root);
        break;
      case "aging_upload":
        await renderAgingUpload(root);
        break;
      case "clients":
        await renderClients(root);
        break;
      case "users":
        await renderUsers(root);
        break;
      case "audit":
        await renderAuditTrail(root);
        break;
    }
  } catch (err) {
    root.innerHTML = `<div class="card"><h3 style="color:#be123c;margin-top:0">Access / Load Notice</h3><p>${escapeHtml(err.message)}</p></div>`;
  }
}

/* ==================== 1. EXECUTIVE DASHBOARD ==================== */
async function renderExecutiveDashboard(root) {
  const q = buildQuery(state.filters);
  const data = await apiFetch(`/api/dashboard${q}`);
  const k = data.kpis;

  document.getElementById("nav-hd-count").textContent = k.high_dollar_count;
  document.getElementById("nav-nt-count").textContent = k.no_touch_count;
  document.getElementById("nav-tfl-count").textContent = k.nearing_tfl_count + k.exceeding_tfl_count;

  const pctStatus = k.pct_90_plus <= 5 ? "status-success" : k.pct_90_plus <= 7.5 ? "status-warn" : "status-danger";

  root.innerHTML = `
    <!-- 10 BRD KPIs -->
    <section class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-top"><span class="kpi-label">Total AR</span><span class="badge badge-neutral">${k.total_claims} claims</span></div>
        <div class="kpi-value num">${fmtCompactCurrency(k.total_ar)}</div>
        <div class="kpi-sub">${fmtCurrency(k.total_ar)}</div>
      </div>
      <div class="kpi-card ${pctStatus}">
        <div class="kpi-top"><span class="kpi-label">Total 90+ AR</span><span class="badge badge-danger">Aged &gt;90d</span></div>
        <div class="kpi-value num">${fmtCompactCurrency(k.total_90_ar)}</div>
        <div class="kpi-sub">${fmtCurrency(k.total_90_ar)}</div>
      </div>
      <div class="kpi-card ${pctStatus}">
        <div class="kpi-top"><span class="kpi-label">90+ Percentage</span><span class="badge ${k.pct_90_plus <= 5 ? "badge-success" : "badge-danger"}">Target &le;5.0%</span></div>
        <div class="kpi-value num">${k.pct_90_plus}%</div>
        <div class="kpi-sub">${k.pct_90_plus <= 5 ? "On Target" : `+${(k.pct_90_plus - 5).toFixed(2)}% above target`}</div>
      </div>
      <div class="kpi-card status-success" data-goto="recoveries">
        <div class="kpi-top"><span class="kpi-label">Recovery %</span><span class="badge badge-success">Realized</span></div>
        <div class="kpi-value num">${k.recovery_pct}%</div>
        <div class="kpi-sub">${fmtCompactCurrency(k.recovered_amount)} collected</div>
      </div>
      <div class="kpi-card status-ai" data-goto="high_dollar">
        <div class="kpi-top"><span class="kpi-label">High Dollar Claims</span><span class="badge badge-ai">Priority</span></div>
        <div class="kpi-value num">${k.high_dollar_count}</div>
        <div class="kpi-sub">${fmtCompactCurrency(k.high_dollar_ar)} balance</div>
      </div>
      <div class="kpi-card status-warn" data-goto="no_touch">
        <div class="kpi-top"><span class="kpi-label">No Touch Claims</span><span class="badge badge-warn">Unworked</span></div>
        <div class="kpi-value num">${k.no_touch_count}</div>
        <div class="kpi-sub">${fmtCompactCurrency(k.no_touch_ar)} at risk</div>
      </div>
      <div class="kpi-card status-warn" data-goto="nearing_tfl">
        <div class="kpi-top"><span class="kpi-label">Nearing TFL</span><span class="badge badge-warn">&le;15 days</span></div>
        <div class="kpi-value num">${k.nearing_tfl_count}</div>
        <div class="kpi-sub">${fmtCompactCurrency(k.nearing_tfl_ar)}</div>
      </div>
      <div class="kpi-card status-danger" data-goto="nearing_tfl">
        <div class="kpi-top"><span class="kpi-label">Exceeding TFL</span><span class="badge badge-danger">Critical</span></div>
        <div class="kpi-value num">${k.exceeding_tfl_count}</div>
        <div class="kpi-sub">${fmtCompactCurrency(k.exceeding_tfl_ar)}</div>
      </div>
      <div class="kpi-card" data-goto="findings">
        <div class="kpi-top"><span class="kpi-label">Open Findings</span><span class="badge badge-info">Audit</span></div>
        <div class="kpi-value num">${k.open_findings}</div>
        <div class="kpi-sub">Active RCM findings</div>
      </div>
      <div class="kpi-card" data-goto="actions">
        <div class="kpi-top"><span class="kpi-label">Open Actions</span><span class="badge badge-info">SLA Queue</span></div>
        <div class="kpi-value num">${k.open_actions}</div>
        <div class="kpi-sub">Pending resolution</div>
      </div>
    </section>

    <!-- Charts Row -->
    <section class="grid-2">
      <div class="card">
        <div class="card-header">
          <div><h3 class="card-title">Aging Bucket Distribution</h3><div class="card-subtitle">90+ buckets highlighted in orange/red</div></div>
        </div>
        ${renderAgingBucketChart(data.aging_buckets)}
      </div>
      <div class="card">
        <div class="card-header">
          <div><h3 class="card-title">90+ AR % Trajectory vs. 5.0% Target</h3><div class="card-subtitle">6-month enterprise reduction trend</div></div>
        </div>
        ${renderTrendChart(data.monthly_trends)}
      </div>
    </section>

    <!-- Breakdown Row -->
    <section class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Top Payers by 90+ AR Exposure</h3></div>
        ${renderHorizontalBars(data.payer_breakdown, "payer", "ar_90_plus", "#4f46e5")}
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Top Status Codes in 90+ AR</h3></div>
        ${renderHorizontalBars(data.status_breakdown, "status_code", "amount", "#e11d48")}
      </div>
    </section>
  `;

  root.querySelectorAll("[data-goto]").forEach((el) => {
    el.addEventListener("click", () => switchView(el.dataset.goto));
  });
}

const DEFAULT_SORT_DIRS = {
  ai_score: "desc",
  claim_balance: "desc",
  aging_days: "desc",
  ai_est_recovery: "desc",
  tfl: "asc",
  tfl_days_remaining: "asc",
  claim_count: "desc",
  total_balance: "desc",
  share_pct: "desc",
  avg_aging_days: "desc",
  yet_to_address_count: "desc",
  tfl_risk_count: "desc",
  rank: "asc",
};

function getSortState(key, fallbackField = "claim_balance", fallbackDir = "desc") {
  if (!state.sortState) state.sortState = {};
  return state.sortState[key] || { field: fallbackField, dir: fallbackDir };
}

function toggleSortState(key, field, fallbackField = "claim_balance", fallbackDir = "desc") {
  const curr = getSortState(key, fallbackField, fallbackDir);
  const nextDir = curr.field === field ? (curr.dir === "asc" ? "desc" : "asc") : (DEFAULT_SORT_DIRS[field] || "asc");
  state.sortState[key] = { field, dir: nextDir };
  return state.sortState[key];
}

function renderSortableTh(label, field, activeSort, sortKey = "") {
  const isAct = activeSort && activeSort.field === field;
  const ind = isAct ? (activeSort.dir === "asc" ? "&#9650;" : "&#9660;") : "&#8693;";
  return `<th><button type="button" class="th-sort ${isAct ? "active" : ""}" data-sort-field="${escapeHtml(field)}"${sortKey ? ` data-sort-key="${escapeHtml(sortKey)}"` : ""}><span>${escapeHtml(label)}</span><span class="sort-ind">${ind}</span></button></th>`;
}

function sortRowsLocally(rows, sortObj) {
  if (!sortObj?.field) return rows || [];
  const f = sortObj.field;
  const mult = sortObj.dir === "desc" ? -1 : 1;
  const fieldAlias = { client: "client_name", tfl: "tfl_days_remaining" }[f] || f;
  return [...(rows || [])].sort((a, b) => {
    const va = a?.[fieldAlias] ?? "";
    const vb = b?.[fieldAlias] ?? "";
    const na = Number(va);
    const nb = Number(vb);
    if (va !== "" && vb !== "" && Number.isFinite(na) && Number.isFinite(nb)) {
      return (na - nb) * mult;
    }
    return String(va).localeCompare(String(vb), undefined, { numeric: true, sensitivity: "base" }) * mult;
  });
}

function renderTopAiWorkqueueCard(claims, canEdit, limit = 20, showAiTabLink = false, sortKey = "ai_recommendations", portfolioSummary = null) {
  const activeSort = getSortState(sortKey, "ai_score", "desc");
  const sliced = sortRowsLocally((claims || []).slice(0, limit), activeSort);
  const claims90 = sliced.filter((c) => Number(c.aging_days || 0) > 90);
  const top90Bal = claims90.reduce((s, c) => s + Number(c.claim_balance || 0), 0);
  const total90Ar = Number(portfolioSummary?.ar_90_plus || 0);
  const totalAr = Number(portfolioSummary?.total_ar || 0);
  const currPct90 = Number(portfolioSummary?.pct_90_plus ?? (totalAr > 0 ? (total90Ar / totalAr) * 100 : 0));
  const shareOf90Pct = total90Ar > 0 ? (top90Bal / total90Ar) * 100 : 0;
  const portfolio90DropPct = totalAr > 0 ? (top90Bal / totalAr) * 100 : 0;
  const projectedPctAfterTop = totalAr > 0 ? Math.max(0, ((total90Ar - top90Bal) / totalAr) * 100) : 0;
  const impactStrip = portfolioSummary
    ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
        <span class="badge badge-ai num" title="Share of Total 90+ AR covered by these displayed claims">90+ Aging Share: ${shareOf90Pct.toFixed(2)}% (${fmtCurrency(top90Bal)} of ${fmtCurrency(total90Ar)})</span>
        <span class="badge badge-success num" title="90+ Aging % drop if these claims are resolved">90+ Aging Impact: -${portfolio90DropPct.toFixed(2)}% (${currPct90.toFixed(2)}% &rarr; ${projectedPctAfterTop.toFixed(2)}%)</span>
      </div>`
    : "";
  return `
    <!-- Top AI Next-Best-Action Claims Table -->
    <section class="card" style="margin-top:14px">
      <div class="card-header">
        <div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <h3 class="card-title">&#10024; AI Next-Best-Action Workqueue (Top ${limit} Highest-Leverage Claims)</h3>
            <span class="badge badge-neutral num">${sliced.length} claims</span>
          </div>
          <div class="card-subtitle">Scored 0-100 by Balance, TFL Window, No-Touch Status &amp; Recovery Probability &bull; ${claims90.length} of ${sliced.length} claims in 90+ Aging (${fmtCurrency(top90Bal)}) &bull; Click any column header to sort</div>
          ${impactStrip}
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${showAiTabLink ? `<button class="btn btn-sm btn-ai" data-goto="ai_recommendations">&#10024; AI Recommendations Tab &rarr;</button>` : ""}
          <button class="btn btn-sm btn-outline" data-goto="high_dollar">View Full Queues &rarr;</button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              ${renderSortableTh("AI Score", "ai_score", activeSort, sortKey)}
              ${renderSortableTh("Visit/Claim #", "claim_id", activeSort, sortKey)}
              ${renderSortableTh("MRN / Chart #", "mrn_chart", activeSort, sortKey)}
              ${renderSortableTh("Client", "client", activeSort, sortKey)}
              ${renderSortableTh("Payer", "payer", activeSort, sortKey)}
              ${renderSortableTh("Age", "aging_days", activeSort, sortKey)}
              ${renderSortableTh("Balance", "claim_balance", activeSort, sortKey)}
              ${renderSortableTh("Status Code", "status_code", activeSort, sortKey)}
              ${renderSortableTh("AI Next Action", "ai_action_code", activeSort, sortKey)}
              ${renderSortableTh("Est. Recovery", "ai_est_recovery", activeSort, sortKey)}
              <th>Quick Actions</th>
            </tr>
          </thead>
          <tbody>
            ${
              sliced.length
                ? sliced
                    .map(
                      (c) => `
              <tr>
                <td><span class="badge ${c.ai_score >= 80 ? "badge-danger" : "badge-ai"} num">${c.ai_score}/100</span></td>
                <td><strong>${escapeHtml(c.claim_id)}</strong><div style="font-size:11px;color:#64748b">${escapeHtml(c.ai_rationale)}</div></td>
                <td class="num">${escapeHtml(c.mrn_chart || "—")}</td>
                <td>${escapeHtml(c.client_name)}</td>
                <td>${escapeHtml(c.payer)}</td>
                <td class="num">${c.aging_days}d ${c.exceeding_tfl ? '<span class="badge badge-danger">TFL Past</span>' : c.nearing_tfl ? `<span class="badge badge-warn">${c.tfl_days_remaining}d TFL</span>` : ""}</td>
                <td class="num"><strong>${fmtCurrency(c.claim_balance)}</strong></td>
                <td><span class="badge badge-neutral">${escapeHtml(c.status_code)}</span></td>
                <td><span class="badge badge-info">${escapeHtml(c.ai_action_code)}</span><div style="font-size:11px;color:#475569;max-width:240px">${escapeHtml(c.ai_recommendation)}</div></td>
                <td class="num" style="color:#059669;font-weight:700">${fmtCurrency(c.ai_est_recovery)} <span style="font-size:11px;color:#64748b">(${c.ai_recovery_prob}%)</span></td>
                <td>
                  <div style="display:flex;gap:5px;flex-wrap:wrap">
                    <button class="btn btn-sm btn-outline act-ai-esc" data-claim='${escapeHtml(JSON.stringify({ client_id: c.client_id, client_name: c.client_name, payer: c.payer, claim_id: c.claim_id, balance: c.claim_balance, status_code: c.status_code, tfl_days: c.tfl_days_remaining, nearing_tfl: c.nearing_tfl, exceeding_tfl: c.exceeding_tfl }))}'>AI Escalate</button>
                    <button class="btn btn-sm btn-ghost act-ai-find" data-claim='${escapeHtml(JSON.stringify({ client_id: c.client_id, claim_id: c.claim_id, balance: c.claim_balance, status_code: c.status_code, payer: c.payer }))}'>+ Finding</button>
                    ${canEdit ? `<button class="btn btn-sm btn-danger act-del-claim" data-cid="${escapeHtml(c.claim_id)}">Delete</button>` : ""}
                  </div>
                </td>
              </tr>`
                    )
                    .join("")
                : `<tr><td colspan="11" style="text-align:center;color:#64748b;padding:24px">No claims uploaded yet. Create a client in Client Master and upload your first aging file in Aging Upload.</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </section>
  `;
}

function bindDashboardQuickActions(root, refreshFn, sortKey = "dashboard", fallbackField = "ai_score", fallbackDir = "desc") {
  root.querySelectorAll("[data-goto]").forEach((el) => {
    el.addEventListener("click", () => switchView(el.dataset.goto));
  });
  root.querySelectorAll(".act-ai-esc").forEach((btn) => {
    btn.addEventListener("click", () => openAiEscalationModal(JSON.parse(btn.dataset.claim)));
  });
  root.querySelectorAll(".act-ai-find").forEach((btn) => {
    btn.addEventListener("click", () => openNewFindingModal(JSON.parse(btn.dataset.claim)));
  });
  root.querySelectorAll(".act-del-claim").forEach((btn) => {
    btn.addEventListener("click", () => confirmAndDeleteClaims([btn.dataset.cid], refreshFn));
  });
  root.querySelectorAll(`.th-sort[data-sort-key="${sortKey}"]`).forEach((btn) => {
    btn.addEventListener("click", () => {
      toggleSortState(sortKey, btn.dataset.sortField, fallbackField, fallbackDir);
      refreshFn();
    });
  });
}

/* ==================== 1B. AI RECOMMENDATIONS TAB ==================== */
async function renderAiRecommendations(root) {
  const q = buildQuery(state.filters);
  const data = await apiFetch(`/api/dashboard${q}`);
  const ai = data.ai;
  const ps = ai.portfolio_summary;
  const canEdit = hasPerm("edit_claims");
  const aboveTarget = ai.clients_above_target || [];

  root.innerHTML = `
    <section class="ai-command-card">
      <div class="ai-banner-top">
        <div class="ai-title-row">
          <span class="ai-pill">&#10024; AI RECOMMENDATION ENGINE</span>
          <div>
            <strong style="font-size:15px">Path-to-5% Intelligence &amp; Prioritized Interventions</strong>
            <div class="card-subtitle">Automated scoring across Balance, TFL countdown, No-Touch decay, and Denial Playbooks</div>
          </div>
        </div>
        <div class="ai-sim-metrics">
          <div class="ai-sim-stat">
            <div class="lbl">90+ AR Gap to 5.0%</div>
            <div class="val num">${fmtCompactCurrency(ps.gap_to_5_dollars)}</div>
          </div>
          <div class="ai-sim-stat">
            <div class="lbl">Top-25 AI Recovery Est.</div>
            <div class="val num">${fmtCompactCurrency(ps.top_25_est_recovery)}</div>
          </div>
          <div class="ai-sim-stat">
            <div class="lbl">Projected 90+ % After Blitz</div>
            <div class="val num" style="color:${ps.projected_pct_after_top25 <= 5 ? "#059669" : "#4338ca"}">${ps.projected_pct_after_top25}%</div>
          </div>
        </div>
      </div>
      <div class="ai-insights-grid">
        ${ai.insights
          .map(
            (ins) => `
          <div class="ai-insight-item">
            <div>
              <div style="display:flex;justify-content:space-between;align-items:center">
                <span class="badge badge-ai">${escapeHtml(ins.category)}</span>
                <span class="badge ${ins.severity === "Critical" ? "badge-danger" : ins.severity === "High" ? "badge-warn" : "badge-success"}">${escapeHtml(ins.severity)}</span>
              </div>
              <h4>${escapeHtml(ins.title)}</h4>
              <p>${escapeHtml(ins.summary)}</p>
            </div>
            <div class="ai-insight-foot">
              <strong class="num" style="font-size:12px;color:#3730a3">Impact: ${fmtCompactCurrency(ins.impact_amount)}</strong>
              <button class="btn btn-sm btn-primary" data-goto="${escapeHtml(ins.target_module)}">${escapeHtml(ins.recommended_action)} &rarr;</button>
            </div>
          </div>`
          )
          .join("")}
      </div>
    </section>

    <section class="card" style="margin-top:14px">
      <div class="card-header">
        <div>
          <h3 class="card-title">Clients Above 5.0% Target (${aboveTarget.length})</h3>
          <div class="card-subtitle">Ranked by 90+ AR reduction gap required to reach client SLA target</div>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Client Code</th><th>Total AR</th><th>90+ AR</th><th>90+ %</th><th>Gap to Target</th><th>No-Touch 90+</th><th>TFL Risk</th></tr></thead>
          <tbody>
            ${
              aboveTarget.length
                ? aboveTarget
                    .map(
                      (c) => `
                <tr>
                  <td><strong>${escapeHtml(c.client_code)}</strong></td>
                  <td class="num">${fmtCurrency(c.total_ar)}</td>
                  <td class="num">${fmtCurrency(c.ar_90_plus)}</td>
                  <td><span class="badge ${c.pct_90_plus > 7.5 ? "badge-danger" : "badge-warn"} num">${c.pct_90_plus}%</span></td>
                  <td class="num"><strong>${fmtCurrency(c.gap_to_target)}</strong></td>
                  <td class="num">${fmtCurrency(c.no_touch_90)}</td>
                  <td class="num">${fmtCurrency(c.tfl_risk_ar)}</td>
                </tr>`
                    )
                    .join("")
                : `<tr><td colspan="7" style="text-align:center;color:#059669;padding:16px">All clients in current filter are compliant (&le; 5.0% 90+ AR).</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </section>

    ${renderTopAiWorkqueueCard(ai.top_claim_recommendations, canEdit, 20, false, "ai_recommendations", ps)}
  `;

  bindDashboardQuickActions(root, () => renderAiRecommendations(root), "ai_recommendations", "ai_score", "desc");
}

/* ==================== 2. LEADERSHIP DASHBOARD ==================== */
async function renderLeadershipDashboard(root) {
  const data = await apiFetch("/api/leadership");
  const s = data.summary;

  root.innerHTML = `
    <section class="grid-3">
      <div class="card">
        <div class="card-header"><h3 class="card-title">100+ Client Compliance Status</h3></div>
        ${renderComplianceDonut(s.compliant_count, s.watch_count, s.critical_count)}
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Ops Manager Leaderboard</h3></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Ops Manager</th><th>Supervisor</th><th>Clients</th><th>&le;5%</th><th>90+ AR %</th></tr></thead>
            <tbody>
              ${data.ops_scorecard
                .map(
                  (o) => `
                <tr>
                  <td><strong>${escapeHtml(o.ops_manager)}</strong></td>
                  <td>${escapeHtml(o.supervisors || "—")}</td>
                  <td class="num">${o.clients}</td>
                  <td class="num">${o.compliant}/${o.clients}</td>
                  <td><span class="badge ${o.pct_90_plus <= 5 ? "badge-success" : o.pct_90_plus <= 7.5 ? "badge-warn" : "badge-danger"} num">${o.pct_90_plus}%</span></td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Monthly Enterprise 90+ %</h3></div>
        ${renderTrendChart(data.monthly_trends)}
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h3 class="card-title">Enterprise Client Portfolio Matrix (${s.total_clients} Clients)</h3>
          <div class="card-subtitle">Ranked by 90+ AR exposure — filter to focus on clients above 5.0% target</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <input id="lead-search" class="filter-search" placeholder="Filter client or specialty..." />
          <select id="lead-tier" class="inline-select">
            <option value="all">All Tiers</option>
            <option value="above_target">Above 5% Target</option>
            <option value="critical">Critical (&gt;7.5%)</option>
            <option value="compliant">Compliant (&le;5%)</option>
          </select>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Code</th><th>Client Name</th><th>Specialty</th><th>Ops Manager</th><th>Supervisor</th>
              <th>Total AR</th><th>90+ AR</th><th>90+ %</th><th>Gap to 5%</th><th>TFL Risk</th><th>No Touch</th><th>Status</th>
            </tr>
          </thead>
          <tbody id="lead-tbody"></tbody>
        </table>
      </div>
    </section>
  `;

  const renderRows = () => {
    const q = (document.getElementById("lead-search").value || "").toLowerCase();
    const tier = document.getElementById("lead-tier").value;
    const rows = data.clients.filter((c) => {
      if (q && !c.client_name.toLowerCase().includes(q) && !c.client_code.toLowerCase().includes(q) && !c.specialty.toLowerCase().includes(q) && !(c.supervisor || "").toLowerCase().includes(q) && !(c.ops_manager || "").toLowerCase().includes(q)) return false;
      if (tier === "above_target" && c.compliance_tier === "Compliant") return false;
      if (tier === "critical" && c.compliance_tier !== "Critical") return false;
      if (tier === "compliant" && c.compliance_tier !== "Compliant") return false;
      return true;
    });
    document.getElementById("lead-tbody").innerHTML = rows
      .map(
        (c) => `
      <tr>
        <td><strong>${escapeHtml(c.client_code)}</strong></td>
        <td><a href="#" class="lead-drill" data-cid="${c.id}" style="color:#1d4ed8;font-weight:600;text-decoration:none">${escapeHtml(c.client_name)}</a></td>
        <td>${escapeHtml(c.specialty)}</td>
        <td>${escapeHtml(c.ops_manager)}</td>
        <td>${escapeHtml(c.supervisor || "—")}</td>
        <td class="num">${fmtCurrency(c.total_ar)}</td>
        <td class="num">${fmtCurrency(c.ar_90_plus)}</td>
        <td class="num"><strong>${c.pct_90_plus}%</strong></td>
        <td class="num">${c.gap_to_target > 0 ? fmtCurrency(c.gap_to_target) : "$0"}</td>
        <td class="num">${fmtCompactCurrency(c.tfl_risk_ar)}</td>
        <td class="num">${fmtCompactCurrency(c.no_touch_ar)}</td>
        <td><span class="badge ${c.compliance_tier === "Compliant" ? "badge-success" : c.compliance_tier === "Watch" ? "badge-warn" : "badge-danger"}">${c.compliance_tier}</span></td>
      </tr>`
      )
      .join("");

    document.querySelectorAll(".lead-drill").forEach((a) => {
      a.addEventListener("click", (e) => {
        e.preventDefault();
        state.filters.client_id = a.dataset.cid;
        const sel = document.getElementById("f-client_id");
        if (sel) sel.value = a.dataset.cid;
        updateFilterBadge();
        switchView("dashboard");
      });
    });
  };

  renderRows();
  document.getElementById("lead-search").addEventListener("input", renderRows);
  document.getElementById("lead-tier").addEventListener("change", renderRows);
}

/* ==================== SHARED WORKQUEUE TABLE & FINDING ROUTING ==================== */
async function confirmAndDeleteClaims(claimIds, onDone) {
  const ids = Array.from(new Set((claimIds || []).map((x) => String(x || "").trim()).filter(Boolean)));
  if (!ids.length) return showToast("Select at least one claim to delete", "error");
  const promptMsg =
    ids.length === 1
      ? `Delete claim "${ids[0]}" from active inventory? This removes it from all dashboards and workqueues.`
      : `Delete ${ids.length} selected claims from active inventory? This removes them from all dashboards and workqueues.`;
  if (!window.confirm(promptMsg)) return;
  try {
    const res =
      ids.length === 1
        ? await apiFetch(`/api/claims/${encodeURIComponent(ids[0])}`, { method: "DELETE" })
        : await apiFetch("/api/claims/bulk-delete", { method: "POST", body: { claim_ids: ids } });
    await loadFilterOptions();
    showToast(`Deleted ${res.deleted_count ?? ids.length} claim(s)`, "success");
    if (onDone) await onDone();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderWorkqueueToolbar() {
  const canFind = hasPerm("manage_findings");
  const canEdit = hasPerm("edit_claims");
  return `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin:10px 0 8px;padding:8px 12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        ${
          canFind
            ? `<button type="button" class="btn btn-sm btn-ai" id="move-to-finding-btn">&#9873; Move Selected Claims to Finding Management</button>`
            : ""
        }
        ${
          canEdit
            ? `<button type="button" class="btn btn-sm btn-danger" id="delete-selected-claims-btn">&#128465; Delete Selected Claims</button>`
            : ""
        }
        <span id="wq-selected-summary" style="font-size:12px;color:#475569">Select claims to route or delete from active inventory</span>
      </div>
      <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:#475569;cursor:pointer">
        <input type="checkbox" id="toggle-hide-moved" ${state.hideMovedFindings ? "checked" : ""}/>
        Hide claims already moved to Finding Management
      </label>
    </div>
  `;
}

function renderWorkqueueTable(claims, canEdit, emptyMessage, activeSort = null, sortKey = "wq") {
  return `
    <div class="table-wrap" style="margin-top:8px">
      <table>
        <thead>
          <tr>
            <th><input type="checkbox" id="chk-all-wq" title="Select all claims"/></th>
            ${renderSortableTh("AI Score", "ai_score", activeSort, sortKey)}
            ${renderSortableTh("Visit/Claim #", "claim_id", activeSort, sortKey)}
            ${renderSortableTh("MRN / Chart #", "mrn_chart", activeSort, sortKey)}
            ${renderSortableTh("Client", "client", activeSort, sortKey)}
            ${renderSortableTh("Payer", "payer", activeSort, sortKey)}
            ${renderSortableTh("Age / Bucket", "aging_days", activeSort, sortKey)}
            ${renderSortableTh("Balance", "claim_balance", activeSort, sortKey)}
            ${renderSortableTh("TFL Window", "tfl", activeSort, sortKey)}
            ${renderSortableTh("Worked By", "worked_by", activeSort, sortKey)}
            ${renderSortableTh("Inv Status", "inventory_status", activeSort, sortKey)}
            ${renderSortableTh("Status Code", "status_code", activeSort, sortKey)}
            ${renderSortableTh("Action Code", "action_code", activeSort, sortKey)}
            ${renderSortableTh("AI Recommendation", "ai_action_code", activeSort, sortKey)}
            <th>Tools</th>
          </tr>
        </thead>
        <tbody>
          ${
            claims.length
              ? claims
                  .map(
                    (c) => `
            <tr style="${c.moved_to_finding ? "background:#faf5ff;" : ""}">
              <td><input type="checkbox" class="wq-chk" value="${escapeHtml(c.claim_id)}"/></td>
              <td><span class="badge ${c.ai_score >= 80 ? "badge-danger" : "badge-ai"} num">${c.ai_score}</span></td>
              <td>
                <strong>${escapeHtml(c.claim_id)}</strong>
                ${c.cpt_code ? `<div style="font-size:10.5px;color:#475569">CPT: ${escapeHtml(c.cpt_code)}</div>` : ""}
                ${
                  c.moved_to_finding && c.finding_codes?.length
                    ? `<div style="margin-top:3px"><span class="badge badge-ai" title="Routed to Finding Management">Moved to Finding (${escapeHtml(c.finding_codes.join(", "))})</span></div>`
                    : ""
                }
              </td>
              <td class="num">${escapeHtml(c.mrn_chart || "—")}</td>
              <td>${escapeHtml(c.client_name)}</td>
              <td>${escapeHtml(c.payer)}</td>
              <td class="num">${c.aging_days}d <span class="badge badge-neutral">${escapeHtml(c.aging_bucket)}</span></td>
              <td class="num"><strong>${fmtCurrency(c.claim_balance)}</strong></td>
              <td>${
                c.exceeding_tfl
                  ? `<span class="badge badge-danger">${escapeHtml(c.tfl_status || "TFL Exceeded")} (${Math.abs(c.tfl_days_remaining)}d)</span>`
                  : c.nearing_tfl
                  ? `<span class="badge badge-warn">${escapeHtml(c.tfl_status || "Nearing TFL")} (${c.tfl_days_remaining}d left)</span>`
                  : `<span class="badge badge-neutral">${c.tfl_days_remaining}d left</span>`
              }<div style="font-size:10.5px;color:#64748b">Limit: ${c.tfl_limit || 180}d</div></td>
              <td>
                <select class="inline-select clm-edit" data-cid="${escapeHtml(c.claim_id)}" data-field="worked_by" ${!canEdit ? "disabled" : ""}>
                  <option value="">Unassigned</option>
                  ${(state.options?.worked_by_options || [])
                    .map((w) => `<option value="${escapeHtml(w)}" ${c.worked_by === w ? "selected" : ""}>${escapeHtml(w)}</option>`)
                    .join("")}
                </select>
              </td>
              <td>
                <select class="inline-select clm-edit" data-cid="${escapeHtml(c.claim_id)}" data-field="inventory_status" ${!canEdit ? "disabled" : ""}>
                  ${(state.options?.inventory_statuses || [])
                    .map((s) => `<option value="${s}" ${c.inventory_status === s ? "selected" : ""}>${s}</option>`)
                    .join("")}
                </select>
              </td>
              <td>
                <select class="inline-select clm-edit" data-cid="${escapeHtml(c.claim_id)}" data-field="status_code" ${!canEdit ? "disabled" : ""}>
                  ${(() => {
                    const scOpts = Array.from(new Set([...(state.options?.status_codes || []), c.status_code].filter(Boolean)));
                    return scOpts.map((sc) => `<option value="${escapeHtml(sc)}" ${c.status_code === sc ? "selected" : ""}>${escapeHtml(sc)}</option>`).join("");
                  })()}
                </select>
              </td>
              <td>
                <select class="inline-select clm-edit" data-cid="${escapeHtml(c.claim_id)}" data-field="action_code" ${!canEdit ? "disabled" : ""}>
                  <option value="">—</option>
                  ${(() => {
                    const acOpts = Array.from(new Set([...(state.options?.action_codes || []), c.action_code].filter(Boolean)));
                    return acOpts.map((a) => `<option value="${escapeHtml(a)}" ${c.action_code === a ? "selected" : ""}>${escapeHtml(a)}</option>`).join("");
                  })()}
                </select>
              </td>
              <td style="max-width:220px;font-size:11.5px;color:#334155"><strong>${escapeHtml(c.ai_action_code)}:</strong> ${escapeHtml(c.ai_recommendation)}</td>
              <td>
                <div style="display:flex;gap:5px;flex-wrap:wrap">
                  <button class="btn btn-sm btn-outline act-ai-esc" data-claim='${escapeHtml(JSON.stringify({ client_id: c.client_id, client_name: c.client_name, payer: c.payer, claim_id: c.claim_id, balance: c.claim_balance, status_code: c.status_code, tfl_days: c.tfl_days_remaining, nearing_tfl: c.nearing_tfl, exceeding_tfl: c.exceeding_tfl }))}'>Escalate</button>
                  ${canEdit ? `<button class="btn btn-sm btn-danger act-del-claim" data-cid="${escapeHtml(c.claim_id)}">Delete</button>` : ""}
                </div>
              </td>
            </tr>`
                  )
                  .join("")
              : `<tr><td colspan="15" style="text-align:center;color:#64748b;padding:24px">${escapeHtml(emptyMessage)}</td></tr>`
          }
        </tbody>
      </table>
    </div>
  `;
}

function bindWorkqueueEvents(root, claims, refreshFn, sortKey = "wq", defaultSortField = "claim_balance", defaultSortDir = "desc") {
  const claimMap = Object.fromEntries(claims.map((c) => [c.claim_id, c]));
  const chkAll = document.getElementById("chk-all-wq");
  const updateSummary = () => {
    const ids = Array.from(root.querySelectorAll(".wq-chk:checked")).map((cb) => cb.value);
    const sumEl = document.getElementById("wq-selected-summary");
    if (!sumEl) return;
    if (!ids.length) {
      sumEl.textContent = "Select claims to route together under one Finding & Team Leader";
    } else {
      const bal = ids.reduce((s, id) => s + Number(claimMap[id]?.claim_balance || 0), 0);
      sumEl.innerHTML = `<strong>${ids.length} claim(s) selected</strong> (${fmtCurrency(bal)} total balance)`;
    }
  };
  chkAll?.addEventListener("change", () => {
    root.querySelectorAll(".wq-chk").forEach((cb) => (cb.checked = chkAll.checked));
    updateSummary();
  });
  root.querySelectorAll(".wq-chk").forEach((cb) => cb.addEventListener("change", updateSummary));

  document.getElementById("toggle-hide-moved")?.addEventListener("change", (e) => {
    state.hideMovedFindings = Boolean(e.target.checked);
    refreshFn();
  });

  document.getElementById("move-to-finding-btn")?.addEventListener("click", () => {
    const ids = Array.from(root.querySelectorAll(".wq-chk:checked")).map((cb) => cb.value);
    if (!ids.length) return showToast("Select at least one claim to move to Finding Management", "error");
    const selectedClaims = ids.map((id) => claimMap[id]).filter(Boolean);
    openMoveToFindingModal(selectedClaims, refreshFn);
  });

  root.querySelectorAll(".clm-edit").forEach((sel) => {
    sel.addEventListener("change", async () => {
      try {
        await apiFetch(`/api/claims/${encodeURIComponent(sel.dataset.cid)}`, {
          method: "PATCH",
          body: { [sel.dataset.field]: sel.value },
        });
        showToast(`Updated ${sel.dataset.cid}`, "success");
        if (["inventory_status", "worked_by", "status_code"].includes(sel.dataset.field)) {
          refreshFn();
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  root.querySelectorAll(".act-ai-esc").forEach((btn) => {
    btn.addEventListener("click", () => openAiEscalationModal(JSON.parse(btn.dataset.claim)));
  });

  document.getElementById("delete-selected-claims-btn")?.addEventListener("click", () => {
    const ids = Array.from(root.querySelectorAll(".wq-chk:checked")).map((cb) => cb.value);
    confirmAndDeleteClaims(ids, refreshFn);
  });

  root.querySelectorAll(".act-del-claim").forEach((btn) => {
    btn.addEventListener("click", () => confirmAndDeleteClaims([btn.dataset.cid], refreshFn));
  });

  root.querySelectorAll(`.th-sort[data-sort-key="${sortKey}"]`).forEach((btn) => {
    btn.addEventListener("click", () => {
      toggleSortState(sortKey, btn.dataset.sortField, defaultSortField, defaultSortDir);
      refreshFn();
    });
  });
}

/* ==================== 2B. PRIORITY WORK QUEUE (4 BUCKET TABS) ==================== */
function buildAgingBucketTabs(bmap, includeAll = false) {
  const ordered = [
    { key: "90+", label: "90+ Claims", badgeClass: "badge-danger", info: bmap["90+"] || { count: 0, balance: 0 } },
    { key: "61-90", label: "61-90 Claims", badgeClass: "badge-warn", info: bmap["61-90"] || { count: 0, balance: 0 } },
    { key: "31-60", label: "31-60 Claims", badgeClass: "badge-info", info: bmap["31-60"] || { count: 0, balance: 0 } },
    { key: "0-30", label: "0-30 Aging Claims", badgeClass: "badge-success", info: bmap["0-30"] || { count: 0, balance: 0 } },
  ];
  if (!includeAll) return ordered;
  const allCnt = Object.values(bmap).reduce((s, x) => s + Number(x.count || 0), 0);
  const allBal = Object.values(bmap).reduce((s, x) => s + Number(x.balance || 0), 0);
  return [{ key: "ALL", label: "All Buckets", badgeClass: "badge-ai", info: { count: allCnt, balance: allBal } }, ...ordered];
}

async function renderPriorityWorkQueue(root) {
  const extraHide = state.hideMovedFindings ? "1" : "";
  const countsQuery = buildQuery({ ...state.filters, hide_moved_findings: extraHide });
  const tabKey = state.pqTab || "90+";
  const sortKey = "priority_queue";
  const activeSort = getSortState(sortKey, "claim_balance", "desc");
  const qClaims = buildQuery({ ...state.filters, aging_bucket: tabKey, hide_moved_findings: extraHide, sort: activeSort.field, sort_dir: activeSort.dir, page_size: 80 });
  const [countsData, claimsData] = await Promise.all([
    apiFetch(`/api/claims/bucket-counts${countsQuery}`),
    apiFetch(`/api/claims${qClaims}`),
  ]);
  const buckets = countsData.buckets || {};
  const claims = claimsData.claims || [];
  const canEdit = hasPerm("edit_claims");

  const tabs = buildAgingBucketTabs(buckets, false);

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div>
          <h3 class="card-title">Priority Work Queue by Aging Bucket</h3>
          <div class="card-subtitle">Prioritized by AI Risk Score &amp; Claim Balance across 90+, 61-90, 31-60, and 0-30 buckets</div>
        </div>
      </div>
      <div class="tab-bar">
        ${tabs
          .map((t) => {
            const info = t.info;
            return `
            <button class="tab-btn ${tabKey === t.key ? "active" : ""}" data-pqtab="${t.key}">
              <span>${t.label}</span>
              <span class="badge ${t.badgeClass} num">${info.count} &bull; ${fmtCompactCurrency(info.balance)}</span>
            </button>`;
          })
          .join("")}
      </div>
      ${renderWorkqueueToolbar()}
      ${renderWorkqueueTable(claims, canEdit, `No claims in ${tabKey} bucket matching current filters.`, activeSort, sortKey)}
    </div>
  `;

  root.querySelectorAll("[data-pqtab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.pqTab = btn.dataset.pqtab;
      renderPriorityWorkQueue(root);
    });
  });
  bindWorkqueueEvents(root, claims, () => renderPriorityWorkQueue(root), sortKey, "claim_balance", "desc");
}

/* ==================== 2C. TOP 10 INSURANCE CLAIMS (BUCKET-WISE BY HIGHER DOLLAR VALUE) ==================== */
async function renderTopPayerQueue(root) {
  const extraHide = state.hideMovedFindings ? "1" : "";
  const bucketTab = state.topPayerTab || "ALL";
  const baseFilter = { ...state.filters, hide_moved_findings: extraHide };
  if (bucketTab !== "ALL") baseFilter.aging_bucket = bucketTab;

  const claimsSortKey = "top_payers";
  const payerSortKey = "top_payers_summary";
  const activeClaimsSort = getSortState(claimsSortKey, "claim_balance", "desc");
  const activePayerSort = getSortState(payerSortKey, "rank", "asc");
  const claimsFilter = { ...baseFilter, queue: "top_payers", sort: activeClaimsSort.field, sort_dir: activeClaimsSort.dir, page_size: 80 };
  if (state.selectedTopPayer) claimsFilter.payer = state.selectedTopPayer;

  const [countsData, topPayerRes, claimsData] = await Promise.all([
    apiFetch(`/api/claims/bucket-counts${buildQuery({ ...state.filters, hide_moved_findings: extraHide })}`),
    apiFetch(`/api/claims/top-payers${buildQuery(baseFilter)}`),
    apiFetch(`/api/claims${buildQuery(claimsFilter)}`),
  ]);

  const bmap = countsData.buckets || {};
  const topPayers = sortRowsLocally(topPayerRes.top_payers || [], activePayerSort);
  const claims = claimsData.claims || [];
  const canEdit = hasPerm("edit_claims");

  const tabs = buildAgingBucketTabs(bmap, true);

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div>
          <h3 class="card-title">Top 10 Insurance Claims &mdash; Higher Dollar Value (Bucket-Wise)</h3>
          <div class="card-subtitle">Top 10 insurance payers ranked by highest Claim Balance ($) within the selected bucket. Click any payer row to filter its claims below.</div>
        </div>
        ${
          state.selectedTopPayer
            ? `<button type="button" class="btn btn-sm btn-outline" id="clear-top-payer-btn">Showing: ${escapeHtml(state.selectedTopPayer)} &bull; Show All Top 10</button>`
            : ""
        }
      </div>

      <div class="tab-bar" style="margin-bottom:12px">
        ${tabs
          .map(
            (t) => `
          <button class="tab-btn ${bucketTab === t.key ? "active" : ""}" data-tptab="${t.key}">
            <span>${t.label}</span>
            <span class="badge ${t.badgeClass} num">${t.info.count} &bull; ${fmtCompactCurrency(t.info.balance)}</span>
          </button>`
          )
          .join("")}
      </div>

      <div class="table-wrap" style="margin-bottom:14px">
        <table>
          <thead>
            <tr>
              ${renderSortableTh("Rank", "rank", activePayerSort, payerSortKey)}
              ${renderSortableTh("Insurance Payer", "payer", activePayerSort, payerSortKey)}
              ${renderSortableTh("Open Claims", "claim_count", activePayerSort, payerSortKey)}
              ${renderSortableTh("Total Balance ($)", "total_balance", activePayerSort, payerSortKey)}
              ${renderSortableTh("% Share of Bucket", "share_pct", activePayerSort, payerSortKey)}
              ${renderSortableTh("Avg Aging", "avg_aging_days", activePayerSort, payerSortKey)}
              ${renderSortableTh("Yet to Address", "yet_to_address_count", activePayerSort, payerSortKey)}
              ${renderSortableTh("TFL Risk Claims", "tfl_risk_count", activePayerSort, payerSortKey)}
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            ${
              topPayers.length
                ? topPayers
                    .map(
                      (p) => `
              <tr class="tp-payer-row" data-payer="${escapeHtml(p.payer)}" style="cursor:pointer;${state.selectedTopPayer === p.payer ? "background:#eef2ff;outline:2px solid #4f46e5;" : ""}">
                <td><span class="badge ${p.rank <= 3 ? "badge-danger" : "badge-ai"} num">#${p.rank}</span></td>
                <td><strong>${escapeHtml(p.payer)}</strong></td>
                <td class="num">${p.claim_count}</td>
                <td class="num"><strong>${fmtCurrency(p.total_balance)}</strong></td>
                <td class="num">${p.share_pct}%</td>
                <td class="num">${p.avg_aging_days}d</td>
                <td class="num"><span class="badge badge-warn">${p.yet_to_address_count}</span></td>
                <td class="num"><span class="badge ${p.tfl_risk_count > 0 ? "badge-danger" : "badge-neutral"}">${p.tfl_risk_count}</span></td>
                <td><button type="button" class="btn btn-sm btn-outline">${state.selectedTopPayer === p.payer ? "Selected" : "View Claims"}</button></td>
              </tr>`
                    )
                    .join("")
                : `<tr><td colspan="9" style="text-align:center;color:#64748b;padding:20px">No insurance claims found for the active bucket and filters.</td></tr>`
            }
          </tbody>
        </table>
      </div>

      ${renderWorkqueueToolbar()}
      ${renderWorkqueueTable(
        claims,
        canEdit,
        state.selectedTopPayer
          ? `No claims for ${state.selectedTopPayer} in ${bucketTab} bucket.`
          : `No claims across Top 10 payers in ${bucketTab} bucket.`,
        activeClaimsSort,
        claimsSortKey
      )}
    </div>
  `;

  root.querySelectorAll("[data-tptab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.topPayerTab = btn.dataset.tptab;
      state.selectedTopPayer = "";
      renderTopPayerQueue(root);
    });
  });
  root.querySelectorAll(".tp-payer-row").forEach((row) => {
    row.addEventListener("click", () => {
      const pName = row.dataset.payer;
      state.selectedTopPayer = state.selectedTopPayer === pName ? "" : pName;
      renderTopPayerQueue(root);
    });
  });
  document.getElementById("clear-top-payer-btn")?.addEventListener("click", () => {
    state.selectedTopPayer = "";
    renderTopPayerQueue(root);
  });
  root.querySelectorAll(`.th-sort[data-sort-key="${payerSortKey}"]`).forEach((btn) => {
    btn.addEventListener("click", () => {
      toggleSortState(payerSortKey, btn.dataset.sortField, "rank", "asc");
      renderTopPayerQueue(root);
    });
  });
  bindWorkqueueEvents(root, claims, () => renderTopPayerQueue(root), claimsSortKey, "claim_balance", "desc");
}

/* ==================== 3, 4, 5. CLAIMS WORKQUEUES (HIGH DOLLAR / NO TOUCH / TFL) ==================== */
async function renderClaimsQueue(root, queueType, heading) {
  const defField = queueType === "high_dollar" ? "claim_balance" : queueType === "tfl_all" ? "tfl" : "aging_days";
  const defDir = queueType === "tfl_all" ? "asc" : "desc";
  const sortKey = `queue_${queueType}`;
  const activeSort = getSortState(sortKey, defField, defDir);
  const isBucketedQueue = queueType === "no_touch" || queueType === "high_dollar";
  const bucketTab = isBucketedQueue ? state.queueBucketTab?.[queueType] || "ALL" : "";
  const activeQueue = queueType === "tfl_all" && state.tflSubFilter ? state.tflSubFilter : queueType;
  const extraHide = state.hideMovedFindings ? "1" : "";
  const claimParams = { ...state.filters, queue: activeQueue, hide_moved_findings: extraHide, sort: activeSort.field, sort_dir: activeSort.dir, page_size: 60 };
  if (isBucketedQueue && bucketTab && bucketTab !== "ALL") {
    claimParams.aging_bucket = bucketTab;
  }
  const q = buildQuery(claimParams);
  const reqs = [apiFetch(`/api/claims${q}`)];
  if (queueType === "tfl_all") {
    reqs.push(apiFetch(`/api/claims/tfl-summary${buildQuery({ ...state.filters, hide_moved_findings: extraHide })}`));
  } else if (isBucketedQueue) {
    reqs.push(apiFetch(`/api/claims/bucket-counts${buildQuery({ ...state.filters, queue: queueType, hide_moved_findings: extraHide })}`));
  }
  const [data, secondaryRes] = await Promise.all(reqs);
  const claims = data.claims || [];
  const totalBal = claims.reduce((acc, c) => acc + Number(c.claim_balance || 0), 0);
  const canEdit = hasPerm("edit_claims");

  const tflCards = queueType === "tfl_all" && secondaryRes?.tfl_summary
    ? (() => {
        const ts = secondaryRes.tfl_summary;
        const cards = [
          { q: "tfl_exceeded_no_followup", label: "TFL Exceeded (No followup happen)", cls: "status-danger", info: ts["TFL Exceeded (No followup happen)"] || { count: 0, balance: 0 } },
          { q: "tfl_exceeded_followup", label: "TFL Exceeded (Already followup happen)", cls: "status-warn", info: ts["TFL Exceeded (Already followup happen)"] || { count: 0, balance: 0 } },
          { q: "tfl_nearing_no_followup", label: "Nearing TFL (No followup happen)", cls: "status-danger", info: ts["Nearing TFL (No followup happen)"] || { count: 0, balance: 0 } },
          { q: "tfl_nearing_followup", label: "Nearing TFL (Already followup happen)", cls: "status-ai", info: ts["Nearing TFL (Already followup happen)"] || { count: 0, balance: 0 } },
        ];
        return `
          <div style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:12px">
            ${cards
              .map(
                (cd) => `
              <div class="kpi-card ${cd.cls} tfl-filter-card" data-tflq="${cd.q}" style="${state.tflSubFilter === cd.q ? "outline:2px solid #4f46e5;" : ""}">
                <div class="kpi-label" style="font-size:10.5px">${escapeHtml(cd.label)}</div>
                <div class="kpi-value num" style="font-size:20px">${cd.info.count} claims</div>
                <div class="kpi-sub">${fmtCompactCurrency(cd.info.balance)}</div>
              </div>`
              )
              .join("")}
          </div>
          ${state.tflSubFilter ? `<div style="margin-bottom:10px"><button class="btn btn-sm btn-outline" id="clear-tfl-sub">Showing filtered TFL group &bull; Show All TFL</button></div>` : ""}
        `;
      })()
    : "";

  const bucketBar =
    isBucketedQueue && secondaryRes?.buckets
      ? (() => {
          const qTabs = buildAgingBucketTabs(secondaryRes.buckets, true);
          return `
            <div class="tab-bar" style="margin-bottom:10px">
              ${qTabs
                .map(
                  (t) => `
                <button class="tab-btn ${bucketTab === t.key ? "active" : ""}" data-qbtab="${t.key}">
                  <span>${t.label}</span>
                  <span class="badge ${t.badgeClass} num">${t.info.count} &bull; ${fmtCompactCurrency(t.info.balance)}</span>
                </button>`
                )
                .join("")}
            </div>
          `;
        })()
      : "";

  const bulkBar =
    queueType === "no_touch" && canEdit
      ? `
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:#fffbeb;border:1px solid #fde68a;padding:10px 14px;border-radius:10px;margin-bottom:8px">
      <strong style="font-size:12.5px;color:#92400e">Bulk Assign Selected No-Touch Claims:</strong>
      <select id="bulk-collector" class="inline-select">
        ${(state.options?.worked_by_options?.length ? state.options.worked_by_options : [state.actor])
          .map((w) => `<option value="${escapeHtml(w)}">${escapeHtml(w)}</option>`)
          .join("")}
      </select>
      <select id="bulk-action" class="inline-select">
        <option value="">Keep AI/Existing Action</option>
        ${(state.options?.action_codes || []).map((a) => `<option value="${a}">${a}</option>`).join("")}
      </select>
      <button class="btn btn-sm btn-primary" id="bulk-assign-btn">Assign Selected</button>
    </div>`
      : "";

  const subNote = isBucketedQueue
    ? `Calculated for &ldquo;Yet to address&rdquo; status code only &bull; Showing ${claims.length} of ${data.total} claims (${fmtCurrency(totalBal)} displayed)`
    : `Showing ${claims.length} of ${data.total} claims (${fmtCurrency(totalBal)} displayed) — ordered by AI priority &amp; risk`;

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div>
          <h3 class="card-title">${escapeHtml(heading)}</h3>
          <div class="card-subtitle">${subNote}</div>
        </div>
      </div>
      ${tflCards}
      ${bucketBar}
      ${bulkBar}
      ${renderWorkqueueToolbar()}
      ${renderWorkqueueTable(claims, canEdit, "No claims matching current filters in this queue/bucket.", activeSort, sortKey)}
    </div>
  `;

  root.querySelectorAll("[data-qbtab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!state.queueBucketTab) state.queueBucketTab = {};
      state.queueBucketTab[queueType] = btn.dataset.qbtab;
      renderClaimsQueue(root, queueType, heading);
    });
  });

  root.querySelectorAll(".tfl-filter-card").forEach((card) => {
    card.addEventListener("click", () => {
      state.tflSubFilter = state.tflSubFilter === card.dataset.tflq ? "" : card.dataset.tflq;
      renderClaimsQueue(root, queueType, heading);
    });
  });
  document.getElementById("clear-tfl-sub")?.addEventListener("click", () => {
    state.tflSubFilter = "";
    renderClaimsQueue(root, queueType, heading);
  });

  bindWorkqueueEvents(root, claims, () => renderClaimsQueue(root, queueType, heading), sortKey, defField, defDir);

  if (queueType === "no_touch") {
    document.getElementById("bulk-assign-btn")?.addEventListener("click", async () => {
      const ids = Array.from(root.querySelectorAll(".wq-chk:checked")).map((c) => c.value);
      if (!ids.length) return showToast("Select at least one No-Touch claim", "error");
      const worked_by = document.getElementById("bulk-collector").value;
      const action_code = document.getElementById("bulk-action").value;
      await apiFetch("/api/claims/bulk-assign", {
        method: "POST",
        body: { claim_ids: ids, worked_by, inventory_status: "In Progress", action_code },
      });
      showToast(`Assigned ${ids.length} claims to ${worked_by}`, "success");
      renderCurrentView();
    });
  }
}

/* ==================== 6. FINDINGS MANAGEMENT ==================== */
async function renderFindings(root) {
  const data = await apiFetch("/api/findings");
  const allFindings = data.findings || [];
  const canManage = hasPerm("manage_findings");
  const tlOptions = state.options?.team_leaders?.length ? state.options.team_leaders : [state.actor];

  const isCompleted = (f) => ["Completed", "Resolved"].includes(f.status);
  const stageCounts = {
    all: allFindings.length,
    open: allFindings.filter((f) => !isCompleted(f)).length,
    pending_email: allFindings.filter((f) => !isCompleted(f) && !f.email_triggered_date).length,
    due_1st: allFindings.filter((f) => !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "1st").length,
    due_2nd: allFindings.filter((f) => !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "2nd").length,
    due_3rd: allFindings.filter((f) => !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "3rd").length,
    due_gt3rd: allFindings.filter((f) => !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "gt3rd").length,
    completed: allFindings.filter((f) => isCompleted(f)).length,
  };

  const activeFilter = state.findingFilterStage || "all";
  const filtered = allFindings.filter((f) => {
    if (activeFilter === "open") return !isCompleted(f);
    if (activeFilter === "pending_email") return !isCompleted(f) && !f.email_triggered_date;
    if (activeFilter === "due_1st") return !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "1st";
    if (activeFilter === "due_2nd") return !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "2nd";
    if (activeFilter === "due_3rd") return !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "3rd";
    if (activeFilter === "due_gt3rd") return !isCompleted(f) && f.is_reminder_due && f.auto_due_stage === "gt3rd";
    if (activeFilter === "completed") return isCompleted(f);
    return true;
  });

  const stagePills = [
    { key: "all", label: "All Findings", cnt: stageCounts.all, cls: "badge-neutral" },
    { key: "open", label: "Active Open", cnt: stageCounts.open, cls: "badge-info" },
    { key: "pending_email", label: "Initial Email Pending", cnt: stageCounts.pending_email, cls: "badge-ai" },
    { key: "due_1st", label: "1st Reminder Due (7d+)", cnt: stageCounts.due_1st, cls: "badge-warn" },
    { key: "due_2nd", label: "2nd Reminder Due (14d+)", cnt: stageCounts.due_2nd, cls: "badge-warn" },
    { key: "due_3rd", label: "3rd Reminder Due (21d+)", cnt: stageCounts.due_3rd, cls: "badge-danger" },
    { key: "due_gt3rd", label: ">3rd Reminder Due (28d+)", cnt: stageCounts.due_gt3rd, cls: "badge-danger" },
    { key: "completed", label: "Completed", cnt: stageCounts.completed, cls: "badge-success" },
  ];

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div>
          <h3 class="card-title">Findings Management &amp; Weekly Team Leader Follow-up</h3>
          <div class="card-subtitle">Assign Team Leaders, multi-select Findings to copy-paste AI emails, track 7-day weekly reminders (1st / 2nd / 3rd / &gt;3rd), and mark Completed</div>
        </div>
        ${canManage ? `<button class="btn btn-primary" id="new-finding-btn">+ New Finding</button>` : ""}
      </div>

      <div class="tab-bar" style="margin-bottom:10px">
        ${stagePills
          .map(
            (p) => `
          <button type="button" class="tab-btn ${activeFilter === p.key ? "active" : ""}" data-fstage="${p.key}">
            <span>${p.label}</span>
            <span class="badge ${p.cls} num">${p.cnt}</span>
          </button>`
          )
          .join("")}
      </div>

      ${
        canManage
          ? `
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:#eef2ff;border:1px solid #c7d2fe;padding:10px 12px;border-radius:10px;margin-bottom:10px">
        <strong style="font-size:12.5px;color:#3730a3">Batch Actions:</strong>
        <button type="button" class="btn btn-sm btn-ai" id="fnd-gen-email-btn">&#10024; Generate AI Email (Copy-Paste)</button>
        <select id="fnd-stage-picker" class="inline-select">
          <option value="auto">Auto-Detect Stage</option>
          <option value="initial">Initial Email</option>
          <option value="1st">1st Reminder (Week 1)</option>
          <option value="2nd">2nd Reminder (Week 2)</option>
          <option value="3rd">3rd Reminder (Week 3)</option>
          <option value="gt3rd">&gt;3rd Reminder (Week 4+)</option>
        </select>
        <button type="button" class="btn btn-sm btn-success" id="fnd-bulk-complete-btn">&#10003; Mark Selected Completed</button>
      </div>`
          : ""
      }

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th><input type="checkbox" id="chk-all-fnd" title="Select all findings"/></th>
              <th>Finding / Claims</th><th>Client</th><th>Title &amp; Category</th>
              <th>Team Leader</th><th>AR Impact</th><th>Email Triggered Date</th>
              <th>Weekly Reminder Cadence</th><th>Status</th><th>Tools</th>
            </tr>
          </thead>
          <tbody>
            ${
              filtered.length
                ? filtered
                    .map((f) => {
                      const remBadgeCls = isCompleted(f)
                        ? "badge-success"
                        : f.is_reminder_due
                        ? f.auto_due_stage === "3rd" || f.auto_due_stage === "gt3rd"
                          ? "badge-danger"
                          : "badge-warn"
                        : f.email_triggered_date
                        ? "badge-info"
                        : "badge-neutral";
                      const fTeamLeader = f.team_leader || f.owner || "";
                      const mergedLeaders = tlOptions.includes(fTeamLeader) || !fTeamLeader ? tlOptions : [fTeamLeader, ...tlOptions];
                      return `
              <tr>
                <td><input type="checkbox" class="fnd-chk" value="${f.id}"/></td>
                <td>
                  <strong>${escapeHtml(f.finding_code)}</strong> ${f.ai_generated ? '<span class="badge badge-ai">AI</span>' : ""}
                  <div style="margin-top:3px">
                    <button type="button" class="btn btn-sm btn-ghost fnd-view-claims" data-fid="${f.id}" style="padding:2px 6px;font-size:11px;color:#4f46e5">
                      ${f.linked_claim_count || (f.claim_id ? 1 : 0)} Claim(s)
                    </button>
                  </div>
                </td>
                <td>${escapeHtml(f.client_name)}</td>
                <td style="max-width:250px">
                  <strong>${escapeHtml(f.title)}</strong>
                  <div style="font-size:11px;color:#64748b">${escapeHtml(f.category)} &bull; <span class="badge ${f.severity === "Critical" ? "badge-danger" : f.severity === "High" ? "badge-warn" : "badge-info"}">${escapeHtml(f.severity)}</span></div>
                </td>
                <td>
                  <select class="inline-select fnd-tl-sel" data-id="${f.id}" ${!canManage ? "disabled" : ""}>
                    ${mergedLeaders.map((tl) => `<option value="${escapeHtml(tl)}" ${fTeamLeader === tl ? "selected" : ""}>${escapeHtml(tl)}</option>`).join("")}
                  </select>
                </td>
                <td class="num"><strong>${fmtCurrency(f.ar_impact)}</strong></td>
                <td>
                  <input type="date" class="inline-select fnd-trig-input" data-id="${f.id}" value="${escapeHtml(f.email_triggered_date || "")}" ${!canManage ? "disabled" : ""} />
                </td>
                <td>
                  <span class="badge ${remBadgeCls}">${escapeHtml(f.reminder_stage_label || "Initial Email Pending")}</span>
                  ${f.next_reminder_due_date && !isCompleted(f) ? `<div style="font-size:10.5px;color:#64748b;margin-top:2px">Next due: ${escapeHtml(f.next_reminder_due_date)}</div>` : ""}
                </td>
                <td>
                  <select class="inline-select fnd-status" data-id="${f.id}" ${!canManage ? "disabled" : ""}>
                    ${["Open", "In Progress", "Escalated", "Completed", "Resolved"].map((s) => `<option ${f.status === s ? "selected" : ""}>${s}</option>`).join("")}
                  </select>
                </td>
                <td>
                  <div style="display:flex;gap:4px;flex-wrap:wrap">
                    <button type="button" class="btn btn-sm btn-outline fnd-row-email" data-id="${f.id}" data-stage="${escapeHtml(f.auto_due_stage === "completed" ? "initial" : f.auto_due_stage || "initial")}">AI Email</button>
                    ${
                      canManage && !isCompleted(f)
                        ? `<button type="button" class="btn btn-sm btn-success fnd-row-complete" data-id="${f.id}">Complete</button>`
                        : ""
                    }
                  </div>
                </td>
              </tr>`;
                    })
                    .join("")
                : `<tr><td colspan="10" style="text-align:center;color:#64748b;padding:24px">No findings match the selected stage filter.</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </div>
  `;

  const fMap = Object.fromEntries(allFindings.map((f) => [String(f.id), f]));
  root.querySelectorAll("[data-fstage]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.findingFilterStage = btn.dataset.fstage;
      renderFindings(root);
    });
  });
  document.getElementById("new-finding-btn")?.addEventListener("click", () => openNewFindingModal());

  const chkAll = document.getElementById("chk-all-fnd");
  chkAll?.addEventListener("change", () => {
    root.querySelectorAll(".fnd-chk").forEach((cb) => (cb.checked = chkAll.checked));
  });

  document.getElementById("fnd-gen-email-btn")?.addEventListener("click", () => {
    const ids = Array.from(root.querySelectorAll(".fnd-chk:checked")).map((c) => Number(c.value));
    if (!ids.length) return showToast("Select at least one Finding first", "error");
    const stg = document.getElementById("fnd-stage-picker")?.value || "auto";
    openFindingEmailModal(ids, stg, () => renderFindings(root));
  });

  document.getElementById("fnd-bulk-complete-btn")?.addEventListener("click", async () => {
    const ids = Array.from(root.querySelectorAll(".fnd-chk:checked")).map((c) => Number(c.value));
    if (!ids.length) return showToast("Select at least one Finding to mark Completed", "error");
    await apiFetch("/api/findings/complete", { method: "POST", body: { finding_ids: ids } });
    showToast(`Marked ${ids.length} finding(s) Completed`, "success");
    renderFindings(root);
  });

  root.querySelectorAll(".fnd-row-email").forEach((b) =>
    b.addEventListener("click", () => openFindingEmailModal([Number(b.dataset.id)], b.dataset.stage || "auto", () => renderFindings(root)))
  );
  root.querySelectorAll(".fnd-row-complete").forEach((b) =>
    b.addEventListener("click", async () => {
      await apiFetch("/api/findings/complete", { method: "POST", body: { finding_ids: [Number(b.dataset.id)] } });
      showToast("Finding marked Completed", "success");
      renderFindings(root);
    })
  );
  root.querySelectorAll(".fnd-view-claims").forEach((b) =>
    b.addEventListener("click", () => {
      const f = fMap[b.dataset.fid];
      if (f) openFindingClaimsModal(f);
    })
  );
  root.querySelectorAll(".fnd-status").forEach((s) =>
    s.addEventListener("change", async () => {
      await apiFetch(`/api/findings/${s.dataset.id}`, { method: "PATCH", body: { status: s.value } });
      showToast("Finding status updated", "success");
      renderFindings(root);
    })
  );
  root.querySelectorAll(".fnd-tl-sel").forEach((s) =>
    s.addEventListener("change", async () => {
      await apiFetch(`/api/findings/${s.dataset.id}`, { method: "PATCH", body: { team_leader: s.value, owner: s.value } });
      showToast(`Assigned Team Leader: ${s.value}`, "success");
    })
  );
  root.querySelectorAll(".fnd-trig-input").forEach((inp) =>
    inp.addEventListener("change", async () => {
      await apiFetch(`/api/findings/${inp.dataset.id}`, { method: "PATCH", body: { email_triggered_date: inp.value } });
      showToast("Updated Email Triggered Date", "success");
      renderFindings(root);
    })
  );
}

/* ==================== 7. RCA MANAGEMENT ==================== */
async function renderRcas(root) {
  const data = await apiFetch("/api/rcas");
  const canManage = hasPerm("manage_rcas");
  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div><h3 class="card-title">Root Cause Analysis (RCA) Register</h3><div class="card-subtitle">5-Why systemic root causes &amp; preventive controls</div></div>
        ${canManage ? `<button class="btn btn-primary" id="new-rca-btn">+ New RCA</button>` : ""}
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>RCA Code</th><th>Client</th><th>Payer</th><th>Root Cause</th><th>5-Why &amp; Corrective Plan</th><th>Owner</th><th>Target</th><th>Status</th></tr></thead>
          <tbody>
            ${data.rcas
              .map(
                (r) => `
              <tr>
                <td><strong>${escapeHtml(r.rca_code)}</strong></td>
                <td>${escapeHtml(r.client_name)}</td>
                <td>${escapeHtml(r.payer)}</td>
                <td><span class="badge badge-info">${escapeHtml(r.root_cause_category)}</span></td>
                <td style="max-width:340px"><div><strong>Why:</strong> ${escapeHtml(r.why_summary)}</div><div style="color:#065f46;margin-top:3px"><strong>Plan:</strong> ${escapeHtml(r.corrective_plan)}</div></td>
                <td>${escapeHtml(r.owner)}</td>
                <td class="num">${escapeHtml(r.target_date)}</td>
                <td>
                  <select class="inline-select rca-status" data-id="${r.id}" ${!canManage ? "disabled" : ""}>
                    ${["In Review", "Approved", "Implemented"].map((s) => `<option ${r.status === s ? "selected" : ""}>${s}</option>`).join("")}
                  </select>
                </td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
  document.getElementById("new-rca-btn")?.addEventListener("click", openNewRcaModal);
  root.querySelectorAll(".rca-status").forEach((s) =>
    s.addEventListener("change", async () => {
      await apiFetch(`/api/rcas/${s.dataset.id}`, { method: "PATCH", body: { status: s.value } });
      showToast("RCA status updated", "success");
    })
  );
}

/* ==================== 8. ACTION TRACKER ==================== */
async function renderActions(root) {
  const data = await apiFetch("/api/actions");
  const canManage = hasPerm("manage_actions");
  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div><h3 class="card-title">Action Tracker</h3><div class="card-subtitle">SLA-tracked corrective actions &amp; expected AR recovery</div></div>
        ${canManage ? `<button class="btn btn-primary" id="new-action-btn">+ New Action</button>` : ""}
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Action ID</th><th>Client</th><th>Title</th><th>Type</th><th>Priority</th><th>Owner</th><th>Due Date</th><th>Exp. Recovery</th><th>Status</th></tr></thead>
          <tbody>
            ${data.actions
              .map(
                (a) => `
              <tr>
                <td><strong>${escapeHtml(a.action_code_ref)}</strong></td>
                <td>${escapeHtml(a.client_name)}</td>
                <td><strong>${escapeHtml(a.title)}</strong></td>
                <td>${escapeHtml(a.action_type)}</td>
                <td><span class="badge ${a.priority === "Critical" ? "badge-danger" : a.priority === "High" ? "badge-warn" : "badge-neutral"}">${escapeHtml(a.priority)}</span></td>
                <td>${escapeHtml(a.owner)}</td>
                <td class="num">${escapeHtml(a.due_date)}</td>
                <td class="num"><strong>${fmtCurrency(a.expected_recovery)}</strong></td>
                <td>
                  <select class="inline-select act-status" data-id="${a.id}" ${!canManage ? "disabled" : ""}>
                    ${["Open", "In Progress", "Completed"].map((s) => `<option ${a.status === s ? "selected" : ""}>${s}</option>`).join("")}
                  </select>
                </td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
  document.getElementById("new-action-btn")?.addEventListener("click", openNewActionModal);
  root.querySelectorAll(".act-status").forEach((s) =>
    s.addEventListener("change", async () => {
      await apiFetch(`/api/actions/${s.dataset.id}`, { method: "PATCH", body: { status: s.value } });
      showToast("Action status updated", "success");
    })
  );
}

/* ==================== 9. RECOVERY TRACKER ==================== */
async function renderRecoveries(root) {
  const data = await apiFetch("/api/recoveries");
  const sum = data.summary;
  const canManage = hasPerm("manage_recoveries");

  root.innerHTML = `
    <section class="grid-3">
      <div class="kpi-card status-success"><div class="kpi-label">Total Recovered</div><div class="kpi-value num">${fmtCurrency(sum.total_recovered)}</div><div class="kpi-sub">Realized 90+ AR cash</div></div>
      <div class="kpi-card"><div class="kpi-label">Expected Recovery</div><div class="kpi-value num">${fmtCurrency(sum.total_expected)}</div><div class="kpi-sub">Target remittance pool</div></div>
      <div class="kpi-card status-ai"><div class="kpi-label">Recovery Yield %</div><div class="kpi-value num">${sum.recovery_pct}%</div><div class="kpi-sub">Realized / Expected</div></div>
    </section>

    <section class="grid-12-7-5">
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Recovery Postings Ledger</h3>
          ${canManage ? `<button class="btn btn-primary" id="new-rec-btn">+ Post Recovery</button>` : ""}
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Code</th><th>Date</th><th>Client</th><th>Payer</th><th>Collector</th><th>Channel</th><th>Expected</th><th>Recovered</th></tr></thead>
            <tbody>
              ${data.recoveries
                .map(
                  (r) => `
                <tr>
                  <td><strong>${escapeHtml(r.recovery_code)}</strong></td>
                  <td class="num">${escapeHtml(r.recovery_date)}</td>
                  <td>${escapeHtml(r.client_name)}</td>
                  <td>${escapeHtml(r.payer)}</td>
                  <td>${escapeHtml(r.collector)}</td>
                  <td><span class="badge badge-info">${escapeHtml(r.recovery_channel)}</span></td>
                  <td class="num">${fmtCurrency(r.expected_amount)}</td>
                  <td class="num" style="color:#059669;font-weight:700">${fmtCurrency(r.recovered_amount)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Recovery by Channel</h3></div>
        ${renderHorizontalBars(sum.by_channel, "channel", "amount", "#059669")}
      </div>
    </section>
  `;
  document.getElementById("new-rec-btn")?.addEventListener("click", openNewRecoveryModal);
}

/* ==================== 10. EMAIL ESCALATION REPOSITORY ==================== */
async function renderEscalations(root) {
  const data = await apiFetch("/api/escalations");
  const canSend = hasPerm("send_escalations");

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div><h3 class="card-title">Email Escalation Repository</h3><div class="card-subtitle">Central tracker for all generated AI emails across Claim Escalations &amp; Findings (Initial + 1st / 2nd / 3rd / &gt;3rd Weekly Reminders)</div></div>
        ${canSend ? `<button class="btn btn-ai" id="new-esc-btn">&#10024; Compose AI Escalation</button>` : ""}
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Code</th><th>Ref / Findings</th><th>Client</th><th>Payer</th><th>Stage / Level</th><th>Subject &amp; Recipient</th><th>AR at Risk</th><th>Next / SLA Due</th><th>Status</th><th>Preview</th></tr></thead>
          <tbody>
            ${data.escalations
              .map(
                (e) => `
              <tr>
                <td><strong>${escapeHtml(e.escalation_code)}</strong></td>
                <td style="font-size:11.5px;color:#334155">${escapeHtml(e.claim_id || "—")}</td>
                <td>${escapeHtml(e.client_name)}</td>
                <td>${escapeHtml(e.payer)}</td>
                <td><span class="badge ${e.escalation_level.includes("3") || e.escalation_level.includes("2") ? (e.escalation_level.includes("3") ? "badge-danger" : "badge-warn") : "badge-info"}">${escapeHtml(e.escalation_level)}</span></td>
                <td><strong>${escapeHtml(e.subject)}</strong><div style="font-size:11px;color:#64748b">To: ${escapeHtml(e.recipient_email)} (${escapeHtml(e.recipient_role)})</div></td>
                <td class="num"><strong>${fmtCurrency(e.ar_at_risk)}</strong></td>
                <td class="num">${escapeHtml(e.sla_due_date)}</td>
                <td>
                  <select class="inline-select esc-status" data-id="${e.id}" ${!canSend ? "disabled" : ""}>
                    ${["Logged (Copy-Paste)", "Sent", "Awaiting Response", "Escalated", "Resolved", "Completed"].map((s) => `<option ${e.status === s ? "selected" : ""}>${s}</option>`).join("")}
                  </select>
                </td>
                <td><button class="btn btn-sm btn-outline view-esc-btn" data-esc='${escapeHtml(JSON.stringify(e))}'>View / Copy</button></td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById("new-esc-btn")?.addEventListener("click", () => openAiEscalationModal({}));
  root.querySelectorAll(".esc-status").forEach((s) =>
    s.addEventListener("change", async () => {
      await apiFetch(`/api/escalations/${s.dataset.id}`, { method: "PATCH", body: { status: s.value } });
      showToast("Escalation status updated", "success");
    })
  );
  root.querySelectorAll(".view-esc-btn").forEach((b) =>
    b.addEventListener("click", () => {
      const e = JSON.parse(b.dataset.esc);
      openModal(
        `Email Record — ${e.escalation_code}`,
        `<div style="font-size:13px">
          <p><strong>To:</strong> ${escapeHtml(e.recipient_email)} (${escapeHtml(e.recipient_role)}) &bull; <strong>Stage/Level:</strong> ${escapeHtml(e.escalation_level)}</p>
          <p><strong>Subject:</strong> ${escapeHtml(e.subject)}</p>
          <div style="display:flex;gap:6px;margin-bottom:8px">
            <button type="button" class="btn btn-sm btn-outline" id="view-esc-copy-subj">Copy Subject</button>
            <button type="button" class="btn btn-sm btn-outline" id="view-esc-copy-body">Copy Body</button>
            <button type="button" class="btn btn-sm btn-primary" id="view-esc-copy-all">Copy Subject + Body</button>
          </div>
          <pre style="white-space:pre-wrap;background:#f8fafc;border:1px solid #e2e8f0;padding:12px;border-radius:8px;font-family:inherit;max-height:360px;overflow:auto">${escapeHtml(e.email_body)}</pre>
        </div>`,
        true
      );
      const cp = async (t, m) => {
        try { await navigator.clipboard.writeText(t); showToast(m, "success"); } catch { showToast("Copy with Ctrl+C", "info"); }
      };
      document.getElementById("view-esc-copy-subj")?.addEventListener("click", () => cp(e.subject, "Copied Subject"));
      document.getElementById("view-esc-copy-body")?.addEventListener("click", () => cp(e.email_body, "Copied Body"));
      document.getElementById("view-esc-copy-all")?.addEventListener("click", () => cp(`Subject: ${e.subject}\n\n${e.email_body}`, "Copied Subject + Body"));
    })
  );
}

/* ==================== 11. AGING UPLOAD & WEEKLY COMPARISON ==================== */
async function renderAgingUpload(root) {
  const [data, initialComp] = await Promise.all([
    apiFetch("/api/aging-uploads"),
    apiFetch(`/api/aging-uploads/compare${state.compareClientId ? `?client_id=${state.compareClientId}` : ""}`),
  ]);
  const canUpload = hasPerm("upload_aging");
  const canCreateClient = hasPerm("manage_clients");

  root.innerHTML = `
    <section class="grid-12-7-5">
      <div class="card">
        <div class="card-header">
          <div><h3 class="card-title">Upload Weekly Aging Report (CSV / TSV / Excel .xlsx)</h3><div class="card-subtitle">Upserts claims, snapshots weekly inventory, and compares closed 90+ vs &lt;90 claims</div></div>
          <button class="btn btn-sm btn-outline" id="dl-sample-csv">Download Sample CSV Template</button>
        </div>
        ${
          canUpload
            ? `
          <div style="background:#ecfdf5;border:1px solid #a7f3d0;color:#065f46;padding:10px 12px;border-radius:8px;font-size:12px;margin-bottom:12px">
            <strong>PHI Guard Active:</strong> This portal does not collect or store Patient Names, DOB, SSN, Member/Subscriber IDs, or patient contact details. Any patient PHI columns present in uploaded files are automatically stripped before ingestion.
          </div>
          <div style="margin-bottom:12px">
            <div style="display:flex;justify-content:space-between;align-items:center">
              <label style="font-size:12px;font-weight:600;color:#475569">Select Client for Weekly Upload <span style="color:#e11d48">*</span></label>
              ${canCreateClient ? `<button type="button" class="btn btn-sm btn-ghost" id="upload-new-client-btn">+ Create New Client</button>` : ""}
            </div>
            <select id="upload-client-id" class="input" required style="margin-top:4px">
              <option value="">-- Select a Client (Required) --</option>
              ${clientOptionsHtml(state.compareClientId || "")}
            </select>
          </div>
          <div class="dropzone" id="dropzone">
            <input type="file" id="aging-file-input" accept=".csv,.tsv,.xlsx" class="hidden" />
            <div style="font-size:28px;margin-bottom:6px">&#8679;</div>
            <strong>Click to select or drag &amp; drop Weekly Aging Report (.csv, .tsv, .xlsx)</strong>
            <div style="font-size:12px;color:#64748b;margin-top:4px">Supports Visit/Claim #, Client Code, MRN / Chart #, Payer, Location, DOS, CPT, Claim Balance, Aging Days, Aging Bucket (incl. 181-365 &amp; 365+), Action Code, Status Code, TFL Limit</div>
          </div>
          <div id="upload-result-box" style="margin-top:12px"></div>
        `
            : `<p class="badge badge-warn">Your role (${escapeHtml(state.role)}) does not have Aging Upload permission.</p>`
        }
      </div>

      <div class="card">
        <div class="card-header"><h3 class="card-title">Supported BRD Column Mapping</h3></div>
        <div style="display:flex;flex-wrap:wrap;gap:6px">
          ${[
            "Visit/Claim # (Unique Claim Rollup)", "Client / Client Code", "MRN / Chart #", "Payer", "Location", "DOS",
            "CPT (Multi-CPT Rolled Up)", "Claim Balance", "Aging Days", "Aging Bucket (181-365 & 365+)",
            "Action Code", "Status Code", "TFL Limit (Auto Nearing/Exceeded)",
          ]
            .map((col) => `<span class="badge badge-info">&#10003; ${col}</span>`)
            .join("")}
        </div>
        <div style="margin-top:12px;font-size:12px;color:#64748b">
          <strong>13-Field Validation &amp; Unique Visit/Claim # Rollup:</strong> Multiple CPT lines under the same <code>Visit/Claim #</code> are automatically rolled up into <strong>1 unique claim</strong> (summing balances and listing CPTs). Uses <code>0-30</code>, <code>31-60</code>, <code>61-90</code>, <code>91-120</code>, <code>121-180</code>, <code>181-365</code>, and <code>365+</code> buckets (and auto-splits any legacy <code>180+</code> label by Aging Days) and any client-specific <code>Status Code</code> / <code>Action Code</code> (only <code>Yet to address</code> triggers No Touch, High Dollar, and TFL No-followup rules).<br/>
          <strong>Auto-Stripped Patient PHI Columns:</strong> Patient Name, DOB, SSN, Member/Subscriber ID, Address, Phone, Email, Guarantor, and Admit/Discharge Dates.
        </div>
      </div>
    </section>

    <!-- Weekly Aging Comparison Section -->
    <section class="card" id="weekly-compare-card">
      <div class="card-header">
        <div>
          <h3 class="card-title">Weekly Aging Comparison (Recent File vs. Previous File)</h3>
          <div class="card-subtitle">Tracks claims closed in the 90+ aging bucket vs. less than 90 (&lt;90) aging bucket per client</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <select id="cmp-client-id" class="inline-select">
            ${
              (state.options?.clients || []).length
                ? clientOptionsHtml(initialComp.client_id || "")
                : `<option value="">No clients yet — create a client first</option>`
            }
          </select>
          <select id="cmp-curr-batch" class="inline-select"></select>
          <span style="font-size:12px;color:#64748b">vs</span>
          <select id="cmp-prev-batch" class="inline-select"></select>
        </div>
      </div>
      <div id="weekly-compare-body"></div>
    </section>

    <section class="card">
      <div class="card-header"><h3 class="card-title">Upload Batch History</h3></div>
      <div id="delete-progress-box" style="margin-bottom:10px"></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Batch Code</th><th>File Name</th><th>Client Scope</th><th>Uploaded By</th><th>Rows</th><th>Inserted / Updated</th><th>Total AR</th><th>90+ AR</th><th>Date</th>${canUpload ? "<th>Actions</th>" : ""}</tr></thead>
          <tbody>
            ${
              data.uploads.length
                ? data.uploads
                    .map(
                      (u) => `
              <tr>
                <td><strong>${escapeHtml(u.batch_code)}</strong></td>
                <td>${escapeHtml(u.file_name)}</td>
                <td>${escapeHtml(u.client_name)}</td>
                <td>${escapeHtml(u.uploaded_by)}</td>
                <td class="num">${u.total_rows}</td>
                <td class="num">${u.inserted_rows} / ${u.updated_rows}</td>
                <td class="num">${fmtCurrency(u.total_ar_amount)}</td>
                <td class="num"><strong>${fmtCurrency(u.ar_90_plus_amount)}</strong></td>
                <td class="num">${escapeHtml(u.uploaded_at)}</td>
                ${
                  canUpload
                    ? `<td class="num"><button class="btn btn-sm btn-danger del-upload-btn" data-bid="${u.id}" data-bcode="${escapeHtml(u.batch_code)}" data-fname="${escapeHtml(u.file_name)}">Delete</button></td>`
                    : ""
                }
              </tr>`
                    )
                    .join("")
                : `<tr><td colspan="${canUpload ? 10 : 9}" style="text-align:center;color:#64748b;padding:18px">No aging upload batches yet.</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </section>
  `;

  if (state.lastUploadSummary) {
    renderUploadResultBanner(state.lastUploadSummary);
  }
  renderWeeklyComparePanel(initialComp);

  const refreshComparison = async () => {
    const cid = document.getElementById("cmp-client-id").value;
    const currId = document.getElementById("cmp-curr-batch").value;
    const prevId = document.getElementById("cmp-prev-batch").value;
    state.compareClientId = cid;
    const comp = await apiFetch(
      `/api/aging-uploads/compare${buildQuery({ client_id: cid, current_batch_id: currId, previous_batch_id: prevId })}`
    );
    renderWeeklyComparePanel(comp);
  };

  document.getElementById("cmp-client-id").addEventListener("change", async () => {
    const val = document.getElementById("cmp-client-id").value;
    if (!val) return;
    state.compareClientId = val;
    const comp = await apiFetch(`/api/aging-uploads/compare?client_id=${state.compareClientId}`);
    renderWeeklyComparePanel(comp);
  });
  document.getElementById("cmp-curr-batch").addEventListener("change", refreshComparison);
  document.getElementById("cmp-prev-batch").addEventListener("change", refreshComparison);
  document.getElementById("upload-new-client-btn")?.addEventListener("click", openNewClientModal);

  root.querySelectorAll(".del-upload-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const bcode = btn.dataset.bcode;
      const fname = btn.dataset.fname;
      if (!window.confirm(`Delete mistaken upload "${fname}" (${bcode}) and remove/revert its claims from active inventory?`)) {
        return;
      }
      root.querySelectorAll(".del-upload-btn").forEach((b) => (b.disabled = true));
      try {
        renderJobProgress("delete-progress-box", "Deleting", fname, 5, `Starting deletion for ${bcode}...`, 0, 0, "delete");
        const startRes = await apiFetch(`/api/aging-uploads/${btn.dataset.bid}?async=1`, { method: "DELETE" });
        let res = startRes;
        if (startRes.job_id) {
          res = await pollAsyncJob(startRes.job_id, (prog) => {
            renderJobProgress(
              "delete-progress-box",
              "Deleting",
              fname,
              prog.percent ?? 20,
              prog.stage || "Deleting claims...",
              prog.processed || 0,
              prog.total || 0,
              "delete"
            );
          });
        }
        state.lastUploadSummary = { deleted_batch: true, ...res };
        await loadFilterOptions();
        showToast(
          `100% Deleted ${res.batch_code}: ${res.removed_claims} claims removed, ${res.restored_claims} reverted`,
          "success"
        );
        await renderCurrentView();
      } catch (err) {
        const dbox = document.getElementById("delete-progress-box");
        if (dbox) dbox.innerHTML = `<span class="badge badge-danger">${escapeHtml(err.message)}</span>`;
        showToast(err.message, "error");
        root.querySelectorAll(".del-upload-btn").forEach((b) => (b.disabled = false));
      }
    });
  });

  document.getElementById("dl-sample-csv")?.addEventListener("click", () => {
    const csv = [
      "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,CPT,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit",
      "VST-9001,CLT-001,MRN-44101,UnitedHealthcare,Main Campus Clinic,01/01/2026,99213,8200,343,181-365,ESC_PAYER,Yet to address,180",
      "VST-9001,CLT-001,MRN-44101,UnitedHealthcare,Main Campus Clinic,01/01/2026,93000,6000,343,181-365,ESC_PAYER,Yet to address,180",
      "VST-9002,CLT-001,MRN-44102,Aetna,North Surgical Pavilion,01/01/2026,27447,7450,390,365+,APPEAL_L1,CO-50 Med Necessity,180",
      "VST-9003,CLT-002,MRN-44103,BlueCross BlueShield,Downtown Outpatient,09/25/2026,99214,3100,76,61-90,PAYER_CALL,Yet to address,90",
      "VST-9004,CLT-003,MRN-44104,Cigna,Westside Imaging Center,09/20/2026,70553,21800,81,61-90,APPEAL_L1,CO-50 Med Necessity,90",
    ].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "sample_aging_upload.csv";
    a.click();
    URL.revokeObjectURL(url);
  });

  const clientSel = document.getElementById("upload-client-id");
  clientSel?.addEventListener("change", () => {
    if (clientSel.value) {
      clientSel.style.borderColor = "";
      const box = document.getElementById("upload-result-box");
      if (box?.dataset?.clientErr === "1") {
        box.innerHTML = "";
        delete box.dataset.clientErr;
      }
    }
  });

  const dz = document.getElementById("dropzone");
  const inp = document.getElementById("aging-file-input");
  if (dz && inp) {
    dz.addEventListener("click", () => {
      if (!requireSelectedUploadClient()) return;
      inp.click();
    });
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (!requireSelectedUploadClient()) return;
      if (e.dataTransfer.files?.[0]) handleUploadFile(e.dataTransfer.files[0]);
    });
    inp.addEventListener("change", () => {
      if (inp.files?.[0]) {
        const picked = inp.files[0];
        inp.value = "";
        handleUploadFile(picked);
      }
    });
  }
}

function renderUploadResultBanner(res) {
  const box = document.getElementById("upload-result-box");
  if (!box) return;
  if (res.deleted_batch) {
    box.innerHTML = `
      <div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;padding:10px 12px;border-radius:8px;font-size:12.5px">
        <strong>100% Deleted ${escapeHtml(res.file_name)} (${escapeHtml(res.batch_code)}):</strong>
        ${res.removed_claims} claim(s) removed, ${res.restored_claims} claim(s) reverted to prior snapshot.
      </div>
    `;
    return;
  }
  const comp = res.comparison;
  const compLine = comp?.available
    ? `<div style="margin-top:6px"><strong>Weekly Comparison (${escapeHtml(comp.client_name)}):</strong> Closed in <strong>90+</strong>: <strong>${comp.closed_90_plus.count}</strong> (${fmtCurrency(comp.closed_90_plus.amount)}) &bull; Closed in <strong>&lt;90</strong>: <strong>${comp.closed_under_90.count}</strong> (${fmtCurrency(comp.closed_under_90.amount)})</div>`
    : "";
  const cptMsg = res.cpt_lines && res.unique_claims ? ` (${res.cpt_lines} CPT line(s) rolled up into ${res.unique_claims} unique Visit/Claim #s)` : "";
  box.innerHTML = `
    <div style="background:#eff6ff;border:1px solid #bfdbfe;color:#1e3a8a;padding:10px 12px;border-radius:8px;font-size:12.5px">
      <strong>100% Imported ${escapeHtml(res.file_name)} (${escapeHtml(res.batch_code)}):</strong>
      ${res.inserted_rows} inserted, ${res.updated_rows} updated${cptMsg} &bull; Total AR ${fmtCurrency(res.total_ar_amount)} &bull; 90+ AR ${fmtCurrency(res.ar_90_plus_amount)}
      ${res.phi_columns_stripped?.length ? `<div><strong>PHI Guard stripped:</strong> ${escapeHtml(res.phi_columns_stripped.join(", "))}</div>` : ""}
      ${compLine}
    </div>
  `;
}

function renderWeeklyComparePanel(comp) {
  const currSel = document.getElementById("cmp-curr-batch");
  const prevSel = document.getElementById("cmp-prev-batch");
  const body = document.getElementById("weekly-compare-body");
  if (!currSel || !prevSel || !body) return;

  const batches = comp.batches || [];
  currSel.innerHTML = batches.length
    ? batches.map((b) => `<option value="${b.id}" ${comp.current_batch?.id === b.id ? "selected" : ""}>Recent: ${escapeHtml(b.batch_code)} (${escapeHtml(b.file_name)})</option>`).join("")
    : `<option value="">No uploads yet</option>`;
  prevSel.innerHTML = batches.length
    ? batches.map((b) => `<option value="${b.id}" ${comp.previous_batch?.id === b.id ? "selected" : ""}>Previous: ${escapeHtml(b.batch_code)} (${escapeHtml(b.file_name)})</option>`).join("")
    : `<option value="">No previous upload</option>`;

  if (!comp.available) {
    body.innerHTML = `<div style="padding:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;color:#475569;font-size:13px">
      ${escapeHtml(comp.reason || "Upload at least 2 weekly aging files for this client to compare closed claims across 90+ and <90 buckets.")}
    </div>`;
    return;
  }

  const c90 = comp.closed_90_plus;
  const cu90 = comp.closed_under_90;
  body.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:14px">
      <div class="kpi-card status-success" style="cursor:default">
        <div class="kpi-label">Closed in 90+ Bucket</div>
        <div class="kpi-value num">${c90.count} claims</div>
        <div class="kpi-sub">${fmtCurrency(c90.amount)} resolved from 90+</div>
      </div>
      <div class="kpi-card status-ai" style="cursor:default">
        <div class="kpi-label">Closed in &lt;90 Bucket</div>
        <div class="kpi-value num">${cu90.count} claims</div>
        <div class="kpi-sub">${fmtCurrency(cu90.amount)} resolved &lt;90 days</div>
      </div>
      <div class="kpi-card" style="cursor:default">
        <div class="kpi-label">Total Closed Claims</div>
        <div class="kpi-value num">${comp.total_closed_count} claims</div>
        <div class="kpi-sub">${fmtCurrency(comp.total_closed_amount)} total closed</div>
      </div>
      <div class="kpi-card ${comp.current_batch.pct_90_plus <= comp.previous_batch.pct_90_plus ? "status-success" : "status-warn"}" style="cursor:default">
        <div class="kpi-label">90+ AR % Shift</div>
        <div class="kpi-value num">${comp.previous_batch.pct_90_plus}% &rarr; ${comp.current_batch.pct_90_plus}%</div>
        <div class="kpi-sub">New 90+: ${comp.new_claims_90_plus_count} &bull; Rolled to 90+: ${comp.rolled_into_90_plus_count}</div>
      </div>
    </div>

    <div class="grid-2">
      <div>
        <h4 style="margin:0 0 8px;font-size:13.5px">Closed Claims — 90+ Aging Bucket (${c90.count})</h4>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Visit/Claim #</th><th>MRN / Chart #</th><th>Payer</th><th>Prior Age / Bucket</th><th>Closed Balance</th><th>Reason</th></tr></thead>
            <tbody>
              ${
                c90.claims.length
                  ? c90.claims
                      .map(
                        (x) => `
                    <tr>
                      <td><strong>${escapeHtml(x.claim_id)}</strong></td>
                      <td class="num">${escapeHtml(x.mrn_chart || "—")}</td>
                      <td>${escapeHtml(x.payer)}</td>
                      <td class="num">${x.prev_aging_days}d <span class="badge badge-danger">${escapeHtml(x.prev_bucket)}</span></td>
                      <td class="num" style="color:#059669;font-weight:700">${fmtCurrency(x.prev_balance)}</td>
                      <td style="font-size:11.5px;color:#475569">${escapeHtml(x.close_reason)}</td>
                    </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="6" style="color:#64748b">No closed 90+ claims between these two files.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>

      <div>
        <h4 style="margin:0 0 8px;font-size:13.5px">Closed Claims — Less Than 90 (&lt;90) Bucket (${cu90.count})</h4>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Visit/Claim #</th><th>MRN / Chart #</th><th>Payer</th><th>Prior Age / Bucket</th><th>Closed Balance</th><th>Reason</th></tr></thead>
            <tbody>
              ${
                cu90.claims.length
                  ? cu90.claims
                      .map(
                        (x) => `
                    <tr>
                      <td><strong>${escapeHtml(x.claim_id)}</strong></td>
                      <td class="num">${escapeHtml(x.mrn_chart || "—")}</td>
                      <td>${escapeHtml(x.payer)}</td>
                      <td class="num">${x.prev_aging_days}d <span class="badge badge-info">${escapeHtml(x.prev_bucket)}</span></td>
                      <td class="num" style="color:#059669;font-weight:700">${fmtCurrency(x.prev_balance)}</td>
                      <td style="font-size:11.5px;color:#475569">${escapeHtml(x.close_reason)}</td>
                    </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="6" style="color:#64748b">No closed &lt;90 claims between these two files.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;
}

function renderJobProgress(boxId, verb, fileName, percent, stageText, processed = 0, total = 0, tone = "upload") {
  const box = document.getElementById(boxId);
  if (!box) return;
  const pct = Math.max(0, Math.min(100, Math.round(Number(percent || 0))));
  const countLine = total > 0 ? `<span class="num"><strong>${processed.toLocaleString()}</strong> / ${total.toLocaleString()} claims</span>` : "";
  const isDel = tone === "delete";
  const bg = isDel ? "#fff1f2" : "#eef2ff";
  const border = isDel ? "#fecdd3" : "#c7d2fe";
  const textCol = isDel ? "#881337" : "#1e1b4b";
  const subCol = isDel ? "#be123c" : "#4338ca";
  const trackCol = isDel ? "#ffe4e6" : "#e0e7ff";
  const barGrad = isDel ? "linear-gradient(90deg,#e11d48,#f97316)" : "linear-gradient(90deg,#4f46e5,#7c3aed)";

  box.innerHTML = `
    <div style="background:${bg};border:1px solid ${border};color:${textCol};padding:14px 16px;border-radius:10px;font-size:12.5px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <div>
          <strong>${escapeHtml(verb)}: ${escapeHtml(fileName)}</strong>
          <div style="font-size:12px;color:${subCol};margin-top:2px">${escapeHtml(stageText || "Processing...")}</div>
        </div>
        <div style="text-align:right">
          <div style="font-size:22px;font-weight:800;color:${subCol}" class="num">${pct}%</div>
          <div style="font-size:11px;color:#475569">${countLine}</div>
        </div>
      </div>
      <div style="height:10px;background:${trackCol};border-radius:999px;overflow:hidden">
        <div style="height:100%;width:${pct}%;background:${barGrad};border-radius:999px;transition:width 0.25s ease"></div>
      </div>
    </div>
  `;
}

function renderUploadProgress(fileName, percent, stageText, processed = 0, total = 0) {
  renderJobProgress("upload-result-box", "Uploading", fileName, percent, stageText, processed, total, "upload");
}

async function pollAsyncJob(jobId, onTick) {
  while (true) {
    await new Promise((r) => setTimeout(r, 300));
    const prog = await apiFetch(`/api/aging-uploads/progress/${encodeURIComponent(jobId)}`);
    if (onTick) onTick(prog);
    if (prog.status === "completed") return prog.result;
    if (prog.status === "failed") {
      const err = new Error(prog.error || "Operation failed.");
      err.data = prog;
      throw err;
    }
  }
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || "");
      const idx = res.indexOf(",");
      resolve(idx >= 0 ? res.slice(idx + 1) : res);
    };
    reader.onerror = () => reject(new Error("Failed to read file from disk."));
    reader.readAsDataURL(file);
  });
}

function postUploadWithProgress(payload, onUploadPct) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/aging-uploads?async=1", true);
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.setRequestHeader("X-Role", state.role);
    xhr.setRequestHeader("X-Actor", state.actor);
    if (state.token) xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);

    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && onUploadPct) {
        const netPct = 5 + Math.round((ev.loaded / Math.max(ev.total, 1)) * 20);
        onUploadPct(netPct, ev.loaded, ev.total);
      }
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = xhr.responseText ? JSON.parse(xhr.responseText) : {};
      } catch {
        data = {};
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
      } else {
        const err = new Error(data.error || `Upload failed (${xhr.status})`);
        err.data = data;
        reject(err);
      }
    };
    xhr.onerror = () => reject(new Error("Network error while uploading file."));
    xhr.send(JSON.stringify(payload));
  });
}

function requireSelectedUploadClient() {
  const clientSel = document.getElementById("upload-client-id");
  const clientId = (clientSel?.value || "").trim();
  const box = document.getElementById("upload-result-box");
  if (!clientId) {
    if (clientSel) {
      clientSel.style.borderColor = "#e11d48";
      clientSel.focus();
    }
    if (box) {
      box.dataset.clientErr = "1";
      box.innerHTML = `<div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;padding:10px 12px;border-radius:8px;font-size:12.5px"><strong>Client Selection Required:</strong> Please select a Client before uploading an aging file.</div>`;
    }
    showToast("Please select a Client before uploading an aging file.", "error");
    return "";
  }
  if (clientSel) clientSel.style.borderColor = "";
  if (box?.dataset?.clientErr === "1") delete box.dataset.clientErr;
  return clientId;
}

async function handleUploadFile(file) {
  const box = document.getElementById("upload-result-box");
  const clientId = requireSelectedUploadClient();
  if (!clientId) return;
  try {
    renderUploadProgress(file.name, 4, "Reading file...", 0, 0);
    const b64 = await readFileAsBase64(file);
    renderUploadProgress(file.name, 8, "Transferring file to Control Tower...", 0, 0);

    const startRes = await postUploadWithProgress(
      {
        file_name: file.name,
        content_base64: b64,
        client_id: Number(clientId),
        async: true,
      },
      (pct, loaded, total) => {
        const kbDone = Math.round(loaded / 1024);
        const kbTot = Math.max(1, Math.round(total / 1024));
        renderUploadProgress(file.name, pct, `Sending file (${kbDone} KB / ${kbTot} KB)...`, 0, 0);
      }
    );

    let res = startRes;
    if (startRes.job_id) {
      renderUploadProgress(file.name, startRes.percent || 25, startRes.stage || "Parsing & validating rows...", 0, 0);
      res = await pollAsyncJob(startRes.job_id, (prog) => {
        renderUploadProgress(
          file.name,
          prog.percent ?? 50,
          prog.stage || "Processing...",
          prog.processed || 0,
          prog.total || 0
        );
      });
    }

    state.lastUploadSummary = res;
    if (clientId) state.compareClientId = clientId;
    await loadFilterOptions();
    const strippedMsg = res.phi_columns_stripped?.length
      ? ` (PHI Guard stripped: ${res.phi_columns_stripped.join(", ")})`
      : "";
    showToast(`100% Complete — Imported ${res.inserted_rows} new, ${res.updated_rows} updated claims${strippedMsg}`, "success");
    await renderCurrentView();
  } catch (err) {
    const details = err.data?.validation_errors || [];
    const listHtml = details.length
      ? `<ul style="margin:6px 0 0 18px;padding:0;max-height:190px;overflow:auto">${details
          .map((d) => `<li>${escapeHtml(d)}</li>`)
          .join("")}</ul>`
      : "";
    box.innerHTML = `
      <div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;padding:10px 12px;border-radius:8px;font-size:12.5px">
        <strong>Upload Validation Failed:</strong> ${escapeHtml(err.message)}
        ${listHtml}
      </div>
    `;
    showToast(err.message, "error");
  }
}

/* ==================== 12. CLIENT MASTER ==================== */
async function renderClients(root) {
  const data = await apiFetch("/api/clients");
  const canManage = hasPerm("manage_clients");

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div><h3 class="card-title">Client Master (${data.total} Clients)</h3><div class="card-subtitle">Enterprise healthcare RCM client registry &amp; thresholds</div></div>
        <div style="display:flex;gap:8px">
          <input id="clt-search" class="filter-search" placeholder="Search client code or name..." />
          ${canManage ? `<button class="btn btn-primary" id="new-client-btn">+ Add Client</button>` : ""}
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Code</th><th>Client Name</th><th>Specialty</th><th>Region</th><th>Ops Manager</th><th>Supervisor</th><th>High Dollar</th><th>Total AR</th><th>90+ %</th><th>Status</th>${canManage ? "<th>Actions</th>" : ""}</tr></thead>
          <tbody id="clt-tbody"></tbody>
        </table>
      </div>
    </div>
  `;

  const draw = () => {
    const q = (document.getElementById("clt-search").value || "").toLowerCase();
    const list = data.clients.filter((c) => !q || c.client_name.toLowerCase().includes(q) || c.client_code.toLowerCase().includes(q));
    document.getElementById("clt-tbody").innerHTML = list
      .map(
        (c) => `
      <tr>
        <td><strong>${escapeHtml(c.client_code)}</strong></td>
        <td><strong>${escapeHtml(c.client_name)}</strong></td>
        <td>${escapeHtml(c.specialty)}</td>
        <td>${escapeHtml(c.region)}</td>
        <td>${escapeHtml(c.ops_manager)}</td>
        <td>${escapeHtml(c.supervisor)}</td>
        <td class="num">${fmtCurrency(c.high_dollar_threshold)}</td>
        <td class="num">${fmtCurrency(c.total_ar)}</td>
        <td><span class="badge ${c.pct_90_plus <= 5 ? "badge-success" : c.pct_90_plus <= 7.5 ? "badge-warn" : "badge-danger"} num">${c.pct_90_plus}%</span></td>
        <td><span class="badge badge-info">${escapeHtml(c.status)}</span></td>
        ${canManage ? `<td><button class="btn btn-sm btn-outline edit-clt-btn" data-clt='${escapeHtml(JSON.stringify(c))}'>Edit</button></td>` : ""}
      </tr>`
      )
      .join("");
    document.querySelectorAll(".edit-clt-btn").forEach((b) =>
      b.addEventListener("click", () => openEditClientModal(JSON.parse(b.dataset.clt)))
    );
  };
  draw();
  document.getElementById("clt-search").addEventListener("input", draw);
  document.getElementById("new-client-btn")?.addEventListener("click", openNewClientModal);
}

/* ==================== 13. USER MANAGEMENT ==================== */
async function renderUsers(root) {
  const data = await apiFetch("/api/users");
  const roles = ["Administrator", "Operations Manager", "Supervisor", "AR Analyst", "Leadership"];
  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div><h3 class="card-title">User Management (${data.users.length} Users)</h3><div class="card-subtitle">Create users, assign RBAC roles, and manage portal access</div></div>
        <button class="btn btn-primary" id="new-user-btn">+ Add User</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Full Name</th><th>Username</th><th>Email</th><th>Role</th><th>Assigned Clients</th><th>Last Login</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>
            ${data.users
              .map(
                (u) => `
              <tr>
                <td><strong>${escapeHtml(u.full_name)}</strong></td>
                <td><code>${escapeHtml(u.username)}</code></td>
                <td>${escapeHtml(u.email)}</td>
                <td>
                  <select class="inline-select usr-role" data-uid="${u.id}">
                    ${roles.map((r) => `<option value="${r}" ${u.role === r ? "selected" : ""}>${r}</option>`).join("")}
                  </select>
                </td>
                <td>
                  <select class="inline-select usr-clients" data-uid="${u.id}">
                    <option value="ALL" ${u.assigned_clients === "ALL" ? "selected" : ""}>ALL — All Clients</option>
                    ${
                      u.assigned_clients && u.assigned_clients !== "ALL" && !(state.options?.clients || []).some((c) => c.client_code === u.assigned_clients)
                        ? `<option value="${escapeHtml(u.assigned_clients)}" selected>${escapeHtml(u.assigned_clients)}</option>`
                        : ""
                    }
                    ${(state.options?.clients || [])
                      .map((c) => `<option value="${escapeHtml(c.client_code)}" ${u.assigned_clients === c.client_code ? "selected" : ""}>${escapeHtml(c.client_code)}</option>`)
                      .join("")}
                  </select>
                </td>
                <td class="num">${escapeHtml(u.last_login_at || "Never")}</td>
                <td>
                  <select class="inline-select usr-active" data-uid="${u.id}">
                    <option value="1" ${u.is_active ? "selected" : ""}>Active</option>
                    <option value="0" ${!u.is_active ? "selected" : ""}>Inactive</option>
                  </select>
                </td>
                <td><button class="btn btn-sm btn-outline reset-pw-btn" data-uid="${u.id}" data-uname="${escapeHtml(u.username)}">Reset Password</button></td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById("new-user-btn").addEventListener("click", openNewUserModal);
  root.querySelectorAll(".usr-role").forEach((sel) =>
    sel.addEventListener("change", async () => {
      await apiFetch(`/api/users/${sel.dataset.uid}`, { method: "PATCH", body: { role: sel.value } });
      showToast("User role updated", "success");
    })
  );
  root.querySelectorAll(".usr-clients").forEach((sel) =>
    sel.addEventListener("change", async () => {
      await apiFetch(`/api/users/${sel.dataset.uid}`, { method: "PATCH", body: { assigned_clients: sel.value } });
      showToast("Assigned clients updated", "success");
    })
  );
  root.querySelectorAll(".usr-active").forEach((sel) =>
    sel.addEventListener("change", async () => {
      await apiFetch(`/api/users/${sel.dataset.uid}`, { method: "PATCH", body: { is_active: Number(sel.value) } });
      showToast("User status updated", "success");
    })
  );
  root.querySelectorAll(".reset-pw-btn").forEach((btn) =>
    btn.addEventListener("click", () => {
      openModal(
        `Reset Password — ${btn.dataset.uname}`,
        `<form id="frm-reset-pw" class="form-grid">
          <div class="form-group full"><label>New Password (min 6 chars)</label><input name="password" type="password" minlength="6" required/></div>
          <div class="form-group full"><button class="btn btn-primary" type="submit">Update Password</button></div>
        </form>`
      );
      document.getElementById("frm-reset-pw").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = Object.fromEntries(new FormData(e.target).entries());
        await apiFetch(`/api/users/${btn.dataset.uid}`, { method: "PATCH", body: { password: fd.password } });
        closeModal();
        showToast("Password updated", "success");
      });
    })
  );
}

/* ==================== AUDIT TRAIL ==================== */
async function renderAuditTrail(root) {
  const data = await apiFetch("/api/audit-logs");
  root.innerHTML = `
    <div class="card">
      <div class="card-header"><h3 class="card-title">Governance &amp; Audit Trail</h3></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Timestamp</th><th>Actor</th><th>Role</th><th>Module</th><th>Action</th><th>Entity Ref</th><th>Details</th></tr></thead>
          <tbody>
            ${data.logs
              .map(
                (l) => `
              <tr>
                <td class="num">${escapeHtml(l.created_at)}</td>
                <td><strong>${escapeHtml(l.actor_name)}</strong></td>
                <td><span class="badge badge-neutral">${escapeHtml(l.actor_role)}</span></td>
                <td>${escapeHtml(l.module)}</td>
                <td><span class="badge badge-info">${escapeHtml(l.action)}</span></td>
                <td>${escapeHtml(l.entity_ref)}</td>
                <td>${escapeHtml(l.details)}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

/* ==================== MODALS & AI COPILOT ==================== */
function openModal(title, html, wide = false) {
  document.querySelector(".modal-card")?.classList.toggle("wide", Boolean(wide));
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = html;
  document.getElementById("modal-backdrop").classList.remove("hidden");
}
function closeModal() {
  document.querySelector(".modal-card")?.classList.remove("wide");
  document.getElementById("modal-backdrop").classList.add("hidden");
}

function openSectionHelpModal(viewKey) {
  const active = SECTION_HELP[viewKey] ? viewKey : "dashboard";
  openModal("Section Help & Card Calculation Guide", buildHelpModalHtml(active), true);
  const bodyEl = document.getElementById("modal-body");
  bodyEl.querySelectorAll(".help-sec-tab").forEach((btn) => {
    btn.addEventListener("click", () => openSectionHelpModal(btn.dataset.hsec));
  });
}

function clientOptionsHtml(selectedId = "") {
  return (state.options?.clients || [])
    .map((c) => `<option value="${c.id}" ${String(c.id) === String(selectedId) ? "selected" : ""}>${escapeHtml(c.client_code)}</option>`)
    .join("");
}

function openNewClientModal() {
  openModal(
    "Add New Client",
    `<form id="frm-client" class="form-grid">
      <div class="form-group"><label>Client Code</label><input name="client_code" placeholder="CLT-106" required/></div>
      <div class="form-group"><label>Client Name</label><input name="client_name" placeholder="NovaCare Health Group" required/></div>
      <div class="form-group"><label>Specialty</label><input name="specialty" value="Multi-Specialty"/></div>
      <div class="form-group"><label>Region</label><input name="region" value="Southwest"/></div>
      <div class="form-group"><label>Ops Manager</label><input name="ops_manager" value="${escapeHtml(state.actor)}"/></div>
      <div class="form-group"><label>Supervisor</label><input name="supervisor" value="${escapeHtml(state.actor)}"/></div>
      <div class="form-group"><label>Target 90+ %</label><input name="target_90_pct" type="number" step="0.1" value="5.0"/></div>
      <div class="form-group"><label>High Dollar Threshold ($)</label><input name="high_dollar_threshold" type="number" value="5000"/></div>
      <div class="form-group full"><button class="btn btn-primary" type="submit">Create Client</button></div>
    </form>`
  );
  document.getElementById("frm-client").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const created = await apiFetch("/api/clients", { method: "POST", body: fd });
    if (created?.id) state.compareClientId = created.id;
    closeModal();
    await loadFilterOptions();
    showToast("Client added to Client Master", "success");
    renderCurrentView();
  });
}

function openEditClientModal(c) {
  openModal(
    `Edit Client — ${c.client_code}`,
    `<form id="frm-edit-client" class="form-grid">
      <div class="form-group full"><label>Client Name</label><input name="client_name" value="${escapeHtml(c.client_name)}" required/></div>
      <div class="form-group"><label>Specialty</label><input name="specialty" value="${escapeHtml(c.specialty)}"/></div>
      <div class="form-group"><label>Region</label><input name="region" value="${escapeHtml(c.region)}"/></div>
      <div class="form-group"><label>Ops Manager</label><input name="ops_manager" value="${escapeHtml(c.ops_manager)}"/></div>
      <div class="form-group"><label>Supervisor</label><input name="supervisor" value="${escapeHtml(c.supervisor)}"/></div>
      <div class="form-group"><label>Target 90+ %</label><input name="target_90_pct" type="number" step="0.1" value="${c.target_90_pct}"/></div>
      <div class="form-group"><label>High Dollar Threshold ($)</label><input name="high_dollar_threshold" type="number" value="${c.high_dollar_threshold}"/></div>
      <div class="form-group full"><label>Status</label><select name="status"><option ${c.status === "Active" ? "selected" : ""}>Active</option><option ${c.status === "Onboarding" ? "selected" : ""}>Onboarding</option><option ${c.status === "Inactive" ? "selected" : ""}>Inactive</option></select></div>
      <div class="form-group full"><button class="btn btn-primary" type="submit">Save Changes</button></div>
    </form>`
  );
  document.getElementById("frm-edit-client").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    await apiFetch(`/api/clients/${c.id}`, { method: "PATCH", body: fd });
    closeModal();
    await loadFilterOptions();
    showToast("Client updated", "success");
    renderCurrentView();
  });
}

async function openNewUserModal() {
  if (!state.options) await loadFilterOptions();
  const clients = state.options?.clients || [];

  openModal(
    "Add New Portal User",
    `<form id="frm-user" class="form-grid">
      <div class="form-group"><label>Full Name</label><input name="full_name" placeholder="Jane Doe" required/></div>
      <div class="form-group"><label>Username</label><input name="username" placeholder="ar.jane" required/></div>
      <div class="form-group full"><label>Email</label><input name="email" type="email" placeholder="jane.doe@imagnumhealth.com" required/></div>
      <div class="form-group"><label>Role</label><select name="role"><option>AR Analyst</option><option>Supervisor</option><option>Operations Manager</option><option>Leadership</option><option>Administrator</option></select></div>
      <div class="form-group"><label>Temporary Password</label><input name="password" type="password" minlength="6" placeholder="Min 6 characters" required/></div>
      <div class="form-group full">
        <label>Assigned Clients</label>
        <input type="hidden" name="assigned_clients" id="usr-assigned-val" value="ALL"/>
        <div class="multi-dd" id="usr-client-dd">
          <button type="button" class="multi-dd-trigger" id="usr-client-trigger">
            <span id="usr-client-label">ALL — All Clients</span>
            <span>&#9662;</span>
          </button>
          <div class="multi-dd-menu hidden" id="usr-client-menu">
            <input type="text" class="multi-dd-search" id="usr-client-search" placeholder="Search clients..." />
            <label class="multi-dd-item">
              <input type="checkbox" value="ALL" class="usr-clt-chk" checked />
              <strong>ALL — All Clients</strong>
            </label>
            <div id="usr-client-list">
              ${clients
                .map(
                  (c) => `
                <label class="multi-dd-item" data-search="${escapeHtml((c.client_code + " " + c.client_name).toLowerCase())}">
                  <input type="checkbox" value="${escapeHtml(c.client_code)}" class="usr-clt-chk" />
                  <span>${escapeHtml(c.client_code)}</span>
                </label>`
                )
                .join("")}
            </div>
          </div>
        </div>
      </div>
      <div class="form-group full"><button class="btn btn-primary" type="submit">Create User</button></div>
    </form>`
  );

  const trigger = document.getElementById("usr-client-trigger");
  const menu = document.getElementById("usr-client-menu");
  const hiddenVal = document.getElementById("usr-assigned-val");
  const labelEl = document.getElementById("usr-client-label");
  const searchEl = document.getElementById("usr-client-search");

  trigger.addEventListener("click", () => menu.classList.toggle("hidden"));
  searchEl.addEventListener("input", () => {
    const q = searchEl.value.trim().toLowerCase();
    document.querySelectorAll("#usr-client-list .multi-dd-item").forEach((el) => {
      el.classList.toggle("hidden", Boolean(q && !el.dataset.search.includes(q)));
    });
  });

  document.querySelectorAll(".usr-clt-chk").forEach((chk) => {
    chk.addEventListener("change", () => {
      const allChk = document.querySelector('.usr-clt-chk[value="ALL"]');
      const others = Array.from(document.querySelectorAll('.usr-clt-chk:not([value="ALL"])'));
      if (chk.value === "ALL" && chk.checked) {
        others.forEach((o) => (o.checked = false));
      } else if (chk.value !== "ALL" && chk.checked) {
        allChk.checked = false;
      }
      const selected = others.filter((o) => o.checked).map((o) => o.value);
      if (!selected.length) {
        allChk.checked = true;
        hiddenVal.value = "ALL";
        labelEl.textContent = "ALL — All Clients";
      } else {
        hiddenVal.value = selected.join(",");
        labelEl.textContent = selected.length <= 3 ? selected.join(", ") : `${selected.length} clients selected`;
      }
    });
  });

  document.getElementById("frm-user").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const fd = Object.fromEntries(new FormData(e.target).entries());
      await apiFetch("/api/users", { method: "POST", body: fd });
      closeModal();
      await loadFilterOptions();
      showToast("User created successfully", "success");
      renderCurrentView();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

function openMoveToFindingModal(selectedClaims, onDone) {
  const totalBal = selectedClaims.reduce((s, c) => s + Number(c.claim_balance || 0), 0);
  const firstClaim = selectedClaims[0] || {};
  const payers = Array.from(new Set(selectedClaims.map((c) => c.payer).filter(Boolean)));
  const tlList = state.options?.team_leaders?.length ? state.options.team_leaders : [state.actor];

  openModal(
    `Move ${selectedClaims.length} Claim(s) to Finding Management`,
    `<form id="frm-move-finding" class="form-grid">
      <div class="form-group full" style="background:#f8fafc;border:1px solid #e2e8f0;padding:10px 12px;border-radius:8px;font-size:12px">
        <strong>Selected Claims (${selectedClaims.length}):</strong>
        <div style="margin-top:4px;color:#334155">${selectedClaims.map((c) => `${escapeHtml(c.claim_id)} (${fmtCurrency(c.claim_balance)})`).join(", ")}</div>
        <div style="margin-top:4px;color:#4f46e5"><strong>Combined AR Impact: ${fmtCurrency(totalBal)}</strong></div>
      </div>
      <div class="form-group"><label>Client</label><select name="client_id" required>${clientOptionsHtml(firstClaim.client_id || "")}</select></div>
      <div class="form-group"><label>Assign Team Leader</label>
        <select name="team_leader" required>
          ${tlList.map((tl) => `<option value="${escapeHtml(tl)}">${escapeHtml(tl)}</option>`).join("")}
        </select>
      </div>
      <div class="form-group full"><label>Finding / Issue Title</label><input name="title" value="${escapeHtml(`${payers.length === 1 ? payers[0] : "Multi-Payer"} Audit Issue (${selectedClaims.length} claims)`)}" required/></div>
      <div class="form-group"><label>Category</label>
        <select name="category">
          <option>Inventory Backlog</option><option>Authorization</option><option>Payer EDI</option>
          <option>Timely Filing</option><option>Clinical Appeal</option><option>Front-End Coding</option>
          <option>Coding / Modifiers</option><option>COB / Secondary</option>
        </select>
      </div>
      <div class="form-group"><label>Severity</label><select name="severity"><option>Critical</option><option selected>High</option><option>Medium</option></select></div>
      <div class="form-group full"><label>Issue Notes / Observations</label><textarea name="description" rows="2">Routed ${selectedClaims.length} claims ($${totalBal.toLocaleString()}) from workqueue for Team Leader resolution.</textarea></div>
      <div class="form-group full"><button class="btn btn-ai" type="submit">Move to Finding Management &amp; Assign Team Leader</button></div>
    </form>`,
    true
  );

  document.getElementById("frm-move-finding").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const res = await apiFetch("/api/findings/from-claims", {
      method: "POST",
      body: { ...fd, claim_ids: selectedClaims.map((c) => c.claim_id) },
    });
    closeModal();
    showToast(`Created ${res.finding_code} (${res.claim_count} claims) assigned to ${res.team_leader}`, "success");
    if (onDone) onDone();
  });
}

function openFindingClaimsModal(finding) {
  const rows = finding.linked_claims || [];
  openModal(
    `${finding.finding_code} — Linked Claims (${rows.length})`,
    `<div style="font-size:12.5px;margin-bottom:10px">
      <strong>Issue:</strong> ${escapeHtml(finding.title)} &bull; <strong>Team Leader:</strong> ${escapeHtml(finding.team_leader || finding.owner)} &bull; <strong>AR Impact:</strong> ${fmtCurrency(finding.ar_impact)}
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Visit/Claim #</th><th>MRN / Chart #</th><th>Payer</th><th>DOS</th><th>Age / Bucket</th><th>Balance</th><th>Status Code</th><th>TFL Status</th></tr></thead>
        <tbody>
          ${
            rows.length
              ? rows
                  .map(
                    (c) => `
              <tr>
                <td><strong>${escapeHtml(c.claim_id)}</strong></td>
                <td class="num">${escapeHtml(c.mrn_chart || "—")}</td>
                <td>${escapeHtml(c.payer)}</td>
                <td class="num">${escapeHtml(c.dos)}</td>
                <td class="num">${c.aging_days}d <span class="badge badge-neutral">${escapeHtml(c.aging_bucket)}</span></td>
                <td class="num"><strong>${fmtCurrency(c.claim_balance)}</strong></td>
                <td>${escapeHtml(c.status_code)}</td>
                <td>${escapeHtml(c.tfl_status || "Within TFL")}</td>
              </tr>`
                  )
                  .join("")
              : `<tr><td colspan="8" style="color:#64748b">Linked reference: ${escapeHtml(finding.claim_id || "None")}</td></tr>`
          }
        </tbody>
      </table>
    </div>`,
    true
  );
}

async function openFindingEmailModal(findingIds, initialStage = "auto", onDone = null) {
  const loadDraft = async (stageVal, trigDateVal = "") => {
    return apiFetch("/api/findings/generate-email", {
      method: "POST",
      body: {
        finding_ids: findingIds,
        reminder_stage: stageVal,
        triggered_date: trigDateVal,
        record_trigger: false,
      },
    });
  };

  let draft = await loadDraft(initialStage);
  openModal(
    `AI Email Generator (Copy & Paste to Email Box) — ${findingIds.length} Finding(s)`,
    `<div class="form-grid">
      <div class="form-group">
        <label>Reminder Stage (7-Day Weekly Cadence)</label>
        <select id="fnd-em-stage">
          <option value="initial" ${draft.stage === "initial" ? "selected" : ""}>Initial Email</option>
          <option value="1st" ${draft.stage === "1st" ? "selected" : ""}>1st Reminder (Week 1 / 7+ days)</option>
          <option value="2nd" ${draft.stage === "2nd" ? "selected" : ""}>2nd Reminder (Week 2 / 14+ days)</option>
          <option value="3rd" ${draft.stage === "3rd" ? "selected" : ""}>3rd Reminder (Week 3 / 21+ days)</option>
          <option value="gt3rd" ${draft.stage === "gt3rd" ? "selected" : ""}>&gt;3rd Reminder (Week 4+ Escalated)</option>
        </select>
      </div>
      <div class="form-group">
        <label>Email Triggered Date (Starts 7-Day Reminder Clock)</label>
        <input type="date" id="fnd-em-trigdate" value="${escapeHtml(draft.triggered_date || "")}"/>
      </div>
      <div class="form-group full">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <label>AI Generated Email Subject</label>
          <button type="button" class="btn btn-sm btn-outline" id="copy-em-subj">Copy Subject</button>
        </div>
        <input id="fnd-em-subject" value="${escapeHtml(draft.subject)}"/>
      </div>
      <div class="form-group full">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <label>AI Generated Email Body</label>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-sm btn-outline" id="copy-em-body">Copy Body</button>
            <button type="button" class="btn btn-sm btn-primary" id="copy-em-all">Copy Subject + Body</button>
          </div>
        </div>
        <textarea id="fnd-em-body" rows="11" style="font-family:ui-monospace,Consolas,monospace;font-size:12px">${escapeHtml(draft.body)}</textarea>
      </div>
      <div class="form-group full" style="background:#f8fafc;border:1px solid #e2e8f0;padding:8px 10px;border-radius:8px;font-size:12px;color:#475569">
        Note: Emails are NOT sent automatically. Copy &amp; paste the subject/body into your Outlook/Gmail box, then click <strong>Save Triggered Date &amp; Stage</strong> below to track your 1-week reminders.
      </div>
      <div class="form-group full">
        <button type="button" class="btn btn-ai" id="save-em-tracking">Save Triggered Date &amp; Reminder Stage</button>
      </div>
    </div>`,
    true
  );

  const stageSel = document.getElementById("fnd-em-stage");
  const dateInp = document.getElementById("fnd-em-trigdate");
  const subjInp = document.getElementById("fnd-em-subject");
  const bodyInp = document.getElementById("fnd-em-body");

  stageSel.addEventListener("change", async () => {
    const next = await loadDraft(stageSel.value, dateInp.value);
    subjInp.value = next.subject;
    bodyInp.value = next.body;
  });

  const copyText = async (txt, msg) => {
    try {
      await navigator.clipboard.writeText(txt);
      showToast(msg, "success");
    } catch {
      showToast("Copy from text box with Ctrl+C", "info");
    }
  };
  document.getElementById("copy-em-subj").addEventListener("click", () => copyText(subjInp.value, "Copied Email Subject"));
  document.getElementById("copy-em-body").addEventListener("click", () => copyText(bodyInp.value, "Copied Email Body"));
  document.getElementById("copy-em-all").addEventListener("click", () =>
    copyText(`Subject: ${subjInp.value}\n\n${bodyInp.value}`, "Copied Subject & Body to clipboard")
  );

  document.getElementById("save-em-tracking").addEventListener("click", async () => {
    const saved = await apiFetch("/api/findings/generate-email", {
      method: "POST",
      body: {
        finding_ids: findingIds,
        reminder_stage: stageSel.value,
        triggered_date: dateInp.value,
        subject: subjInp.value,
        email_body: bodyInp.value,
        record_trigger: true,
      },
    });
    closeModal();
    showToast(`Saved Triggered Date & logged in Email Escalations (${saved.escalation_code || "OK"})`, "success");
    if (onDone) onDone();
  });
}

function openNewFindingModal(prefill = {}) {
  const tlList = state.options?.team_leaders?.length ? state.options.team_leaders : [state.actor];
  openModal(
    "Create Finding",
    `<form id="frm-finding" class="form-grid">
      <div class="form-group"><label>Client</label><select name="client_id" required>${clientOptionsHtml(prefill.client_id || "")}</select></div>
      <div class="form-group"><label>Assign Team Leader</label>
        <select name="team_leader" required>
          ${tlList.map((tl) => `<option value="${escapeHtml(tl)}">${escapeHtml(tl)}</option>`).join("")}
        </select>
      </div>
      <div class="form-group full"><label>Finding Title</label><input name="title" value="${prefill.claim_id ? `AI Risk Audit: ${escapeHtml(prefill.claim_id)} (${escapeHtml(prefill.status_code || "")})` : ""}" required/></div>
      <div class="form-group"><label>Visit/Claim # (Optional)</label><input name="claim_id" value="${escapeHtml(prefill.claim_id || "")}"/></div>
      <div class="form-group"><label>AR Impact ($)</label><input name="ar_impact" type="number" step="0.01" value="${prefill.balance || 15000}"/></div>
      <div class="form-group"><label>Category</label><input name="category" value="Timely Filing"/></div>
      <div class="form-group"><label>Severity</label><select name="severity"><option>Critical</option><option>High</option><option>Medium</option></select></div>
      <div class="form-group full"><label>Description</label><textarea name="description" rows="2">${prefill.payer ? `Flagged for ${escapeHtml(prefill.payer)} 90+ AR follow-up.` : ""}</textarea></div>
      <div class="form-group full"><button class="btn btn-primary" type="submit">Save Finding</button></div>
    </form>`
  );
  document.getElementById("frm-finding").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    fd.ai_generated = Boolean(prefill.claim_id);
    await apiFetch("/api/findings", { method: "POST", body: fd });
    closeModal();
    showToast("Finding created", "success");
    renderCurrentView();
  });
}

function openNewRcaModal() {
  openModal(
    "Create Root Cause Analysis (RCA)",
    `<form id="frm-rca" class="form-grid">
      <div class="form-group"><label>Client</label><select name="client_id" required>${clientOptionsHtml()}</select></div>
      <div class="form-group"><label>Payer</label><input name="payer" value="UnitedHealthcare" required/></div>
      <div class="form-group full"><label>Root Cause Category</label><input name="root_cause_category" placeholder="Prior Auth Workflow Gap" required/></div>
      <div class="form-group full"><label>5-Why Summary</label><textarea name="why_summary" rows="2" required></textarea></div>
      <div class="form-group full"><label>Corrective Plan</label><textarea name="corrective_plan" rows="2" required></textarea></div>
      <div class="form-group full"><button class="btn btn-primary" type="submit">Save RCA</button></div>
    </form>`
  );
  document.getElementById("frm-rca").addEventListener("submit", async (e) => {
    e.preventDefault();
    await apiFetch("/api/rcas", { method: "POST", body: Object.fromEntries(new FormData(e.target).entries()) });
    closeModal();
    showToast("RCA logged", "success");
    renderCurrentView();
  });
}

function openNewActionModal() {
  openModal(
    "Create Action Item",
    `<form id="frm-action" class="form-grid">
      <div class="form-group full"><label>Client</label><select name="client_id" required>${clientOptionsHtml()}</select></div>
      <div class="form-group full"><label>Action Title</label><input name="title" required/></div>
      <div class="form-group"><label>Action Type</label><input name="action_type" value="Payer Escalation"/></div>
      <div class="form-group"><label>Priority</label><select name="priority"><option>Critical</option><option>High</option><option>Medium</option></select></div>
      <div class="form-group"><label>Owner</label><input name="owner" value="${escapeHtml(state.actor)}"/></div>
      <div class="form-group"><label>Due Date</label><input name="due_date" type="date" value="2026-12-18"/></div>
      <div class="form-group full"><label>Expected Recovery ($)</label><input name="expected_recovery" type="number" value="25000"/></div>
      <div class="form-group full"><button class="btn btn-primary" type="submit">Create Action</button></div>
    </form>`
  );
  document.getElementById("frm-action").addEventListener("submit", async (e) => {
    e.preventDefault();
    await apiFetch("/api/actions", { method: "POST", body: Object.fromEntries(new FormData(e.target).entries()) });
    closeModal();
    showToast("Action created", "success");
    renderCurrentView();
  });
}

function openNewRecoveryModal() {
  openModal(
    "Post Recovery Payment",
    `<form id="frm-rec" class="form-grid">
      <div class="form-group"><label>Client</label><select name="client_id" required>${clientOptionsHtml()}</select></div>
      <div class="form-group"><label>Payer</label><input name="payer" value="UnitedHealthcare" required/></div>
      <div class="form-group"><label>Collector</label><input name="collector" value="${escapeHtml(state.actor)}"/></div>
      <div class="form-group"><label>Channel</label><select name="recovery_channel"><option>Payer Appeal Won</option><option>Electronic Rebill</option><option>Payer Rep Escalation</option><option>Retro-Auth Approved</option></select></div>
      <div class="form-group"><label>Expected ($)</label><input name="expected_amount" type="number" step="0.01" value="12000"/></div>
      <div class="form-group"><label>Recovered ($)</label><input name="recovered_amount" type="number" step="0.01" value="11400" required/></div>
      <div class="form-group full"><button class="btn btn-success" type="submit">Post Recovery</button></div>
    </form>`
  );
  document.getElementById("frm-rec").addEventListener("submit", async (e) => {
    e.preventDefault();
    await apiFetch("/api/recoveries", { method: "POST", body: Object.fromEntries(new FormData(e.target).entries()) });
    closeModal();
    showToast("Recovery posted", "success");
    renderCurrentView();
  });
}

async function openAiEscalationModal(prefill = {}) {
  const draft = await apiFetch("/api/ai/draft-escalation", {
    method: "POST",
    body: {
      client_name: prefill.client_name || state.options?.clients?.[0]?.client_name || "Selected Client",
      payer: prefill.payer || "UnitedHealthcare",
      claim_id: prefill.claim_id || "",
      balance: prefill.balance || 15000,
      status_code: prefill.status_code || "CO-50 Med Necessity",
      tfl_days: prefill.tfl_days ?? 14,
      nearing_tfl: prefill.nearing_tfl ?? true,
      exceeding_tfl: prefill.exceeding_tfl ?? false,
    },
  });

  openModal(
    "\u2728 AI-Drafted Email Escalation",
    `<form id="frm-esc" class="form-grid">
      <div class="form-group"><label>Client</label><select name="client_id" required>${clientOptionsHtml(prefill.client_id || "")}</select></div>
      <div class="form-group"><label>Payer</label><input name="payer" value="${escapeHtml(prefill.payer || "UnitedHealthcare")}" required/></div>
      <div class="form-group"><label>Recipient Email</label><input name="recipient_email" value="provider.relations@payer-ops.example" required/></div>
      <div class="form-group"><label>Escalation Level</label><input name="escalation_level" value="${escapeHtml(draft.level)}"/></div>
      <div class="form-group"><label>Visit/Claim #</label><input name="claim_id" value="${escapeHtml(prefill.claim_id || "")}"/></div>
      <div class="form-group"><label>AR at Risk ($)</label><input name="ar_at_risk" type="number" step="0.01" value="${prefill.balance || 15000}"/></div>
      <div class="form-group full">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <label>Subject</label>
          <button type="button" class="btn btn-sm btn-outline" id="esc-cp-subj">Copy Subject</button>
        </div>
        <input name="subject" id="esc-subj-inp" value="${escapeHtml(draft.subject)}" required/>
      </div>
      <div class="form-group full">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <label>AI-Generated Email Body</label>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-sm btn-outline" id="esc-cp-body">Copy Body</button>
            <button type="button" class="btn btn-sm btn-primary" id="esc-cp-all">Copy Subject + Body</button>
          </div>
        </div>
        <textarea name="email_body" id="esc-body-inp" rows="7" required>${escapeHtml(draft.body)}</textarea>
      </div>
      <div class="form-group full"><button class="btn btn-ai" type="submit">Log to Email Escalations Repository</button></div>
    </form>`
  );
  const cpEsc = async (t, m) => {
    try { await navigator.clipboard.writeText(t); showToast(m, "success"); } catch { showToast("Copy with Ctrl+C", "info"); }
  };
  document.getElementById("esc-cp-subj")?.addEventListener("click", () => cpEsc(document.getElementById("esc-subj-inp").value, "Copied Subject"));
  document.getElementById("esc-cp-body")?.addEventListener("click", () => cpEsc(document.getElementById("esc-body-inp").value, "Copied Body"));
  document.getElementById("esc-cp-all")?.addEventListener("click", () => cpEsc(`Subject: ${document.getElementById("esc-subj-inp").value}\n\n${document.getElementById("esc-body-inp").value}`, "Copied Subject + Body"));
  document.getElementById("frm-esc").addEventListener("submit", async (e) => {
    e.preventDefault();
    await apiFetch("/api/escalations", { method: "POST", body: Object.fromEntries(new FormData(e.target).entries()) });
    closeModal();
    showToast("Escalation logged in repository", "success");
    if (state.currentView === "escalations") renderCurrentView();
  });
}

function formatAiAnswerHtml(text) {
  return escapeHtml(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code style=\"background:#e2e8f0;padding:1px 4px;border-radius:4px;font-size:11.5px\">$1</code>");
}

async function sendAiQuery(question) {
  const log = document.getElementById("ai-chat-log");
  const uMsg = document.createElement("div");
  uMsg.className = "ai-msg user";
  uMsg.textContent = question;
  log.appendChild(uMsg);
  const bMsg = document.createElement("div");
  bMsg.className = "ai-msg bot";
  bMsg.textContent = "Analyzing live Control Tower data...";
  log.appendChild(bMsg);
  log.scrollTop = log.scrollHeight;

  try {
    const res = await apiFetch("/api/ai/query", {
      method: "POST",
      body: { question, filters: state.filters },
    });
    const modMeta = res.suggested_module && VIEW_META[res.suggested_module];
    bMsg.innerHTML =
      `<div>${formatAiAnswerHtml(res.answer || "")}</div>` +
      (modMeta
        ? `<div style="margin-top:8px"><button type="button" class="btn btn-sm btn-outline ai-jump-btn" data-view="${escapeHtml(res.suggested_module)}">Open ${escapeHtml(modMeta[0])} &rarr;</button></div>`
        : "");
    bMsg.querySelector(".ai-jump-btn")?.addEventListener("click", () => {
      switchView(res.suggested_module);
    });
    log.scrollTop = log.scrollHeight;
  } catch (err) {
    bMsg.remove();
    showToast(err.message, "error");
  }
}

async function openPdfReport() {
  const q = buildQuery(state.filters);
  const hdrs = { "X-Role": state.role, "X-Actor": state.actor };
  if (state.token) hdrs["Authorization"] = `Bearer ${state.token}`;
  const res = await fetch(`/api/export/pdf-report${q}`, { headers: hdrs });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return showToast(err.error || "PDF report failed", "error");
  }
  const html = await res.text();
  const blob = new Blob([html], { type: "text/html;charset=utf-8" });
  window.open(URL.createObjectURL(blob), "_blank");
}

async function downloadExport(endpoint) {
  const q = buildQuery(state.filters);
  const hdrs = { "X-Role": state.role, "X-Actor": state.actor };
  if (state.token) hdrs["Authorization"] = `Bearer ${state.token}`;
  const res = await fetch(`${endpoint}${q}`, {
    headers: hdrs,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return showToast(err.error || "Export failed", "error");
  }
  const blob = await res.blob();
  const cd = res.headers.get("Content-Disposition") || "";
  const match = cd.match(/filename="([^"]+)"/);
  const filename = match ? match[1] : "export";
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
  showToast(`Downloaded ${filename}`, "success");
}

init();
