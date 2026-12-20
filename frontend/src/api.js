// All calls go to the same origin under /api (nginx or the Vite dev server proxies them).
// The session is an HttpOnly cookie, so the browser sends it automatically.

export const UNAUTHORIZED_EVENT = "cloudpulse:unauthorized";

async function request(path, options = {}) {
  let resp;
  try {
    resp = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new Error("Cannot reach the CloudPulse API. Is the backend running?");
  }
  let body = null;
  try {
    body = await resp.json();
  } catch {
    body = null;
  }
  if (!resp.ok) {
    // Session expired or account disabled while using the app -> AuthContext signs out.
    if (resp.status === 401 && !path.startsWith("/api/auth/")) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    }
    let detail = body && body.detail;
    if (Array.isArray(detail)) {
      // FastAPI validation errors: [{loc, msg}, ...]
      detail = detail.map((d) => d.msg.replace(/^Value error, /, "")).join("; ");
    }
    const err = new Error(detail || `Request failed (HTTP ${resp.status})`);
    err.status = resp.status;
    throw err;
  }
  return body;
}

const json = (method, data) => ({ method, body: JSON.stringify(data) });

export const api = {
  // auth
  me: () => request("/api/auth/me"),
  login: (email, password) => request("/api/auth/login", json("POST", { email, password })),
  signup: (full_name, email, password) =>
    request("/api/auth/signup", json("POST", { full_name, email, password })),
  logout: () => request("/api/auth/logout", { method: "POST" }),
  providers: () => request("/api/auth/providers"),
  forgotPassword: (email) => request("/api/auth/forgot-password", json("POST", { email })),
  resetPassword: (token, new_password) =>
    request("/api/auth/reset-password", json("POST", { token, new_password })),

  // my account
  settings: () => request("/api/me/settings"),
  updateSettings: (email_alerts, alert_min_severity) =>
    request("/api/me/settings", json("PUT", { email_alerts, alert_min_severity })),
  myNotifications: (limit = 20) => request(`/api/me/notifications?limit=${limit}`),
  sendTestEmail: () => request("/api/me/notifications/test", { method: "POST" }),
  updateProfile: (full_name) => request("/api/me/profile", json("PUT", { full_name })),
  changePassword: (current_password, new_password) =>
    request("/api/me/password", json("PUT", { current_password, new_password })),

  // my alert rules
  rules: () => request("/api/rules"),
  addRule: (rule) => request("/api/rules", json("POST", rule)),
  updateRule: (id, rule) => request(`/api/rules/${id}`, json("PUT", rule)),
  deleteRule: (id) => request(`/api/rules/${id}`, { method: "DELETE" }),

  // monitoring
  health: () => request("/api/health"),
  status: (host) => request(`/api/status${host ? `?host=${encodeURIComponent(host)}` : ""}`),
  history: (metric, minutes = 30, host) =>
    request(`/api/metrics/history?metric=${encodeURIComponent(metric)}&minutes=${minutes}` +
      (host ? `&host=${encodeURIComponent(host)}` : "")),
  alerts: (status = "all", limit = 20, host) =>
    request(`/api/alerts?status=${status}&limit=${limit}${host ? `&host=${encodeURIComponent(host)}` : ""}`),
  hosts: () => request("/api/hosts"),
  websites: () => request("/api/websites"),
  websiteHistory: (name, minutes = 60) =>
    request(`/api/websites/${encodeURIComponent(name)}/history?minutes=${minutes}`),
  thresholds: () => request("/api/thresholds"),
  updateThreshold: (metric, warning, critical) =>
    request(`/api/thresholds/${encodeURIComponent(metric)}`, json("PUT", { warning, critical })),

  // admin
  users: () => request("/api/admin/users"),
  updateUser: (id, changes) => request(`/api/admin/users/${id}`, json("PATCH", changes)),
  deleteUser: (id) => request(`/api/admin/users/${id}`, { method: "DELETE" }),
  audit: (limit = 100) => request(`/api/admin/audit?limit=${limit}`),
  system: () => request("/api/admin/system"),
  addHost: (name, address) => request("/api/admin/hosts", json("POST", { name, address })),
  addWebsite: (name, url) => request("/api/websites", json("POST", { name, url })),
  removeWebsite: (name) => request(`/api/websites/${encodeURIComponent(name)}`, { method: "DELETE" }),
  addServer: (name) => request("/api/servers", json("POST", { name })),
  newServerToken: (name) => request(`/api/servers/${encodeURIComponent(name)}/token`, { method: "POST" }),
  removeServer: (name) => request(`/api/servers/${encodeURIComponent(name)}`, { method: "DELETE" }),
  removeHost: (name) => request(`/api/admin/hosts/${encodeURIComponent(name)}`, { method: "DELETE" }),
};
