/** API & RBAC client for iMagnum 90+ AR Control Tower */

// Clear any legacy persistent token so copying URL to a new tab always requires login
try { localStorage.removeItem("ct_token"); } catch {}

export const state = {
  token: sessionStorage.getItem("ct_token") || "",
  role: "Administrator",
  actor: "Sriram Levan",
  permissions: [],
  filters: {},
  options: null,
  currentView: "dashboard",
  pqTab: "90+",
  topPayerTab: "ALL",
  selectedTopPayer: "",
  hideMovedFindings: false,
  findingFilterStage: "all",
  queueBucketTab: { no_touch: "ALL", high_dollar: "ALL" },
  sortState: {},
};

export function buildQuery(paramsObj = {}) {
  const sp = new URLSearchParams();
  Object.entries(paramsObj).forEach(([k, v]) => {
    if (v !== undefined && v !== null && String(v).trim() !== "") {
      sp.set(k, String(v).trim());
    }
  });
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export async function apiFetch(path, opts = {}) {
  const headers = {
    "X-Role": state.role,
    "X-Actor": state.actor,
    ...(opts.headers || {}),
  };
  if (state.token) {
    headers["Authorization"] = `Bearer ${state.token}`;
  }
  if (opts.body && typeof opts.body !== "string") {
    headers["Content-Type"] = "application/json";
    opts = { ...opts, body: JSON.stringify(opts.body) };
  }
  const res = await fetch(path, { ...opts, headers });
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function fmtCurrency(num) {
  const n = Number(num || 0);
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: n >= 10000 ? 0 : 2,
  }).format(n);
}

export function fmtCompactCurrency(num) {
  const n = Number(num || 0);
  if (Math.abs(n) >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
  if (Math.abs(n) >= 1_000) return `$${(n / 1_000).toFixed(1)}K`;
  return fmtCurrency(n);
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function hasPerm(perm) {
  return state.permissions.includes(perm);
}

export function showToast(msg, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}
