const DEFAULT_API = "http://127.0.0.1:8000";

export const API_BASE = (import.meta.env.VITE_API_URL || DEFAULT_API).replace(/\/+$/, "");

export function wsRoomUrl(roomId, token) {
  const wsBase = API_BASE.replace(/^http/i, "ws");
  const params = new URLSearchParams({ token });
  return `${wsBase}/ws/rooms/${roomId}?${params.toString()}`;
}

async function apiFetch(path, { method = "GET", body, token } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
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

export function registerAccount({ email, displayName, password }) {
  return apiFetch("/auth/register", {
    method: "POST",
    body: { email, display_name: displayName, password },
  });
}

export function loginAccount({ email, password }) {
  return apiFetch("/auth/login", {
    method: "POST",
    body: { email, password },
  });
}

export function fetchMe(token) {
  return apiFetch("/auth/me", { token });
}

export function fetchRooms(token) {
  return apiFetch("/rooms", { token });
}

export function createRoom(token, { name, topic }) {
  return apiFetch("/rooms", {
    method: "POST",
    token,
    body: { name, topic },
  });
}

export function joinRoom(token, roomId) {
  return apiFetch(`/rooms/${roomId}/join`, {
    method: "POST",
    token,
  });
}

export function fetchMessages(token, roomId, { limit = 30, beforeId, afterId } = {}) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (beforeId !== undefined && beforeId !== null) {
    params.set("before_id", String(beforeId));
  }
  if (afterId !== undefined && afterId !== null) {
    params.set("after_id", String(afterId));
  }
  return apiFetch(`/rooms/${roomId}/messages?${params.toString()}`, { token });
}
