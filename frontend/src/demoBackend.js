const STORAGE_KEY = "csit_chat_demo_state_v1";
const CHANNEL_NAME = "csit_chat_demo_sync_v1";

function nowIso() {
  return new Date().toISOString();
}

function createSeedState() {
  const t0 = Date.now() - 1000 * 60 * 45;
  const iso = (offsetMin) => new Date(t0 + offsetMin * 60 * 1000).toISOString();

  return {
    nextUserId: 3,
    nextRoomId: 4,
    nextMsgId: 7,
    users: [
      {
        id: 1,
        email: "alice@example.com",
        display_name: "Alice (CSIT)",
        password: "StudyDemo123!",
      },
      {
        id: 2,
        email: "bob@example.com",
        display_name: "Bob (CSIT)",
        password: "StudyDemo123!",
      },
    ],
    rooms: [
      {
        id: 1,
        name: "algorithms",
        topic: "DSA, graphs, dynamic programming & past-paper prep",
        memberIds: [1, 2],
      },
      {
        id: 2,
        name: "operating-systems",
        topic: "Scheduling, deadlocks, paging & virtual memory",
        memberIds: [1, 2],
      },
      {
        id: 3,
        name: "dbms-lab",
        topic: "SQL joins, normalization (1NF-3NF) & ACID transactions",
        memberIds: [1],
      },
    ],
    messages: [
      {
        id: 1,
        room_id: 1,
        sender_id: 1,
        sender_name: "Alice (CSIT)",
        body: "Welcome to #algorithms! Drop any graph or DP questions here before Friday's lab.",
        created_at_utc: iso(0),
      },
      {
        id: 2,
        room_id: 1,
        sender_id: 2,
        sender_name: "Bob (CSIT)",
        body: "Quick tip: Dijkstra fails on negative edge weights — use Bellman-Ford when edges can be negative.",
        created_at_utc: iso(4),
      },
      {
        id: 3,
        room_id: 1,
        sender_id: 1,
        sender_name: "Alice (CSIT)",
        body: "Also remember O((V + E) log V) with a binary heap!",
        created_at_utc: iso(7),
      },
      {
        id: 4,
        room_id: 2,
        sender_id: 2,
        sender_name: "Bob (CSIT)",
        body: "Anyone reviewing Banker's algorithm for deadlock avoidance tonight?",
        created_at_utc: iso(12),
      },
      {
        id: 5,
        room_id: 2,
        sender_id: 1,
        sender_name: "Alice (CSIT)",
        body: "Yes! Focusing on safe-state checks and Need = Max - Allocation.",
        created_at_utc: iso(16),
      },
      {
        id: 6,
        room_id: 3,
        sender_id: 1,
        sender_name: "Alice (CSIT)",
        body: "Uploaded our 3NF normalization checklist for the DBMS lab.",
        created_at_utc: iso(20),
      },
    ],
  };
}

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && Array.isArray(parsed.users) && Array.isArray(parsed.rooms)) {
        return parsed;
      }
    }
  } catch {
    // Fall back to fresh seed state
  }
  const seeded = createSeedState();
  saveState(seeded);
  return seeded;
}

function saveState(state) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Ignore storage quota errors
  }
}

function sanitizeUser(u) {
  return { id: u.id, email: u.email, display_name: u.display_name };
}

function userFromToken(state, token) {
  if (!token || !token.startsWith("demo:")) return null;
  const uid = Number(token.slice(5));
  return state.users.find((u) => u.id === uid) || null;
}

function formatRoom(room, userId, onlineIds = []) {
  return {
    id: room.id,
    name: room.name,
    topic: room.topic || "",
    is_member: room.memberIds.includes(userId),
    online_count: Math.max(1, onlineIds.length),
  };
}

export const demoApi = {
  registerAccount({ email, displayName, password }) {
    const state = loadState();
    const normEmail = email.trim().toLowerCase();
    if (!normEmail || !displayName.trim() || !password || password.length < 8) {
      const err = new Error("Provide a valid email, display name, and 8+ character password.");
      err.status = 422;
      throw err;
    }
    if (state.users.some((u) => u.email.toLowerCase() === normEmail)) {
      const err = new Error("An account with this email already exists.");
      err.status = 409;
      throw err;
    }
    const newUser = {
      id: state.nextUserId++,
      email: normEmail,
      display_name: displayName.trim(),
      password,
    };
    state.users.push(newUser);
    // Auto-join general rooms for smooth onboarding
    for (const r of state.rooms.slice(0, 2)) {
      if (!r.memberIds.includes(newUser.id)) r.memberIds.push(newUser.id);
    }
    saveState(state);
    return {
      access_token: `demo:${newUser.id}`,
      user: sanitizeUser(newUser),
    };
  },

  loginAccount({ email, password }) {
    const state = loadState();
    const normEmail = email.trim().toLowerCase();
    const found = state.users.find(
      (u) => u.email.toLowerCase() === normEmail && u.password === password
    );
    if (!found) {
      const err = new Error("Invalid email or password.");
      err.status = 401;
      throw err;
    }
    return {
      access_token: `demo:${found.id}`,
      user: sanitizeUser(found),
    };
  },

  fetchMe(token) {
    const state = loadState();
    const user = userFromToken(state, token);
    if (!user) {
      const err = new Error("Session expired.");
      err.status = 401;
      throw err;
    }
    return sanitizeUser(user);
  },

  fetchRooms(token) {
    const state = loadState();
    const user = userFromToken(state, token);
    if (!user) {
      const err = new Error("Not authenticated.");
      err.status = 401;
      throw err;
    }
    return state.rooms.map((r) => formatRoom(r, user.id, [user.id]));
  },

  createRoom(token, { name, topic }) {
    const state = loadState();
    const user = userFromToken(state, token);
    if (!user) {
      const err = new Error("Not authenticated.");
      err.status = 401;
      throw err;
    }
    const cleanName = name
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9-_]+/g, "-")
      .replace(/^-+|-+$/g, "");
    if (!cleanName) {
      const err = new Error("Room name must include letters or numbers.");
      err.status = 422;
      throw err;
    }
    if (state.rooms.some((r) => r.name === cleanName)) {
      const err = new Error(`Room #${cleanName} already exists.`);
      err.status = 409;
      throw err;
    }
    const room = {
      id: state.nextRoomId++,
      name: cleanName,
      topic: (topic || "").trim(),
      memberIds: [user.id],
    };
    state.rooms.push(room);
    saveState(state);
    return formatRoom(room, user.id, [user.id]);
  },

  joinRoom(token, roomId) {
    const state = loadState();
    const user = userFromToken(state, token);
    if (!user) {
      const err = new Error("Not authenticated.");
      err.status = 401;
      throw err;
    }
    const room = state.rooms.find((r) => r.id === roomId);
    if (!room) {
      const err = new Error("Room not found.");
      err.status = 404;
      throw err;
    }
    if (!room.memberIds.includes(user.id)) {
      room.memberIds.push(user.id);
      saveState(state);
    }
    return formatRoom(room, user.id, [user.id]);
  },

  fetchMessages(token, roomId, { limit = 30, beforeId, afterId } = {}) {
    const state = loadState();
    const user = userFromToken(state, token);
    if (!user) {
      const err = new Error("Not authenticated.");
      err.status = 401;
      throw err;
    }
    const room = state.rooms.find((r) => r.id === roomId);
    if (!room || !room.memberIds.includes(user.id)) {
      const err = new Error("Join the room to read its messages.");
      err.status = 403;
      throw err;
    }
    let list = state.messages.filter((m) => m.room_id === roomId);
    if (afterId !== undefined && afterId !== null) {
      list = list.filter((m) => m.id > afterId);
      return { messages: list.slice(0, limit), has_more: false, next_before_id: null };
    }
    if (beforeId !== undefined && beforeId !== null) {
      list = list.filter((m) => m.id < beforeId);
    }
    const sliceStart = Math.max(0, list.length - limit);
    const page = list.slice(sliceStart);
    return {
      messages: page,
      has_more: sliceStart > 0,
      next_before_id: page.length > 0 ? page[0].id : null,
    };
  },
};

export class DemoSocket {
  constructor(roomId, token) {
    this.roomId = roomId;
    this.token = token;
    this.readyState = 0; // CONNECTING
    this.onopen = null;
    this.onmessage = null;
    this.onclose = null;
    this.onerror = null;
    this._closed = false;

    const state = loadState();
    this.user = userFromToken(state, token);
    this._channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel(CHANNEL_NAME) : null;

    if (this._channel) {
      this._channel.onmessage = (ev) => {
        if (this._closed || !ev?.data) return;
        const payload = ev.data;
        if (payload.room_id !== this.roomId) return;
        this._emitMessage(payload);
      };
    }

    setTimeout(() => {
      if (this._closed) return;
      if (!this.user) {
        this.readyState = 3;
        this.onclose?.({ code: 1008 });
        return;
      }
      this.readyState = 1; // OPEN
      this.onopen?.({});
      this._emitMessage({
        type: "presence_snapshot",
        room_id: this.roomId,
        online_users: [{ user_id: this.user.id, display_name: this.user.display_name }],
      });
    }, 60);
  }

  _emitMessage(obj) {
    this.onmessage?.({ data: JSON.stringify(obj) });
  }

  send(raw) {
    if (this._closed || this.readyState !== 1 || !this.user) return;
    let data;
    try {
      data = JSON.parse(raw);
    } catch {
      return;
    }

    if (data.type === "typing") {
      const event = {
        type: "typing",
        room_id: this.roomId,
        user_id: this.user.id,
        display_name: this.user.display_name,
        is_typing: Boolean(data.is_typing),
      };
      this._channel?.postMessage(event);
      return;
    }

    if (data.type === "message") {
      const body = String(data.body || "").trim();
      if (!body) return;
      const state = loadState();
      const msg = {
        id: state.nextMsgId++,
        room_id: this.roomId,
        sender_id: this.user.id,
        sender_name: this.user.display_name,
        body,
        created_at_utc: nowIso(),
      };
      state.messages.push(msg);
      saveState(state);

      const event = { type: "message", room_id: this.roomId, message: msg };
      this._emitMessage(event);
      this._channel?.postMessage(event);
    }
  }

  close() {
    if (this._closed) return;
    this._closed = true;
    this.readyState = 3;
    try {
      this._channel?.close();
    } catch {
      // ignore
    }
  }
}
