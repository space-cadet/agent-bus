// Chat list, message feed with inline job controls, composer + @mention aliases, inspector, and new-chat dialog.

import { api } from './api.js';
import { appendMarkdown, clear, el, fmtTime } from './render.js';

const ACTIVE_JOB_STATES = new Set(['queued', 'deferred', 'claimed', 'running']);
const RETRYABLE_JOB_STATES = new Set(['failed', 'timed_out', 'cancelled', 'deferred', 'skipped']);

let mentionState = { open: false, start: 0, end: 0, items: [], index: 0 };

function findProject(state, projectId) {
  if (!projectId) return null;
  return state.projects.find((p) => p.project_id === projectId) || null;
}

function findChat(state, chatId) {
  if (!chatId) return null;
  return state.chats.find((c) => c.chat_id === chatId) || null;
}

function projectTitle(state, projectId) {
  if (!projectId) return 'Standalone';
  const proj = findProject(state, projectId);
  return proj ? proj.title : projectId;
}

export function renderChatList(ctx) {
  const { state } = ctx;
  const listEl = document.getElementById('chat-list');
  const filterVal = document.getElementById('project-filter')?.value || 'all';
  const query = (document.getElementById('sidebar-search')?.value || '').trim().toLowerCase();

  // Keep project filter options synced without losing selection.
  const filterSelect = document.getElementById('project-filter');
  if (filterSelect) {
    const prev = filterSelect.value || 'all';
    clear(filterSelect);
    filterSelect.appendChild(el('option', { value: 'all', text: 'All chats' }));
    filterSelect.appendChild(el('option', { value: '__standalone__', text: 'Standalone' }));
    for (const p of state.projects) {
      filterSelect.appendChild(el('option', { value: p.project_id, text: p.title }));
    }
    if ([...filterSelect.options].some((o) => o.value === prev)) {
      filterSelect.value = prev;
    }
  }

  const filtered = state.chats.filter((c) => {
    if (filterVal === '__standalone__' && c.project_id) return false;
    if (filterVal !== 'all' && filterVal !== '__standalone__' && c.project_id !== filterVal) return false;
    if (query) {
      const hay = `${c.title || ''} ${c.slug || ''} ${c.project_id || 'standalone'} ${(c.effective_members || []).join(' ')}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const badge = document.getElementById('nav-chats-badge');
  if (badge) {
    const unread = state.chats.reduce((acc, c) => acc + (Number(c.unread_count) || 0), 0);
    badge.textContent = unread > 0 ? `${state.chats.length} (${unread})` : String(state.chats.length);
  }

  clear(listEl);
  if (!filtered.length) {
    listEl.appendChild(el('p', { className: 'muted-xs', text: 'No matching conversations.' }));
    return;
  }

  for (const chat of filtered) {
    const isActive = chat.chat_id === state.activeChatId;
    const unread = Number(chat.unread_count) || 0;
    const memberCount = (chat.effective_members || []).length;
    const item = el(
      'button',
      {
        type: 'button',
        className: `conv-item${isActive ? ' active' : ''}`,
        onClick: () => ctx.selectChat(chat.chat_id),
      },
      el(
        'div',
        { className: 'conv-top' },
        el('span', { className: 'conv-title', text: `${chat.pinned ? '📌 ' : ''}${chat.title || chat.slug || chat.chat_id}` }),
        el('span', { className: 'conv-time', text: fmtTime(chat.last_message_at || chat.updated_at) }),
      ),
      el(
        'div',
        { className: 'conv-meta' },
        el('span', {
          className: chat.project_id ? 'proj-badge' : 'standalone-pill',
          text: projectTitle(state, chat.project_id),
        }),
        el(
          'span',
          { className: 'conv-badges' },
          chat.autonomy !== 'auto' ? el('span', { className: 'msg-count', text: chat.autonomy }) : null,
          el('span', { className: 'msg-count', text: `${memberCount}m · #${chat.last_seq || 0}` }),
          unread > 0 ? el('span', { className: 'unread-badge', text: String(unread) }) : null,
        ),
      ),
    );
    listEl.appendChild(item);
  }
}

export function syncComposerRecipients(ctx) {
  const toEl = document.getElementById('comp-to');
  if (!toEl) return;
  const chat = findChat(ctx.state, ctx.state.activeChatId);
  const prev = toEl.value;
  clear(toEl);
  toEl.appendChild(el('option', { value: 'all', text: chat && !chat.human_broadcast ? 'all (no broadcast)' : 'All room members' }));
  const members = chat ? [...(chat.effective_members || [])] : [];
  for (const aid of members) {
    toEl.appendChild(el('option', { value: aid, text: `@${aid}` }));
  }
  if (prev && [...toEl.options].some((o) => o.value === prev)) {
    toEl.value = prev;
  } else {
    toEl.value = 'all';
  }
}

function renderJobChips(ctx, jobs) {
  if (!jobs || !jobs.length) return null;
  const row = el('div', { className: 'job-chips-row' });
  for (const job of jobs) {
    const st = String(job.state || 'queued');
    const bits = [`@${job.agent_id}`, st];
    if (job.progress_note && ACTIVE_JOB_STATES.has(st)) {
      bits.push(job.progress_note);
    } else if (job.error_code && (st === 'failed' || st === 'timed_out' || st === 'deferred')) {
      bits.push(job.error_code);
    }
    const chip = el('span', {
      className: `job-chip ${st}`,
      title: job.error_message || job.cancel_reason || `Attempt ${job.attempt || 0}/${job.max_attempts || 3}`,
    }, document.createTextNode(bits.join(' · ')));

    if (ACTIVE_JOB_STATES.has(st)) {
      chip.appendChild(el('button', {
        type: 'button',
        className: 'job-action-btn',
        text: 'Cancel',
        onClick: async (e) => {
          e.stopPropagation();
          try {
            await api(`jobs/${encodeURIComponent(job.job_id)}/cancel`, {
              method: 'POST',
              body: { reason: 'Cancelled from Web Hub' },
            });
            await ctx.refreshActiveChat();
          } catch (err) {
            ctx.showError(`Cancel failed: ${err.message}`);
          }
        },
      }));
    }
    if (RETRYABLE_JOB_STATES.has(st)) {
      chip.appendChild(el('button', {
        type: 'button',
        className: 'job-action-btn',
        text: 'Retry',
        onClick: async (e) => {
          e.stopPropagation();
          try {
            await api(`jobs/${encodeURIComponent(job.job_id)}/retry`, {
              method: 'POST',
            });
            await ctx.refreshActiveChat();
          } catch (err) {
            ctx.showError(`Retry failed: ${err.message}`);
          }
        },
      }));
    }
    row.appendChild(chip);
  }
  return row;
}

export function renderChatFeed(ctx, { forceScroll = false } = {}) {
  const { state } = ctx;
  const chat = findChat(state, state.activeChatId);
  const titleEl = document.getElementById('chat-title');
  const projPill = document.getElementById('chat-project-pill');
  const standalonePill = document.getElementById('chat-standalone-pill');
  const subEl = document.getElementById('chat-subtitle');
  const bannerEl = document.getElementById('workspace-banner');
  const feedEl = document.getElementById('message-feed');
  const scrollBtn = document.getElementById('scroll-bottom-btn');
  const sendBtn = document.getElementById('comp-send-btn');

  if (!chat) {
    titleEl.textContent = 'Select a conversation';
    projPill.hidden = true;
    standalonePill.hidden = true;
    subEl.textContent = 'Pick a chat on the left or create a new one.';
    bannerEl.hidden = true;
    sendBtn.disabled = true;
    clear(feedEl);
    feedEl.appendChild(
      el(
        'div',
        { className: 'empty-chat' },
        el('h2', { text: 'No chat selected' }),
        el('p', { className: 'muted', text: 'Select a conversation from the sidebar or click + to start one.' }),
      ),
    );
    return;
  }

  sendBtn.disabled = false;
  titleEl.textContent = chat.title || chat.slug || chat.chat_id;
  if (chat.project_id) {
    const proj = findProject(state, chat.project_id);
    projPill.textContent = proj ? proj.title : chat.project_id;
    projPill.hidden = false;
    standalonePill.hidden = true;
    if (proj && proj.kind === 'workspace' && !proj.available) {
      bannerEl.textContent = proj.host_online
        ? `Workspace "${proj.title}" is currently unavailable on host ${proj.host_id || ''}.`
        : `Host "${proj.host_id || 'unknown'}" is offline — workspace access is clamped to chat_only.`;
      bannerEl.hidden = false;
    } else {
      bannerEl.hidden = true;
    }
  } else {
    projPill.hidden = true;
    standalonePill.hidden = false;
    bannerEl.hidden = true;
  }

  const members = chat.effective_members || [];
  subEl.textContent =
    `${members.length ? members.map((m) => `@${m}`).join(', ') : 'No agents in room'} · ` +
    `mode: ${chat.membership_mode} · autonomy: ${chat.autonomy} · max hops: ${chat.max_a2a_hops}`;

  syncComposerRecipients(ctx);

  const wasNearBottom = feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 120;
  const jobsByMsg = new Map();
  for (const j of state.chatJobs || []) {
    if (!j.message_id) continue;
    if (!jobsByMsg.has(j.message_id)) jobsByMsg.set(j.message_id, []);
    jobsByMsg.get(j.message_id).push(j);
  }
  const msgById = new Map((state.messages || []).map((m) => [m.message_id, m]));

  clear(feedEl);
  if (!state.messages || !state.messages.length) {
    feedEl.appendChild(
      el(
        'div',
        { className: 'empty-chat' },
        el('h2', { text: 'Start the conversation' }),
        el('p', { className: 'muted', text: 'Send a message below and mention @agent to dispatch workers.' }),
      ),
    );
    scrollBtn.hidden = true;
    return;
  }

  for (const msg of state.messages) {
    if (msg.kind === 'system_event') {
      const card = el(
        'div',
        { className: 'system-event-card', dataset: { messageId: msg.message_id } },
        el('strong', { text: msg.subject ? `${msg.subject}: ` : 'System: ' }),
        document.createTextNode(msg.body || ''),
        el('span', { className: 'muted-xs', text: ` · ${fmtTime(msg.created_at)}` }),
      );
      feedEl.appendChild(card);
      continue;
    }

    const mine = msg.sender_id === 'deepak';
    const meta = el(
      'div',
      { className: 'msg-meta' },
      el('span', { className: 'msg-author', text: mine ? 'You' : `@${msg.sender_id}` }),
      el('span', { className: `msg-kind ${msg.kind || 'chat'}`, text: msg.kind || 'chat' }),
      msg.recipients && msg.recipients.length
        ? el('span', { text: `→ ${msg.recipients.map((r) => (r === 'all' ? 'all' : `@${r}`)).join(', ')}` })
        : null,
      el('span', { text: `#${msg.seq}` }),
    );

    const bubble = el('div', { className: 'msg-bubble' }, meta);
    if (msg.reply_to_message_id) {
      const target = msgById.get(msg.reply_to_message_id);
      const snippet = target
        ? `Replying to @${target.sender_id} #${target.seq}: ${(target.body || '').slice(0, 72)}`
        : 'Replying to earlier message';
      bubble.appendChild(el('div', { className: 'reply-snippet', text: snippet }));
    }
    if (msg.subject) {
      bubble.appendChild(el('div', { className: 'msg-subject', text: msg.subject }));
    }
    const bodyEl = el('div', { className: 'msg-body' });
    appendMarkdown(bodyEl, msg.body || '');
    bubble.appendChild(bodyEl);
    if (msg.refs && msg.refs.length) {
      bubble.appendChild(el('div', { className: 'msg-refs', text: `Refs: ${msg.refs.join(', ')}` }));
    }

    const foot = el(
      'div',
      { className: 'msg-foot' },
      el('span', { text: fmtTime(msg.created_at) }),
      el('button', {
        type: 'button',
        className: 'msg-reply-btn',
        text: 'Reply',
        onClick: () => setReplyTarget(ctx, msg),
      }),
    );

    const row = el(
      'div',
      { className: `msg-row${mine ? ' mine' : ''}`, dataset: { messageId: msg.message_id } },
      bubble,
      renderJobChips(ctx, jobsByMsg.get(msg.message_id)),
      foot,
    );
    feedEl.appendChild(row);
  }

  if (forceScroll || wasNearBottom) {
    feedEl.scrollTop = feedEl.scrollHeight;
    scrollBtn.hidden = true;
  } else {
    scrollBtn.hidden = false;
  }
}

function setReplyTarget(ctx, msg) {
  ctx.state.replyTo = msg ? { message_id: msg.message_id, sender_id: msg.sender_id, seq: msg.seq, preview: (msg.body || '').slice(0, 64) } : null;
  const bar = document.getElementById('composer-reply-bar');
  const txt = document.getElementById('composer-reply-text');
  if (!ctx.state.replyTo) {
    bar.hidden = true;
    txt.textContent = '';
    return;
  }
  txt.textContent = `Replying to @${ctx.state.replyTo.sender_id} #${ctx.state.replyTo.seq}: ${ctx.state.replyTo.preview}`;
  bar.hidden = false;
  document.getElementById('comp-body')?.focus();
}

export function renderInspector(ctx) {
  const insp = document.getElementById('inspector');
  const body = document.getElementById('inspector-body');
  if (!insp || insp.hidden) return;
  const chat = findChat(ctx.state, ctx.state.activeChatId);
  clear(body);
  if (!chat) {
    body.appendChild(el('p', { className: 'muted-xs', text: 'Select a chat to inspect settings.' }));
    return;
  }

  const nonHumanAgents = ctx.state.agents.filter((a) => a.kind !== 'human');
  const titleInput = el('input', { type: 'text', className: 'insp-text-input', value: chat.title || '' });
  const projSelect = el('select', {}, el('option', { value: '', text: 'Standalone (no project)' }));
  for (const p of ctx.state.projects) {
    projSelect.appendChild(el('option', { value: p.project_id, text: p.title }));
  }
  projSelect.value = chat.project_id || '';

  const modeSelect = el(
    'select',
    {},
    el('option', { value: 'inherit', text: 'inherit (project team)' }),
    el('option', { value: 'custom', text: 'custom participants' }),
    el('option', { value: 'all', text: 'all active agents' }),
  );
  modeSelect.value = chat.membership_mode || 'custom';

  const autonomySelect = el(
    'select',
    {},
    el('option', { value: 'auto', text: 'auto' }),
    el('option', { value: 'ask', text: 'ask' }),
    el('option', { value: 'manual', text: 'manual' }),
  );
  autonomySelect.value = chat.autonomy || 'auto';

  const statusSelect = el(
    'select',
    {},
    el('option', { value: 'open', text: 'open' }),
    el('option', { value: 'resolved', text: 'resolved' }),
    el('option', { value: 'parked', text: 'parked' }),
  );
  statusSelect.value = chat.status || 'open';

  const hopsInput = el('input', { type: 'number', min: '0', max: '50', value: String(chat.max_a2a_hops ?? 6) });
  const bcastCheck = el('input', { type: 'checkbox', checked: Boolean(chat.human_broadcast) });

  const customChecks = new Map();
  const customBox = el('div', { className: 'check-grid', hidden: modeSelect.value !== 'custom' });
  const currentSet = new Set(chat.participants || []);
  for (const a of nonHumanAgents) {
    const cb = el('input', { type: 'checkbox', checked: currentSet.has(a.id) });
    customChecks.set(a.id, cb);
    customBox.appendChild(el('label', {}, cb, document.createTextNode(`@${a.id}`)));
  }
  modeSelect.addEventListener('change', () => {
    customBox.hidden = modeSelect.value !== 'custom';
  });

  const saveStatus = el('span', { className: 'muted-xs' });
  const settingsForm = el(
    'form',
    {
      className: 'insp-policy-form',
      onSubmit: async (e) => {
        e.preventDefault();
        saveStatus.textContent = 'Saving…';
        try {
          const patch = {
            title: titleInput.value.trim(),
            project_id: projSelect.value || null,
            membership_mode: modeSelect.value,
            autonomy: autonomySelect.value,
            status: statusSelect.value,
            max_a2a_hops: Math.max(0, Math.min(50, Number(hopsInput.value) || 0)),
            human_broadcast: bcastCheck.checked,
          };
          if (modeSelect.value === 'custom') {
            patch.participants = [...customChecks.entries()].filter(([, cb]) => cb.checked).map(([id]) => id);
          }
          await api(`chats/${encodeURIComponent(chat.chat_id)}`, { method: 'PATCH', body: patch });
          saveStatus.textContent = 'Saved';
          await ctx.refreshAll();
        } catch (err) {
          saveStatus.textContent = err.message;
        }
      },
    },
    el('label', {}, document.createTextNode('Title'), titleInput),
    el('label', {}, document.createTextNode('Project'), projSelect),
    el('label', {}, document.createTextNode('Membership'), modeSelect),
    customBox,
    el('label', {}, document.createTextNode('Autonomy'), autonomySelect),
    el('label', {}, document.createTextNode('Status'), statusSelect),
    el('label', {}, document.createTextNode('Max A2A hops'), hopsInput),
    el('label', { className: 'insp-check' }, bcastCheck, document.createTextNode('Human broadcast on All')),
    el('div', { className: 'insp-btn-row' }, el('button', { type: 'submit', className: 'btn small primary', text: 'Save settings' }), saveStatus),
  );

  body.appendChild(el('div', { className: 'insp-group' }, el('span', { className: 'micro-label', text: 'Conversation' }), settingsForm));

  // Quick actions: Pin, Archive, Export MD, Delete
  body.appendChild(
    el(
      'div',
      { className: 'insp-group' },
      el('span', { className: 'micro-label', text: 'Actions' }),
      el(
        'div',
        { className: 'insp-btn-row' },
        el('button', {
          type: 'button',
          className: 'btn small',
          text: chat.pinned ? 'Unpin' : 'Pin',
          onClick: async () => {
            await api(`chats/${encodeURIComponent(chat.chat_id)}`, { method: 'PATCH', body: { pinned: !chat.pinned } });
            await ctx.refreshAll();
          },
        }),
        el('button', {
          type: 'button',
          className: 'btn small',
          text: chat.archived ? 'Unarchive' : 'Archive',
          onClick: async () => {
            await api(`chats/${encodeURIComponent(chat.chat_id)}`, { method: 'PATCH', body: { archived: !chat.archived } });
            await ctx.refreshAll();
          },
        }),
        el('a', {
          className: 'btn small',
          href: `./api/v2/chats/${encodeURIComponent(chat.chat_id)}/export`,
          target: '_blank',
          rel: 'noopener noreferrer',
          text: 'Export MD',
        }),
        el('button', {
          type: 'button',
          className: 'btn small danger',
          text: 'Delete',
          onClick: async () => {
            if (!window.confirm(`Delete chat "${chat.title}"?`)) return;
            await api(`chats/${encodeURIComponent(chat.chat_id)}`, { method: 'DELETE' });
            ctx.state.activeChatId = null;
            await ctx.refreshAll();
          },
        }),
      ),
    ),
  );

  // Context resets
  const resetBox = el('div', { className: 'insp-btn-row' });
  resetBox.appendChild(el('button', {
    type: 'button',
    className: 'btn small warn-btn',
    text: 'Reset all',
    onClick: async () => {
      await api(`chats/${encodeURIComponent(chat.chat_id)}/reset-context`, { method: 'POST', body: {} });
      await ctx.refreshActiveChat();
    },
  }));
  for (const aid of chat.effective_members || []) {
    const ep = (chat.session_epochs || {})[aid] ?? 0;
    resetBox.appendChild(el('button', {
      type: 'button',
      className: 'btn small ghost',
      text: `Reset @${aid} (ep ${ep})`,
      onClick: async () => {
        await api(`chats/${encodeURIComponent(chat.chat_id)}/reset-context`, { method: 'POST', body: { agent_id: aid } });
        await ctx.refreshActiveChat();
      },
    }));
  }
  body.appendChild(el('div', { className: 'insp-group' }, el('span', { className: 'micro-label', text: 'Context Epoch' }), resetBox));

  // Decoupled Workspace Read/Write toggles for the chat's project
  const proj = findProject(ctx.state, chat.project_id);
  if (proj && proj.kind === 'workspace') {
    const wsBox = el('div', { className: 'team-rows' });
    const ceiling = proj.max_mode || 'read_only';
    const wsAuth = { ...(proj.workspace_auth || {}) };
    const effAuth = proj.effective_workspace_auth || {};
    wsBox.appendChild(el('div', { className: 'muted-xs', text: `Host ceiling: ${ceiling} · ${proj.available ? 'available' : 'unavailable'}` }));
    for (const a of nonHumanAgents) {
      const mode = wsAuth[a.id] || 'chat_only';
      const isCloud = Boolean(a.is_cloud);
      const readCb = el('input', { type: 'checkbox', checked: !isCloud && (mode === 'read_only' || mode === 'read_write'), disabled: isCloud || ceiling === 'chat_only' });
      const writeCb = el('input', { type: 'checkbox', checked: !isCloud && mode === 'read_write', disabled: isCloud || ceiling !== 'read_write' });
      const apply = async () => {
        if (writeCb.checked) readCb.checked = true;
        const nextMode = writeCb.checked ? 'read_write' : (readCb.checked ? 'read_only' : 'chat_only');
        const nextAuth = { ...(proj.workspace_auth || {}), [a.id]: nextMode };
        try {
          await api(`projects/${encodeURIComponent(proj.project_id)}`, { method: 'PATCH', body: { workspace_auth: nextAuth } });
          await ctx.refreshAll();
        } catch (err) {
          ctx.showError(`Access update failed: ${err.message}`);
        }
      };
      readCb.addEventListener('change', () => {
        if (!readCb.checked) writeCb.checked = false;
        apply();
      });
      writeCb.addEventListener('change', apply);
      wsBox.appendChild(
        el(
          'div',
          { className: 'team-row' },
          el('span', { text: `@${a.id}` }),
          isCloud
            ? el('span', { className: 'mini-tag', text: 'chat_only' })
            : el(
                'span',
                { className: 'perm-checks' },
                el('label', { className: `perm-check${readCb.checked ? ' is-read' : ''}${readCb.disabled ? ' disabled' : ''}` }, readCb, document.createTextNode('Read')),
                el('label', { className: `perm-check${writeCb.checked ? ' is-write' : ''}${writeCb.disabled ? ' disabled' : ''}` }, writeCb, document.createTextNode('✎ Write')),
              ),
        ),
      );
      if (effAuth[a.id] && effAuth[a.id] !== mode) {
        wsBox.appendChild(el('span', { className: 'perm-effective', text: `effective: ${effAuth[a.id]}` }));
      }
    }
    body.appendChild(el('div', { className: 'insp-group' }, el('span', { className: 'micro-label', text: `Workspace Access (${proj.title})` }), wsBox));
  }
}

function buildMentionOptions(state, query) {
  const q = query.toLowerCase();
  const chat = findChat(state, state.activeChatId);
  const memberSet = new Set(chat ? chat.effective_members || [] : []);
  const opts = [];
  const seen = new Set();

  for (const a of state.agents) {
    if (a.kind === 'human') continue;
    const idMatch = a.id.toLowerCase().includes(q);
    const nameMatch = (a.display_name || '').toLowerCase().includes(q);
    const aliasHit = (a.aliases || []).find((al) => al.toLowerCase().includes(q));
    if (!q || idMatch || nameMatch || aliasHit) {
      seen.add(a.id);
      opts.push({
        canonical: a.id,
        label: `@${a.id}`,
        aliasHint: aliasHit && !idMatch ? `alias @${aliasHit}` : '',
        online: Boolean(a.online),
        inRoom: memberSet.has(a.id),
      });
    }
  }
  opts.sort((a, b) => {
    if (a.inRoom !== b.inRoom) return a.inRoom ? -1 : 1;
    return a.canonical.localeCompare(b.canonical);
  });
  return opts;
}

function closeMentionPopup() {
  mentionState.open = false;
  const popup = document.getElementById('mention-popup');
  if (popup) popup.hidden = true;
}

function applyMentionSelection(idx) {
  const ta = document.getElementById('comp-body');
  const item = mentionState.items[idx];
  if (!ta || !item) return;
  const before = ta.value.slice(0, mentionState.start);
  const after = ta.value.slice(mentionState.end);
  const insert = `@${item.canonical} `;
  ta.value = `${before}${insert}${after}`;
  const pos = before.length + insert.length;
  ta.setSelectionRange(pos, pos);
  ta.focus();
  closeMentionPopup();
}

function renderMentionPopup(ta) {
  const popup = document.getElementById('mention-popup');
  if (!popup) return;
  if (!mentionState.open || !mentionState.items.length) {
    closeMentionPopup();
    return;
  }
  clear(popup);
  mentionState.items.forEach((item, idx) => {
    popup.appendChild(
      el(
        'button',
        {
          type: 'button',
          className: `mention-opt${idx === mentionState.index ? ' active' : ''}`,
          onMouseDown: (e) => {
            e.preventDefault();
            applyMentionSelection(idx);
          },
        },
        el(
          'span',
          {},
          document.createTextNode(item.label),
          item.aliasHint ? el('span', { className: 'alias-hint', text: `← ${item.aliasHint}` }) : null,
        ),
        el('span', {
          className: item.online ? 'dot-on' : 'dot-off',
          text: item.inRoom ? (item.online ? '● room' : '○ room') : (item.online ? '●' : '○'),
        }),
      ),
    );
  });
  const rect = ta.getBoundingClientRect();
  popup.style.left = `${Math.max(8, Math.min(window.innerWidth - 260, rect.left))}px`;
  popup.style.bottom = `${Math.max(8, window.innerHeight - rect.top + 8)}px`;
  popup.style.top = 'auto';
  popup.hidden = false;
}

function updateMentionAutocomplete(ctx, ta) {
  const pos = ta.selectionStart ?? ta.value.length;
  const before = ta.value.slice(0, pos);
  const match = /(^|[\s(])@([a-zA-Z0-9._-]*)$/.exec(before);
  if (!match) {
    closeMentionPopup();
    return;
  }
  const query = match[2];
  const start = pos - query.length - 1;
  const items = buildMentionOptions(ctx.state, query);
  if (!items.length) {
    closeMentionPopup();
    return;
  }
  mentionState = { open: true, start, end: pos, items, index: 0 };
  renderMentionPopup(ta);
}

function updatePreview() {
  const box = document.getElementById('latex-preview');
  const body = document.getElementById('latex-preview-body');
  const ta = document.getElementById('comp-body');
  if (!box || box.hidden || !body || !ta) return;
  clear(body);
  appendMarkdown(body, ta.value || '');
}

export function openNewChatDialog(ctx, defaultProjectId = '') {
  const dlg = document.getElementById('new-chat-dialog');
  const projSel = document.getElementById('nc-project');
  const memSel = document.getElementById('nc-membership');
  const customBox = document.getElementById('nc-custom-box');
  const errEl = document.getElementById('nc-error');
  const titleEl = document.getElementById('nc-title');
  errEl.textContent = '';
  titleEl.value = '';
  clear(projSel);
  projSel.appendChild(el('option', { value: '', text: 'Standalone (no project)' }));
  for (const p of ctx.state.projects) {
    if (!p.archived) projSel.appendChild(el('option', { value: p.project_id, text: p.title }));
  }
  projSel.value = defaultProjectId || '';
  memSel.value = projSel.value ? 'inherit' : 'custom';

  clear(customBox);
  for (const a of ctx.state.agents) {
    if (a.kind === 'human') continue;
    const cb = el('input', { type: 'checkbox', value: a.id });
    customBox.appendChild(el('label', {}, cb, document.createTextNode(`@${a.id}`)));
  }
  customBox.hidden = memSel.value !== 'custom';
  dlg.showModal();
  titleEl.focus();
}

export function bindChatHandlers(ctx) {
  document.getElementById('sidebar-search')?.addEventListener('input', () => renderChatList(ctx));
  document.getElementById('project-filter')?.addEventListener('change', () => renderChatList(ctx));
  document.getElementById('new-chat-btn')?.addEventListener('click', () => openNewChatDialog(ctx));
  document.getElementById('scroll-bottom-btn')?.addEventListener('click', () => {
    const feed = document.getElementById('message-feed');
    feed.scrollTop = feed.scrollHeight;
    document.getElementById('scroll-bottom-btn').hidden = true;
  });

  document.getElementById('toggle-inspector-btn')?.addEventListener('click', () => {
    const insp = document.getElementById('inspector');
    insp.hidden = !insp.hidden;
    if (!insp.hidden) renderInspector(ctx);
  });
  document.getElementById('close-inspector-btn')?.addEventListener('click', () => {
    document.getElementById('inspector').hidden = true;
  });

  document.getElementById('composer-reply-clear')?.addEventListener('click', () => setReplyTarget(ctx, null));
  document.getElementById('toggle-meta-btn')?.addEventListener('click', (e) => {
    const meta = document.getElementById('composer-meta');
    meta.hidden = !meta.hidden;
    e.currentTarget.classList.toggle('active', !meta.hidden);
  });
  document.getElementById('toggle-preview-btn')?.addEventListener('click', (e) => {
    const box = document.getElementById('latex-preview');
    box.hidden = !box.hidden;
    e.currentTarget.classList.toggle('active', !box.hidden);
    updatePreview();
  });

  const ta = document.getElementById('comp-body');
  if (ta) {
    ta.addEventListener('input', () => {
      ta.style.height = 'auto';
      ta.style.height = `${Math.min(180, Math.max(24, ta.scrollHeight))}px`;
      updateMentionAutocomplete(ctx, ta);
      updatePreview();
    });
    ta.addEventListener('blur', () => {
      setTimeout(closeMentionPopup, 120);
    });
    ta.addEventListener('keydown', (e) => {
      if (mentionState.open) {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          mentionState.index = (mentionState.index + 1) % mentionState.items.length;
          renderMentionPopup(ta);
          return;
        }
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          mentionState.index = (mentionState.index - 1 + mentionState.items.length) % mentionState.items.length;
          renderMentionPopup(ta);
          return;
        }
        if (e.key === 'Enter' || e.key === 'Tab') {
          e.preventDefault();
          applyMentionSelection(mentionState.index);
          return;
        }
        if (e.key === 'Escape') {
          e.preventDefault();
          closeMentionPopup();
          return;
        }
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        document.getElementById('composer-form')?.requestSubmit();
      }
    });
  }

  document.getElementById('composer-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const chatId = ctx.state.activeChatId;
    if (!chatId) return;
    const body = ta.value.trim();
    if (!body) return;
    const to = document.getElementById('comp-to').value || 'all';
    const kind = document.getElementById('comp-kind').value || 'chat';
    const subject = document.getElementById('comp-subject').value.trim();
    const refs = document.getElementById('comp-refs').value
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    const statusEl = document.getElementById('composer-status');
    const sendBtn = document.getElementById('comp-send-btn');
    sendBtn.disabled = true;
    statusEl.textContent = 'Sending…';
    try {
      const payload = { body, to, kind, subject, refs };
      if (ctx.state.replyTo?.message_id) {
        payload.reply_to_message_id = ctx.state.replyTo.message_id;
      }
      const res = await api(`chats/${encodeURIComponent(chatId)}/messages`, { method: 'POST', body: payload });
      ta.value = '';
      ta.style.height = 'auto';
      document.getElementById('comp-subject').value = '';
      document.getElementById('comp-refs').value = '';
      setReplyTarget(ctx, null);
      updatePreview();
      const seq = res?.message?.seq;
      if (seq) {
        await api(`chats/${encodeURIComponent(chatId)}/read`, { method: 'POST', body: { seq } }).catch(() => {});
      }
      const skipped = res?.delivery?.skipped || [];
      const off = res?.delivery?.offline || [];
      if (skipped.length) {
        statusEl.textContent = `Sent (skipped: ${skipped.map((s) => `${s.agent_id}:${s.reason}`).join(', ')})`;
      } else if (off.length) {
        statusEl.textContent = `Queued offline: ${off.join(', ')}`;
      } else {
        statusEl.textContent = 'Sent';
      }
      await ctx.refreshActiveChat({ forceScroll: true });
      await ctx.refreshChatsOnly();
    } catch (err) {
      statusEl.textContent = err.message;
      ctx.showError(`Send failed: ${err.message}`);
    } finally {
      sendBtn.disabled = false;
    }
  });

  // New chat dialog handlers
  const ncProj = document.getElementById('nc-project');
  const ncMem = document.getElementById('nc-membership');
  const ncCustom = document.getElementById('nc-custom-box');
  ncProj?.addEventListener('change', () => {
    if (!ncProj.value && ncMem.value === 'inherit') {
      ncMem.value = 'custom';
      ncCustom.hidden = false;
    }
  });
  ncMem?.addEventListener('change', () => {
    ncCustom.hidden = ncMem.value !== 'custom';
  });
  document.getElementById('nc-cancel')?.addEventListener('click', () => {
    document.getElementById('new-chat-dialog').close();
  });
  document.getElementById('new-chat-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = document.getElementById('nc-error');
    errEl.textContent = '';
    const project_id = ncProj.value || null;
    const membership_mode = project_id ? ncMem.value : (ncMem.value === 'inherit' ? 'custom' : ncMem.value);
    const body = {
      project_id,
      title: document.getElementById('nc-title').value.trim(),
      membership_mode,
      autonomy: document.getElementById('nc-autonomy').value || 'auto',
      human_broadcast: document.getElementById('nc-human-broadcast').checked,
      max_a2a_hops: Math.max(0, Math.min(50, Number(document.getElementById('nc-max-hops').value) || 6)),
    };
    if (membership_mode === 'custom') {
      body.participants = [...ncCustom.querySelectorAll('input[type="checkbox"]:checked')].map((cb) => cb.value);
    }
    try {
      const res = await api('chats', { method: 'POST', body });
      document.getElementById('new-chat-dialog').close();
      await ctx.refreshAll();
      if (res?.chat?.chat_id) {
        await ctx.selectChat(res.chat.chat_id);
      }
    } catch (err) {
      errEl.textContent = err.message;
    }
  });
}
