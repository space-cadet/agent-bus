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

  const VALID_VIEWS = new Set(['chat', 'sessions', 'locks', 'log']);
  const MATH_RE = /(`[^`\n]+`)|(\$\$[\s\S]+?\$\$)|(\\\[[\s\S]+?\\\])|(\\\([\s\S]+?\\\))|(\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$(?!\d))|(\\\$)/g;

  let overview = null;
  let boards = new Map(); // slug -> board JSON
  let activeView = 'chat';
  let currentProject = '';
  let activeThread = '';
  let replyTarget = null;
  let currentEvents = [];
  let logProject = '';
  let activePairUrl = '';
  let controlTarget = null;
  let pollTimer = null;
  let sse = null;
  let mentionState = null;
  let previewOn = false;
  let metaOpen = false;
  let inspectorOpen = false;
  let lastRenderedKey = '';
  let lastRenderedCount = 0;
  let lastRenderedFingerprint = '';

  // -------------------- Routing --------------------
  function parseRoute() {
    const raw = (location.hash || '').replace(/^#/, '');
    if (!raw) return { view: 'chat', project: '', thread: '' };
    const [tabPart, queryPart] = raw.split('?');
    const mapped = tabPart === 'threads' ? 'chat' : tabPart;
    const view = VALID_VIEWS.has(mapped) ? mapped : 'chat';
    const qs = new URLSearchParams(queryPart || '');
    return {
      view,
      project: qs.get('project') || '',
      thread: qs.get('thread') || '',
    };
  }

  function writeRoute(push = false) {
    const qs = new URLSearchParams();
    if (activeView === 'chat') {
      if (currentProject) qs.set('project', currentProject);
      if (activeThread) qs.set('thread', activeThread);
    } else if (activeView === 'log' && logProject) {
      qs.set('project', logProject);
    }
    const hash = `#${activeView}${qs.toString() ? `?${qs.toString()}` : ''}`;
    if (location.hash === hash) return;
    if (push) history.pushState(null, '', hash);
    else history.replaceState(null, '', hash);
  }

  // -------------------- Formatting --------------------
  function ageLabel(sec) {
    if (sec === null || sec === undefined || Number.isNaN(sec)) return '–';
    if (sec < 60) return `${Math.round(sec)}s`;
    if (sec < 3600) return `${Math.round(sec / 60)}m`;
    if (sec < 86400) return `${Math.round(sec / 3600)}h`;
    return `${Math.round(sec / 86400)}d`;
  }

  function fmtShortTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const sameDay = d.toDateString() === new Date().toDateString();
    return sameDay
      ? d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false })
      : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }

  function fmtFullTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
  }

  function showError(msg) {
    const box = $('global-error');
    box.hidden = !msg;
    box.textContent = msg || '';
  }

  // -------------------- Rich Text + LaTeX --------------------
  function appendMentions(parent, text) {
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

  function renderMathNode(tex, displayMode) {
    const node = el(displayMode ? 'div' : 'span', displayMode ? 'msg-math-display' : 'msg-math-inline');
    if (window.katex && typeof window.katex.render === 'function') {
      try {
        window.katex.render(tex, node, {
          displayMode,
          throwOnError: false,
          strict: 'ignore',
          trust: false,
        });
        return node;
      } catch {
        // Fallback to raw text
      }
    }
    node.textContent = displayMode ? `\\[${tex}\\]` : `$${tex}$`;
    return node;
  }

  function appendRichText(parent, text) {
    const src = String(text || '');
    MATH_RE.lastIndex = 0;
    let lastIdx = 0;
    let match;
    while ((match = MATH_RE.exec(src)) !== null) {
      if (match.index > lastIdx) appendMentions(parent, src.slice(lastIdx, match.index));
      if (match[1]) parent.append(el('code', 'msg-code', match[1].slice(1, -1)));
      else if (match[2]) parent.append(renderMathNode(match[2].slice(2, -2).trim(), true));
      else if (match[3]) parent.append(renderMathNode(match[3].slice(2, -2).trim(), true));
      else if (match[4]) parent.append(renderMathNode(match[4].slice(2, -2).trim(), false));
      else if (match[5]) parent.append(renderMathNode(match[5].slice(1, -1).trim(), false));
      else if (match[6]) parent.append(document.createTextNode('$'));
      lastIdx = match.index + match[0].length;
    }
    if (lastIdx < src.length) appendMentions(parent, src.slice(lastIdx));
  }

  function updateLatexPreview() {
    const box = $('latex-preview');
    const body = $('latex-preview-body');
    const val = $('comp-body').value;
    if (!previewOn || !val.trim()) {
      box.hidden = true;
      body.replaceChildren();
      return;
    }
    box.hidden = false;
    body.replaceChildren();
    appendRichText(body, val);
  }

  // -------------------- API --------------------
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

  // -------------------- Recipients & @mentions --------------------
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
    }
    for (const b of boards.values()) {
      for (const pr of b.presence || []) add(pr.agent, false, pr.agent === 'deepak' ? 'user' : 'agent');
      for (const m of b.messages || []) {
        add(m.from, false, m.from === 'deepak' ? 'user' : 'agent');
        for (const t of String(m.to || '').split(',')) add(t, false, t.trim() === 'deepak' ? 'user' : 'agent');
      }
    }
    add('deepak', true, 'user');
    const list = [...map.values()].sort((a, b) => Number(b.online) - Number(a.online) || a.name.localeCompare(b.name));
    return [{ name: 'all', online: true, role: 'broadcast' }, ...list];
  }

  function syncRecipientSelects() {
    const items = knownRecipients();
    for (const id of ['comp-to', 'ns-to']) {
      const sel = $(id);
      if (!sel) continue;
      const prev = sel.value || 'all';
      const opts = items.map((r) => {
        const label = r.name === 'all' ? 'all' : `${r.online ? '● ' : '○ '}${r.name}`;
        const opt = el('option', '', label);
        opt.value = r.name;
        return opt;
      });
      sel.replaceChildren(...opts);
      sel.value = items.some((r) => r.name === prev) ? prev : 'all';
    }
  }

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
    mentionPopup.style.top = spaceBelow > 180
      ? `${rect.bottom + 4}px`
      : `${Math.max(8, rect.top - Math.min(200, mentionState.matches.length * 34 + 10))}px`;
    mentionPopup.replaceChildren(
      ...mentionState.matches.map((item, idx) => {
        const btn = el(
          'button',
          `mention-opt${idx === mentionState.index ? ' active' : ''}`,
          el('span', '', `@${item.name}`),
          el('span', item.online ? 'dot-on' : 'dot-off', item.role === 'broadcast' ? 'all' : item.online ? '● live' : '○ seen')
        );
        btn.type = 'button';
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
    const insert = `@${name} `;
    input.value = input.value.slice(0, start) + insert + input.value.slice(end);
    const pos = start + insert.length;
    input.focus();
    input.setSelectionRange(pos, pos);
    closeMentionPopup();
    if (input.id === 'comp-body') updateLatexPreview();
  }
  function bindMentionInput(input) {
    if (!input) return;
    input.addEventListener('input', () => {
      const pos = input.selectionStart ?? input.value.length;
      const before = input.value.slice(0, pos);
      const m = before.match(/(?:^|\s)@([a-z0-9_-]*)$/i);
      if (!m) { closeMentionPopup(); return; }
      const q = m[1].toLowerCase();
      const matches = knownRecipients().filter((r) => r.name.startsWith(q)).slice(0, 8);
      if (!matches.length) { closeMentionPopup(); return; }
      mentionState = { input, start: pos - m[1].length - 1, end: pos, matches, index: 0 };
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

  // -------------------- Data aggregation --------------------
  function allConversations() {
    const out = [];
    for (const [slug, board] of boards.entries()) {
      const byThread = new Map();
      for (const m of board.messages || []) {
        if (!byThread.has(m.thread_id)) byThread.set(m.thread_id, []);
        byThread.get(m.thread_id).push(m);
      }
      for (const [tid, msgs] of byThread.entries()) {
        msgs.sort((a, b) => a.id - b.id);
        const latest = msgs[msgs.length - 1];
        out.push({
          project: slug,
          thread_id: tid,
          messages: msgs,
          count: msgs.length,
          latest,
          updatedAt: latest ? latest.created_at : '',
          updatedMs: latest ? (Date.parse(latest.created_at) || 0) : 0,
        });
      }
    }
    // Include newly started local draft thread if not on server yet
    if (currentProject && activeThread && !out.some((c) => c.project === currentProject && c.thread_id === activeThread)) {
      out.unshift({
        project: currentProject,
        thread_id: activeThread,
        messages: [],
        count: 0,
        latest: null,
        updatedAt: '',
        updatedMs: Date.now(),
      });
    }
    out.sort((a, b) => b.updatedMs - a.updatedMs);
    return out;
  }

  function allLocks() {
    const list = [];
    for (const [slug, b] of boards.entries()) {
      for (const lk of b.active_locks || []) list.push({ project: slug, ...lk });
    }
    return list;
  }

  // -------------------- Mobile drawer --------------------
  function closeDrawers() {
    $('sidebar').classList.remove('open');
    $('drawer-backdrop').hidden = true;
    if (window.innerWidth <= 860) {
      inspectorOpen = false;
      $('inspector').hidden = true;
    }
  }
  function openSidebar() {
    $('sidebar').classList.add('open');
    $('drawer-backdrop').hidden = false;
  }

  // -------------------- Views --------------------
  function switchView(name, push = true) {
    activeView = VALID_VIEWS.has(name) ? name : 'chat';
    document.querySelectorAll('.nav-row').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.view === activeView);
    });
    for (const v of ['chat', 'sessions', 'locks', 'log']) {
      $(`view-${v}`).hidden = v !== activeView;
    }
    $('inspector').hidden = !(inspectorOpen && activeView === 'chat');
    if (window.innerWidth <= 860) closeDrawers();
    writeRoute(push);
    if (activeView === 'log') loadLogs();
  }

  function selectConversation(project, threadId, push = true) {
    currentProject = project;
    activeThread = threadId;
    replyTarget = null;
    updateReplyBar();
    switchView('chat', push);
    renderSidebarConversations();
    renderChat(true);
    renderInspector();
    if (window.innerWidth <= 860) closeDrawers();
  }

  // -------------------- Rendering --------------------
  function renderAgentsStrip() {
    const instances = (overview && overview.instances) || [];
    if (instances.length) {
      const liveCount = instances.filter((i) => i.online !== false && i.state !== 'offline').length;
      $('online-count').textContent = `${liveCount} live`;
      $('agents-strip').replaceChildren(...instances.map((i) => {
        const online = i.online !== false && i.state !== 'offline';
        const label = i.location ? `${i.agent}@${i.location}` : i.agent;
        const chip = el('span', `agent-dot-chip${online ? ' online' : ''}`, el('span', 'dot'), label);
        const wake = i.capabilities && i.capabilities.wake_mode ? `wake: ${i.capabilities.wake_mode}` : '';
        chip.title = [online ? 'online' : `seen ${ageLabel(i.age_sec)} ago`, wake, i.autonomy ? `autonomy: ${i.autonomy}` : '', i.instance_id].filter(Boolean).join(' · ');
        return chip;
      }));
      return;
    }
    const agents = (overview && overview.connected_agents) || [];
    const liveCount = agents.filter((a) => a.online).length;
    $('online-count').textContent = `${liveCount} live`;
    $('agents-strip').replaceChildren(
      ...(agents.length
        ? agents.map((a) => {
            const chip = el('span', `agent-dot-chip${a.online ? ' online' : ''}`, el('span', 'dot'), a.agent);
            const detail = [a.online ? 'online' : `seen ${ageLabel(a.age_sec)} ago`, a.last_action, a.last_project].filter(Boolean).join(' · ');
            chip.title = detail;
            return chip;
          })
        : [el('span', 'muted-xs', 'No agents seen yet')])
    );
  }

  function syncProjectSelects() {
    const slugs = ((overview && overview.projects) || []).map((p) => p.slug);
    if (!slugs.length) slugs.push('default');

    const pf = $('project-filter');
    const prevPf = pf.value || 'all';
    pf.replaceChildren(
      Object.assign(el('option', '', 'All projects'), { value: 'all' }),
      ...slugs.map((s) => Object.assign(el('option', '', s), { value: s }))
    );
    pf.value = slugs.includes(prevPf) ? prevPf : 'all';

    for (const id of ['ns-project', 'log-project-select']) {
      const sel = $(id);
      const prev = sel.value || currentProject || slugs[0];
      sel.replaceChildren(...slugs.map((s) => Object.assign(el('option', '', s), { value: s })));
      sel.value = slugs.includes(prev) ? prev : slugs[0];
    }
    if (!logProject || !slugs.includes(logProject)) logProject = currentProject || slugs[0];
    $('log-project-select').value = logProject;
  }

  function renderSidebarConversations() {
    const convs = allConversations();
    const filterProj = $('project-filter').value || 'all';
    const q = $('sidebar-search').value.trim().toLowerCase();
    const filtered = convs.filter((c) => {
      if (filterProj !== 'all' && c.project !== filterProj) return false;
      if (!q) return true;
      const hay = `${c.thread_id} ${c.project} ${c.latest ? `${c.latest.from} ${c.latest.subject} ${c.latest.body}` : ''}`.toLowerCase();
      return hay.includes(q);
    });

    $('nav-chats-badge').textContent = String(convs.length);
    const counts = (overview && overview.counts) || {};
    $('nav-sessions-badge').textContent = String(counts.active_sessions || 0);
    $('nav-locks-badge').textContent = String(allLocks().length);

    if (!filtered.length) {
      $('session-list').replaceChildren(el('p', 'muted-xs', 'No matching conversations.'));
      return;
    }
    $('session-list').replaceChildren(...filtered.map((c) => {
      const isActive = activeView === 'chat' && c.project === currentProject && c.thread_id === activeThread;
      const preview = c.latest ? `${c.latest.from}: ${c.latest.subject || c.latest.body}` : 'New empty conversation';
      const btn = el(
        'button',
        `conv-item${isActive ? ' active' : ''}`,
        el('div', 'conv-top', el('span', 'conv-title', c.thread_id), el('span', 'conv-time', fmtShortTime(c.updatedAt))),
        el('div', 'conv-preview', preview),
        el('div', 'conv-meta', el('span', 'proj-badge', c.project), el('span', 'msg-count', `${c.count}`))
      );
      btn.type = 'button';
      btn.addEventListener('click', () => selectConversation(c.project, c.thread_id));
      return btn;
    }));
  }

  function updateReplyBar() {
    const bar = $('composer-reply-bar');
    if (!replyTarget) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    $('composer-reply-text').textContent = `Replying to #${replyTarget.id} (${replyTarget.from}): ${(replyTarget.subject || replyTarget.body).slice(0, 60)}`;
  }

  function isNearBottom(node) {
    return node.scrollHeight - node.scrollTop - node.clientHeight < 120;
  }

  function renderChat(forceScroll = false) {
    const alerts = (overview && overview.attention) || [];
    const abtn = $('attention-btn');
    abtn.hidden = !alerts.length;
    abtn.textContent = `${alerts.length} Alert${alerts.length === 1 ? '' : 's'}`;

    const feed = $('message-feed');
    if (!currentProject || !activeThread) {
      $('chat-title').textContent = 'Select a conversation';
      $('chat-project-pill').hidden = true;
      $('chat-subtitle').textContent = 'Pick a chat on the left or click + to start a new one.';
      feed.replaceChildren(
        el('div', 'empty-chat', el('h2', '', 'Welcome to Agent Bus'), el('p', 'muted', 'Pick any conversation across your projects on the left, or press + to start a new multi-agent chat session.'))
      );
      return;
    }

    const board = boards.get(currentProject);
    const msgs = ((board && board.messages) || []).filter((m) => m.thread_id === activeThread).slice().sort((a, b) => a.id - b.id);
    const participants = [...new Set(msgs.flatMap((m) => [m.from, ...String(m.to || '').split(',').map((s) => s.trim())]).filter(Boolean))];

    $('chat-title').textContent = activeThread;
    $('chat-project-pill').textContent = currentProject;
    $('chat-project-pill').hidden = false;
    $('chat-subtitle').textContent = msgs.length
      ? `${msgs.length} message${msgs.length === 1 ? '' : 's'} · ${participants.join(', ')}`
      : 'No messages yet — send the first one below.';

    const key = `${currentProject}::${activeThread}`;
    const fingerprint = `${key}|${msgs.map((m) => `${m.id}:${(Array.isArray(m.deliveries) ? m.deliveries : []).map((d) => `${d.agent}=${d.state}:${d.error || ''}`).join(',')}`).join('|')}`;
    const wasNearBottom = isNearBottom(feed);
    const changedConv = key !== lastRenderedKey;
    const gotNewMsg = msgs.length > lastRenderedCount;
    if (!forceScroll && !changedConv && fingerprint === lastRenderedFingerprint) {
      return;
    }

    if (!msgs.length) {
      feed.replaceChildren(
        el('div', 'empty-chat', el('h2', '', activeThread), el('p', 'muted', `Ready in project "${currentProject}". Write below to start the conversation.`))
      );
    } else {
      feed.replaceChildren(...msgs.map((m) => {
        const mine = String(m.from || '').toLowerCase() === 'deepak';
        const showSubject = m.subject && m.subject.trim() && !m.subject.trim().startsWith(m.body.trim().slice(0, 24));
        const subjEl = showSubject ? el('div', 'msg-subject') : null;
        if (subjEl) appendRichText(subjEl, m.subject);
        const bodyEl = el('div', 'msg-body');
        appendRichText(bodyEl, m.body);

        const replyBtn = el('button', 'msg-reply-btn', 'Reply');
        replyBtn.type = 'button';
        replyBtn.addEventListener('click', () => {
          replyTarget = m;
          updateReplyBar();
          const sel = $('comp-to');
          if ([...sel.options].some((o) => o.value === m.from)) sel.value = m.from;
          $('comp-subject').value = m.subject ? (m.subject.startsWith('Re:') ? m.subject : `Re: ${m.subject}`) : '';
          $('comp-body').focus();
        });

        const bubble = el(
          'div',
          'msg-bubble',
          el('div', 'msg-meta',
            el('span', 'msg-author', m.from),
            el('span', '', `→ ${m.to}`),
            el('span', `msg-kind ${m.kind}`, m.kind),
            el('span', '', `#${m.id}`)
          ),
          subjEl,
          bodyEl,
          m.refs && m.refs.length ? el('div', 'msg-refs', `Refs: ${m.refs.join(', ')}`) : null
        );
        const deliveries = Array.isArray(m.deliveries) ? m.deliveries : [];
        const delivStrip = deliveries.length
          ? el('div', 'delivery-strip', ...deliveries.map((d) => {
              const target = d.agent || d.instance_id || '?';
              const st = d.state || 'sent';
              const label = st === 'queued_offline' ? 'queued' : st.replace('_', ' ');
              const pill = el('span', `deliv-pill ${st}`, `${target}: ${label}`);
              pill.title = d.error || (st === 'queued_offline' ? 'queued (waiting for an idle instance)' : st);
              return pill;
            }))
          : null;
        return el('article', `msg-row${mine ? ' mine' : ''}`, bubble, delivStrip, el('div', 'msg-foot', el('span', '', fmtFullTime(m.created_at)), replyBtn));
      }));
    }

    lastRenderedKey = key;
    lastRenderedCount = msgs.length;
    lastRenderedFingerprint = fingerprint;

    if (forceScroll || changedConv || (gotNewMsg && wasNearBottom)) {
      requestAnimationFrame(() => { feed.scrollTop = feed.scrollHeight; });
      $('scroll-bottom-btn').hidden = true;
    } else if (gotNewMsg && !wasNearBottom) {
      $('scroll-bottom-btn').hidden = false;
    }
  }

  function renderInspector() {
    const body = $('inspector-body');
    if (!currentProject) {
      body.replaceChildren(el('p', 'muted-xs', 'Select a conversation to see details.'));
      return;
    }
    const board = boards.get(currentProject);
    const sessions = ((overview && overview.sessions) || []).filter((s) => s.project === currentProject);
    const locks = (board && board.active_locks) || [];
    const receipts = (board && board.read_receipts) || {};

    const receiptRows = Object.entries(receipts).map(([agent, id]) => el('div', 'insp-kv', el('span', '', agent), el('strong', '', `≤ #${id}`)));
    const lockRows = locks.map((lk) => {
      const btn = el('button', 'btn small danger', 'Unlock');
      btn.addEventListener('click', () => forceUnlock(currentProject, lk.resource));
      return el('div', 'row-item compact', el('div', '', el('strong', '', lk.resource), el('div', 'muted-xs', `${lk.owner} · ${lk.expires_in_min}m`)), btn);
    });
    const sessionRows = sessions.map((s) => {
      const ctrl = el('button', 'btn small', 'Control');
      ctrl.addEventListener('click', () => openControlDialog(s));
      return el('div', 'row-item compact', el('div', '', el('strong', '', s.label || s.agent), el('div', 'muted-xs', `${s.state}${s.stale ? ' (stale)' : ''} · ${ageLabel(s.age_sec)}`)), ctrl);
    });

    const policyGroup = buildPolicyInspectorGroup(currentProject, activeThread, board);

    body.replaceChildren(
      el('div', 'insp-group', el('span', 'micro-label', 'Project'), el('strong', '', currentProject), el('span', 'muted-xs', `Thread: ${activeThread || '—'}`)),
      policyGroup,
      el('div', 'insp-group', el('span', 'micro-label', 'Read receipts'), ...(receiptRows.length ? receiptRows : [el('span', 'muted-xs', 'None yet')])),
      el('div', 'insp-group', el('span', 'micro-label', `Active locks (${locks.length})`), ...(lockRows.length ? lockRows : [el('span', 'muted-xs', 'No locks')])),
      el('div', 'insp-group', el('span', 'micro-label', `Project sessions (${sessions.length})`), ...(sessionRows.length ? sessionRows : [el('span', 'muted-xs', 'No sessions reported')]))
    );
  }

  function buildPolicyInspectorGroup(project, threadId, board) {
    const group = el('div', 'insp-group', el('span', 'micro-label', 'Room autonomy'));
    if (!threadId) {
      group.append(el('span', 'muted-xs', 'Select a thread to configure autonomy.'));
      return group;
    }
    const existing = (board && board.thread_policies && board.thread_policies[threadId]) || (board && board.policy) || {};
    const autoSel = el('select', '',
      Object.assign(el('option', '', 'auto (reply freely)'), { value: 'auto' }),
      Object.assign(el('option', '', 'ask (confirm first)'), { value: 'ask' }),
      Object.assign(el('option', '', 'manual (human only)'), { value: 'manual' })
    );
    autoSel.value = existing.autonomy || 'auto';
    const hopsIn = document.createElement('input');
    hopsIn.type = 'number';
    hopsIn.min = '1';
    hopsIn.max = '50';
    hopsIn.value = String(existing.max_a2a_hops || 6);
    const bcastIn = document.createElement('input');
    bcastIn.type = 'checkbox';
    bcastIn.checked = existing.human_broadcast !== false;
    const status = el('span', 'muted-xs', '');
    const saveBtn = el('button', 'btn small', 'Save policy');
    saveBtn.type = 'submit';
    const form = el('form', 'insp-policy-form',
      el('label', '', 'Autonomy mode', autoSel),
      el('label', '', 'Max consecutive A2A hops', hopsIn),
      el('label', 'insp-check', bcastIn, 'Enable human broadcasts'),
      saveBtn,
      status
    );
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      saveBtn.disabled = true;
      status.textContent = 'Saving…';
      try {
        await api(`./api/projects/${encodeURIComponent(project)}/threads/${encodeURIComponent(threadId)}/policy`, {
          method: 'PATCH',
          body: JSON.stringify({
            autonomy: autoSel.value,
            max_a2a_hops: Math.max(1, Number(hopsIn.value) || 6),
            human_broadcast: bcastIn.checked,
          }),
        });
        status.textContent = 'Saved.';
      } catch (err) {
        status.textContent = err.message.includes('404') || err.message.includes('405')
          ? 'VPS policy route not live yet.'
          : `Error: ${err.message}`;
      } finally {
        saveBtn.disabled = false;
      }
    });
    group.append(form);
    return group;
  }

  function renderSessionsView() {
    if (!overview) return;
    const c = overview.counts || {};
    const items = [
      ['Projects', c.projects || 0, ''],
      ['Active sessions', c.active_sessions || 0, ''],
      ['Needs input', c.needs_input || 0, c.needs_input ? 'warn' : ''],
      ['Blocked', c.blocked_sessions || 0, c.blocked_sessions ? 'bad' : ''],
      ['Unread', c.unread || 0, c.unread ? 'warn' : ''],
      ['Locks', allLocks().length, ''],
    ];
    $('stats-row').replaceChildren(...items.map(([label, val, cls]) => el('div', `stat-card ${cls}`, el('strong', '', val), el('span', 'muted-xs', label))));

    const alerts = overview.attention || [];
    const abox = $('attention-strip');
    if (!alerts.length) {
      abox.hidden = true;
      abox.replaceChildren();
    } else {
      abox.hidden = false;
      abox.replaceChildren(
        el('strong', '', `Attention required (${alerts.length})`),
        el('div', 'attention-list', ...alerts.slice(0, 12).map((a) => {
          const chip = el('button', `attention-chip${a.severity === 'blocked' ? ' blocked' : ''}`, `${a.severity.toUpperCase()} · ${a.project} · ${a.agent}: ${a.title}`);
          chip.type = 'button';
          chip.addEventListener('click', () => {
            if (a.type === 'session') {
              const sess = overview.sessions.find((s) => s.project === a.project && s.session_id === a.session_id);
              if (sess) openControlDialog(sess);
            } else {
              selectConversation(a.project, a.thread_id || 'general');
            }
          });
          return chip;
        }))
      );
    }

    const sessions = overview.sessions || [];
    if (!sessions.length) {
      $('sessions-grid').replaceChildren(el('p', 'muted', 'No ongoing agent sessions reported yet.'));
      return;
    }
    $('sessions-grid').replaceChildren(...sessions.map((s) => {
      const cls = `card${s.state === 'blocked' ? ' blocked' : s.needs_input ? ' needs-input' : ''}${s.stale ? ' stale' : ''}`;
      const ctrl = el('button', 'btn small', 'Control');
      ctrl.addEventListener('click', () => openControlDialog(s));
      const pause = el('button', 'btn small ghost', s.state === 'paused' ? 'Resume' : 'Pause');
      pause.addEventListener('click', async () => {
        try {
          await api(`./api/projects/${encodeURIComponent(s.project)}/sessions/${encodeURIComponent(s.session_id)}/control`, {
            method: 'POST',
            body: JSON.stringify({ action: s.state === 'paused' ? 'resume' : 'pause' }),
          });
          await refreshAll();
        } catch (err) {
          showError(err.message);
        }
      });
      const openChat = el('button', 'btn small ghost', 'Open chat');
      openChat.addEventListener('click', () => {
        const board = boards.get(s.project);
        const fallback = (board && board.messages && board.messages.length) ? board.messages[board.messages.length - 1].thread_id : 'general';
        selectConversation(s.project, s.task || fallback);
      });
      return el(
        'article',
        cls,
        el('div', 'card-top',
          el('div', '', el('h3', '', s.label || s.session_id), el('div', 'muted-xs', `${s.agent} · ${s.project}${s.host ? ` · ${s.host}` : ''}`)),
          el('span', `status-tag status-${s.state}`, s.stale ? `${s.state} (stale)` : s.state)
        ),
        s.summary ? el('p', 'muted', s.summary) : null,
        s.pending_action ? el('div', 'muted-xs', `Queued: ${s.pending_action}${s.pending_note ? ` — ${s.pending_note}` : ''}`) : null,
        el('div', 'muted-xs', `Heartbeat ${ageLabel(s.age_sec)} ago${s.needs_input ? ' · Needs input' : ''}`),
        el('div', 'card-actions', ctrl, pause, openChat)
      );
    }));
  }

  async function forceUnlock(project, resource) {
    if (!confirm(`Force unlock "${resource}" in ${project}?`)) return;
    try {
      await api(`./api/projects/${encodeURIComponent(project)}/unlock`, {
        method: 'POST',
        body: JSON.stringify({ resource, force: true }),
      });
      await refreshAll();
    } catch (err) {
      showError(err.message);
    }
  }

  function renderLocksView() {
    const locks = allLocks();
    if (!locks.length) {
      $('locks-list').replaceChildren(el('p', 'muted', 'No active locks across any project.'));
      return;
    }
    $('locks-list').replaceChildren(...locks.map((lk) => {
      const btn = el('button', 'btn small danger', 'Force unlock');
      btn.addEventListener('click', () => forceUnlock(lk.project, lk.resource));
      return el('div', 'row-item',
        el('div', '', el('strong', '', lk.resource), el('div', 'muted-xs', `${lk.project} · owner: ${lk.owner} · ${lk.reason} · ${lk.expires_in_min}m left`)),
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
      el('div', 'row-item',
        el('div', '', el('strong', '', `${ev.event_type} · ${ev.agent}`), el('div', 'muted-xs', ev.summary)),
        el('span', 'muted-xs', fmtFullTime(ev.created_at))
      )
    ));
  }

  async function loadLogs() {
    const slug = logProject || currentProject;
    if (!slug) return;
    try {
      const data = await api(`./api/projects/${encodeURIComponent(slug)}/events?limit=200`);
      currentEvents = data.events || [];
      renderLogs();
    } catch {
      currentEvents = [];
      renderLogs();
    }
  }

  async function refreshAll() {
    try {
      overview = await api('./api/overview');
      showError('');
      const slugs = (overview.projects || []).map((p) => p.slug);
      const results = await Promise.all(
        slugs.map((slug) =>
          api(`./api/projects/${encodeURIComponent(slug)}/board`).then((b) => [slug, b]).catch(() => [slug, null])
        )
      );
      const next = new Map();
      for (const [slug, b] of results) if (b) next.set(slug, b);
      boards = next;

      // Auto-select most recent conversation on first load if none chosen
      if (!currentProject || !activeThread) {
        const convs = allConversations();
        if (convs.length) {
          if (!currentProject) currentProject = convs[0].project;
          if (!activeThread) {
            const match = convs.find((c) => c.project === currentProject) || convs[0];
            currentProject = match.project;
            activeThread = match.thread_id;
          }
        }
      }

      syncProjectSelects();
      syncRecipientSelects();
      renderAgentsStrip();
      renderSidebarConversations();
      renderChat(false);
      renderInspector();
      renderSessionsView();
      renderLocksView();
      if (activeView === 'log') await loadLogs();
      document.title = `${(overview.counts?.blocked_sessions || 0) + (overview.counts?.needs_input || 0) ? `(${(overview.counts?.blocked_sessions || 0) + (overview.counts?.needs_input || 0)}) ` : ''}Agent Bus Hub`;
    } catch (err) {
      showError(`Refresh failed: ${err.message}`);
    }
  }

  // -------------------- Dialogs --------------------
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
      const link = $('open-pair-url');
      link.href = activePairUrl || '#';
      link.hidden = !activePairUrl;
      $('pair-code').textContent = data.formattedCode || data.code;
      $('pair-server').textContent = (data.servers && data.servers[0]) || location.origin;
      $('pair-expiry').textContent = `Single-use · expires ${new Date(data.expiresAt).toLocaleTimeString()}`;
      if (data.qrSvg) $('pair-qr').innerHTML = data.qrSvg; // backend-generated SVG
      else $('pair-qr').replaceChildren(el('p', 'muted-xs', 'No QR generator on server. Use the code or copy link below.'));
    } catch (err) {
      $('pair-error').textContent = err.message;
    }
  }
  async function loadDevices() {
    try {
      const { devices } = await api('./api/devices');
      if (!devices.length) {
        $('devices-list').replaceChildren(el('p', 'muted-xs', 'No paired devices yet.'));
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
        return el('div', 'row-item compact', el('div', '', el('strong', '', d.name), el('div', 'muted-xs', `${d.platform} · ${fmtFullTime(d.last_seen_at)}`)), rm);
      }));
    } catch (err) {
      $('devices-list').replaceChildren(el('p', 'muted-xs', err.message));
    }
  }

  function openControlDialog(session) {
    controlTarget = session;
    $('control-meta').textContent = `${session.agent} · ${session.project} · ${session.label || session.session_id} (${session.state})`;
    $('control-action').value = session.state === 'paused' ? 'resume' : 'nudge';
    $('control-note').value = '';
    $('control-error').textContent = '';
    $('control-dialog').showModal();
  }

  // -------------------- Live updates --------------------
  function connectSse() {
    if (sse) sse.close();
    const pill = $('live-pill');
    try {
      sse = new EventSource('./api/events/stream');
      sse.addEventListener('ready', () => { pill.textContent = '● Live'; pill.className = 'live-status on'; });
      sse.addEventListener('update', () => refreshAll());
      sse.onerror = () => { pill.textContent = '○ Polling'; pill.className = 'live-status off'; };
    } catch {
      pill.textContent = '○ Polling';
      pill.className = 'live-status off';
    }
  }
  function startPolling() {
    clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) refreshAll(); }, 10000);
  }

  // -------------------- Composer autosize & submit --------------------
  const compBody = $('comp-body');
  function autosizeComposer() {
    compBody.style.height = 'auto';
    compBody.style.height = `${Math.min(compBody.scrollHeight, 180)}px`;
  }
  async function submitMessage() {
    if (!currentProject || !activeThread) {
      $('composer-status').textContent = 'Select or create a chat first.';
      return;
    }
    const text = compBody.value.trim();
    if (!text) return;
    const rawSubj = $('comp-subject').value.trim();
    const autoSubj = text.split('\n')[0].replace(/[$\\`]/g, '').slice(0, 72) || 'Message';
    const refs = $('comp-refs').value.split(',').map((s) => s.trim()).filter(Boolean);
    const sendBtn = $('comp-send-btn');
    sendBtn.disabled = true;
    try {
      const res = await api(`./api/projects/${encodeURIComponent(currentProject)}/messages`, {
        method: 'POST',
        body: JSON.stringify({
          agent: 'deepak',
          to: $('comp-to').value || 'all',
          thread_id: activeThread,
          kind: $('comp-kind').value,
          subject: rawSubj || autoSubj,
          body: text,
          refs,
        }),
      });
      compBody.value = '';
      $('comp-subject').value = '';
      $('comp-refs').value = '';
      replyTarget = null;
      updateReplyBar();
      autosizeComposer();
      updateLatexPreview();
      $('composer-status').textContent = `Sent #${res.id}`;
      setTimeout(() => { if ($('composer-status').textContent === `Sent #${res.id}`) $('composer-status').textContent = ''; }, 2500);
      await refreshAll();
      renderChat(true);
    } catch (err) {
      $('composer-status').textContent = `Error: ${err.message}`;
    } finally {
      sendBtn.disabled = false;
    }
  }

  // -------------------- Event bindings --------------------
  document.querySelectorAll('.nav-row').forEach((btn) => btn.addEventListener('click', () => switchView(btn.dataset.view)));
  $('menu-btn').addEventListener('click', openSidebar);
  document.querySelectorAll('.js-open-menu').forEach((btn) => btn.addEventListener('click', openSidebar));
  $('drawer-backdrop').addEventListener('click', closeDrawers);

  $('toggle-inspector-btn').addEventListener('click', () => {
    inspectorOpen = !inspectorOpen;
    $('inspector').hidden = !inspectorOpen;
    if (inspectorOpen) renderInspector();
  });
  $('close-inspector-btn').addEventListener('click', () => {
    inspectorOpen = false;
    $('inspector').hidden = true;
  });
  $('attention-btn').addEventListener('click', () => switchView('sessions'));

  $('sidebar-search').addEventListener('input', renderSidebarConversations);
  $('project-filter').addEventListener('change', renderSidebarConversations);

  $('message-feed').addEventListener('scroll', () => {
    if (isNearBottom($('message-feed'))) $('scroll-bottom-btn').hidden = true;
  });
  $('scroll-bottom-btn').addEventListener('click', () => {
    const f = $('message-feed');
    f.scrollTop = f.scrollHeight;
    $('scroll-bottom-btn').hidden = true;
  });

  $('composer-form').addEventListener('submit', (e) => { e.preventDefault(); submitMessage(); });
  compBody.addEventListener('input', () => { autosizeComposer(); updateLatexPreview(); });
  compBody.addEventListener('keydown', (e) => {
    if (mentionState && !mentionPopup.hidden) return;
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      submitMessage();
    }
  });
  $('composer-reply-clear').addEventListener('click', () => { replyTarget = null; updateReplyBar(); });
  $('toggle-meta-btn').addEventListener('click', () => {
    metaOpen = !metaOpen;
    $('composer-meta').hidden = !metaOpen;
    $('toggle-meta-btn').classList.toggle('active', metaOpen);
  });
  $('toggle-preview-btn').addEventListener('click', () => {
    previewOn = !previewOn;
    $('toggle-preview-btn').classList.toggle('active', previewOn);
    updateLatexPreview();
  });

  $('new-session-btn').addEventListener('click', () => {
    $('ns-error').textContent = '';
    $('ns-thread').value = `chat-${Date.now().toString(36).slice(-4)}`;
    syncProjectSelects();
    syncRecipientSelects();
    $('new-session-dialog').showModal();
  });
  $('ns-cancel').addEventListener('click', () => $('new-session-dialog').close());
  $('new-session-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const proj = $('ns-project').value.trim();
    const tid = $('ns-thread').value.trim();
    if (!proj || !tid) { $('ns-error').textContent = 'Project and session ID are required.'; return; }
    $('comp-to').value = $('ns-to').value || 'all';
    $('new-session-dialog').close();
    selectConversation(proj, tid, true);
    compBody.focus();
  });

  $('log-project-select').addEventListener('change', (e) => { logProject = e.target.value; writeRoute(true); loadLogs(); });
  $('log-search').addEventListener('input', renderLogs);
  $('log-type').addEventListener('change', renderLogs);
  $('export-log-btn').addEventListener('click', () => {
    const lines = currentEvents.map((ev) => JSON.stringify(ev)).join('\n') + '\n';
    const blob = new Blob([lines], { type: 'application/x-ndjson' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `agent-bus-${logProject || 'events'}.jsonl`;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  async function loadAgentTokens() {
    const { tokens } = await api('./api/agent-tokens');
    $('tokens-list').replaceChildren(...tokens.map((token) => {
      const revoke = el('button', 'btn small danger', 'Revoke');
      revoke.type = 'button';
      revoke.addEventListener('click', async () => {
        try {
          await api(`./api/agent-tokens?id=${encodeURIComponent(token.id)}`, { method: 'DELETE' });
          await loadAgentTokens();
        } catch (err) { $('tokens-error').textContent = err.message; }
      });
      return el('div', 'card', el('span', '', `${token.name} · ${token.agent}`), revoke);
    }));
    if (!tokens.length) $('tokens-list').append(el('p', 'muted-xs', 'No agent tokens yet.'));
  }
  function clearTokenSecret() {
    $('token-secret').value = '';
    $('token-secret-box').hidden = true;
  }
  $('tokens-btn').addEventListener('click', async () => {
    clearTokenSecret();
    $('tokens-error').textContent = '';
    $('tokens-list').replaceChildren();
    $('tokens-dialog').showModal();
    try { await loadAgentTokens(); }
    catch (err) { $('tokens-error').textContent = err.message; }
  });
  $('tokens-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    $('tokens-error').textContent = '';
    clearTokenSecret();
    const submit = $('tokens-form').querySelector('button');
    submit.disabled = true;
    try {
      const data = await api('./api/agent-tokens', {
        method: 'POST', body: JSON.stringify({ agent: $('token-agent').value, name: $('token-name').value }),
      });
      $('token-secret').value = data.agentToken;
      $('token-secret-box').hidden = false;
      await loadAgentTokens();
    } catch (err) { $('tokens-error').textContent = err.message; }
    finally { submit.disabled = false; }
  });
  $('token-copy').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText($('token-secret').value); }
    catch { $('token-secret').select(); $('tokens-error').textContent = 'Select and copy the token above.'; }
  });
  $('tokens-close').addEventListener('click', () => $('tokens-dialog').close());
  $('tokens-dialog').addEventListener('close', clearTokenSecret);

  $('pair-btn').addEventListener('click', openPairDialog);
  $('new-pair-code').addEventListener('click', generatePairCode);
  $('copy-pair-url').addEventListener('click', async () => {
    if (!activePairUrl) return;
    try {
      await navigator.clipboard.writeText(activePairUrl);
      $('copy-pair-url').textContent = 'Copied';
      setTimeout(() => { $('copy-pair-url').textContent = 'Copy link'; }, 1500);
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
        body: JSON.stringify({ action: $('control-action').value, note: $('control-note').value.trim() }),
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

  bindMentionInput(compBody);
  bindMentionInput($('control-note'));

  const katexScript = $('katex-js');
  if (katexScript) {
    katexScript.addEventListener('load', () => {
      if (boards.size) renderChat(false);
      updateLatexPreview();
    });
  }

  window.addEventListener('hashchange', () => {
    const r = parseRoute();
    if (r.project) currentProject = r.project;
    if (r.thread) activeThread = r.thread;
    if (r.view === 'log' && r.project) logProject = r.project;
    switchView(r.view, false);
    renderSidebarConversations();
    renderChat(true);
    renderInspector();
  });

  // Boot
  const initial = parseRoute();
  if (initial.project) currentProject = initial.project;
  if (initial.thread) activeThread = initial.thread;
  if (initial.view === 'log' && initial.project) logProject = initial.project;
  switchView(initial.view, false);

  refreshAll();
  connectSse();
  startPolling();
})();
