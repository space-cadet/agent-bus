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

  const VALID_VIEWS = new Set(['chat', 'projects', 'agents', 'apps', 'locks', 'log']);
  const INLINE_RE = /(`[^`\n]+`)|(\$\$[\s\S]+?\$\$)|(\\\[[\s\S]+?\\\])|(\\\([\s\S]+?\\\))|(\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$(?!\d))|(\\\$)|(\[([^\]\n]+)\]\(((?:https?:\/\/|file:\/\/|\.\.?\/|(?:\/[A-Za-z0-9._~-]+){2,})[^\s)]*)\))|(\*\*([^*\n]+?)\*\*)|(~~([^~\n]+?)~~)|(\*(?!\s)([^*\n]+?)(?<!\s)\*)/g;

  let overview = null;
  let catalogCache = null;
  let boards = new Map(); // slug -> board JSON
  let activeView = 'chat';
  let currentProject = '';
  let activeThread = '';
  let selectedProjectDetail = '';
  let replyTarget = null;
  let currentEvents = [];
  let logProject = '';
  let activePairUrl = '';
  let controlTarget = null;
  let addProjectMode = 'workspace';
  let selectedDiscovered = null;
  let editingProject = null;
  let pollTimer = null;
  let sse = null;
  let mentionState = null;
  let previewOn = false;
  let metaOpen = false;
  let inspectorOpen = false;
  let lastRenderedKey = '';
  let lastRenderedCount = 0;
  let lastRenderedFingerprint = '';
  let projectDetailDirty = false;
  let projectDetailDirtySlug = '';
  let inspectorAccessDirty = false;
  let inspectorPolicyDirty = false;
  let inspectorDirtyKey = '';
  let appChatsData = [];
  let appChatFilter = 'all';
  let activeAppChat = null;

  // -------------------- Routing --------------------
  function parseRoute() {
    const raw = (location.hash || '').replace(/^#/, '');
    if (!raw) return { view: 'chat', project: '', thread: '' };
    const [tabPart, queryPart] = raw.split('?');
    const mapped = tabPart === 'threads' ? 'chat' : tabPart === 'sessions' ? 'agents' : tabPart;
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
    } else if (activeView === 'projects' && selectedProjectDetail) {
      qs.set('project', selectedProjectDetail);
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

  function appendInlineRich(parent, text) {
    const src = String(text || '');
    const re = new RegExp(INLINE_RE.source, 'g');
    let lastIdx = 0;
    let match;
    while ((match = re.exec(src)) !== null) {
      if (match.index > lastIdx) appendMentions(parent, src.slice(lastIdx, match.index));
      if (match[1]) parent.append(el('code', 'msg-code', match[1].slice(1, -1)));
      else if (match[2]) parent.append(renderMathNode(match[2].slice(2, -2).trim(), true));
      else if (match[3]) parent.append(renderMathNode(match[3].slice(2, -2).trim(), true));
      else if (match[4]) parent.append(renderMathNode(match[4].slice(2, -2).trim(), false));
      else if (match[5]) parent.append(renderMathNode(match[5].slice(1, -1).trim(), false));
      else if (match[6]) parent.append(document.createTextNode('$'));
      else if (match[7]) {
        const label = match[8];
        const url = match[9];
        if (/^https?:\/\//i.test(url)) {
          const a = el('a', 'md-link');
          appendInlineRich(a, label);
          a.href = url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          parent.append(a);
        } else {
          const clean = label.startsWith('`') && label.endsWith('`') && label.length > 2 ? label.slice(1, -1) : label;
          const chip = el('code', 'msg-code md-file', clean);
          chip.title = url.replace(/^file:\/\//i, '');
          parent.append(chip);
        }
      } else if (match[10]) {
        const s = el('strong', '');
        appendInlineRich(s, match[11]);
        parent.append(s);
      } else if (match[12]) {
        const d = el('del', '');
        appendInlineRich(d, match[13]);
        parent.append(d);
      } else if (match[14]) {
        const em = el('em', '');
        appendInlineRich(em, match[15]);
        parent.append(em);
      }
      lastIdx = match.index + match[0].length;
    }
    if (lastIdx < src.length) appendMentions(parent, src.slice(lastIdx));
  }

  function splitTableRow(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
  }

  function appendMarkdown(parent, text) {
    const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
    let i = 0;
    const isBlockStart = (ln) =>
      /^```/.test(ln.trim()) ||
      /^\$\$/.test(ln.trim()) ||
      /^\\\[/.test(ln.trim()) ||
      /^#{1,6}\s+/.test(ln) ||
      /^>\s?/.test(ln) ||
      /^\s*[-*+]\s+/.test(ln) ||
      /^\s*\d+\.\s+/.test(ln) ||
      /^\s*([-*_])\1{2,}\s*$/.test(ln);

    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }

      if (/^```/.test(line.trim())) {
        const codeLines = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i].trim())) {
          codeLines.push(lines[i]);
          i++;
        }
        if (i < lines.length) i++;
        parent.append(el('pre', 'md-pre', el('code', '', codeLines.join('\n'))));
        continue;
      }

      const trimmed = line.trim();
      if (trimmed.startsWith('$$')) {
        const rest = trimmed.slice(2);
        const endIdx = rest.indexOf('$$');
        if (endIdx >= 0) {
          parent.append(renderMathNode(rest.slice(0, endIdx).trim(), true));
          const tail = rest.slice(endIdx + 2).trim();
          if (tail) {
            const p = el('p', 'md-p');
            appendInlineRich(p, tail);
            parent.append(p);
          }
          i++;
          continue;
        }
        const buf = [rest];
        i++;
        while (i < lines.length) {
          const idx = lines[i].indexOf('$$');
          if (idx >= 0) {
            buf.push(lines[i].slice(0, idx));
            i++;
            break;
          }
          buf.push(lines[i]);
          i++;
        }
        parent.append(renderMathNode(buf.join('\n').trim(), true));
        continue;
      }
      if (trimmed.startsWith('\\[')) {
        const rest = trimmed.slice(2);
        const endIdx = rest.indexOf('\\]');
        if (endIdx >= 0) {
          parent.append(renderMathNode(rest.slice(0, endIdx).trim(), true));
          const tail = rest.slice(endIdx + 2).trim();
          if (tail) {
            const p = el('p', 'md-p');
            appendInlineRich(p, tail);
            parent.append(p);
          }
          i++;
          continue;
        }
        const buf = [rest];
        i++;
        while (i < lines.length) {
          const idx = lines[i].indexOf('\\]');
          if (idx >= 0) {
            buf.push(lines[i].slice(0, idx));
            i++;
            break;
          }
          buf.push(lines[i]);
          i++;
        }
        parent.append(renderMathNode(buf.join('\n').trim(), true));
        continue;
      }

      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
        parent.append(el('hr', 'md-hr'));
        i++;
        continue;
      }

      const hm = line.match(/^(#{1,6})\s+(.*)$/);
      if (hm) {
        const h = el(`h${Math.min(4, hm[1].length)}`, 'md-h');
        appendInlineRich(h, hm[2]);
        parent.append(h);
        i++;
        continue;
      }

      if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
        const headers = splitTableRow(line);
        i += 2;
        const tbody = el('tbody', '');
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          const tr = el('tr', '');
          for (const cell of splitTableRow(lines[i])) {
            const td = el('td', '');
            appendInlineRich(td, cell);
            tr.append(td);
          }
          tbody.append(tr);
          i++;
        }
        const thead = el('thead', '', el('tr', '', ...headers.map((h) => {
          const th = el('th', '');
          appendInlineRich(th, h);
          return th;
        })));
        parent.append(el('div', 'md-table-wrap', el('table', 'md-table', thead, tbody)));
        continue;
      }

      if (/^>\s?/.test(line)) {
        const qLines = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) {
          qLines.push(lines[i].replace(/^>\s?/, ''));
          i++;
        }
        const bq = el('blockquote', 'md-quote');
        appendMarkdown(bq, qLines.join('\n'));
        parent.append(bq);
        continue;
      }

      if (/^\s*[-*+]\s+/.test(line)) {
        const ul = el('ul', 'md-list');
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          const li = el('li', '');
          appendInlineRich(li, lines[i].replace(/^\s*[-*+]\s+/, ''));
          ul.append(li);
          i++;
        }
        parent.append(ul);
        continue;
      }

      if (/^\s*\d+\.\s+/.test(line)) {
        const ol = el('ol', 'md-list');
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          const li = el('li', '');
          appendInlineRich(li, lines[i].replace(/^\s*\d+\.\s+/, ''));
          ol.append(li);
          i++;
        }
        parent.append(ol);
        continue;
      }

      const pLines = [];
      const startI = i;
      while (i < lines.length && lines[i].trim() && (i === startI || !isBlockStart(lines[i]))) {
        if (i > startI && lines[i].includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) break;
        pLines.push(lines[i]);
        i++;
      }
      if (i === startI) {
        pLines.push(lines[i]);
        i++;
      }
      const p = el('p', 'md-p');
      pLines.forEach((pl, idx) => {
        if (idx > 0) p.append(document.createElement('br'));
        appendInlineRich(p, pl);
      });
      parent.append(p);
    }
  }

  function appendRichText(parent, text) {
    appendMarkdown(parent, text);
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

  function knownAgentsOnly() {
    const set = new Set();
    if (overview) {
      for (const i of overview.instances || []) if (i.agent) set.add(String(i.agent).toLowerCase());
      for (const a of overview.connected_agents || []) if (a.agent) set.add(String(a.agent).toLowerCase());
      for (const p of overview.projects || []) {
        for (const a of p.default_team || []) set.add(String(a).toLowerCase());
        for (const a of Object.keys(p.workspace_auth || {})) set.add(String(a).toLowerCase());
      }
    }
    set.delete('deepak');
    set.delete('all');
    if (!set.size) ['claude', 'codex', 'neon'].forEach((a) => set.add(a));
    return [...set].sort();
  }

  function projectMetaFor(slug) {
    const board = boards.get(slug);
    if (board && board.project_meta) return board.project_meta;
    const ovProj = ((overview && overview.projects) || []).find((p) => p.slug === slug);
    return ovProj || null;
  }

  function projectDisplayTitle(slug) {
    const m = projectMetaFor(slug);
    return (m && m.title) || slug;
  }

  function threadDisplayTitle(project, threadId) {
    const board = boards.get(project);
    const pol = board && board.thread_policies && board.thread_policies[threadId];
    return (pol && pol.title) || threadId;
  }

  // -------------------- Data aggregation --------------------
  function allConversations() {
    const out = [];
    for (const [slug, board] of boards.entries()) {
      const meta = projectMetaFor(slug);
      if (meta && meta.archived && slug !== currentProject) continue;
      const byThread = new Map();
      for (const m of board.messages || []) {
        if (!byThread.has(m.thread_id)) byThread.set(m.thread_id, []);
        byThread.get(m.thread_id).push(m);
      }
      for (const t of board.threads || []) {
        if (!byThread.has(t.thread_id)) byThread.set(t.thread_id, []);
      }
      for (const [tid, msgs] of byThread.entries()) {
        msgs.sort((a, b) => a.id - b.id);
        const latest = msgs[msgs.length - 1] || null;
        const pol = (board.thread_policies && board.thread_policies[tid]) || {};
        out.push({
          project: slug,
          projectTitle: projectDisplayTitle(slug),
          thread_id: tid,
          title: pol.title || tid,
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
        projectTitle: projectDisplayTitle(currentProject),
        thread_id: activeThread,
        title: threadDisplayTitle(currentProject, activeThread),
        messages: [],
        count: 0,
        latest: null,
        updatedAt: '',
        updatedMs: Date.now(),
      });
    }
    out.sort((a, b) => (b.updatedMs - a.updatedMs) || a.title.localeCompare(b.title));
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
    const mapped = name === 'sessions' ? 'agents' : name;
    activeView = VALID_VIEWS.has(mapped) ? mapped : 'chat';
    document.querySelectorAll('.nav-row').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.view === activeView);
    });
    for (const v of ['chat', 'projects', 'agents', 'apps', 'locks', 'log']) {
      $(`view-${v}`).hidden = v !== activeView;
    }
    $('inspector').hidden = !(inspectorOpen && activeView === 'chat');
    if (window.innerWidth <= 860) closeDrawers();
    writeRoute(push);
    if (activeView === 'log') loadLogs();
    if (activeView === 'projects') renderProjectsView();
    if (activeView === 'agents') renderAgentsView();
    if (activeView === 'apps') loadAppChats();
  }

  function openProjectWorkspace(slug, push = true) {
    if (selectedProjectDetail !== slug) {
      projectDetailDirty = false;
      projectDetailDirtySlug = '';
    }
    selectedProjectDetail = slug;
    switchView('projects', push);
    renderProjectsView();
  }

  function selectConversation(project, threadId, push = true) {
    const nextKey = `${project}::${threadId}`;
    if (inspectorDirtyKey !== nextKey) {
      inspectorAccessDirty = false;
      inspectorPolicyDirty = false;
      inspectorDirtyKey = nextKey;
    }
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
  function fmtResetEta(unixSec) {
    if (!unixSec || Number.isNaN(unixSec)) return '';
    const diff = Math.round(unixSec - Date.now() / 1000);
    if (diff <= 0) return 'resets now';
    if (diff < 60) return `resets in ${diff}s`;
    if (diff < 3600) return `resets in ${Math.round(diff / 60)}m`;
    if (diff < 86400) {
      const h = Math.floor(diff / 3600);
      const m = Math.round((diff % 3600) / 60);
      return m > 0 ? `resets in ${h}h ${m}m` : `resets in ${h}h`;
    }
    const d = Math.floor(diff / 86400);
    const h = Math.round((diff % 86400) / 3600);
    return h > 0 ? `resets in ${d}d ${h}h` : `resets in ${d}d`;
  }

  function fmtCompactNum(n) {
    const val = Number(n);
    if (!Number.isFinite(val)) return '';
    if (val >= 1e9) return `${(val / 1e9).toFixed(1)}B`;
    if (val >= 1e6) return `${(val / 1e6).toFixed(1)}M`;
    if (val >= 1e3) return `${(val / 1e3).toFixed(1)}k`;
    return String(Math.round(val));
  }

  function activeDeliveryFor(inst) {
    const list = (overview && overview.active_deliveries) || [];
    return list.find((d) => d.instance_id === inst.instance_id)
      || list.find((d) => !d.instance_id && d.agent === inst.agent)
      || null;
  }

  function renderAgentsStrip() {
    const instances = (overview && overview.instances) || [];
    if (instances.length) {
      const liveCount = instances.filter((i) => i.online !== false && i.state !== 'offline').length;
      $('online-count').textContent = `${liveCount} live`;
      $('agents-strip').replaceChildren(...instances.map((i) => {
        const online = i.online !== false && i.state !== 'offline';
        const act = (i.activity && typeof i.activity === 'object') ? i.activity : activeDeliveryFor(i);
        const busy = online && (i.state === 'busy' || Boolean(act));
        const label = i.location ? `${i.agent}@${i.location}` : i.agent;
        const chip = el('span', `agent-dot-chip${online ? ' online' : ''}${busy ? ' busy' : ''}`, el('span', 'dot'), label);
        const wake = i.capabilities && i.capabilities.wake_mode ? `wake: ${i.capabilities.wake_mode}` : '';
        const actText = act ? `working: ${act.project}/${act.thread_id} #${act.message_id}` : '';
        const defModel = i.telemetry && i.telemetry.default_model ? `model: ${i.telemetry.default_model}` : '';
        chip.title = [online ? (busy ? 'busy' : 'online') : `seen ${ageLabel(i.age_sec)} ago`, actText, defModel, wake, i.autonomy ? `autonomy: ${i.autonomy}` : '', i.instance_id].filter(Boolean).join(' · ');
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
    const projList = ((overview && overview.projects) || []).filter((p) => !p.archived || p.slug === currentProject);
    const slugs = projList.map((p) => p.slug);
    if (!slugs.length) slugs.push('default');
    const labelOf = (s) => {
      const p = projList.find((x) => x.slug === s);
      return p && p.title && p.title !== s ? `${p.title} (${s})` : s;
    };

    const pf = $('project-filter');
    const prevPf = pf.value || 'all';
    pf.replaceChildren(
      Object.assign(el('option', '', 'All projects'), { value: 'all' }),
      ...slugs.map((s) => Object.assign(el('option', '', labelOf(s)), { value: s }))
    );
    pf.value = slugs.includes(prevPf) ? prevPf : 'all';

    for (const id of ['ns-project', 'log-project-select']) {
      const sel = $(id);
      const prev = sel.value || currentProject || slugs[0];
      sel.replaceChildren(...slugs.map((s) => Object.assign(el('option', '', labelOf(s)), { value: s })));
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
      const hay = `${c.title} ${c.thread_id} ${c.projectTitle} ${c.project} ${c.latest ? `${c.latest.from} ${c.latest.subject} ${c.latest.body}` : ''}`.toLowerCase();
      return hay.includes(q);
    });

    $('nav-chats-badge').textContent = String(convs.length);
    const activeProjs = ((overview && overview.projects) || []).filter((p) => !p.archived);
    $('nav-projects-badge').textContent = String(activeProjs.length);
    const instances = (overview && overview.instances) || [];
    const liveAgents = instances.length
      ? instances.filter((i) => i.online !== false && i.state !== 'offline').length
      : ((overview && overview.connected_agents) || []).filter((a) => a.online).length;
    $('nav-agents-badge').textContent = String(liveAgents);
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
        el('div', 'conv-top', el('span', 'conv-title', c.title), el('span', 'conv-time', fmtShortTime(c.updatedAt))),
        el('div', 'conv-preview', preview),
        el('div', 'conv-meta', el('span', 'proj-badge', c.projectTitle), el('span', 'msg-count', `${c.count}`))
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
    const meta = projectMetaFor(currentProject);
    const wsBanner = $('workspace-banner');
    const effAuth = (meta && (meta.effective_workspace_auth || meta.workspace_auth)) || {};
    const writers = meta && meta.kind === 'workspace' && meta.available !== false
      ? Object.entries(effAuth).filter(([, m]) => m === 'read_write').map(([a]) => a)
      : [];
    if (meta && meta.kind === 'workspace' && meta.available === false) {
      wsBanner.hidden = false;
      wsBanner.textContent = meta.host_online === false
        ? `Host "${meta.host}" is currently offline — workspace files are temporarily unavailable.`
        : `Workspace directory for "${meta.title || currentProject}" is currently unavailable (external drive unmounted or folder moved).`;
    } else if (writers.length) {
      wsBanner.hidden = false;
      wsBanner.textContent = `✎ Write access enabled for: ${writers.join(', ')} (manage in Projects → ${meta.title || currentProject}).`;
    } else {
      wsBanner.hidden = true;
      wsBanner.textContent = '';
    }

    const msgs = ((board && board.messages) || []).filter((m) => m.thread_id === activeThread).slice().sort((a, b) => a.id - b.id);
    const threadRow = ((board && board.threads) || []).find((t) => t.thread_id === activeThread);
    const hasEffectiveList = Boolean(threadRow && Array.isArray(threadRow.effective_participants));
    const effectiveTeam = hasEffectiveList ? threadRow.effective_participants : [];
    const participants = hasEffectiveList
      ? effectiveTeam
      : [...new Set(msgs.flatMap((m) => [m.from, ...String(m.to || '').split(',').map((s) => s.trim())]).filter(Boolean))];
    const chatTitle = threadDisplayTitle(currentProject, activeThread);
    const projTitle = projectDisplayTitle(currentProject);

    $('chat-title').textContent = chatTitle;
    $('chat-project-pill').textContent = projTitle;
    $('chat-project-pill').hidden = false;
    $('chat-subtitle').textContent = msgs.length
      ? `${msgs.length} message${msgs.length === 1 ? '' : 's'} · ${participants.length ? participants.join(', ') : 'no active agents'}`
      : `Ready · ${participants.length ? `team: ${participants.join(', ')}` : 'no active agents'}`;

    const key = `${currentProject}::${activeThread}`;
    const fingerprint = `${key}|${chatTitle}|${msgs.map((m) => `${m.id}:${(Array.isArray(m.deliveries) ? m.deliveries : []).map((d) => `${d.agent}=${d.state}:${d.error || ''}`).join(',')}`).join('|')}`;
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
        if (subjEl) appendInlineRich(subjEl, m.subject);
        const bodyEl = el('div', 'msg-body');
        appendMarkdown(bodyEl, m.body);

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
              const wsNote = d.workspace_access ? ` · access: ${d.workspace_access}` : '';
              pill.title = (d.error || (st === 'queued_offline' ? 'queued (waiting for an idle instance)' : st)) + wsNote;
              if (st === 'failed' && d.error) {
                pill.addEventListener('click', () => alert(`${target} delivery failed:\n\n${d.error}`));
              }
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

  function buildAccessCheckboxes(initialMode, allowWrite, onChange) {
    const readCb = document.createElement('input');
    readCb.type = 'checkbox';
    const writeCb = document.createElement('input');
    writeCb.type = 'checkbox';
    writeCb.disabled = !allowWrite;

    const effInit = (!allowWrite && initialMode === 'read_write') ? 'read_only' : (initialMode || 'chat_only');
    readCb.checked = effInit === 'read_only' || effInit === 'read_write';
    writeCb.checked = allowWrite && effInit === 'read_write';

    const readLbl = el('label', 'perm-check', readCb, 'Read');
    const writeLbl = el('label', `perm-check${allowWrite ? '' : ' disabled'}`, writeCb, '✎ Write');
    if (!allowWrite) writeLbl.title = 'Host ceiling is read_only';

    const syncStyle = () => {
      readLbl.classList.toggle('is-read', readCb.checked && !writeCb.checked);
      writeLbl.classList.toggle('is-write', writeCb.checked);
    };
    syncStyle();

    readCb.addEventListener('change', () => {
      if (!readCb.checked) writeCb.checked = false;
      syncStyle();
      if (onChange) onChange(getMode());
    });
    writeCb.addEventListener('change', () => {
      if (writeCb.checked) readCb.checked = true;
      syncStyle();
      if (onChange) onChange(getMode());
    });

    function getMode() {
      if (allowWrite && writeCb.checked) return 'read_write';
      if (readCb.checked) return 'read_only';
      return 'chat_only';
    }

    return {
      el: el('div', 'perm-checks', readLbl, writeLbl),
      getMode,
    };
  }

  function renderInspector(fromBackgroundRefresh = false) {
    const body = $('inspector-body');
    if (!currentProject) {
      body.replaceChildren(el('p', 'muted-xs', 'Select a conversation to see details.'));
      return;
    }
    const convKey = `${currentProject}::${activeThread}`;
    if (fromBackgroundRefresh && (inspectorAccessDirty || inspectorPolicyDirty) && inspectorDirtyKey === convKey) {
      return;
    }
    if (inspectorDirtyKey !== convKey) {
      inspectorAccessDirty = false;
      inspectorPolicyDirty = false;
      inspectorDirtyKey = convKey;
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

    const meta = projectMetaFor(currentProject);
    const hasMacWs = Boolean(meta && meta.kind === 'workspace' && meta.host);
    const wsGroup = el('div', 'insp-group', el('span', 'micro-label', 'Project & folder access'), el('strong', '', projectDisplayTitle(currentProject)), el('span', 'muted-xs', `Slug: ${currentProject} · Thread ID: ${activeThread || '—'}`));
    if (meta && (meta.registered || hasMacWs)) {
      const statusText = hasMacWs
        ? (meta.available ? `● ${meta.host} workspace available` : (meta.host_online ? '⚠ Workspace directory unavailable' : `○ Host ${meta.host} offline`))
        : 'Discussion-only project';
      wsGroup.append(el('span', `mini-tag ${hasMacWs ? (meta.available ? 'ok' : 'warn') : ''}`, statusText));
      if (hasMacWs) {
        const agents = knownAgentsOnly();
        const maxMode = meta.max_mode || hostMaxModeFor(meta.host);
        const allowWrite = maxMode === 'read_write';
        const effAuth = meta.effective_workspace_auth || meta.workspace_auth || {};
        const pickers = new Map();
        const dirtyTag = el('span', 'unsaved-tag', '');
        const rows = el('div', 'team-rows', el('div', 'team-head', el('span', '', 'Agent'), el('span', '', 'Folder access')));
        for (const a of agents) {
          const cur = meta.registered ? (effAuth[a] || 'chat_only') : 'chat_only';
          const picker = buildAccessCheckboxes(cur, allowWrite, () => {
            inspectorAccessDirty = true;
            inspectorDirtyKey = convKey;
            dirtyTag.textContent = 'Unsaved changes';
          });
          pickers.set(a, picker);
          rows.append(el('div', 'team-row', el('span', '', a), picker.el));
        }
        const stEl = el('span', 'muted-xs', '');
        const saveAccessBtn = el('button', 'btn small primary', meta.registered ? 'Save folder access' : 'Enable & save access');
        saveAccessBtn.type = 'button';
        saveAccessBtn.addEventListener('click', async () => {
          saveAccessBtn.disabled = true;
          stEl.textContent = 'Saving…';
          try {
            const auth = {};
            for (const [a, picker] of pickers.entries()) auth[a] = picker.getMode();
            if (meta.registered) {
              await api(`./api/projects/${encodeURIComponent(meta.slug)}`, {
                method: 'PATCH',
                body: JSON.stringify({ workspace_auth: auth }),
              });
            } else {
              await api('./api/projects/register', {
                method: 'POST',
                body: JSON.stringify({
                  kind: 'workspace',
                  slug: meta.slug,
                  host: meta.host,
                  title: meta.title || meta.slug,
                  default_team: [],
                  workspace_auth: auth,
                }),
              });
            }
            inspectorAccessDirty = false;
            dirtyTag.textContent = '';
            stEl.textContent = 'Saved.';
            await refreshAll();
          } catch (err) {
            stEl.textContent = `Error: ${err.message}`;
          } finally {
            saveAccessBtn.disabled = false;
          }
        });
        wsGroup.append(rows, el('div', 'card-actions', saveAccessBtn, dirtyTag), stEl);
      }
      const manageBtn = el('button', 'btn small ghost', 'Open project workspace');
      manageBtn.type = 'button';
      manageBtn.addEventListener('click', () => openProjectWorkspace(meta.slug));
      wsGroup.append(manageBtn);
    }

    const policyGroup = buildPolicyInspectorGroup(currentProject, activeThread, board);

    body.replaceChildren(
      wsGroup,
      policyGroup,
      el('div', 'insp-group', el('span', 'micro-label', 'Read receipts'), ...(receiptRows.length ? receiptRows : [el('span', 'muted-xs', 'None yet')])),
      el('div', 'insp-group', el('span', 'micro-label', `Active locks (${locks.length})`), ...(lockRows.length ? lockRows : [el('span', 'muted-xs', 'No locks')])),
      el('div', 'insp-group', el('span', 'micro-label', `Project sessions (${sessions.length})`), ...(sessionRows.length ? sessionRows : [el('span', 'muted-xs', 'No sessions reported')]))
    );
  }

  function buildPolicyInspectorGroup(project, threadId, board) {
    const group = el('div', 'insp-group', el('span', 'micro-label', 'Chat policy & participants'));
    if (!threadId) {
      group.append(el('span', 'muted-xs', 'Select a thread to configure policy.'));
      return group;
    }
    const existing = (board && board.thread_policies && board.thread_policies[threadId]) || (board && board.policy) || {};
    const meta = projectMetaFor(project);
    const titleIn = document.createElement('input');
    titleIn.type = 'text';
    titleIn.maxLength = 120;
    titleIn.placeholder = threadId;
    titleIn.value = existing.title || '';

    const memSel = el('select', '',
      Object.assign(el('option', '', 'Use project team (inherit)'), { value: 'inherit' }),
      Object.assign(el('option', '', 'Customize participants'), { value: 'custom' }),
      Object.assign(el('option', '', 'All eligible agents'), { value: 'all' })
    );
    const initialMem = existing.membership || ((existing.participants && existing.participants.length) ? 'custom' : (meta && meta.registered ? 'inherit' : 'all'));
    memSel.value = initialMem;

    const allAgents = knownAgentsOnly();
    const selectedSet = new Set(existing.participants || []);
    const customChecks = el('div', 'check-grid');
    const checkInputs = new Map();
    for (const a of allAgents) {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = selectedSet.has(a);
      checkInputs.set(a, cb);
      customChecks.append(el('label', '', cb, a));
    }
    const inheritHint = el('span', 'muted-xs', meta && meta.default_team && meta.default_team.length ? `Project team: ${meta.default_team.join(', ')}` : 'Project team is empty');
    const syncMemVisibility = () => {
      customChecks.hidden = memSel.value !== 'custom';
      inheritHint.hidden = memSel.value !== 'inherit';
    };
    memSel.addEventListener('change', syncMemVisibility);
    syncMemVisibility();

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
    const markPolicyDirty = () => {
      inspectorPolicyDirty = true;
      inspectorDirtyKey = `${project}::${threadId}`;
    };
    titleIn.addEventListener('input', markPolicyDirty);
    memSel.addEventListener('change', markPolicyDirty);
    autoSel.addEventListener('change', markPolicyDirty);
    hopsIn.addEventListener('input', markPolicyDirty);
    bcastIn.addEventListener('change', markPolicyDirty);
    for (const cb of checkInputs.values()) cb.addEventListener('change', markPolicyDirty);

    const form = el('form', 'insp-policy-form',
      el('label', '', 'Display title', titleIn),
      el('label', '', 'Participants', memSel),
      inheritHint,
      customChecks,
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
        const chosenParticipants = memSel.value === 'custom'
          ? [...checkInputs.entries()].filter(([, cb]) => cb.checked).map(([a]) => a)
          : [];
        await api(`./api/projects/${encodeURIComponent(project)}/threads/${encodeURIComponent(threadId)}/policy`, {
          method: 'PATCH',
          body: JSON.stringify({
            title: titleIn.value.trim(),
            membership: memSel.value,
            participants: chosenParticipants,
            autonomy: autoSel.value,
            max_a2a_hops: Math.max(1, Number(hopsIn.value) || 6),
            human_broadcast: bcastIn.checked,
          }),
        });
        inspectorPolicyDirty = false;
        status.textContent = 'Saved.';
        await refreshAll();
      } catch (err) {
        status.textContent = `Error: ${err.message}`;
      } finally {
        saveBtn.disabled = false;
      }
    });
    group.append(form);
    return group;
  }

  // -------------------- Projects view & Project Workspace detail --------------------
  function hostMaxModeFor(hostId) {
    const h = ((overview && overview.hosts) || []).find((x) => x.host_id === hostId);
    return (h && h.max_mode) || 'read_only';
  }

  function renderTeamEditor(container, agents, selectedTeam, workspaceAuth, isWorkspace, maxMode = 'read_write', onDirty = null) {
    const teamSet = new Set(selectedTeam || []);
    const allowWrite = isWorkspace && maxMode === 'read_write';
    const controls = [];
    const header = el('div', 'team-head',
      el('span', '', 'Default team'),
      isWorkspace ? el('span', '', 'Folder access') : el('span', '', 'Chat only')
    );
    const rows = agents.map((agent) => {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = teamSet.has(agent);
      cb.addEventListener('change', () => { if (onDirty) onDirty(); });
      if (!isWorkspace) {
        controls.push({ agent, cb, picker: null });
        return el('div', 'team-row', el('label', '', cb, agent), el('span', 'muted-xs', 'Chat only'));
      }
      const rawMode = (workspaceAuth && workspaceAuth[agent]) || 'chat_only';
      const picker = buildAccessCheckboxes(rawMode, allowWrite, () => {
        if (onDirty) onDirty();
      });
      controls.push({ agent, cb, picker });
      return el('div', 'team-row', el('label', '', cb, agent), picker.el);
    });
    container.replaceChildren(header, ...rows);
    return () => {
      const team = controls.filter((c) => c.cb.checked).map((c) => c.agent);
      const auth = {};
      if (isWorkspace) {
        for (const c of controls) auth[c.agent] = c.picker ? c.picker.getMode() : 'chat_only';
      }
      return { default_team: team, workspace_auth: auth };
    };
  }

  function renderProjectDetailView(p, fromBackgroundRefresh = false) {
    const pane = $('project-detail-pane');
    const title = p.title || p.slug;
    $('projects-heading').textContent = title;
    $('projects-sub').textContent = p.registered
      ? `${p.slug} · ${p.kind === 'workspace' ? `Mac workspace (${p.host})` : 'Discussion-only'}${p.archived ? ' · Archived' : ''}`
      : `${p.slug} · Legacy bus project`;
    $('project-back-btn').hidden = false;
    $('show-archived-wrap').hidden = true;
    $('projects-list-pane').hidden = true;
    pane.hidden = false;

    const projChats = allConversations().filter((c) => c.project === p.slug);
    const newChatBtn = el('button', 'btn small primary', '+ New chat');
    newChatBtn.type = 'button';
    newChatBtn.addEventListener('click', () => openNewChatDialog(p.slug));

    const chatsList = projChats.length
      ? el('div', 'stack-list', ...projChats.map((c) => {
          const preview = c.latest ? `${c.latest.from}: ${c.latest.subject || c.latest.body}` : 'Empty chat — click to start';
          const row = el('div', 'row-item clickable',
            el('div', '', el('strong', '', c.title), el('div', 'muted-xs', preview)),
            el('span', 'muted-xs', `${c.count} · ${fmtShortTime(c.updatedAt)}`)
          );
          row.addEventListener('click', () => selectConversation(p.slug, c.thread_id));
          return row;
        }))
      : el('p', 'muted', 'No chats in this project yet. Click "+ New chat" to start one.');

    const chatsSection = el('div', 'proj-detail-section',
      el('div', 'proj-detail-head', el('h2', '', `Chats (${projChats.length})`), newChatBtn),
      chatsList
    );

    // Preserve unsaved team/permission edits during background SSE/poll refreshes.
    const existingProps = pane.querySelector('[data-proj-props-slug]');
    if (
      fromBackgroundRefresh &&
      projectDetailDirty &&
      projectDetailDirtySlug === p.slug &&
      existingProps &&
      existingProps.dataset.projPropsSlug === p.slug
    ) {
      const layout = pane.querySelector('.proj-detail-layout');
      if (layout && layout.firstChild) {
        layout.replaceChild(chatsSection, layout.firstChild);
        return;
      }
    }

    const propsSection = el('div', 'proj-detail-section');
    propsSection.dataset.projPropsSlug = p.slug;
    const tags = [];
    if (p.registered) {
      tags.push(el('span', 'mini-tag', p.kind === 'workspace' ? `Mac (${p.host})` : 'Discussion'));
      if (p.kind === 'workspace') {
        tags.push(el('span', `mini-tag ${p.available ? 'ok' : 'warn'}`, p.available ? '● Workspace available' : (p.host_online ? '⚠ Unmounted' : '○ Host offline')));
      }
      if (p.archived) tags.push(el('span', 'mini-tag warn', 'Archived'));
    } else {
      tags.push(el('span', 'mini-tag', 'Legacy bus project'));
    }
    const ind = p.indicators || {};
    if (ind.has_git) tags.push(el('span', 'mini-tag', 'git'));
    if (ind.has_memory_bank) tags.push(el('span', 'mini-tag', 'Memory Bank'));
    if (ind.has_latex) tags.push(el('span', 'mini-tag', 'LaTeX'));

    propsSection.append(
      el('div', 'proj-detail-head', el('h2', '', 'Team & Workspace Access')),
      el('div', 'catalog-tags', ...tags)
    );

    const hasMacWorkspace = p.kind === 'workspace' && Boolean(p.host);
    if (p.registered || hasMacWorkspace) {
      const teamBox = el('div', 'team-rows');
      const agents = knownAgentsOnly();
      const initTeam = p.registered ? (p.default_team || []) : [];
      const effAuth = p.effective_workspace_auth || p.workspace_auth || {};
      const initAuth = p.registered ? effAuth : {};
      const maxMode = hasMacWorkspace ? (p.max_mode || hostMaxModeFor(p.host)) : 'chat_only';
      const dirtyTag = el('span', 'unsaved-tag', '');
      const readTeamValues = renderTeamEditor(
        teamBox,
        agents,
        initTeam,
        initAuth,
        hasMacWorkspace,
        maxMode,
        () => {
          projectDetailDirty = true;
          projectDetailDirtySlug = p.slug;
          dirtyTag.textContent = 'Unsaved changes';
        }
      );
      const saveStatus = el('span', 'muted-xs', '');
      const saveBtn = el('button', 'btn small primary', p.registered ? 'Save team & permissions' : 'Enable & save permissions');
      saveBtn.type = 'button';
      saveBtn.addEventListener('click', async () => {
        saveBtn.disabled = true;
        saveStatus.textContent = 'Saving…';
        try {
          const vals = readTeamValues();
          if (p.registered) {
            await api(`./api/projects/${encodeURIComponent(p.slug)}`, {
              method: 'PATCH',
              body: JSON.stringify(vals),
            });
          } else {
            await api('./api/projects/register', {
              method: 'POST',
              body: JSON.stringify({
                kind: 'workspace',
                slug: p.slug,
                host: p.host,
                title: p.title || p.slug,
                default_team: vals.default_team,
                workspace_auth: vals.workspace_auth,
              }),
            });
          }
          projectDetailDirty = false;
          projectDetailDirtySlug = '';
          dirtyTag.textContent = '';
          saveStatus.textContent = 'Saved.';
          await refreshAll();
        } catch (err) {
          saveStatus.textContent = `Error: ${err.message}`;
        } finally {
          saveBtn.disabled = false;
        }
      });
      const actions = [saveBtn];
      if (p.registered) {
        const settingsBtn = el('button', 'btn small ghost', 'Rename / Archive / Remove');
        settingsBtn.type = 'button';
        settingsBtn.addEventListener('click', () => openProjectSettingsDialog(p));
        actions.push(settingsBtn);
      }
      propsSection.append(
        el('p', 'muted-xs', !p.registered && hasMacWorkspace
          ? `Matched Mac folder on ${p.host}. Default team and folder permissions are separate — check only what you want and save.`
          : hasMacWorkspace
            ? 'Team membership and folder access are independent. Revoking access cancels active turns and resets that agent’s CLI session.'
            : 'Discussion-only project (no local workspace access).'),
        teamBox,
        el('div', 'card-actions', ...actions, dirtyTag),
        saveStatus
      );
    } else {
      propsSection.append(el('p', 'muted-xs', 'This legacy project is not linked to a discovered Mac folder yet. Use "+ Add project" to browse Mac folders.'));
    }

    pane.replaceChildren(el('div', 'proj-detail-layout', chatsSection, propsSection));
  }

  function renderProjectsView(fromBackgroundRefresh = false) {
    if (!overview) return;
    if (selectedProjectDetail) {
      const target = (overview.projects || []).find((p) => p.slug === selectedProjectDetail);
      if (target) {
        renderProjectDetailView(target, fromBackgroundRefresh);
        return;
      }
      selectedProjectDetail = '';
      projectDetailDirty = false;
      projectDetailDirtySlug = '';
    }
    $('projects-heading').textContent = 'Projects';
    $('projects-sub').textContent = 'Click any project to view its chats, assigned agents, and Read/Write permissions.';
    $('project-back-btn').hidden = true;
    $('show-archived-wrap').hidden = false;
    $('projects-list-pane').hidden = false;
    $('project-detail-pane').hidden = true;

    const hosts = overview.hosts || [];
    const discCount = overview.discovered_count || 0;
    $('hosts-strip').replaceChildren(
      ...(hosts.length
        ? hosts.map((h) => el(
            'span',
            `host-pill${h.online ? ' online' : ''}`,
            el('span', 'dot'),
            `${h.label || h.host_id} · ${h.online ? 'Online' : `Offline (${ageLabel(h.age_sec)})`} · ${discCount} discovered · ceiling: ${h.max_mode}`
          ))
        : [el('span', 'muted-xs', 'No host scanners connected yet.')])
    );

    const showArchived = $('show-archived-projects').checked;
    const projects = (overview.projects || []).filter((p) => showArchived || !p.archived);
    if (!projects.length) {
      $('projects-grid').replaceChildren(el('p', 'muted', 'No projects yet. Click "+ Add project" to browse discovered Mac projects or create a discussion project.'));
      return;
    }
    const convs = allConversations();
    $('projects-grid').replaceChildren(...projects.map((p) => {
      const title = p.title || p.slug;
      const chatCount = convs.filter((c) => c.project === p.slug).length;
      const tags = [];
      if (p.registered) {
        tags.push(el('span', 'mini-tag', p.kind === 'workspace' ? `Mac (${p.host})` : 'Discussion'));
        if (p.kind === 'workspace') {
          tags.push(el('span', `mini-tag ${p.available ? 'ok' : 'warn'}`, p.available ? '● Available' : (p.host_online ? '⚠ Unmounted' : '○ Host offline')));
        }
        if (p.archived) tags.push(el('span', 'mini-tag warn', 'Archived'));
      } else {
        tags.push(el('span', 'mini-tag', 'Legacy bus project'));
      }
      const ind = p.indicators || {};
      if (ind.has_git) tags.push(el('span', 'mini-tag', 'git'));
      if (ind.has_memory_bank) tags.push(el('span', 'mini-tag', 'Memory Bank'));
      if (ind.has_latex) tags.push(el('span', 'mini-tag', 'LaTeX'));

      const effAuth = p.effective_workspace_auth || p.workspace_auth || {};
      const teamChips = (p.default_team || []).map((a) => {
        const req = (p.workspace_auth || {})[a] || 'chat_only';
        const eff = effAuth[a] || 'chat_only';
        const capped = req !== eff;
        const mode = eff === 'read_write' ? '✎ Write' : eff === 'read_only' ? (capped ? 'Read (capped)' : 'Read') : 'Chat';
        const cls = eff === 'read_write' ? 'warn' : eff === 'read_only' ? 'ok' : '';
        return el('span', `mini-tag ${cls}`, `${a}: ${mode}`);
      });

      const openBtn = el('button', 'btn small primary', `Open (${chatCount} chat${chatCount === 1 ? '' : 's'})`);
      openBtn.type = 'button';
      openBtn.addEventListener('click', (e) => { e.stopPropagation(); openProjectWorkspace(p.slug); });

      const newChatBtn = el('button', 'btn small ghost', '+ New chat');
      newChatBtn.type = 'button';
      newChatBtn.addEventListener('click', (e) => { e.stopPropagation(); openNewChatDialog(p.slug); });

      const card = el(
        'article',
        `card clickable${p.archived ? ' stale' : ''}`,
        el('div', 'card-top',
          el('div', '', el('h3', '', title), title !== p.slug ? el('div', 'muted-xs', p.slug) : null),
          el('span', 'muted-xs', `${p.unread || 0} unread`)
        ),
        el('div', 'catalog-tags', ...tags),
        teamChips.length ? el('div', 'catalog-tags', ...teamChips) : el('div', 'muted-xs', p.registered ? 'No default team assigned' : 'Manage via room policy'),
        el('div', 'card-actions', openBtn, newChatBtn)
      );
      card.addEventListener('click', () => openProjectWorkspace(p.slug));
      return card;
    }));
  }

  let getAddTeamValues = () => ({ default_team: [], workspace_auth: {} });
  let getEditTeamValues = () => ({ default_team: [], workspace_auth: {} });

  function renderAddProjectCatalog() {
    const list = $('ap-catalog-list');
    const q = $('ap-search').value.trim().toLowerCase();
    const discovered = (catalogCache && catalogCache.discovered) || [];
    const filtered = discovered.filter((d) => {
      if (!q) return true;
      const indText = Object.entries(d.indicators || {}).filter(([, v]) => v).map(([k]) => k).join(' ');
      return `${d.name} ${d.slug} ${d.root_label || ''} ${d.host_label || ''} ${indText}`.toLowerCase().includes(q);
    });
    if (!filtered.length) {
      list.replaceChildren(el('p', 'muted-xs', discovered.length ? 'No matching projects.' : 'No discovered projects reported by host yet.'));
      return;
    }
    list.replaceChildren(...filtered.slice(0, 80).map((d) => {
      const isSel = selectedDiscovered && selectedDiscovered.host === d.host && selectedDiscovered.slug === d.slug;
      const indTags = [];
      if (d.root_label) indTags.push(el('span', 'mini-tag', d.root_label));
      if (d.indicators && d.indicators.has_memory_bank) indTags.push(el('span', 'mini-tag ok', 'MB'));
      if (d.indicators && d.indicators.has_git) indTags.push(el('span', 'mini-tag', 'git'));
      if (d.indicators && d.indicators.has_latex) indTags.push(el('span', 'mini-tag', 'LaTeX'));
      const statusTag = d.registered
        ? el('span', 'mini-tag', 'Registered')
        : el('span', `mini-tag ${d.available ? 'ok' : 'warn'}`, d.available ? '● Available' : '○ Offline');
      const btn = el(
        'button',
        `catalog-item${isSel ? ' selected' : ''}${d.registered ? ' registered' : ''}`,
        el('div', '', el('strong', '', d.name), el('div', 'catalog-tags', el('span', 'muted-xs', d.slug), ...indTags)),
        statusTag
      );
      btn.type = 'button';
      btn.disabled = d.registered;
      btn.addEventListener('click', () => {
        selectedDiscovered = d;
        $('ap-title').value = d.name;
        $('ap-selected-summary').textContent = `Selected: ${d.name} (${d.slug}) on ${d.host_label || d.host}${d.root_label ? ` · ${d.root_label}` : ''}`;
        const agents = knownAgentsOnly();
        const defaultTeam = agents.filter((a) => ['claude', 'codex', 'neon'].includes(a));
        getAddTeamValues = renderTeamEditor($('ap-team-list'), agents, defaultTeam.length ? defaultTeam : agents, {}, true, d.max_mode || 'read_only');
        renderAddProjectCatalog();
      });
      return btn;
    }));
  }

  function setAddProjectMode(mode) {
    addProjectMode = mode;
    const isWs = mode === 'workspace';
    $('ap-tab-browse').classList.toggle('active', isWs);
    $('ap-tab-discussion').classList.toggle('active', !isWs);
    $('ap-browse-pane').hidden = !isWs;
    $('ap-slug-wrap').hidden = isWs;
    $('ap-error').textContent = '';
    const agents = knownAgentsOnly();
    const defaultTeam = agents.filter((a) => ['claude', 'codex', 'neon'].includes(a));
    const maxMode = isWs ? ((selectedDiscovered && selectedDiscovered.max_mode) || 'read_write') : 'chat_only';
    getAddTeamValues = renderTeamEditor($('ap-team-list'), agents, defaultTeam.length ? defaultTeam : agents, {}, isWs, maxMode);
  }

  async function openAddProjectDialog() {
    selectedDiscovered = null;
    $('ap-search').value = '';
    $('ap-title').value = '';
    $('ap-slug').value = '';
    $('ap-selected-summary').textContent = 'Select a discovered project above.';
    setAddProjectMode('workspace');
    $('add-project-dialog').showModal();
    $('ap-catalog-list').replaceChildren(el('p', 'muted-xs', 'Loading Mac project catalog…'));
    try {
      catalogCache = await api('./api/catalog');
      renderAddProjectCatalog();
    } catch (err) {
      $('ap-error').textContent = err.message;
    }
  }

  function openProjectSettingsDialog(proj) {
    editingProject = proj;
    $('ps-meta').textContent = `${proj.slug} · ${proj.kind === 'workspace' ? `Mac workspace (${proj.host})` : 'Discussion-only'}`;
    $('ps-title').value = proj.title || proj.slug;
    $('ps-archived').checked = Boolean(proj.archived);
    $('ps-error').textContent = '';
    const maxMode = proj.kind === 'workspace' ? (proj.max_mode || hostMaxModeFor(proj.host)) : 'chat_only';
    getEditTeamValues = renderTeamEditor(
      $('ps-team-list'),
      knownAgentsOnly(),
      proj.default_team || [],
      proj.effective_workspace_auth || proj.workspace_auth || {},
      proj.kind === 'workspace',
      maxMode
    );
    $('project-settings-dialog').showModal();
  }

  function syncNewChatDefaultsForProject(slug) {
    const meta = projectMetaFor(slug);
    const isReg = Boolean(meta && meta.registered);
    $('ns-membership').value = isReg ? 'inherit' : 'all';
    const box = $('ns-custom-box');
    const preselected = new Set(isReg ? (meta.default_team || []) : knownAgentsOnly());
    box.replaceChildren(...knownAgentsOnly().map((a) => {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = a;
      cb.checked = preselected.has(a);
      return el('label', '', cb, a);
    }));
    box.hidden = $('ns-membership').value !== 'custom';
  }

  function openNewChatDialog(presetProject = '') {
    $('ns-error').textContent = '';
    $('ns-title').value = '';
    syncProjectSelects();
    syncRecipientSelects();
    if (presetProject) $('ns-project').value = presetProject;
    syncNewChatDefaultsForProject($('ns-project').value);
    $('new-session-dialog').showModal();
    $('ns-title').focus();
  }

  function renderAgentsView() {
    if (!overview) return;
    const c = overview.counts || {};
    const instances = overview.instances || [];
    const liveInst = instances.filter((i) => i.online !== false && i.state !== 'offline').length;
    const items = [
      ['Agents online', liveInst, liveInst ? '' : 'warn'],
      ['Projects', c.projects || 0, ''],
      ['Unread', c.unread || 0, c.unread ? 'warn' : ''],
      ['Needs input', c.needs_input || 0, c.needs_input ? 'warn' : ''],
      ['Blocked', c.blocked_sessions || 0, c.blocked_sessions ? 'bad' : ''],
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

    const dirGrid = $('agents-dir-grid');
    const queuedMap = overview.queued_by_agent || {};
    if (instances.length) {
      dirGrid.replaceChildren(...instances.map((inst) => {
        const online = inst.online !== false && inst.state !== 'offline';
        const wake = (inst.capabilities && inst.capabilities.wake_mode) || 'none';
        const sessCount = inst.sessions ? Object.keys(inst.sessions).length : 0;
        const projList = (overview.projects || []).filter((p) => (p.default_team || []).includes(inst.agent));
        const act = (inst.activity && typeof inst.activity === 'object') ? inst.activity : activeDeliveryFor(inst);
        const isBusy = online && (inst.state === 'busy' || Boolean(act));
        const queuedCount = Number(queuedMap[inst.agent] || 0);
        const tel = (inst.telemetry && typeof inst.telemetry === 'object') ? inst.telemetry : null;
        const lt = (inst.last_turn && typeof inst.last_turn === 'object') ? inst.last_turn : null;

        const statusLabel = !online ? 'Offline' : isBusy ? 'Busy' : wake === 'email' ? 'On wake' : 'Idle';
        const statusCls = !online ? 'status-paused' : isBusy ? 'status-waiting' : 'status-working';

        const card = el(
          'article',
          `card${online ? '' : ' stale'}${isBusy ? ' needs-input' : ''}`,
          el('div', 'card-top',
            el('div', '', el('h3', '', inst.agent), el('div', 'muted-xs', `${inst.location || inst.host} · ${inst.instance_id}`)),
            el('span', `status-tag ${statusCls}`, statusLabel)
          )
        );

        const tags = [
          el('span', 'mini-tag', `wake: ${wake}`),
          el('span', 'mini-tag', `autonomy: ${inst.autonomy || 'manual'}`),
          el('span', 'mini-tag', `${sessCount} context${sessCount === 1 ? '' : 's'}`),
        ];
        if (queuedCount > 0) tags.push(el('span', 'mini-tag warn', `${queuedCount} queued`));
        if (tel && tel.plan) tags.push(el('span', 'mini-tag ok', `plan: ${tel.plan}`));
        if (tel && tel.default_model) tags.push(el('span', 'mini-tag', `model: ${tel.default_model}`));
        card.append(el('div', 'catalog-tags', ...tags));

        // Live activity ("who is doing what")
        if (isBusy && act) {
          const bits = [`${act.project || '?'}/${act.thread_id || '?'}`];
          if (act.message_id) bits[0] += ` #${act.message_id}`;
          if (act.sender) bits.push(`from ${act.sender}`);
          if (act.workspace_access) bits.push(act.workspace_access);
          if (act.model) bits.push(act.model);
          if (act.started_at) bits.push(`${ageLabel(Math.max(0, Date.now() / 1000 - act.started_at))}`);
          card.append(el('div', 'agent-activity-box', el('strong', '', 'Doing now: '), bits.join(' · ')));
        }

        // Quotas / rate limits
        if (tel && Array.isArray(tel.quotas) && tel.quotas.length) {
          const qBox = el('div', 'agent-quotas');
          for (const q of tel.quotas) {
            const hasPct = typeof q.used_percent === 'number' && Number.isFinite(q.used_percent);
            const pct = hasPct ? Math.max(0, Math.min(100, q.used_percent)) : 0;
            const tone = pct >= 90 ? 'bad' : pct >= 65 ? 'warn' : 'ok';
            const rightBits = [];
            if (hasPct) rightBits.push(`${Math.round(pct)}%`);
            if (q.remaining) rightBits.push(q.remaining);
            else if (q.resets_at) rightBits.push(fmtResetEta(q.resets_at));
            let trackNode = null;
            if (hasPct) {
              const fillNode = el('div', `quota-fill ${tone}`);
              fillNode.style.width = `${pct}%`;
              trackNode = el('div', 'quota-track', fillNode);
            }
            const row = el(
              'div',
              'quota-row',
              el('div', 'quota-head',
                el('span', '', q.label || 'Quota'),
                el('span', 'muted-xs', rightBits.join(' · '))
              ),
              trackNode
            );
            qBox.append(row);
          }
          const qMeta = [];
          if (tel.ordinary_usage_allowed === false) qMeta.push('⚠ usage blocked');
          if (tel.credits_balance && tel.credits_balance !== '0') qMeta.push(`credits: ${tel.credits_balance}`);
          if (tel.quota_source) qMeta.push(tel.quota_source);
          if (tel.quota_updated_at) qMeta.push(`${ageLabel(Math.max(0, Date.now() / 1000 - tel.quota_updated_at))} ago`);
          if (qMeta.length) qBox.append(el('div', 'muted-xs', qMeta.join(' · ')));
          card.append(qBox);
        }

        if (tel && tel.probe_error) {
          card.append(el('div', 'agent-probe-err', `⚠ ${tel.probe_error}`));
        }

        if (tel && tel.usage_summary && typeof tel.usage_summary === 'object') {
          const us = tel.usage_summary;
          const uBits = [];
          if (us.lifetime_tokens) uBits.push(`${fmtCompactNum(us.lifetime_tokens)} lifetime tok`);
          else if (us.total_tokens) uBits.push(`${fmtCompactNum(us.total_tokens)} tok`);
          if (us.total_messages) uBits.push(`${fmtCompactNum(us.total_messages)} msgs`);
          if (us.streak_days) uBits.push(`${us.streak_days}d streak`);
          if (us.last_computed_date) uBits.push(`thru ${us.last_computed_date}`);
          if (uBits.length) {
            card.append(el('div', 'muted-xs', `Usage: ${uBits.join(' · ')}${us.note ? ` (${us.note})` : ''}`));
          }
        }

        if (lt) {
          const lBits = [lt.status || 'ok'];
          if (lt.project) lBits.push(`${lt.project}/${lt.thread_id || ''}${lt.message_id ? ` #${lt.message_id}` : ''}`);
          if (lt.model) lBits.push(lt.model);
          if (typeof lt.duration_sec === 'number') lBits.push(`${lt.duration_sec}s`);
          if (lt.usage && lt.usage.total_tokens) lBits.push(`${fmtCompactNum(lt.usage.total_tokens)} tok`);
          if (lt.error) lBits.push(lt.error);
          card.append(el('div', 'muted-xs', `Last turn: ${lBits.join(' · ')}`));
        }

        if (tel && Array.isArray(tel.models) && tel.models.length) {
          const det = el(
            'details',
            'models-details',
            el('summary', '', `Available models (${tel.models.length}${tel.models_source ? ` · ${tel.models_source}` : ''})`),
            el('div', 'catalog-tags', ...tel.models.map((m) => el('span', `mini-tag${m === tel.default_model ? ' ok' : ''}`, m)))
          );
          card.append(det);
        }

        card.append(
          projList.length
            ? el('div', 'muted-xs', `Assigned: ${projList.map((p) => p.title || p.slug).join(', ')} · HB ${ageLabel(inst.age_sec)} ago`)
            : el('div', 'muted-xs', `Heartbeat ${ageLabel(inst.age_sec)} ago`)
        );
        return card;
      }));
    } else {
      dirGrid.replaceChildren(el('p', 'muted', 'No enrolled agent adapters yet.'));
    }

    const sessions = overview.sessions || [];
    const wrap = $('manual-sessions-wrap');
    if (!sessions.length) {
      wrap.hidden = true;
      $('sessions-grid').replaceChildren();
      return;
    }
    wrap.hidden = false;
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
      renderProjectsView(true);
      renderChat(false);
      renderInspector(true);
      renderAgentsView();
      renderLocksView();
      if (activeView === 'apps') await loadAppChats(false);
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
  $('attention-btn').addEventListener('click', () => switchView('agents'));
  $('project-back-btn').addEventListener('click', () => {
    selectedProjectDetail = '';
    projectDetailDirty = false;
    projectDetailDirtySlug = '';
    writeRoute(true);
    renderProjectsView();
  });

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

  $('new-session-btn').addEventListener('click', () => openNewChatDialog(currentProject));
  $('ns-project').addEventListener('change', () => syncNewChatDefaultsForProject($('ns-project').value));
  $('ns-membership').addEventListener('change', () => {
    $('ns-custom-box').hidden = $('ns-membership').value !== 'custom';
  });
  $('ns-cancel').addEventListener('click', () => $('new-session-dialog').close());
  $('new-session-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const proj = $('ns-project').value.trim();
    const title = $('ns-title').value.trim();
    if (!proj || !title) { $('ns-error').textContent = 'Project and chat title are required.'; return; }
    const membership = $('ns-membership').value;
    const payload = { title, membership, autonomy: 'auto' };
    if (membership === 'custom') {
      payload.participants = [...$('ns-custom-box').querySelectorAll('input[type="checkbox"]:checked')].map((cb) => cb.value);
    }
    try {
      const created = await api(`./api/projects/${encodeURIComponent(proj)}/threads`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      $('comp-to').value = $('ns-to').value || 'all';
      $('new-session-dialog').close();
      await refreshAll();
      selectConversation(proj, created.thread_id, true);
      compBody.focus();
    } catch (err) {
      $('ns-error').textContent = err.message;
    }
  });

  $('add-project-btn').addEventListener('click', openAddProjectDialog);
  $('show-archived-projects').addEventListener('change', renderProjectsView);
  $('ap-tab-browse').addEventListener('click', () => setAddProjectMode('workspace'));
  $('ap-tab-discussion').addEventListener('click', () => setAddProjectMode('discussion'));
  $('ap-search').addEventListener('input', renderAddProjectCatalog);
  $('ap-refresh-btn').addEventListener('click', async () => {
    $('ap-error').textContent = '';
    try {
      catalogCache = await api('./api/catalog');
      renderAddProjectCatalog();
    } catch (err) { $('ap-error').textContent = err.message; }
  });
  $('ap-cancel').addEventListener('click', () => $('add-project-dialog').close());
  $('add-project-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('ap-error').textContent = '';
    const title = $('ap-title').value.trim();
    if (!title) { $('ap-error').textContent = 'Display title is required.'; return; }
    const teamData = getAddTeamValues();
    const payload = { kind: addProjectMode, title, ...teamData };
    if (addProjectMode === 'workspace') {
      if (!selectedDiscovered) { $('ap-error').textContent = 'Select a discovered Mac project first.'; return; }
      payload.slug = selectedDiscovered.slug;
      payload.host = selectedDiscovered.host;
    } else {
      const rawSlug = $('ap-slug').value.trim();
      if (rawSlug) payload.slug = rawSlug;
    }
    $('ap-submit').disabled = true;
    try {
      const reg = await api('./api/projects/register', { method: 'POST', body: JSON.stringify(payload) });
      $('add-project-dialog').close();
      await refreshAll();
      switchView('projects');
      if (reg && reg.slug) currentProject = reg.slug;
    } catch (err) {
      $('ap-error').textContent = err.message;
    } finally {
      $('ap-submit').disabled = false;
    }
  });

  $('ps-cancel').addEventListener('click', () => $('project-settings-dialog').close());
  $('project-settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!editingProject) return;
    $('ps-error').textContent = '';
    const teamData = getEditTeamValues();
    $('ps-save').disabled = true;
    try {
      await api(`./api/projects/${encodeURIComponent(editingProject.slug)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          title: $('ps-title').value.trim(),
          archived: $('ps-archived').checked,
          ...teamData,
        }),
      });
      $('project-settings-dialog').close();
      await refreshAll();
    } catch (err) {
      $('ps-error').textContent = err.message;
    } finally {
      $('ps-save').disabled = false;
    }
  });
  $('ps-remove').addEventListener('click', async () => {
    if (!editingProject) return;
    if (!confirm(`Remove "${editingProject.title || editingProject.slug}" from Agent Hub?\n\nYour files on the Mac and message history will NOT be deleted.`)) return;
    try {
      await api(`./api/projects/${encodeURIComponent(editingProject.slug)}`, { method: 'DELETE' });
      $('project-settings-dialog').close();
      await refreshAll();
    } catch (err) {
      $('ps-error').textContent = err.message;
    }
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

  // -------------------- App Chats (native Codex / AGY / Claude) --------------------
  const APP_LABELS = {
    codex: 'Codex',
    'agy-desktop': 'AGY Desktop',
    'agy-cli': 'AGY CLI',
    claude: 'Claude',
  };

  function modelsForApp(appKey) {
    const insts = (overview && overview.instances) || [];
    const wantAgent = appKey === 'codex' ? 'codex' : appKey === 'claude' ? 'claude' : 'neon';
    const match = insts.find((i) => i.agent === wantAgent && i.telemetry && Array.isArray(i.telemetry.models));
    return (match && match.telemetry.models) || [];
  }

  function populateModelSelect(sel, appKey) {
    const models = modelsForApp(appKey);
    sel.replaceChildren(
      Object.assign(el('option', '', 'Default model'), { value: '' }),
      ...models.map((m) => Object.assign(el('option', '', m), { value: m }))
    );
  }

  async function loadAppChats(showLoading = false) {
    if (showLoading) $('apps-chat-list').replaceChildren(el('p', 'muted', 'Loading app chats…'));
    try {
      const data = await api('./api/app-chats');
      appChatsData = data.hosts || [];
      renderAppChatsView();
    } catch (err) {
      $('apps-chat-list').replaceChildren(el('p', 'error', err.message));
    }
  }

  function renderAppChatsView() {
    const strip = $('apps-status-strip');
    const list = $('apps-chat-list');
    const statusTags = [];
    const allChats = [];
    for (const h of appChatsData) {
      const stMap = h.status || {};
      for (const key of ['codex', 'agy-desktop', 'agy-cli', 'claude']) {
        const st = stMap[key];
        if (!st) continue;
        const ok = Boolean(st.available && h.host_online);
        const tag = el(
          'span',
          `mini-tag ${ok ? 'ok' : 'warn'}`,
          `${APP_LABELS[key] || key}: ${ok ? `${st.count || 0}` : (st.error || 'offline')}`
        );
        tag.title = `${h.host_id}${st.error ? ` · ${st.error}` : ''}`;
        statusTags.push(tag);
      }
      for (const c of h.chats || []) {
        allChats.push({ ...c, host_id: h.host_id, host_online: h.host_online });
      }
    }
    const badge = $('nav-apps-badge');
    if (badge) badge.textContent = String(allChats.length);
    strip.replaceChildren(...statusTags);

    document.querySelectorAll('[data-app-filter]').forEach((btn) => {
      const active = btn.dataset.appFilter === appChatFilter;
      btn.className = `btn small ${active ? 'primary' : 'ghost'}`;
    });

    const filtered = appChatFilter === 'all' ? allChats : allChats.filter((c) => c.app === appChatFilter);
    if (!filtered.length) {
      list.replaceChildren(el('p', 'muted', allChats.length ? 'No chats match this filter.' : 'No native app chats synced yet. Check that agent_bus_host.py is running.'));
      return;
    }
    list.replaceChildren(...filtered.map((c) => {
      const statusCls = c.status === 'running' ? 'status-working' : c.status === 'idle' ? 'status-waiting' : 'status-ended';
      const card = el(
        'article',
        'card app-chat-card',
        el('div', 'card-top',
          el('div', '', el('h3', '', c.title || c.id), el('div', 'muted-xs', `${APP_LABELS[c.app] || c.app} · ${c.project || c.cwd || c.host_id}`)),
          el('span', `status-tag ${statusCls}`, c.status || 'idle')
        ),
        c.preview ? el('p', 'muted-xs', c.preview) : null,
        el('div', 'catalog-tags',
          c.model ? el('span', 'mini-tag', c.model) : null,
          c.updated_at ? el('span', 'mini-tag', `${ageLabel(Math.max(0, Date.now() / 1000 - c.updated_at))} ago`) : null
        )
      );
      card.addEventListener('click', () => openAppChatDialog(c));
      return card;
    }));
  }

  const APP_CHAT_CACHE_KEY = 'ab_app_chat_cache_v1';
  const APP_CHAT_CACHE_MAX = 25;

  function loadAppChatCache() {
    try {
      const raw = localStorage.getItem(APP_CHAT_CACHE_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch {
      return {};
    }
  }

  function appChatCacheId(chat) {
    return `${chat.host_id || ''}::${chat.app || ''}::${chat.id || ''}`;
  }

  function getCachedAppChat(chat) {
    const cache = loadAppChatCache();
    return cache[appChatCacheId(chat)] || null;
  }

  function saveCachedAppChat(chat, messages, note = '') {
    try {
      const cache = loadAppChatCache();
      cache[appChatCacheId(chat)] = {
        messages: Array.isArray(messages) ? messages : [],
        note: String(note || ''),
        updated_at: Number(chat.updated_at || 0),
        saved_at: Date.now(),
      };
      const keys = Object.keys(cache);
      if (keys.length > APP_CHAT_CACHE_MAX) {
        keys.sort((a, b) => (cache[a].saved_at || 0) - (cache[b].saved_at || 0));
        for (const k of keys.slice(0, keys.length - APP_CHAT_CACHE_MAX)) delete cache[k];
      }
      localStorage.setItem(APP_CHAT_CACHE_KEY, JSON.stringify(cache));
    } catch {
      // Ignore storage quota errors cleanly
    }
  }

  function renderAppChatTranscript(messages) {
    const box = $('ac-messages');
    if (!Array.isArray(messages) || !messages.length) {
      box.replaceChildren(el('p', 'muted-xs', 'No messages returned yet.'));
      return;
    }
    box.replaceChildren(...messages.map((m) => {
      const role = m.role || 'assistant';
      const bodyEl = el('div', 'msg-body');
      try {
        if (role === 'tool') {
          bodyEl.append(el('pre', 'md-pre', el('code', '', m.text || '')));
        } else {
          appendMarkdown(bodyEl, m.text || '');
        }
      } catch {
        bodyEl.textContent = m.text || '';
      }
      return el('div', `app-turn ${role}`, el('span', 'app-turn-role', role), bodyEl);
    }));
    box.scrollTop = box.scrollHeight;
  }

  async function fetchAppChatTranscript(chat, force = false) {
    const cached = getCachedAppChat(chat);
    const curUpdated = Number(chat.updated_at || 0);
    if (cached) {
      renderAppChatTranscript(cached.messages || []);
      const cacheFresh = !force && cached.messages && cached.messages.length > 0 && curUpdated > 0 && Number(cached.updated_at || 0) >= curUpdated;
      $('ac-note').textContent = cacheFresh
        ? (cached.note || `Cached · ${ageLabel(Math.max(0, (Date.now() - (cached.saved_at || Date.now())) / 1000))} ago (tap Refresh to reload)`)
        : 'Showing cached copy · checking Mac host…';
      if (cacheFresh) return;
    } else {
      $('ac-messages').replaceChildren(el('p', 'muted-xs', 'Loading from Mac host…'));
      $('ac-note').textContent = '';
    }
    $('ac-error').textContent = '';
    try {
      const res = await api(`./api/hosts/${encodeURIComponent(chat.host_id)}/app-chats/action`, {
        method: 'POST',
        body: JSON.stringify({ app: chat.app, action: 'read', id: chat.id }),
      });
      if (res.state === 'done' && res.result) {
        const msgs = res.result.messages || [];
        const note = res.result.note || '';
        saveCachedAppChat(chat, msgs, note);
        if (activeAppChat && appChatCacheId(activeAppChat) === appChatCacheId(chat)) {
          renderAppChatTranscript(msgs);
          $('ac-note').textContent = note;
        }
      } else {
        $('ac-error').textContent = res.error || `State: ${res.state}`;
      }
    } catch (err) {
      if (cached) {
        $('ac-note').textContent = `Offline / cached copy (${err.message})`;
      } else {
        $('ac-error').textContent = err.message;
      }
    }
  }

  async function openAppChatDialog(chat) {
    activeAppChat = chat;
    $('ac-title').textContent = chat.title || chat.id;
    $('ac-meta').textContent = `${APP_LABELS[chat.app] || chat.app} · ${chat.host_id} · ${chat.id}${chat.cwd ? ` · ${chat.cwd}` : ''}`;
    $('ac-note').textContent = '';
    $('ac-error').textContent = '';
    $('ac-prompt').value = '';
    $('ac-write-toggle').checked = false;
    populateModelSelect($('ac-model'), chat.app);
    $('app-chat-dialog').showModal();
    await fetchAppChatTranscript(chat, false);
  }

  function openNewAppChatDialog() {
    $('nac-error').textContent = '';
    $('nac-prompt').value = '';
    $('nac-title-input').value = '';
    $('nac-write-toggle').checked = false;
    const hostSel = $('nac-host');
    const hosts = appChatsData.length ? appChatsData.map((h) => h.host_id) : ((overview && overview.hosts) || []).map((h) => h.host_id);
    hostSel.replaceChildren(...(hosts.length ? hosts : ['deepak-mac']).map((h) => Object.assign(el('option', '', h), { value: h })));
    const projSel = $('nac-project');
    const wsProjs = ((overview && overview.projects) || []).filter((p) => p.kind === 'workspace' && !p.archived);
    projSel.replaceChildren(
      Object.assign(el('option', '', 'Scratch folder (no repo)'), { value: '' }),
      ...wsProjs.map((p) => Object.assign(el('option', '', p.title || p.slug), { value: p.slug }))
    );
    populateModelSelect($('nac-model'), $('nac-app').value);
    $('new-app-chat-dialog').showModal();
  }

  $('apps-refresh-btn').addEventListener('click', async () => {
    $('apps-refresh-btn').disabled = true;
    try {
      const hosts = appChatsData.length ? appChatsData.map((h) => h.host_id) : ((overview && overview.hosts) || []).map((h) => h.host_id);
      if (hosts.length) {
        await api(`./api/hosts/${encodeURIComponent(hosts[0])}/app-chats/action`, {
          method: 'POST',
          body: JSON.stringify({ app: 'codex', action: 'refresh' }),
        });
      }
      await loadAppChats();
    } catch (err) {
      showError(err.message);
    } finally {
      $('apps-refresh-btn').disabled = false;
    }
  });
  $('apps-new-btn').addEventListener('click', openNewAppChatDialog);
  document.querySelectorAll('[data-app-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      appChatFilter = btn.dataset.appFilter || 'all';
      renderAppChatsView();
    });
  });
  $('nac-app').addEventListener('change', () => populateModelSelect($('nac-model'), $('nac-app').value));
  $('nac-cancel').addEventListener('click', () => $('new-app-chat-dialog').close());
  $('new-app-chat-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = $('nac-submit');
    btn.disabled = true;
    $('nac-error').textContent = '';
    try {
      const hostId = $('nac-host').value;
      const body = {
        app: $('nac-app').value,
        action: 'start',
        project: $('nac-project').value || undefined,
        model: $('nac-model').value || undefined,
        title: $('nac-title-input').value.trim() || undefined,
        prompt: $('nac-prompt').value.trim(),
        mode: $('nac-write-toggle').checked ? 'read_write' : 'read_only',
      };
      const res = await api(`./api/hosts/${encodeURIComponent(hostId)}/app-chats/action`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      if (res.state !== 'done') throw new Error(res.error || `State: ${res.state}`);
      $('new-app-chat-dialog').close();
      await loadAppChats();
      if (res.result && res.result.id) {
        openAppChatDialog({ app: body.app, id: res.result.id, host_id: hostId, title: body.title || res.result.id });
      }
    } catch (err) {
      $('nac-error').textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
  $('ac-close-btn').addEventListener('click', () => $('app-chat-dialog').close());
  $('ac-refresh-btn').addEventListener('click', () => {
    if (activeAppChat) fetchAppChatTranscript(activeAppChat, true);
  });
  $('ac-send-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!activeAppChat) return;
    const prompt = $('ac-prompt').value.trim();
    if (!prompt) return;
    const btn = $('ac-send-btn');
    btn.disabled = true;
    $('ac-error').textContent = '';
    try {
      const res = await api(`./api/hosts/${encodeURIComponent(activeAppChat.host_id)}/app-chats/action`, {
        method: 'POST',
        body: JSON.stringify({
          app: activeAppChat.app,
          action: 'send',
          id: activeAppChat.id,
          project: activeAppChat.project || undefined,
          model: $('ac-model').value || undefined,
          prompt,
          mode: $('ac-write-toggle').checked ? 'read_write' : 'read_only',
        }),
      });
      if (res.state !== 'done') throw new Error(res.error || `State: ${res.state}`);
      $('ac-prompt').value = '';
      const reply = res.result && res.result.reply;
      const existing = (getCachedAppChat(activeAppChat) || {}).messages || [];
      const nextMsgs = [...existing, { role: 'user', text: prompt }];
      if (reply) nextMsgs.push({ role: 'assistant', text: reply });
      saveCachedAppChat({ ...activeAppChat, updated_at: Date.now() / 1000 }, nextMsgs, '');
      renderAppChatTranscript(nextMsgs);
      await loadAppChats();
    } catch (err) {
      $('ac-error').textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
  $('ac-stop-btn').addEventListener('click', async () => {
    if (!activeAppChat) return;
    try {
      await api(`./api/hosts/${encodeURIComponent(activeAppChat.host_id)}/app-chats/action`, {
        method: 'POST',
        body: JSON.stringify({ app: activeAppChat.app, action: 'stop', id: activeAppChat.id }),
      });
      $('ac-note').textContent = 'Stop signal sent.';
    } catch (err) {
      $('ac-error').textContent = err.message;
    }
  });
  $('ac-rename-btn').addEventListener('click', async () => {
    if (!activeAppChat) return;
    const title = prompt('New chat title:', activeAppChat.title || '');
    if (!title || !title.trim()) return;
    try {
      const res = await api(`./api/hosts/${encodeURIComponent(activeAppChat.host_id)}/app-chats/action`, {
        method: 'POST',
        body: JSON.stringify({ app: activeAppChat.app, action: 'rename', id: activeAppChat.id, title: title.trim() }),
      });
      if (res.state !== 'done') throw new Error(res.error || 'Rename failed');
      $('ac-title').textContent = title.trim();
      await loadAppChats();
    } catch (err) {
      $('ac-error').textContent = err.message;
    }
  });
  $('ac-archive-btn').addEventListener('click', async () => {
    if (!activeAppChat || !confirm(`Archive "${activeAppChat.title || activeAppChat.id}"?`)) return;
    try {
      const res = await api(`./api/hosts/${encodeURIComponent(activeAppChat.host_id)}/app-chats/action`, {
        method: 'POST',
        body: JSON.stringify({ app: activeAppChat.app, action: 'archive', id: activeAppChat.id }),
      });
      if (res.state !== 'done') throw new Error(res.error || 'Archive failed');
      $('app-chat-dialog').close();
      await loadAppChats();
    } catch (err) {
      $('ac-error').textContent = err.message;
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
    if (r.view === 'projects') selectedProjectDetail = r.project || '';
    if (r.project && r.view !== 'projects') currentProject = r.project;
    if (r.thread) activeThread = r.thread;
    if (r.view === 'log' && r.project) logProject = r.project;
    switchView(r.view, false);
    renderSidebarConversations();
    renderChat(true);
    renderInspector();
  });

  // Boot
  const initial = parseRoute();
  if (initial.view === 'projects') selectedProjectDetail = initial.project || '';
  if (initial.project && initial.view !== 'projects') currentProject = initial.project;
  if (initial.thread) activeThread = initial.thread;
  if (initial.view === 'log' && initial.project) logProject = initial.project;
  switchView(initial.view, false);

  refreshAll();
  connectSse();
  startPolling();
})();
