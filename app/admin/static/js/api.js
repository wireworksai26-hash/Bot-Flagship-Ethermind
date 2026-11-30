const BASE = "/api/v1/admin";

export class ApiError extends Error {
  constructor(message, status, code, details) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export const auth = { csrf: null, expiresAt: null, role: "admin", onExpired: () => {} };

async function request(path, { method = "GET", body, params } = {}) {
  const url = new URL(BASE + path, window.location.origin);
  for (const [k, v] of Object.entries(params || {})) if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && auth.csrf) headers["X-CSRF-Token"] = auth.csrf;
  let res;
  try {
    res = await fetch(url, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, credentials: "same-origin" });
  } catch (_) {
    throw new ApiError("Tidak dapat terhubung ke server. Periksa koneksi Anda.", 0, "network");
  }
  let json = null;
  try { json = await res.json(); } catch (_) { /* respons non-JSON */ }
  if (!res.ok) {
    const e = json && json.error;
    if (res.status === 401 && !path.startsWith("/session")) auth.onExpired();
    throw new ApiError(e ? e.message : `Terjadi kesalahan (${res.status}).`, res.status, e ? e.code : "", e ? e.details : undefined);
  }
  return json;
}

export const get = (path, params) => request(path, { params });
export const post = (path, body) => request(path, { method: "POST", body: body === undefined ? {} : body });
export const put = (path, body) => request(path, { method: "PUT", body });
export const patch = (path, body) => request(path, { method: "PATCH", body });
export const del = (path) => request(path, { method: "DELETE" });

export async function checkSession() {
  const { data } = await request("/session");
  auth.csrf = data.authenticated ? data.csrf : null;
  auth.expiresAt = data.authenticated ? data.expires_at : null;
  auth.role = data.authenticated && data.role === "super" ? "super" : "admin";
  return data.authenticated;
}

export async function login(token) {
  const { data } = await request("/session", { method: "POST", body: { token } });
  auth.csrf = data.csrf;
  auth.expiresAt = data.expires_at;
  auth.role = data.role === "super" ? "super" : "admin";
}

export async function logout() {
  try { await request("/session", { method: "DELETE" }); } finally { auth.csrf = null; }
}
