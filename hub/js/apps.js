// Owner-only Native App Chats view, command polling, transcript viewer, and bounded cache.

import { api, AppChatCache } from './api.js';
import { appendMarkdown, clear, el, fmtAge } from './render.js';

const APP_LABELS = {
  codex: 'Codex',
  'agy-desktop': 'AGY Desktop',
  'agy-cli': 'AGY CLI',
  claude: 'Claude',
};

let activeAppChat = null;

async function waitForCommand(commandId, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 700));
    const res = await api(`host/commands/${encodeURIComponent(commandId)}`);
    const cmd = res?.command;
    if (!cmd) throw new Error('Command missing');
    if (cmd.state === 'succeeded') return cmd.result;
    if (cmd.state === 'failed') throw new Error(cmd.error || 'Host command failed');
  }
  throw new Error('Timed out waiting for host response');
}

async function runHostCommand(hostId, app, action, payload = {}) {
  const created = await api('host/commands', {
    method: 'POST',
    body: { host_id: hostId, app, action, payload },
  });
  const cmdId = created?.command?.command_id;
  if (!cmdId) throw new Error('Host command did not return an ID');
  return waitForCommand(cmdId);
}

function flattenHosts(appChatsRes) {
  const hosts = appChatsRes?.hosts || [];
  const items = [];
  const statuses = [];
  for (const h of hosts) {
    const data = h.data || {};
    const apps = data.apps || {};
    const stMap = data.status || {};
    for (const [appKey, st] of Object.entries(stMap)) {
      statuses.push({ host_id: h.host_id, app: appKey, ...st });
    }
    for (const [appKey, list] of Object.entries(apps)) {
      if (!Array.isArray(list)) continue;
      for (const entry of list) {
        items.push({ ...entry, app: entry.app || appKey, host_id: h.host_id, host_label: h.label || h.host_id });
      }
    }
  }
  items.sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
  return { items, statuses };
}

function renderTranscriptTurns(container, turns) {
  clear(container);
  if (!Array.isArray(turns) || !turns.length) {
    container.appendChild(el('p', { className: 'muted-xs', text: 'No transcript turns returned yet.' }));
    return;
  }
  for (const t of turns) {
    const role = String(t.role || t.sender || 'assistant').toLowerCase();
    const cls = role.includes('user') ? 'user' : (role.includes('tool') ? 'tool' : 'assistant');
    const node = el('div', { className: `app-turn ${cls}` }, el('span', { className: 'app-turn-role', text: role }));
    const text = String(t.text ?? t.content ?? t.body ?? '');
    if (cls === 'tool') {
      node.appendChild(document.createTextNode(text));
    } else {
      appendMarkdown(node, text);
    }
    container.appendChild(node);
  }
  container.scrollTop = container.scrollHeight;
}

async function openAppChatDialog(item) {
  activeAppChat = item;
  const dlg = document.getElementById('app-chat-dialog');
  document.getElementById('ac-title').textContent = item.title || item.id;
  document.getElementById('ac-meta').textContent = `${APP_LABELS[item.app] || item.app} · ${item.host_label} · ${item.project || item.cwd || item.id}`;
  document.getElementById('ac-status').textContent = item.status || 'idle';
  document.getElementById('ac-status').className = `status-tag status-${item.status || 'idle'}`;
  document.getElementById('ac-error').textContent = '';
  document.getElementById('ac-body').value = '';
  const cacheNote = document.getElementById('ac-cache-note');
  const transcriptEl = document.getElementById('ac-transcript');

  const cached = AppChatCache.get(item.host_id, item.app, item.id);
  if (cached?.turns) {
    renderTranscriptTurns(transcriptEl, cached.turns);
    cacheNote.textContent = `Cached ${fmtAge(cached.cachedAt)} · refreshing…`;
  } else {
    clear(transcriptEl);
    transcriptEl.appendChild(el('p', { className: 'muted-xs', text: 'Loading transcript from host…' }));
    cacheNote.textContent = '';
  }

  dlg.showModal();
  await refreshActiveTranscript();
}

async function refreshActiveTranscript() {
  if (!activeAppChat) return;
  const errEl = document.getElementById('ac-error');
  const cacheNote = document.getElementById('ac-cache-note');
  const transcriptEl = document.getElementById('ac-transcript');
  errEl.textContent = '';
  try {
    const result = await runHostCommand(activeAppChat.host_id, activeAppChat.app, 'read', {
      id: activeAppChat.id,
    });
    const turns = result?.turns || result?.messages || (Array.isArray(result) ? result : []);
    AppChatCache.set(activeAppChat.host_id, activeAppChat.app, activeAppChat.id, { turns });
    renderTranscriptTurns(transcriptEl, turns);
    cacheNote.textContent = 'Live';
  } catch (err) {
    errEl.textContent = err.message;
    cacheNote.textContent = 'Refresh failed';
  }
}

export function renderAppsView(ctx) {
  const { items, statuses } = flattenHosts(ctx.state.appChats);
  const badge = document.getElementById('nav-apps-badge');
  if (badge) badge.textContent = String(items.length);

  const strip = document.getElementById('apps-status-strip');
  if (strip) {
    clear(strip);
    for (const s of statuses) {
      strip.appendChild(
        el('span', {
          className: `mini-tag ${s.available ? 'ok' : 'warn'}`,
          title: s.error || '',
          text: `${s.host_id}/${APP_LABELS[s.app] || s.app}: ${s.available ? s.count : 'unavailable'}`,
        }),
      );
    }
  }

  const filterBar = document.getElementById('apps-filter-bar');
  if (filterBar) {
    for (const btn of filterBar.querySelectorAll('[data-app-filter]')) {
      const on = btn.dataset.appFilter === ctx.state.appFilter;
      btn.className = `btn small ${on ? 'primary' : 'ghost'}`;
    }
  }

  const grid = document.getElementById('apps-chat-list');
  clear(grid);
  const visible = ctx.state.appFilter === 'all' ? items : items.filter((i) => i.app === ctx.state.appFilter);
  if (!visible.length) {
    grid.appendChild(el('p', { className: 'muted', text: 'No native app chats synced for this filter.' }));
    return;
  }

  for (const item of visible) {
    grid.appendChild(
      el(
        'article',
        {
          className: `card app-chat-card${item.archived ? ' stale' : ''}`,
          onClick: () => openAppChatDialog(item),
        },
        el('div', { className: 'card-top' },
          el('div', {},
            el('h3', { text: item.title || item.id }),
            el('p', { className: 'muted-xs', text: `${APP_LABELS[item.app] || item.app} · ${item.host_label}` }),
          ),
          el('span', { className: `status-tag status-${item.status || 'idle'}`, text: item.status || 'idle' }),
        ),
        item.preview ? el('p', { className: 'muted-xs', text: item.preview }) : null,
        el('div', { className: 'catalog-tags' },
          item.project ? el('span', { className: 'mini-tag', text: item.project }) : null,
          item.model ? el('span', { className: 'mini-tag', text: item.model }) : null,
          item.updated_at ? el('span', { className: 'muted-xs', text: fmtAge(item.updated_at) }) : null,
        ),
      ),
    );
  }
}

export function openNewAppChatDialog(ctx) {
  const dlg = document.getElementById('new-app-chat-dialog');
  const hostSel = document.getElementById('nac-host');
  clear(hostSel);
  for (const h of ctx.state.hosts) {
    hostSel.appendChild(el('option', { value: h.host_id, text: `${h.label || h.host_id}${h.online ? '' : ' (offline)'}` }));
  }
  document.getElementById('nac-error').textContent = '';
  document.getElementById('nac-prompt').value = '';
  dlg.showModal();
}

export function bindAppsHandlers(ctx) {
  document.getElementById('apps-filter-bar')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-app-filter]');
    if (!btn) return;
    ctx.state.appFilter = btn.dataset.appFilter;
    renderAppsView(ctx);
  });

  document.getElementById('apps-refresh-btn')?.addEventListener('click', async () => {
    await ctx.refreshAppChats();
    const firstHost = ctx.state.hosts.find((h) => h.online) || ctx.state.hosts[0];
    if (firstHost) {
      await api('host/commands', {
        method: 'POST',
        body: { host_id: firstHost.host_id, app: 'codex', action: 'refresh', payload: {} },
      }).catch(() => {});
    }
    renderAppsView(ctx);
  });

  document.getElementById('apps-new-btn')?.addEventListener('click', () => openNewAppChatDialog(ctx));
  document.getElementById('nac-cancel')?.addEventListener('click', () => document.getElementById('new-app-chat-dialog').close());
  document.getElementById('nac-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = document.getElementById('nac-error');
    errEl.textContent = '';
    const host_id = document.getElementById('nac-host').value;
    const app = document.getElementById('nac-app').value;
    const project = document.getElementById('nac-project').value.trim();
    const model = document.getElementById('nac-model').value.trim();
    const prompt = document.getElementById('nac-prompt').value.trim();
    if (!host_id || !prompt) return;
    try {
      await runHostCommand(host_id, app, 'start', { prompt, project: project || undefined, model: model || undefined });
      document.getElementById('new-app-chat-dialog').close();
      await ctx.refreshAppChats();
      renderAppsView(ctx);
    } catch (err) {
      errEl.textContent = err.message;
    }
  });

  document.getElementById('ac-close')?.addEventListener('click', () => {
    activeAppChat = null;
    document.getElementById('app-chat-dialog').close();
  });
  document.getElementById('ac-refresh-btn')?.addEventListener('click', () => refreshActiveTranscript());
  document.getElementById('ac-stop-btn')?.addEventListener('click', async () => {
    if (!activeAppChat) return;
    const errEl = document.getElementById('ac-error');
    errEl.textContent = '';
    try {
      await runHostCommand(activeAppChat.host_id, activeAppChat.app, 'stop', { id: activeAppChat.id });
      await refreshActiveTranscript();
    } catch (err) {
      errEl.textContent = err.message;
    }
  });
  document.getElementById('ac-rename-btn')?.addEventListener('click', async () => {
    if (!activeAppChat) return;
    const next = window.prompt('New chat title:', activeAppChat.title || '');
    if (!next || !next.trim()) return;
    const errEl = document.getElementById('ac-error');
    errEl.textContent = '';
    try {
      await runHostCommand(activeAppChat.host_id, activeAppChat.app, 'rename', { id: activeAppChat.id, title: next.trim() });
      activeAppChat.title = next.trim();
      document.getElementById('ac-title').textContent = next.trim();
      await ctx.refreshAppChats();
      renderAppsView(ctx);
    } catch (err) {
      errEl.textContent = err.message;
    }
  });
  document.getElementById('ac-archive-btn')?.addEventListener('click', async () => {
    if (!activeAppChat) return;
    if (!window.confirm(`Archive native chat "${activeAppChat.title || activeAppChat.id}"?`)) return;
    const errEl = document.getElementById('ac-error');
    errEl.textContent = '';
    try {
      await runHostCommand(activeAppChat.host_id, activeAppChat.app, 'archive', { id: activeAppChat.id });
      AppChatCache.remove(activeAppChat.host_id, activeAppChat.app, activeAppChat.id);
      activeAppChat = null;
      document.getElementById('app-chat-dialog').close();
      await ctx.refreshAppChats();
      renderAppsView(ctx);
    } catch (err) {
      errEl.textContent = err.message;
    }
  });
  document.getElementById('ac-send-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!activeAppChat) return;
    const ta = document.getElementById('ac-body');
    const text = ta.value.trim();
    if (!text) return;
    const errEl = document.getElementById('ac-error');
    const sendBtn = document.getElementById('ac-send-btn');
    errEl.textContent = '';
    sendBtn.disabled = true;
    try {
      await runHostCommand(activeAppChat.host_id, activeAppChat.app, 'send', { id: activeAppChat.id, prompt: text });
      ta.value = '';
      await refreshActiveTranscript();
    } catch (err) {
      errEl.textContent = err.message;
    } finally {
      sendBtn.disabled = false;
    }
  });
}
