(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, ...children) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  };

  const VALID_TABS = new Set(['sessions', 'threads', 'locks', 'log']);
  let overview = null;
  let activeTab = 'sessions';
  let currentProject = '';
  let activeThread = '';
  let currentBoard = null;
  let currentEvents = [];
  let activePairUrl = '';
  let controlTarget = null;
  let pollTimer = null;
  let sse = null;
  let mentionState = null;

  function parseRoute() {
    const raw = (location.hash || '').replace(/^#/, '');
    if (!raw) return { tab: 'sessions', project: '', thread: '' };
    const [tabPart, queryPart] = raw.split('?');
    const tab = VALID_TABS.has(tabPart) ? tabPart : 'sessions';
    const qs = new URLSearchParams(queryPart || '');
    return {
      tab,
      project: qs.get('project') || '',
      thread: qs.get('thread') || '',
    };
  }

  function writeRoute(push = false) {
    const qs = new URLSearchParams();
    if (currentProject && activeTab !== 'sessions') qs.set('project', currentProject);
    if (activeThread && activeTab === 'threads') qs.set('thread', activeThread);
    const hash = `#${activeTab}${qs.toString() ? `?${qs.toString()}` : ''}`;
    if (location.hash === hash) return;
    if (push) history.pushState(null, '', hash);
    else history.replaceState(null, '', hash);
  }

  function knownRecipients() {
    const map = new Map();
    const add = (name, online = false, role = 'agent') => {
      const clean = String(name || '').trim().toLowerCase();
      if (!clean || clean === 'all') return;
      const prev = map.get(clean);
      map.set(clean, {
        name: clean,
        online: Boolean(online || (prev && prev.online)),
        role: prev ? prev.role : role,
      });
    };
    if (overview) {
      for (const a of overview.connected_agents || []) add(a.agent, a.online, 'agent');
      for (const s of overview.sessions || []) add(s.agent, !s.stale && s.state !== 'ended', 'agent');
      for (const p of overview.projects || []) {
        for (const pr of p.presence || []) add(pr.agent, false, pr.agent === 'deepak' ? 'user' : 'agent');
      }
    }
    if (currentBoard) {
      for (const pr of currentBoard.presence || []) add(pr.agent, false, pr.agent === 'deepak' ? 'user' : 'agent');
      for (const m of currentBoard.messages || []) {
        add(m.from, false, m.from === 'deepak' ? 'user' : 'agent');
        for (const t of String(m.to || '').split(',')) add(t, false, t.trim() === 'deepak' ? 'user' : 'agent');
      }
    }
    add('deepak', true, 'user');
    const list = [...map.values()].sort((a, b) => Number(b.online) - Number(a.online) || a.name.localeCompare(b.name));
    return [{ name: 'all', online: true, role: 'broadcast' }, ...list];
  }

  function syncRecipientDropdown() {
    const sel = $('comp-to');
    if (!sel) return;
    const prev = sel.value || 'all';
    const items = knownRecipients();
    const options = items.map((r) => {
      const opt = el('option', '', r.name === 'all' ? 'all (broadcast)' : `${r.online ? '●' : '○'} ${r.name}${r.role === 'user' ? ' (user)' : ''}`);
      opt.value = r.name;
      return opt;
    });
    sel.replaceChildren(...options);
    sel.value = items.some((r) => r.name === prev) ? prev : 'all';
  }

  function appendMessageBodyWithMentions(parent, text) {
    const re = /(^|\s)(@[a-z][a-z0-9_-]{1,31})\b/gi;
    let lastIdx = 0;
    let match;
    while ((match = re.exec(text || '')) !== null) {
      const start = match.index + match[1].length;
      if (start > lastIdx) parent.append(document.createTextNode(text.slice(lastIdx, start)));
      parent.append(el('span', 'msg-mention', match[2]));
      lastIdx = start + match[2].length;
    }
    if (lastIdx < (text || '').length) parent.append(document.createTextNode(text.slice(lastIdx)));
  }

  // @mention autocomplete popup
  const mentionPopup = $('mention-popup');

  function closeMentionPopup() {
    mentionState = null;
    mentionPopup.hidden = true;
    mentionPopup.replaceChildren();
  }

  function renderMentionPopup() {
    if (!mentionState || !mentionState.matches.length) {
      closeMentionPopup();
      return;
    }
    const rect = mentionState.input.getBoundingClientRect();
    mentionPopup.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - 220))}px`;
    const spaceBelow = window.innerHeight - rect.bottom;
    mentionPopup.style.top = spaceBelow > 160 ? `${rect.bottom + 4}px` : `${Math.max(8, rect.top - Math.min(200, mentionState.matches.length * 36 + 12))}px`;
    mentionPopup.replaceChildren(
      ...mentionState.matches.map((item, idx) => {
        const btn = el(
          'button',
          `mention-opt${idx === mentionState.index ? ' active' : ''}`,
          el('span', '', `@${item.name}`),
          el('span', item.online ? 'dot-on' : 'dot-off', item.role === 'broadcast' ? 'all' : item.role === 'user' ? 'user' : item.online ? '● online' : '○ seen')
        );
        btn.type = 'button';
        btn.setAttribute('role', 'option');
        btn.addEventListener('mousedown', (e) => {
          e.preventDefault();
          acceptMention(item.name);
        });
        return btn;
      })
    );
    mentionPopup.hidden = false;
  }

  function acceptMention(name) {
    if (!mentionState) return;
    const { input, start, end } = mentionState;
    const val = input.value;
    const insert = `@${name} `;
    input.value = val.slice(0, start) + insert + val.slice(end);
    const pos = start + insert.length;
    input.focus();
    input.setSelectionRange(pos, pos);
    closeMentionPopup();
  }

  function bindMentionInput(input) {
    if (!input) return;
    input.addEventListener('input', () => {
      const pos = input.selectionStart ?? input.value.length;
      const before = input.value.slice(0, pos);
      const m = before.match(/(?:^|\s)@([a-z0-9_-]*)$/i);
      if (!m) {
        closeMentionPopup();
        return;
      }
      const query = m[1].toLowerCase();
      const matches = knownRecipients().filter((r) => r.name.startsWith(query)).slice(0, 8);
      if (!matches.length) {
        closeMentionPopup();
        return;
      }
      mentionState = {
        input,
        start: pos - m[1].length - 1,
        end: pos,
        matches,
        index: 0,
      };
      renderMentionPopup();
    });
    input.addEventListener('keydown', (e) => {
      if (!mentionState || mentionState.input !== input || mentionPopup.hidden) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        mentionState.index = (mentionState.index + 1) % mentionState.matches.length;
        renderMentionPopup();
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        mentionState.index = (mentionState.index - 1 + mentionState.matches.length) % mentionState.matches.length;
        renderMentionPopup();
      } else if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        acceptMention(mentionState.matches[mentionState.index].name);
      } else if (e.key === 'Escape') {
        e.preventDefault();
        closeMentionPopup();
      }
    });
    input.addEventListener('blur', () => setTimeout(closeMentionPopup, 120));
  }

  async function api(path, opts = {}) {
    const headers = {
      'X-Agent-Bus-Hub': '1',
      ...(opts.body ? { 'Content-Type': 'application/json' } : {}),
      ...(opts.headers || {}),
    };
    const res = await fetch(path, {
      ...opts,
      cache: 'no-store',
      headers,
      signal: AbortSignal.timeout(15000),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && data.login) {
      location.reload();
      throw new Error('Login required');
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function ageLabel(sec) {
    if (sec === null || sec === undefined || Number.isNaN(sec)) return '–';
    if (sec < 60) return `${Math.round(sec)}s ago`;
    if (sec < 3600) return `${Math.round(sec / 60)}m ago`;
    if (sec < 86400) return `${Math.round(sec / 3600)}h ago`;
    return `${Math.round(sec / 86400)}d ago`;
  }

  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
  }

  function showError(msg) {
    const box = $('global-error');
    if (!msg) {
      box.hidden = true;
      box.textContent = '';
    } else {
      box.hidden = false;
      box.textContent = msg;
    }
  }

  function switchTab(name, pushRoute = true) {
    const target = VALID_TABS.has(name) ? name : 'sessions';
    activeTab = target;
    document.querySelectorAll('.tab').forEach((btn) => {
      const on = btn.dataset.tab === target;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-selected', String(on));
    });
    for (const key of ['sessions', 'threads', 'locks', 'log']) {
      $(`panel-${key}`).hidden = key !== target;
    }
    writeRoute(pushRoute);
  }

  function syncProjectSelects(projects) {
    const slugs = projects.map((p) => p.slug);
    if (!currentProject || !slugs.includes(currentProject)) {
      currentProject = slugs[0] || '';
    }

    const sf = $('session-filter');
    const prevSf = sf.value || 'all';
    sf.replaceChildren(el('option', '', 'All projects'), ...slugs.map((s) => el('option', '', s)));
    sf.options[0].value = 'all';
    sf.value = slugs.includes(prevSf) ? prevSf : 'all';

    for (const id of ['project-select', 'locks-project-select', 'log-project-select']) {
      const sel = $(id);
      sel.replaceChildren(...(slugs.length ? slugs : ['default']).map((s) => el('option', '', s)));
      if (currentProject) sel.value = currentProject;
    }
  }

  function renderStats(data) {
    const c = data.counts || {};
    const items = [
      ['Projects', c.projects || 0, ''],
      ['Active sessions', c.active_sessions || 0, ''],
      ['Needs input', c.needs_input || 0, c.needs_input ? 'warn' : ''],
      ['Blocked', c.blocked_sessions || 0, c.blocked_sessions ? 'bad' : ''],
      ['Unread', c.unread || 0, c.unread ? 'warn' : ''],
      ['Locks', c.active_locks || 0, ''],
    ];
    $('stats-row').replaceChildren(
      ...items.map(([label, val, cls]) => el('div', `stat-card ${cls}`, el('strong', '', val), el('span', 'muted', label)))
    );
    $('locks-badge').textContent = String(c.active_locks || 0);
    const parts = [`${c.active_sessions || 0} active`];
    if (c.needs_input) parts.push(`${c.needs_input} needs input`);
    if (c.blocked_sessions) parts.push(`${c.blocked_sessions} blocked`);
    if (c.unread) parts.push(`${c.unread} unread`);
    $('summary').textContent = `${parts.join(' · ')} · updated ${new Date().toLocaleTimeString()}`;
    const alertCount = (c.blocked_sessions || 0) + (c.needs_input || 0);
    document.title = `${alertCount ? `(${alertCount}) ` : ''}Agent Bus Hub`;
  }

  function renderAttention(data) {
    const list = data.attention || [];
    const box = $('attention-strip');
    if (!list.length) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    box.hidden = false;
    const chips = list.slice(0, 12).map((a) => {
      const chip = el(
        'button',
        `attention-chip ${a.severity === 'blocked' ? 'blocked' : ''}`,
        `${a.severity.toUpperCase()} · ${a.project} · ${a.agent}: ${a.title}`
      );
      chip.type = 'button';
      chip.addEventListener('click', () => {
        currentProject = a.project;
        syncProjectSelects(data.projects || []);
        if (a.type === 'session') {
          openControlDialog(data.sessions.find((s) => s.project === a.project && s.session_id === a.session_id));
        } else {
          activeThread = a.thread_id || '';
          switchTab('threads');
          loadProjectDetails();
        }
      });
      return chip;
    });
    box.replaceChildren(el('strong', '', `Attention required (${list.length})`), el('div', 'attention-list', ...chips));
  }

  function renderConnectedAgents(data) {
    const agents = data.connected_agents || [];
    const wrap = $('connected-agents-wrap');
    const strip = $('connected-agents');
    if (!agents.length) {
      wrap.hidden = true;
      strip.replaceChildren();
      return;
    }
    wrap.hidden = false;
    strip.replaceChildren(...agents.map((a) => {
      const chip = el('span', `agent-chip ${a.online ? 'online' : 'offline'}`, `${a.agent} · ${ageLabel(a.age_sec)}`);
      const detail = [a.last_action, a.last_project].filter(Boolean).join(' · ');
      if (detail) chip.title = detail;
      return chip;
    }));
  }

  function renderSessions(data) {
    const filter = $('session-filter').value || 'all';
    const sessions = (data.sessions || []).filter((s) => filter === 'all' || s.project === filter);
    if (!sessions.length) {
      $('sessions-grid').replaceChildren(
        el('p', 'muted', 'No ongoing sessions reported yet. Agents report sessions via heartbeat_session or --cli session-heartbeat.')
      );
      return;
    }
    $('sessions-grid').replaceChildren(...sessions.map((s) => {
      const cls = `card${s.state === 'blocked' ? ' blocked' : s.needs_input ? ' needs-input' : ''}${s.stale ? ' stale' : ''}`;
      const controlBtn = el('button', 'btn small', 'Control');
      controlBtn.addEventListener('click', () => openControlDialog(s));
      const openBtn = el('button', 'btn small quiet', 'Open project');
      openBtn.addEventListener('click', () => {
        currentProject = s.project;
        activeThread = s.task || '';
        syncProjectSelects(data.projects || []);
        switchTab('threads');
        loadProjectDetails();
      });
      const quickPause = el('button', 'btn small quiet', s.state === 'paused' ? 'Resume' : 'Pause');
      quickPause.addEventListener('click', async () => {
        const action = s.state === 'paused' ? 'resume' : 'pause';
        try {
          await api(`./api/projects/${encodeURIComponent(s.project)}/sessions/${encodeURIComponent(s.session_id)}/control`, {
            method: 'POST',
            body: JSON.stringify({ action }),
          });
          await refreshAll();
        } catch (err) {
          showError(err.message);
        }
      });
      return el(
        'article',
        cls,
        el(
          'div',
          'card-top',
          el('div', '', el('h3', '', s.label || s.session_id), el('div', 'muted', `${s.agent} · ${s.project}${s.host ? ` · ${s.host}` : ''}`)),
          el('span', `status-tag status-${s.state}`, s.stale ? `${s.state} (stale)` : s.state)
        ),
        s.task ? el('div', 'muted', `Task: ${s.task}`) : null,
        s.summary ? el('p', '', s.summary) : null,
        s.pending_action ? el('div', 'muted', `Queued: ${s.pending_action}${s.pending_note ? ` — ${s.pending_note}` : ''}`) : null,
        el('div', 'muted', `Heartbeat ${ageLabel(s.age_sec)}${s.needs_input ? ' · Needs input' : ''}`),
        el('div', 'card-actions', controlBtn, quickPause, openBtn)
      );
    }));
  }

  function renderProjects(data) {
    const projects = data.projects || [];
    if (!projects.length) {
      $('projects-grid').replaceChildren(el('p', 'muted', 'No project buses found on this server yet.'));
      return;
    }
    $('projects-grid').replaceChildren(...projects.map((p) => {
      const openBtn = el('button', 'btn small', 'Open threads');
      openBtn.addEventListener('click', () => {
        currentProject = p.slug;
        activeThread = p.latest_message ? p.latest_message.thread_id : '';
        syncProjectSelects(projects);
        switchTab('threads');
        loadProjectDetails();
      });
      const presLine = (p.presence || []).map((x) => `${x.agent}: ${x.state}`).join(' · ');
      return el(
        'article',
        `card${p.blocked ? ' blocked' : p.needs_input ? ' needs-input' : ''}`,
        el(
          'div',
          'card-top',
          el('h3', '', p.slug),
          el('span', 'muted', `${p.active_sessions} sessions · ${p.unread} unread · ${p.active_locks} locks`)
        ),
        presLine ? el('div', 'muted', presLine) : null,
        p.latest_message
          ? el('p', 'muted', `Latest: [${p.latest_message.kind}] ${p.latest_message.from} → ${p.latest_message.to}: ${p.latest_message.subject}`)
          : el('p', 'muted', 'No messages yet.'),
        el('div', 'card-actions', openBtn)
      );
    }));
  }

  function renderThreads() {
    if (!currentBoard) return;
    const threads = currentBoard.threads || [];
    if (!activeThread && threads.length) activeThread = threads[0].thread_id;

    $('thread-list').replaceChildren(
      ...(threads.length
        ? threads.map((t) => {
            const btn = el(
              'button',
              `thread-item${t.thread_id === activeThread ? ' active' : ''}`,
              el('div', '', t.thread_id),
              el('div', 'thread-item-sub', el('span', '', `${t.latest_from}: ${t.latest_subject.slice(0, 34)}`), el('span', '', `${t.message_count}`))
            );
            btn.type = 'button';
            btn.addEventListener('click', () => {
              activeThread = t.thread_id;
              $('comp-thread').value = t.thread_id;
              writeRoute(true);
              renderThreads();
            });
            return btn;
          })
        : [el('p', 'muted', 'No threads yet.')])
    );

    const msgs = (currentBoard.messages || []).filter((m) => m.thread_id === activeThread).slice().reverse();
    $('thread-title').textContent = activeThread || 'New thread';
    $('thread-meta').textContent = `${msgs.length} message(s)`;
    $('comp-thread').value = activeThread || 'general';

    $('message-feed').replaceChildren(
      ...(msgs.length
        ? msgs.map((m) => {
            const bodyEl = el('div', 'msg-body');
            appendMessageBodyWithMentions(bodyEl, m.body);
            const replyBtn = el('button', 'msg-reply-btn', `Reply to ${m.from}`);
            replyBtn.type = 'button';
            replyBtn.addEventListener('click', () => {
              syncRecipientDropdown();
              const sel = $('comp-to');
              if ([...sel.options].some((o) => o.value === m.from)) sel.value = m.from;
              $('comp-thread').value = m.thread_id;
              $('comp-subject').value = m.subject.startsWith('Re:') ? m.subject : `Re: ${m.subject}`;
              $('comp-body').focus();
            });
            return el(
              'article',
              'msg-card',
              el('div', 'msg-head', el('span', '', `#${m.id} · [${m.kind}] · ${m.from} → ${m.to}`), el('span', '', fmtTime(m.created_at))),
              el('div', 'msg-subject', m.subject),
              bodyEl,
              m.refs && m.refs.length ? el('div', 'msg-refs', `Refs: ${m.refs.join(', ')}`) : null,
              el('div', 'msg-actions', replyBtn)
            );
          })
        : [el('p', 'muted', 'No messages in this thread yet.')])
    );
  }

  function renderLocks() {
    const locks = (currentBoard && currentBoard.active_locks) || [];
    if (!locks.length) {
      $('locks-list').replaceChildren(el('p', 'muted', `No active locks in ${currentProject || 'project'}.`));
      return;
    }
    $('locks-list').replaceChildren(...locks.map((lk) => {
      const btn = el('button', 'btn small danger', 'Force unlock');
      btn.addEventListener('click', async () => {
        if (!confirm(`Force unlock "${lk.resource}" held by ${lk.owner}?`)) return;
        try {
          await api(`./api/projects/${encodeURIComponent(currentProject)}/unlock`, {
            method: 'POST',
            body: JSON.stringify({ resource: lk.resource, force: true }),
          });
          await refreshAll();
        } catch (err) {
          showError(err.message);
        }
      });
      return el(
        'div',
        'row-item',
        el('div', '', el('strong', '', lk.resource), el('div', 'muted', `Owner: ${lk.owner} · ${lk.reason} · expires in ${lk.expires_in_min}m`)),
        btn
      );
    }));
  }

  function renderLogs() {
    const q = $('log-search').value.trim().toLowerCase();
    const type = $('log-type').value;
    const filtered = currentEvents.filter((ev) => {
      if (type && ev.event_type !== type) return false;
      if (!q) return true;
      return `${ev.event_type} ${ev.agent} ${ev.summary}`.toLowerCase().includes(q);
    });
    if (!filtered.length) {
      $('log-list').replaceChildren(el('p', 'muted', 'No matching events.'));
      return;
    }
    $('log-list').replaceChildren(...filtered.map((ev) =>
      el(
        'div',
        'row-item',
        el('div', '', el('strong', '', `${ev.event_type} · ${ev.agent}`), el('div', 'muted', ev.summary)),
        el('span', 'muted', fmtTime(ev.created_at))
      )
    ));
  }

  async function loadProjectDetails() {
    if (!currentProject) return;
    try {
      const [board, evData] = await Promise.all([
        api(`./api/projects/${encodeURIComponent(currentProject)}/board`),
        api(`./api/projects/${encodeURIComponent(currentProject)}/events?limit=200`).catch(() => ({ events: [] })),
      ]);
      currentBoard = board;
      currentEvents = evData.events || [];
      syncRecipientDropdown();
      renderThreads();
      renderLocks();
      renderLogs();
    } catch (err) {
      showError(err.message);
    }
  }

  async function refreshAll() {
    try {
      overview = await api('./api/overview');
      showError('');
      syncProjectSelects(overview.projects || []);
      syncRecipientDropdown();
      renderStats(overview);
      renderAttention(overview);
      renderConnectedAgents(overview);
      renderSessions(overview);
      renderProjects(overview);
      if (currentProject) await loadProjectDetails();
    } catch (err) {
      showError(`Refresh failed: ${err.message}`);
    }
  }

  async function openPairDialog() {
    $('pair-error').textContent = '';
    $('pair-qr').replaceChildren();
    $('pair-code').textContent = '…';
    $('pair-server').textContent = '';
    $('pair-expiry').textContent = '';
    $('pair-dialog').showModal();
    await Promise.all([generatePairCode(), loadDevices()]);
  }

  async function generatePairCode() {
    $('pair-error').textContent = '';
    try {
      const data = await api('./api/pairing-code', { method: 'POST', body: '{}' });
      activePairUrl = data.pairUrl || '';
      const openLink = $('open-pair-url');
      if (openLink) {
        openLink.href = activePairUrl || '#';
        openLink.hidden = !activePairUrl;
      }
      $('pair-code').textContent = data.formattedCode || data.code;
      $('pair-server').textContent = (data.servers && data.servers[0]) || location.origin;
      $('pair-expiry').textContent = `Single-use code · expires ${new Date(data.expiresAt).toLocaleTimeString()}`;
      if (data.qrSvg) {
        $('pair-qr').innerHTML = data.qrSvg; // generated by our own backend
      } else {
        $('pair-qr').replaceChildren(el('p', 'muted', 'Install qrencode or Python qrcode on the server to display inline QR. Use the code or copy link below.'));
      }
    } catch (err) {
      $('pair-error').textContent = err.message;
    }
  }

  async function loadDevices() {
    try {
      const { devices } = await api('./api/devices');
      if (!devices.length) {
        $('devices-list').replaceChildren(el('p', 'muted', 'No paired devices yet.'));
        return;
      }
      $('devices-list').replaceChildren(...devices.map((d) => {
        const rm = el('button', 'btn small danger', 'Revoke');
        rm.addEventListener('click', async () => {
          if (!confirm(`Revoke "${d.name}"?`)) return;
          try {
            await api(`./api/devices?id=${encodeURIComponent(d.id)}`, { method: 'DELETE' });
            await loadDevices();
          } catch (err) {
            $('pair-error').textContent = err.message;
          }
        });
        return el(
          'div',
          'row-item compact',
          el('div', '', el('strong', '', d.name), el('div', 'muted', `${d.platform} · last seen ${fmtTime(d.last_seen_at)}`)),
          rm
        );
      }));
    } catch (err) {
      $('devices-list').replaceChildren(el('p', 'muted', `Could not load devices: ${err.message}`));
    }
  }

  function openControlDialog(session) {
    if (!session) return;
    controlTarget = session;
    $('control-meta').textContent = `${session.agent} · ${session.project} · ${session.label || session.session_id} (${session.state})`;
    $('control-action').value = session.state === 'paused' ? 'resume' : 'nudge';
    $('control-note').value = '';
    $('control-error').textContent = '';
    $('control-dialog').showModal();
  }

  function connectSse() {
    if (sse) sse.close();
    const pill = $('live-pill');
    try {
      sse = new EventSource('./api/events/stream');
      sse.addEventListener('ready', () => {
        pill.textContent = '● Live';
        pill.className = 'pill live-on';
      });
      sse.addEventListener('update', () => {
        refreshAll();
      });
      sse.onerror = () => {
        pill.textContent = '○ Polling';
        pill.className = 'pill live-off';
      };
    } catch {
      pill.textContent = '○ Polling';
      pill.className = 'pill live-off';
    }
  }

  function startPolling() {
    clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      if (!document.hidden) refreshAll();
    }, 10000);
  }

  // Event bindings
  document.querySelectorAll('.tab').forEach((btn) => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));
  $('session-filter').addEventListener('change', () => overview && renderSessions(overview));
  for (const id of ['project-select', 'locks-project-select', 'log-project-select']) {
    $(id).addEventListener('change', (e) => {
      currentProject = e.target.value;
      activeThread = '';
      $('comp-thread').value = 'general';
      if (overview) syncProjectSelects(overview.projects || []);
      writeRoute(true);
      loadProjectDetails();
    });
  }
  $('new-thread-btn').addEventListener('click', () => {
    activeThread = '';
    $('comp-thread').value = `topic-${Date.now().toString(36).slice(-4)}`;
    $('thread-title').textContent = 'New thread';
    $('comp-subject').focus();
  });
  $('composer-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentProject) return;
    const refs = $('comp-refs').value.split(',').map((s) => s.trim()).filter(Boolean);
    const body = {
      agent: 'deepak',
      to: $('comp-to').value.trim() || 'all',
      thread_id: $('comp-thread').value.trim() || 'general',
      kind: $('comp-kind').value,
      subject: $('comp-subject').value.trim(),
      body: $('comp-body').value.trim(),
      refs,
    };
    try {
      const res = await api(`./api/projects/${encodeURIComponent(currentProject)}/messages`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      activeThread = res.thread_id;
      $('comp-subject').value = '';
      $('comp-body').value = '';
      $('comp-refs').value = '';
      $('composer-status').textContent = `Sent #${res.id}`;
      await refreshAll();
    } catch (err) {
      $('composer-status').textContent = `Error: ${err.message}`;
    }
  });
  $('log-search').addEventListener('input', renderLogs);
  $('log-type').addEventListener('change', renderLogs);
  $('export-log-btn').addEventListener('click', () => {
    const lines = currentEvents.map((ev) => JSON.stringify(ev)).join('\n') + '\n';
    const blob = new Blob([lines], { type: 'application/x-ndjson' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `agent-bus-${currentProject || 'events'}.jsonl`;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  $('pair-btn').addEventListener('click', openPairDialog);
  $('new-pair-code').addEventListener('click', generatePairCode);
  $('copy-pair-url').addEventListener('click', async () => {
    if (!activePairUrl) return;
    try {
      await navigator.clipboard.writeText(activePairUrl);
      $('copy-pair-url').textContent = 'Copied';
      setTimeout(() => { $('copy-pair-url').textContent = 'Copy pair link'; }, 1500);
    } catch {
      prompt('Copy pairing link:', activePairUrl);
    }
  });
  $('pair-close').addEventListener('click', () => $('pair-dialog').close());

  $('control-cancel').addEventListener('click', () => $('control-dialog').close());
  $('control-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!controlTarget) return;
    try {
      await api(`./api/projects/${encodeURIComponent(controlTarget.project)}/sessions/${encodeURIComponent(controlTarget.session_id)}/control`, {
        method: 'POST',
        body: JSON.stringify({
          action: $('control-action').value,
          note: $('control-note').value.trim(),
        }),
      });
      $('control-dialog').close();
      await refreshAll();
    } catch (err) {
      $('control-error').textContent = err.message;
    }
  });

  $('refresh-btn').addEventListener('click', refreshAll);
  $('logout-btn').addEventListener('click', async () => {
    await api('./api/logout', { method: 'POST', body: '{}' }).catch(() => {});
    location.reload();
  });

  bindMentionInput($('comp-body'));
  bindMentionInput($('control-note'));

  window.addEventListener('hashchange', () => {
    const route = parseRoute();
    if (route.project) currentProject = route.project;
    if (route.thread) activeThread = route.thread;
    switchTab(route.tab, false);
    if (overview) {
      syncProjectSelects(overview.projects || []);
      loadProjectDetails();
    }
  });

  // Restore initial route from URL hash before first render
  const initialRoute = parseRoute();
  if (initialRoute.project) currentProject = initialRoute.project;
  if (initialRoute.thread) activeThread = initialRoute.thread;
  switchTab(initialRoute.tab, false);
  syncRecipientDropdown();

  refreshAll();
  connectSse();
  startPolling();
})();
