import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createRoom,
  fetchMe,
  fetchMessages,
  fetchRooms,
  isDemoMode,
  joinRoom,
  loginAccount,
  registerAccount,
  wsRoomUrl,
} from "./api.js";
import { DemoSocket } from "./demoBackend.js";

const TOKEN_STORAGE_KEY = "csit_chat_token";
const TYPING_EXPIRY_MS = 3000;
const TYPING_IDLE_STOP_MS = 1800;
const TYPING_THROTTLE_MS = 1100;
const MAX_BACKOFF_MS = 15000;

const DEMO_ACCOUNTS = [
  { label: "Alice (Demo)", email: "alice@example.com", password: "StudyDemo123!" },
  { label: "Bob (Demo)", email: "bob@example.com", password: "StudyDemo123!" },
];

function mergeMessages(existing, incoming) {
  const byId = new Map();
  for (const msg of existing) {
    byId.set(msg.id, msg);
  }
  for (const msg of incoming) {
    if (msg && typeof msg.id === "number") {
      byId.set(msg.id, msg);
    }
  }
  return Array.from(byId.values()).sort((a, b) => a.id - b.id);
}

function formatTime(isoString) {
  try {
    const dt = new Date(isoString);
    return dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

function initials(name) {
  const parts = String(name || "?")
    .trim()
    .split(/\s+/)
    .slice(0, 2);
  return parts.map((p) => p[0]?.toUpperCase() || "").join("") || "?";
}

export default function App() {
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_STORAGE_KEY) || "");
  const [user, setUser] = useState(null);
  const [authMode, setAuthMode] = useState("login");
  const [authForm, setAuthForm] = useState({ email: "", displayName: "", password: "" });
  const [authError, setAuthError] = useState("");
  const [authBusy, setAuthBusy] = useState(false);

  const [rooms, setRooms] = useState([]);
  const [activeRoomId, setActiveRoomId] = useState(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [newRoomName, setNewRoomName] = useState("");
  const [newRoomTopic, setNewRoomTopic] = useState("");
  const [roomError, setRoomError] = useState("");

  const [messages, setMessages] = useState([]);
  const [hasMore, setHasMore] = useState(false);
  const [nextBeforeId, setNextBeforeId] = useState(null);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [draft, setDraft] = useState("");
  const [sendError, setSendError] = useState("");

  const [onlineUsers, setOnlineUsers] = useState([]);
  const [typingUsers, setTypingUsers] = useState({}); // { userId: { name, expiresAt } }
  const [connStatus, setConnStatus] = useState("offline"); // "connected" | "reconnecting" | "offline"
  const [reconnectAttempt, setReconnectAttempt] = useState(0);

  const wsRef = useRef(null);
  const lastSeenIdRef = useRef(0);
  const reconnectTimerRef = useRef(null);
  const typingStopTimerRef = useRef(null);
  const lastTypingSentAtRef = useRef(0);
  const messagesEndRef = useRef(null);
  const shouldStickToBottomRef = useRef(true);

  const activeRoom = useMemo(
    () => rooms.find((r) => r.id === activeRoomId) || null,
    [rooms, activeRoomId]
  );

  // Save/clear token cleanly
  const applySession = useCallback((session) => {
    localStorage.setItem(TOKEN_STORAGE_KEY, session.access_token);
    setToken(session.access_token);
    setUser(session.user);
    setAuthError("");
  }, []);

  const logout = useCallback(() => {
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    if (reconnectTimerRef.current) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    setToken("");
    setUser(null);
    setRooms([]);
    setActiveRoomId(null);
    setMessages([]);
    setOnlineUsers([]);
    setTypingUsers({});
    setConnStatus("offline");
  }, []);

  // Validate saved token on load
  useEffect(() => {
    if (!token) {
      setUser(null);
      return;
    }
    let cancelled = false;
    fetchMe(token)
      .then((profile) => {
        if (!cancelled) setUser(profile);
      })
      .catch(() => {
        if (!cancelled) logout();
      });
    return () => {
      cancelled = true;
    };
  }, [token, logout]);

  const refreshRooms = useCallback(async () => {
    if (!token || !user) return;
    try {
      const list = await fetchRooms(token);
      setRooms(list);
      setActiveRoomId((prev) => {
        if (prev && list.some((r) => r.id === prev)) return prev;
        const firstMemberRoom = list.find((r) => r.is_member);
        return firstMemberRoom ? firstMemberRoom.id : list[0]?.id ?? null;
      });
    } catch (err) {
      if (err.status === 401) logout();
    }
  }, [token, user, logout]);

  useEffect(() => {
    refreshRooms();
  }, [refreshRooms]);

  // Periodically expire remote typing indicators (~3s expiry)
  useEffect(() => {
    const timer = setInterval(() => {
      const now = Date.now();
      setTypingUsers((prev) => {
        let changed = false;
        const next = {};
        for (const [uid, info] of Object.entries(prev)) {
          if (info.expiresAt > now) {
            next[uid] = info;
          } else {
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    }, 500);
    return () => clearInterval(timer);
  }, []);

  // Track lastSeenId for reconnect gap-fill
  useEffect(() => {
    if (messages.length > 0) {
      lastSeenIdRef.current = messages[messages.length - 1].id;
    }
    if (shouldStickToBottomRef.current) {
      messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages]);

  // Load initial history + manage WebSocket lifecycle with exponential backoff & gap-fill
  useEffect(() => {
    if (!token || !user || !activeRoomId) {
      setMessages([]);
      setOnlineUsers([]);
      setTypingUsers({});
      setConnStatus("offline");
      return;
    }

    const selected = rooms.find((r) => r.id === activeRoomId);
    if (!selected || !selected.is_member) {
      setMessages([]);
      setOnlineUsers([]);
      setTypingUsers({});
      setConnStatus("offline");
      return;
    }

    let disposed = false;
    let attempt = 0;
    lastSeenIdRef.current = 0;
    setMessages([]);
    setHasMore(false);
    setNextBeforeId(null);
    setOnlineUsers([]);
    setTypingUsers({});
    setSendError("");
    shouldStickToBottomRef.current = true;

    async function loadInitial() {
      setLoadingHistory(true);
      try {
        const page = await fetchMessages(token, activeRoomId, { limit: 30 });
        if (disposed) return;
        setMessages((prev) => mergeMessages(prev, page.messages));
        setHasMore(page.has_more);
        setNextBeforeId(page.next_before_id);
        if (page.messages.length > 0) {
          lastSeenIdRef.current = Math.max(
            lastSeenIdRef.current,
            page.messages[page.messages.length - 1].id
          );
        }
      } catch (err) {
        if (!disposed) setSendError(err.message);
      } finally {
        if (!disposed) setLoadingHistory(false);
      }
    }

    async function gapFillAfterReconnect() {
      const afterId = lastSeenIdRef.current;
      try {
        const page = await fetchMessages(token, activeRoomId, {
          limit: 100,
          afterId,
        });
        if (disposed || page.messages.length === 0) return;
        shouldStickToBottomRef.current = true;
        setMessages((prev) => mergeMessages(prev, page.messages));
      } catch {
        // Non-fatal: next reconnect will retry gap-fill.
      }
    }

    function clearReconnectTimer() {
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
    }

    function scheduleReconnect() {
      if (disposed) return;
      clearReconnectTimer();
      if (!navigator.onLine) {
        setConnStatus("offline");
        return;
      }
      attempt += 1;
      setReconnectAttempt(attempt);
      setConnStatus("reconnecting");
      const base = Math.min(1000 * 2 ** (attempt - 1), MAX_BACKOFF_MS);
      const jitter = Math.floor(Math.random() * 400);
      reconnectTimerRef.current = setTimeout(() => {
        connectSocket(true);
      }, base + jitter);
    }

    function connectSocket(isReconnect) {
      if (disposed) return;
      if (!navigator.onLine) {
        setConnStatus("offline");
        return;
      }
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      const socket = isDemoMode()
        ? new DemoSocket(activeRoomId, token)
        : new WebSocket(wsRoomUrl(activeRoomId, token));
      wsRef.current = socket;

      socket.onopen = () => {
        if (disposed) {
          socket.close();
          return;
        }
        attempt = 0;
        setReconnectAttempt(0);
        setConnStatus("connected");
        if (isReconnect) {
          gapFillAfterReconnect();
        }
      };

      socket.onmessage = (event) => {
        let data;
        try {
          data = JSON.parse(event.data);
        } catch {
          return;
        }

        if (data.type === "ping") {
          if (socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: "pong" }));
          }
          return;
        }

        if (data.type === "presence_snapshot" || data.type === "presence") {
          if (Array.isArray(data.online_users)) {
            setOnlineUsers(data.online_users);
            setRooms((prev) =>
              prev.map((room) =>
                room.id === activeRoomId
                  ? { ...room, online_count: data.online_users.length }
                  : room
              )
            );
          }
          return;
        }

        if (data.type === "typing") {
          if (data.user_id === user.id) return;
          setTypingUsers((prev) => {
            const next = { ...prev };
            if (data.is_typing) {
              next[data.user_id] = {
                name: data.display_name,
                expiresAt: Date.now() + TYPING_EXPIRY_MS,
              };
            } else {
              delete next[data.user_id];
            }
            return next;
          });
          return;
        }

        if (data.type === "message" && data.message) {
          // Clear typing state for sender when their message lands.
          setTypingUsers((prev) => {
            if (!prev[data.message.sender_id]) return prev;
            const next = { ...prev };
            delete next[data.message.sender_id];
            return next;
          });
          shouldStickToBottomRef.current = true;
          setMessages((prev) => mergeMessages(prev, [data.message]));
          return;
        }

        if (data.type === "error") {
          setSendError(data.detail || "Message rejected");
        }
      };

      socket.onclose = (ev) => {
        if (disposed) return;
        if (wsRef.current === socket) {
          wsRef.current = null;
        }
        // 1008 means auth or membership failed; do not spam reconnects.
        if (ev.code === 1008) {
          setConnStatus("offline");
          setSendError("WebSocket access denied for this room.");
          return;
        }
        scheduleReconnect();
      };

      socket.onerror = () => {
        // onclose handles backoff scheduling cleanly.
      };
    }

    function handleOnline() {
      if (disposed) return;
      if (!wsRef.current || wsRef.current.readyState === WebSocket.CLOSED) {
        setConnStatus("reconnecting");
        connectSocket(true);
      }
    }

    function handleOffline() {
      if (disposed) return;
      clearReconnectTimer();
      setConnStatus("offline");
    }

    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);

    loadInitial().then(() => {
      if (!disposed) {
        connectSocket(false);
      }
    });

    return () => {
      disposed = true;
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
      clearReconnectTimer();
      if (typingStopTimerRef.current) {
        clearTimeout(typingStopTimerRef.current);
        typingStopTimerRef.current = null;
      }
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [token, user, activeRoomId, activeRoom?.is_member]);

  async function handleAuthSubmit(e) {
    e.preventDefault();
    setAuthError("");
    setAuthBusy(true);
    try {
      const session =
        authMode === "login"
          ? await loginAccount({ email: authForm.email, password: authForm.password })
          : await registerAccount({
              email: authForm.email,
              displayName: authForm.displayName,
              password: authForm.password,
            });
      applySession(session);
      setAuthForm({ email: "", displayName: "", password: "" });
    } catch (err) {
      setAuthError(err.message);
    } finally {
      setAuthBusy(false);
    }
  }

  async function quickSignInDemo(account) {
    setAuthError("");
    setAuthBusy(true);
    try {
      const session = await loginAccount({ email: account.email, password: account.password });
      applySession(session);
      setAuthForm({ email: "", displayName: "", password: "" });
    } catch (err) {
      setAuthMode("login");
      setAuthForm({ email: account.email, displayName: "", password: account.password });
      setAuthError(err.message);
    } finally {
      setAuthBusy(false);
    }
  }

  async function handleCreateRoom(e) {
    e.preventDefault();
    if (!newRoomName.trim()) return;
    setRoomError("");
    try {
      const created = await createRoom(token, { name: newRoomName, topic: newRoomTopic });
      setRooms((prev) => [...prev, created]);
      setActiveRoomId(created.id);
      setNewRoomName("");
      setNewRoomTopic("");
      setSidebarOpen(false);
    } catch (err) {
      setRoomError(err.message);
    }
  }

  async function handleJoinRoom(roomId) {
    setRoomError("");
    try {
      const updated = await joinRoom(token, roomId);
      setRooms((prev) => prev.map((r) => (r.id === roomId ? updated : r)));
      setActiveRoomId(roomId);
      setSidebarOpen(false);
    } catch (err) {
      setRoomError(err.message);
    }
  }

  async function handleLoadOlder() {
    if (!nextBeforeId || loadingHistory || !activeRoomId) return;
    setLoadingHistory(true);
    shouldStickToBottomRef.current = false;
    try {
      const page = await fetchMessages(token, activeRoomId, {
        limit: 30,
        beforeId: nextBeforeId,
      });
      setMessages((prev) => mergeMessages(page.messages, prev));
      setHasMore(page.has_more);
      setNextBeforeId(page.next_before_id);
    } catch (err) {
      setSendError(err.message);
    } finally {
      setLoadingHistory(false);
    }
  }

  function sendTyping(isTyping) {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ type: "typing", is_typing: isTyping }));
  }

  function handleDraftChange(e) {
    const value = e.target.value;
    setDraft(value);
    setSendError("");

    const now = Date.now();
    if (value.trim() && now - lastTypingSentAtRef.current >= TYPING_THROTTLE_MS) {
      sendTyping(true);
      lastTypingSentAtRef.current = now;
    }

    if (typingStopTimerRef.current) {
      clearTimeout(typingStopTimerRef.current);
    }
    typingStopTimerRef.current = setTimeout(() => {
      sendTyping(false);
    }, TYPING_IDLE_STOP_MS);
  }

  function handleSendMessage(e) {
    e.preventDefault();
    const cleaned = draft.trim();
    if (!cleaned) return;
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      setSendError("Not connected yet. Reconnecting...");
      return;
    }
    ws.send(JSON.stringify({ type: "message", body: cleaned }));
    sendTyping(false);
    if (typingStopTimerRef.current) {
      clearTimeout(typingStopTimerRef.current);
      typingStopTimerRef.current = null;
    }
    lastTypingSentAtRef.current = 0;
    setDraft("");
    setSendError("");
  }

  const typingText = useMemo(() => {
    const names = Object.values(typingUsers).map((t) => t.name);
    if (names.length === 0) return "";
    if (names.length === 1) return `${names[0]} is typing...`;
    return `${names.slice(0, 2).join(", ")} are typing...`;
  }, [typingUsers]);

  if (!user) {
    return (
      <div className="auth-shell">
        <div className="auth-card">
          <div className="brand-row">
            <span className="brand-dot" aria-hidden="true" />
            <h1>CSIT Study-Group Chat</h1>
          </div>
          <p className="auth-subtitle">
            Real-time room chat with persisted history, presence, typing indicators, and
            reconnect gap-fill.
          </p>

          <div className="demo-box">
            <span className="demo-label">
              {isDemoMode()
                ? "Instant demo (local browser sync — no server setup needed)"
                : "Demo accounts (seeded backend)"}
            </span>
            <div className="demo-buttons">
              {DEMO_ACCOUNTS.map((acct) => (
                <button
                  key={acct.email}
                  type="button"
                  className="btn-secondary"
                  disabled={authBusy}
                  onClick={() => quickSignInDemo(acct)}
                >
                  Enter as {acct.label}
                </button>
              ))}
            </div>
          </div>

          <div className="tab-row" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={authMode === "login"}
              className={authMode === "login" ? "tab active" : "tab"}
              onClick={() => {
                setAuthMode("login");
                setAuthError("");
              }}
            >
              Sign in
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={authMode === "register"}
              className={authMode === "register" ? "tab active" : "tab"}
              onClick={() => {
                setAuthMode("register");
                setAuthError("");
              }}
            >
              Register
            </button>
          </div>

          <form onSubmit={handleAuthSubmit} className="auth-form">
            {authMode === "register" && (
              <label>
                Display name
                <input
                  type="text"
                  required
                  value={authForm.displayName}
                  onChange={(e) => setAuthForm({ ...authForm, displayName: e.target.value })}
                  placeholder="e.g. Priya (CSIT)"
                />
              </label>
            )}
            <label>
              Email
              <input
                type="email"
                required
                value={authForm.email}
                onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })}
                placeholder="alice@example.com"
              />
            </label>
            <label>
              Password
              <input
                type="password"
                required
                minLength={authMode === "register" ? 8 : 1}
                value={authForm.password}
                onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })}
                placeholder={authMode === "register" ? "At least 8 characters" : "Password"}
              />
            </label>
            {authError && <div className="error-banner">{authError}</div>}
            <button type="submit" className="btn-primary" disabled={authBusy}>
              {authBusy ? "Please wait..." : authMode === "login" ? "Sign in" : "Create account"}
            </button>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      {sidebarOpen && (
        <div
          className="sidebar-backdrop"
          onClick={() => setSidebarOpen(false)}
          aria-hidden="true"
        />
      )}

      <aside className={sidebarOpen ? "sidebar open" : "sidebar"}>
        <div className="sidebar-header">
          <div className="brand-row">
            <span className="brand-dot" aria-hidden="true" />
            <h2>Study Rooms</h2>
          </div>
          <button
            type="button"
            className="btn-icon mobile-only"
            onClick={() => setSidebarOpen(false)}
            aria-label="Close room list"
          >
            ✕
          </button>
        </div>

        <ul className="room-list">
          {rooms.map((room) => {
            const isActive = room.id === activeRoomId;
            return (
              <li key={room.id} className={isActive ? "room-item active" : "room-item"}>
                <button
                  type="button"
                  className="room-select"
                  onClick={() => {
                    setActiveRoomId(room.id);
                    setSidebarOpen(false);
                  }}
                >
                  <div className="room-title-row">
                    <span className="room-name">#{room.name}</span>
                    {room.online_count > 0 && (
                      <span className="online-pill" title="Users online now">
                        <span className="presence-dot online" />
                        {room.online_count}
                      </span>
                    )}
                  </div>
                  <span className="room-meta">
                    {room.is_member ? room.topic || "Study room" : "Not joined yet"}
                  </span>
                </button>
                {!room.is_member && (
                  <button
                    type="button"
                    className="btn-join"
                    onClick={() => handleJoinRoom(room.id)}
                  >
                    Join
                  </button>
                )}
              </li>
            );
          })}
        </ul>

        <form className="new-room-form" onSubmit={handleCreateRoom}>
          <h3>Create room</h3>
          <input
            type="text"
            placeholder="room-name (e.g. ai-lab)"
            value={newRoomName}
            onChange={(e) => setNewRoomName(e.target.value)}
            required
          />
          <input
            type="text"
            placeholder="Short topic (optional)"
            value={newRoomTopic}
            onChange={(e) => setNewRoomTopic(e.target.value)}
          />
          {roomError && <div className="error-text">{roomError}</div>}
          <button type="submit" className="btn-secondary full-width">
            + Create &amp; join
          </button>
        </form>

        <div className="sidebar-footer">
          <div className="user-chip">
            <span className="avatar-badge">{initials(user.display_name)}</span>
            <div className="user-info">
              <div className="user-name">{user.display_name}</div>
              <div className="user-email">{user.email}</div>
            </div>
          </div>
          <button type="button" className="btn-link" onClick={logout}>
            Sign out
          </button>
        </div>
      </aside>

      <main className="chat-pane">
        <header className="chat-header">
          <div className="header-left">
            <button
              type="button"
              className="btn-icon mobile-only"
              onClick={() => setSidebarOpen(true)}
              aria-label="Open room list"
            >
              ☰
            </button>
            <div>
              <h1>{activeRoom ? `#${activeRoom.name}` : "Select a room"}</h1>
              <p className="header-topic">
                {activeRoom?.topic || "Pick a study room to start chatting"}
              </p>
            </div>
          </div>

          <div className="online-strip" aria-label="Online users">
            {onlineUsers.map((person) => (
              <span key={person.user_id} className="online-user-chip">
                <span className="presence-dot online" />
                {person.display_name}
              </span>
            ))}
          </div>
        </header>

        <div className={`status-banner ${connStatus}`} role="status">
          <span className={`presence-dot ${connStatus}`} />
          {connStatus === "connected" && (
            <span>
              {isDemoMode()
                ? "Demo Mode (Browser Sync) — open a 2nd tab to test live multi-tab chat"
                : "Connected — live WebSocket updates active"}
            </span>
          )}
          {connStatus === "reconnecting" && (
            <span>
              Reconnecting... (attempt {reconnectAttempt}, will gap-fill missed messages)
            </span>
          )}
          {connStatus === "offline" && (
            <span>
              {activeRoom && !activeRoom.is_member
                ? "Join this room to connect and read history"
                : "Offline — waiting for connection"}
            </span>
          )}
        </div>

        {activeRoom && !activeRoom.is_member ? (
          <div className="empty-state">
            <h2>Join #{activeRoom.name}</h2>
            <p>Room history and live WebSocket messages require membership.</p>
            <button
              type="button"
              className="btn-primary"
              onClick={() => handleJoinRoom(activeRoom.id)}
            >
              Join room
            </button>
          </div>
        ) : (
          <>
            <section className="messages-scroll" aria-live="polite">
              {hasMore && (
                <div className="load-older-row">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={handleLoadOlder}
                    disabled={loadingHistory}
                  >
                    {loadingHistory ? "Loading..." : "Load older messages"}
                  </button>
                </div>
              )}

              {loadingHistory && messages.length === 0 && (
                <p className="muted-center">Loading messages...</p>
              )}

              {!loadingHistory && messages.length === 0 && (
                <p className="muted-center">No messages yet. Say hello to start the session!</p>
              )}

              {messages.map((msg) => {
                const mine = msg.sender_id === user.id;
                return (
                  <article key={msg.id} className={mine ? "msg-row mine" : "msg-row"}>
                    {!mine && (
                      <span className="avatar-badge msg-avatar" aria-hidden="true">
                        {initials(msg.sender_name)}
                      </span>
                    )}
                    <div className="msg-bubble">
                      <div className="msg-meta">
                        <strong>{mine ? "You" : msg.sender_name}</strong>
                        <span>{formatTime(msg.created_at_utc)}</span>
                      </div>
                      <p className="msg-body">{msg.body}</p>
                    </div>
                  </article>
                );
              })}
              <div ref={messagesEndRef} />
            </section>

            <div className="typing-bar" aria-live="polite">
              {typingText}
            </div>

            {sendError && <div className="error-banner inline-error">{sendError}</div>}

            <form className="composer" onSubmit={handleSendMessage}>
              <input
                type="text"
                placeholder={
                  connStatus === "connected"
                    ? "Write a study note or question..."
                    : "Reconnecting to room..."
                }
                value={draft}
                onChange={handleDraftChange}
                maxLength={2000}
                disabled={!activeRoom || !activeRoom.is_member}
              />
              <button
                type="submit"
                className="btn-primary"
                disabled={!draft.trim() || connStatus !== "connected"}
              >
                Send
              </button>
            </form>
          </>
        )}
      </main>
    </div>
  );
}
