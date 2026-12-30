// Main bootstrap, state store, hash router, SSE live updates, and polling fallback.

import { api, connectEvents } from './api.js';
import { bindAgentsHandlers, renderAgentsStrip, renderAgentsView, renderLocksView, renderSearchView } from './agents.js';
import { bindAppsHandlers, renderAppsView } from './apps.js';
import { bindChatHandlers, renderChatFeed, renderChatList, renderInspector } from './chat.js';
import { bindProjectHandlers, renderProjectsView } from './projects.js';

const VIEWS = ['chat', 'projects', 'agents', 'apps', 'locks', 'search'];

const state = {
  view: 'chat',
  activeChatId: null,
  selectedProjectId: null,
  overview: {},
  agents: [],
  projects: [],
  hosts: [],
  chats: [],
  messages: [],
  chatJobs: [],
  telemetry: { workers: [], active_jobs: [], queued_by_agent: {} },
  appChats: { hosts: [] },
  locks: [],
  replyTo: null,
  appFilter: 'all',
  sseConnected: false,
};

let refreshTimer = null;
let sseHandle = null;

function showError(msg) {
  const banner = document.getElementById('global-error');
  if (!banner) return;
  if (!msg) {
    banner.hidden = true;
    banner.textContent = '';
    return;
  }
  banner.textContent = msg;
  banner.hidden = false;
}

function closeMobileDrawers() {
  document.getElementById('sidebar')?.classList.remove('open');
  document.getElementById('drawer-backdrop').hidden = true;
}

function openMobileSidebar() {
  document.getElementById('sidebar')?.classList.add('open');
  document.getElementById('drawer-backdrop').hidden = false;
}

function parseHash() {
  const raw = (location.hash || '#chat').slice(1);
  const [viewPart, queryPart] = raw.split('?');
  const view = VIEWS.includes(viewPart) ? viewPart : 'chat';
  const params = new URLSearchParams(queryPart || '');
  return { view, params };
}

function setView(view, { updateHash = true } = {}) {
  if (!VIEWS.includes(view)) view = 'chat';
  state.view = view;
  for (const name of VIEWS) {
    const sec = document.getElementById(`view-${name}`);
    if (sec) sec.hidden = name !== view;
  }
  for (const btn of document.querySelectorAll('.nav-row[data-view]')) {
    btn.classList.toggle('active', btn.dataset.view === view);
  }
  if (view !== 'chat') {
    document.getElementById('inspector').hidden = true;
  }
  if (updateHash) {
    let hash = `#${view}`;
    if (view === 'chat' && state.activeChatId) hash += `?chat=${encodeURIComponent(state.activeChatId)}`;
    if (view === 'projects' && state.selectedProjectId) hash += `?project=${encodeURIComponent(state.selectedProjectId)}`;
    history.replaceState(null, '', hash);
  }
  closeMobileDrawers();
  renderAll();
}

function updateAttentionButton() {
  const btn = document.getElementById('attention-btn');
  if (!btn) return;
  const count = (state.overview?.attention || []).length;
  btn.hidden = count === 0;
  btn.textContent = `${count} Attention`;
}

function updateNavBadges() {
  const projBadge = document.getElementById('nav-projects-badge');
  if (projBadge) projBadge.textContent = String(state.projects.filter((p) => !p.archived).length);
  const agentsBadge = document.getElementById('nav-agents-badge');
  if (agentsBadge) agentsBadge.textContent = String((state.telemetry?.workers || []).filter((w) => w.online).length);
  const appsBadge = document.getElementById('nav-apps-badge');
  if (appsBadge) {
    let appTotal = 0;
    for (const h of state.appChats?.hosts || []) {
      const apps = h?.data?.apps || {};
      for (const list of Object.values(apps)) {
        if (Array.isArray(list)) appTotal += list.length;
      }
    }
    appsBadge.textContent = String(appTotal);
  }
  const locksBadge = document.getElementById('nav-locks-badge');
  if (locksBadge) locksBadge.textContent = String((state.locks || []).length);
}

function renderAll({ background = false } = {}) {
  renderAgentsStrip(ctx);
  renderChatList(ctx);
  updateAttentionButton();
  updateNavBadges();
  const activeEl = document.activeElement;
  if (state.view === 'chat') {
    renderChatFeed(ctx);
    const editingInspector = background && activeEl && document.getElementById('inspector')?.contains(activeEl);
    if (!editingInspector) renderInspector(ctx);
  } else if (state.view === 'projects') {
    const editingProject = background && activeEl && document.getElementById('project-detail-pane')?.contains(activeEl);
    if (!editingProject) renderProjectsView(ctx);
  } else if (state.view === 'agents') {
    renderAgentsView(ctx);
  } else if (state.view === 'apps') {
    renderAppsView(ctx);
  } else if (state.view === 'locks') {
    renderLocksView(ctx);
  } else if (state.view === 'search') {
    renderSearchView(ctx);
  }
}

async function refreshHosts() {
  const res = await api('hosts');
  state.hosts = res?.hosts || [];
}

async function refreshAppChats() {
  const res = await api('host/app-chats');
  state.appChats = res || { hosts: [] };
}

async function refreshChatsOnly() {
  const res = await api('chats?limit=200');
  state.chats = res?.chats || [];
  renderChatList(ctx);
}

async function refreshLocks() {
  const activeProjects = state.projects.filter((p) => !p.archived);
  const results = await Promise.all(
    activeProjects.map((p) =>
      api(`projects/${encodeURIComponent(p.project_id)}/locks`)
        .then((r) => r?.locks || [])
        .catch(() => []),
    ),
  );
  state.locks = results.flat();
}

async function refreshActiveChat({ forceScroll = false, background = false } = {}) {
  if (!state.activeChatId) {
    state.messages = [];
    state.chatJobs = [];
    if (state.view === 'chat') renderChatFeed(ctx);
    return;
  }
  const cid = state.activeChatId;
  try {
    const [msgRes, jobRes] = await Promise.all([
      api(`chats/${encodeURIComponent(cid)}/messages?limit=250`),
      api(`jobs?chat_id=${encodeURIComponent(cid)}&limit=250`),
    ]);
    if (state.activeChatId !== cid) return;
    state.messages = msgRes?.messages || [];
    state.chatJobs = jobRes?.jobs || [];
    if (state.view === 'chat') {
      renderChatFeed(ctx, { forceScroll });
      const activeEl = document.activeElement;
      const editingInspector = background && activeEl && document.getElementById('inspector')?.contains(activeEl);
      if (!editingInspector) renderInspector(ctx);
    }
  } catch (err) {
    showError(`Failed to load chat: ${err.message}`);
  }
}

async function refreshAll({ background = false } = {}) {
  const showArchived = Boolean(document.getElementById('show-archived-projects')?.checked);
  try {
    const [ov, dir, proj, hosts, chats, tel, apps] = await Promise.all([
      api('overview'),
      api('directory?include_inactive=true'),
      api(`projects?include_archived=${showArchived ? 'true' : 'false'}`),
      api('hosts'),
      api('chats?limit=200'),
      api('telemetry'),
      api('host/app-chats'),
    ]);
    showError('');
    state.overview = ov || {};
    state.agents = dir?.agents || [];
    state.projects = proj?.projects || [];
    state.hosts = hosts?.hosts || [];
    state.chats = chats?.chats || [];
    state.telemetry = tel || { workers: [], active_jobs: [], queued_by_agent: {} };
    state.appChats = apps || { hosts: [] };
    if (state.activeChatId && !state.chats.some((c) => c.chat_id === state.activeChatId)) {
      state.activeChatId = null;
    }
    if (!state.activeChatId && state.chats.length && state.view === 'chat') {
      state.activeChatId = state.chats[0].chat_id;
    }
    await refreshLocks();
    if (state.activeChatId) {
      await refreshActiveChat({ background });
    }
    renderAll({ background });
  } catch (err) {
    if (err.status !== 401) {
      showError(`Sync error: ${err.message}`);
    }
  }
}

async function selectChat(chatId) {
  if (!chatId) return;
  state.activeChatId = chatId;
  state.replyTo = null;
  document.getElementById('composer-reply-bar').hidden = true;
  setView('chat');
  await refreshActiveChat({ forceScroll: true });
  const chat = state.chats.find((c) => c.chat_id === chatId);
  if (chat && (chat.unread_count || 0) > 0 && (chat.last_seq || 0) > 0) {
    api(`chats/${encodeURIComponent(chatId)}/read`, {
      method: 'POST',
      body: { seq: chat.last_seq },
    })
      .then(() => refreshChatsOnly())
      .catch(() => {});
  }
}

function scheduleRefresh(delayMs = 250) {
  if (refreshTimer) return;
  refreshTimer = setTimeout(async () => {
    refreshTimer = null;
    await refreshAll({ background: true });
  }, delayMs);
}

function updateLivePill() {
  const pill = document.getElementById('live-pill');
  if (!pill) return;
  if (state.sseConnected) {
    pill.textContent = '● Live';
    pill.className = 'live-status on';
  } else {
    pill.textContent = '○ Polling';
    pill.className = 'live-status off';
  }
}

const ctx = {
  state,
  showError,
  setView,
  selectChat,
  refreshAll,
  refreshActiveChat,
  refreshChatsOnly,
  refreshHosts,
  refreshAppChats,
  refreshLocks,
};

function bindShellHandlers() {
  for (const btn of document.querySelectorAll('.nav-row[data-view]')) {
    btn.addEventListener('click', () => setView(btn.dataset.view));
  }
  document.getElementById('menu-btn')?.addEventListener('click', openMobileSidebar);
  for (const btn of document.querySelectorAll('.js-open-menu')) {
    btn.addEventListener('click', openMobileSidebar);
  }
  document.getElementById('drawer-backdrop')?.addEventListener('click', closeMobileDrawers);
  document.getElementById('attention-btn')?.addEventListener('click', () => setView('agents'));
  document.getElementById('refresh-btn')?.addEventListener('click', () => refreshAll());
  document.getElementById('logout-btn')?.addEventListener('click', async () => {
    await api('auth/logout', { method: 'POST', body: {}, noReload: true }).catch(() => {});
    location.reload();
  });
  window.addEventListener('hashchange', () => {
    const { view, params } = parseHash();
    if (params.get('chat')) state.activeChatId = params.get('chat');
    if (params.get('project')) state.selectedProjectId = params.get('project');
    setView(view, { updateHash: false });
    if (view === 'chat' && state.activeChatId) refreshActiveChat({ forceScroll: true });
  });
}

async function boot() {
  bindShellHandlers();
  bindChatHandlers(ctx);
  bindProjectHandlers(ctx);
  bindAgentsHandlers(ctx);
  bindAppsHandlers(ctx);

  const { view, params } = parseHash();
  if (params.get('chat')) state.activeChatId = params.get('chat');
  if (params.get('project')) state.selectedProjectId = params.get('project');
  setView(view, { updateHash: false });

  await refreshAll();

  sseHandle = connectEvents({
    onStatus: (status) => {
      state.sseConnected = status === 'open';
      updateLivePill();
    },
    onEvent: (eventType, data) => {
      if (eventType === 'worker.heartbeat') {
        scheduleRefresh(1200);
        return;
      }
      if (eventType === 'message.posted' && data?.payload?.chat_id === state.activeChatId) {
        refreshActiveChat({ background: true });
        refreshChatsOnly();
        return;
      }
      scheduleRefresh(250);
    },
  });

  setInterval(() => {
    if (!state.sseConnected || state.view === 'agents') {
      refreshAll({ background: true });
    }
  }, 15000);

  window.addEventListener('beforeunload', () => {
    if (sseHandle) sseHandle.close();
  });
}

boot();
