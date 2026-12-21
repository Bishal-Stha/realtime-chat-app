import { demoApi } from "./demoBackend.js";

const DEFAULT_API = "http://127.0.0.1:8000";
const EXPLICIT_API = Boolean(import.meta.env.VITE_API_URL);

export const API_BASE = (import.meta.env.VITE_API_URL || DEFAULT_API).replace(/\/+$/, "");
export const WS_BASE = (
  import.meta.env.VITE_WS_URL || API_BASE.replace(/^http/i, "ws")
).replace(/\/+$/, "");

function isLocalhost() {
  if (typeof window === "undefined") return true;
  const h = window.location.hostname;
  return h === "localhost" || h === "127.0.0.1";
}

let demoModeActive = !EXPLICIT_API && !isLocalhost();

export function isDemoMode() {
  return demoModeActive;
}

export function wsRoomUrl(roomId, token) {
  const params = new URLSearchParams({ token });
  return `${WS_BASE}/ws/rooms/${roomId}?${params.toString()}`;
}

async function apiFetch(path, { method = "GET", body, token } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (networkErr) {
    if (!EXPLICIT_API) {
      demoModeActive = true;
      throw Object.assign(new Error("DEMO_FALLBACK"), { isDemoFallback: true, cause: networkErr });
    }
    throw networkErr;
  }

  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const err = new Error(data?.detail || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function withFallback(liveFn, demoFn) {
  if (demoModeActive) {
    return demoFn();
  }
  try {
    return await liveFn();
  } catch (err) {
    if (err?.isDemoFallback) {
      return demoFn();
    }
    throw err;
  }
}

export function registerAccount({ email, displayName, password }) {
  return withFallback(
    () =>
      apiFetch("/auth/register", {
        method: "POST",
        body: { email, display_name: displayName, password },
      }),
    () => demoApi.registerAccount({ email, displayName, password })
  );
}

export function loginAccount({ email, password }) {
  return withFallback(
    () =>
      apiFetch("/auth/login", {
        method: "POST",
        body: { email, password },
      }),
    () => demoApi.loginAccount({ email, password })
  );
}

export function fetchMe(token) {
  if (token?.startsWith("demo:")) {
    demoModeActive = true;
  }
  return withFallback(() => apiFetch("/auth/me", { token }), () => demoApi.fetchMe(token));
}

export function fetchRooms(token) {
  return withFallback(() => apiFetch("/rooms", { token }), () => demoApi.fetchRooms(token));
}

export function createRoom(token, { name, topic }) {
  return withFallback(
    () =>
      apiFetch("/rooms", {
        method: "POST",
        token,
        body: { name, topic },
      }),
    () => demoApi.createRoom(token, { name, topic })
  );
}

export function joinRoom(token, roomId) {
  return withFallback(
    () =>
      apiFetch(`/rooms/${roomId}/join`, {
        method: "POST",
        token,
      }),
    () => demoApi.joinRoom(token, roomId)
  );
}

export function fetchMessages(token, roomId, { limit = 30, beforeId, afterId } = {}) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (beforeId !== undefined && beforeId !== null) {
    params.set("before_id", String(beforeId));
  }
  if (afterId !== undefined && afterId !== null) {
    params.set("after_id", String(afterId));
  }
  return withFallback(
    () => apiFetch(`/rooms/${roomId}/messages?${params.toString()}`, { token }),
    () => demoApi.fetchMessages(token, roomId, { limit, beforeId, afterId })
  );
}
