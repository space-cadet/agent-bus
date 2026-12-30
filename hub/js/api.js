// Agent Hub v3 API client, SSE event stream, and bounded native app-chat cache.

const MUTATING = new Set(['POST', 'PATCH', 'PUT', 'DELETE']);
const SSE_EVENT_TYPES = [
  'message.posted',
  'chat.created',
  'chat.updated',
  'chat.deleted',
  'chat.context_reset',
  'project.registered',
  'project.updated',
  'project.removed',
  'job.queued',
  'job.updated',
  'job.cancelled',
  'worker.enrolled',
  'worker.heartbeat',
  'host.workspaces_synced',
  'host.app_chats_synced',
  'host.command_queued',
  'host.command_completed',
  'lock.claimed',
  'lock.released',
];

function errorMessageFromPayload(payload, status) {
  if (payload && typeof payload === 'object') {
    if (payload.error && typeof payload.error === 'object') {
      return payload.error.message || payload.error.code || `HTTP ${status}`;
    }
    if (typeof payload.error === 'string' && payload.error) {
      return payload.error;
    }
    if (typeof payload.detail === 'string' && payload.detail) {
      return payload.detail;
    }
  }
  return `HTTP ${status}`;
}

export async function api(path, options = {}) {
  const clean = String(path || '').replace(/^\/+/, '');
  const method = String(options.method || 'GET').toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (MUTATING.has(method)) {
    headers['X-Agent-Hub'] = '1';
  }
  let body = options.body;
  if (body !== undefined && body !== null && typeof body !== 'string' && !(body instanceof FormData)) {
    if (!headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    body = JSON.stringify(body);
  }
  const res = await fetch(`./api/v2/${clean}`, {
    method,
    headers,
    body,
    credentials: 'same-origin',
    signal: options.signal,
  });
  if (res.status === 401) {
    if (!options.noReload) {
      location.reload();
    }
    const err = new Error('Authentication required');
    err.status = 401;
    err.payload = {};
    throw err;
  }
  const ctype = res.headers.get('content-type') || '';
  const payload = ctype.includes('application/json')
    ? await res.json().catch(() => ({}))
    : await res.text().catch(() => '');
  if (!res.ok) {
    const err = new Error(errorMessageFromPayload(payload, res.status));
    err.status = res.status;
    err.payload = payload;
    throw err;
  }
  return payload;
}

export function connectEvents({ onEvent, onStatus } = {}) {
  if (typeof EventSource === 'undefined') {
    if (onStatus) onStatus('error');
    return { close() {} };
  }
  const es = new EventSource('./api/v2/events/stream', { withCredentials: true });
  const handle = (ev) => {
    let data = null;
    try {
      data = ev.data ? JSON.parse(ev.data) : null;
    } catch {
      data = null;
    }
    if (onEvent) onEvent(ev.type, data);
  };
  for (const name of SSE_EVENT_TYPES) {
    es.addEventListener(name, handle);
  }
  es.onmessage = handle;
  es.onopen = () => {
    if (onStatus) onStatus('open');
  };
  es.onerror = () => {
    if (onStatus) onStatus('error');
  };
  return {
    close() {
      es.close();
    },
  };
}

const CACHE_KEY = 'ah_app_chat_cache_v3';
const CACHE_MAX = 25;

function loadCacheMap() {
  try {
    const raw = localStorage.getItem(CACHE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function saveCacheMap(map) {
  try {
    const entries = Object.entries(map).sort((a, b) => (b[1]?.cachedAt || 0) - (a[1]?.cachedAt || 0));
    const trimmed = Object.fromEntries(entries.slice(0, CACHE_MAX));
    localStorage.setItem(CACHE_KEY, JSON.stringify(trimmed));
  } catch {
    // Ignore storage quota or private-mode errors.
  }
}

export const AppChatCache = {
  key(hostId, app, id) {
    return `${hostId || ''}\x00${app || ''}\x00${id || ''}`;
  },
  get(hostId, app, id) {
    const map = loadCacheMap();
    return map[this.key(hostId, app, id)] || null;
  },
  set(hostId, app, id, value) {
    const map = loadCacheMap();
    map[this.key(hostId, app, id)] = {
      ...value,
      cachedAt: Date.now() / 1000,
    };
    saveCacheMap(map);
  },
  remove(hostId, app, id) {
    const map = loadCacheMap();
    delete map[this.key(hostId, app, id)];
    saveCacheMap(map);
  },
};
