package dev.agentbus.hub

/**
 * Generates the dark-mode chat stream HTML rendered inside ProjectActivity's WebView.
 * Renders Markdown (headings, bold/italic/strikethrough, code blocks, lists, blockquotes,
 * tables, and safe http(s) links), @mentions, and KaTeX 0.16.22 math with graceful fallback.
 * All content is built strictly via DOM nodes (no innerHTML) and KaTeX trust:false.
 */
object ChatHtml {
    const val TEMPLATE: String = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<style>
  :root {
    color-scheme: dark;
    --bg: #090f1d;
    --surface: #111b31;
    --border: #203050;
    --text: #e6edf7;
    --soft: #cbd5e1;
    --muted: #8ea0bd;
    --accent: #60a5fa;
    --green: #4ade80;
    --amber: #fbbf24;
    --red: #f87171;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, Roboto, sans-serif;
    line-height: 1.48;
  }
  #feed {
    display: flex; flex-direction: column; gap: 10px;
    padding: 12px 12px 18px;
  }
  .empty {
    margin: 48px auto; text-align: center;
    color: var(--muted); font-size: 14px; max-width: 280px;
  }
  .row { display: flex; flex-direction: column; max-width: 94%; align-self: flex-start; }
  .row.mine { align-self: flex-end; align-items: flex-end; }
  .bubble {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px; border-top-left-radius: 4px;
    padding: 9px 12px; max-width: 100%; overflow-wrap: anywhere;
  }
  .row.mine .bubble {
    background: rgba(37, 99, 235, 0.22);
    border-color: rgba(96, 165, 250, 0.4);
    border-top-left-radius: 14px; border-top-right-radius: 4px;
  }
  .meta {
    display: flex; flex-wrap: wrap; align-items: center; gap: 5px;
    font-size: 11px; color: var(--muted); margin-bottom: 4px;
  }
  .author { font-weight: 700; color: var(--text); }
  .row.mine .author { color: #93c5fd; }
  .kind {
    font-size: 10px; text-transform: uppercase; letter-spacing: 0.04em;
    padding: 0 5px; border-radius: 4px; border: 1px solid var(--border);
  }
  .kind.question { color: var(--amber); border-color: rgba(251,191,36,0.4); }
  .kind.result { color: var(--green); border-color: rgba(74,222,128,0.4); }
  .kind.instruction { color: var(--accent); border-color: rgba(96,165,250,0.4); }
  .kind.critique { color: var(--red); border-color: rgba(248,113,113,0.4); }
  .subj { font-size: 13.5px; font-weight: 600; margin-bottom: 4px; color: var(--text); }
  .body { font-size: 14px; word-break: break-word; color: var(--soft); }
  .body > *:first-child { margin-top: 0; }
  .body > *:last-child { margin-bottom: 0; }
  .md-p { margin: 0 0 7px; }
  .md-h { margin: 10px 0 5px; color: var(--text); font-weight: 700; line-height: 1.3; }
  h1.md-h { font-size: 16px; }
  h2.md-h { font-size: 15px; }
  h3.md-h, h4.md-h { font-size: 14px; }
  .md-list { margin: 4px 0 7px; padding-left: 20px; }
  .md-list li { margin: 2px 0; }
  .md-quote {
    margin: 6px 0; padding: 4px 10px;
    border-left: 3px solid var(--accent);
    background: rgba(9, 15, 29, 0.45);
    color: var(--muted); border-radius: 0 6px 6px 0;
  }
  .md-pre {
    margin: 6px 0; padding: 8px 10px;
    background: rgba(9, 15, 29, 0.88);
    border: 1px solid var(--border); border-radius: 8px;
    overflow-x: auto; font-family: monospace; font-size: 12.2px;
    line-height: 1.4; color: #dbeafe; white-space: pre;
  }
  .md-hr { border: none; border-top: 1px solid var(--border); margin: 8px 0; }
  .md-table-wrap { overflow-x: auto; margin: 6px 0; }
  .md-table { border-collapse: collapse; font-size: 12.5px; width: 100%; }
  .md-table th, .md-table td {
    border: 1px solid var(--border); padding: 4px 7px; text-align: left;
  }
  .md-table th { background: rgba(9, 15, 29, 0.65); color: var(--text); font-weight: 600; }
  .md-link { color: var(--accent); text-decoration: underline; }
  .md-file { color: #93c5fd; border-color: rgba(96, 165, 250, 0.35); background: rgba(37, 99, 235, 0.14); }
  .md-fallback { margin: 0; white-space: pre-wrap; font-family: inherit; font-size: 14px; color: var(--soft); }
  .refs { font-size: 10.5px; color: var(--muted); margin-top: 5px; }
  .mention {
    display: inline-block; color: var(--accent);
    background: rgba(96, 165, 250, 0.16);
    border-radius: 4px; padding: 0 4px; font-weight: 500;
  }
  .code {
    font-family: monospace; font-size: 0.86em;
    background: rgba(9, 15, 29, 0.85);
    border: 1px solid var(--border); border-radius: 4px; padding: 1px 4px;
  }
  .math-disp {
    margin: 7px 0; padding: 8px 10px;
    background: rgba(9, 15, 29, 0.6);
    border: 1px solid var(--border); border-radius: 8px;
    overflow-x: auto; overflow-y: hidden; max-width: 100%;
  }
  .math-disp .katex-display { margin: 0.1em 0; }
  .foot {
    display: flex; align-items: center; gap: 10px;
    font-size: 11px; color: var(--muted);
    margin-top: 3px; padding: 0 4px;
  }
  .reply-btn {
    background: transparent; border: none; color: var(--accent);
    font-size: 11px; font-weight: 600; padding: 0;
  }
  .deliv-strip { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 3px; padding: 0 4px; }
  .deliv {
    font-size: 10px; font-weight: 600; padding: 1px 6px; border-radius: 999px;
    border: 1px solid var(--border); color: var(--muted); background: var(--surface);
    cursor: pointer;
  }
  .deliv.replied { color: var(--green); border-color: rgba(74,222,128,0.4); }
  .deliv.processing, .deliv.delivered { color: var(--accent); border-color: rgba(96,165,250,0.4); }
  .deliv.queued_offline, .deliv.sent { color: var(--amber); border-color: rgba(251,191,36,0.35); }
  .deliv.failed { color: var(--red); border-color: rgba(248,113,113,0.5); }
</style>
</head>
<body>
<div id="feed"></div>
<script>
  const INLINE_RE = /(`[^`\n]+`)|(\$\$[\s\S]+?\$\$)|(\\\[[\s\S]+?\\\])|(\\\([\s\S]+?\\\))|(\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$(?!\d))|(\\\$)|(\[([^\]\n]+)\]\(((?:https?:\/\/|file:\/\/|\.\.?\/|(?:\/[A-Za-z0-9._~-]+){2,})[^\s)]*)\))|(\*\*([^*\n]+?)\*\*)|(~~([^~\n]+?)~~)|(\*(?!\s)([^*\n]+?)(?<!\s)\*)/g;
  let lastMessages = [];

  function reportJsError(msg) {
    try {
      if (window.AndroidBridge && window.AndroidBridge.onJsError) {
        window.AndroidBridge.onJsError(String(msg || 'Unknown JS error'));
      }
    } catch (_) {}
  }

  window.onerror = function(message, source, lineno, colno) {
    reportJsError(String(message) + ' @' + lineno + ':' + colno);
    return false;
  };
  window.addEventListener('unhandledrejection', (ev) => {
    reportJsError('Unhandled rejection: ' + (ev && ev.reason ? String(ev.reason) : 'unknown'));
  });

  function el(tag, cls, ...children) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return n;
  }

  function appendMentions(parent, text) {
    const re = /(^|\s)(@[a-z][a-z0-9_-]{1,31})\b/gi;
    let last = 0, m;
    while ((m = re.exec(text || '')) !== null) {
      const s = m.index + m[1].length;
      if (s > last) parent.append(document.createTextNode(text.slice(last, s)));
      parent.append(el('span', 'mention', m[2]));
      last = s + m[2].length;
    }
    if (last < (text || '').length) parent.append(document.createTextNode(text.slice(last)));
  }

  function mathNode(tex, displayMode) {
    const n = el(displayMode ? 'div' : 'span', displayMode ? 'math-disp' : 'math-in');
    if (window.katex && typeof window.katex.render === 'function') {
      try {
        window.katex.render(tex, n, { displayMode, throwOnError: false, strict: 'ignore', trust: false });
        return n;
      } catch (e) {}
    }
    n.textContent = displayMode ? '\\[' + tex + '\\]' : '$' + tex + '$';
    return n;
  }

  function appendInline(parent, text) {
    const src = String(text || '');
    const re = new RegExp(INLINE_RE.source, 'g');
    let last = 0, m;
    while ((m = re.exec(src)) !== null) {
      if (m.index > last) appendMentions(parent, src.slice(last, m.index));
      if (m[1]) parent.append(el('code', 'code', m[1].slice(1, -1)));
      else if (m[2]) parent.append(mathNode(m[2].slice(2, -2).trim(), true));
      else if (m[3]) parent.append(mathNode(m[3].slice(2, -2).trim(), true));
      else if (m[4]) parent.append(mathNode(m[4].slice(2, -2).trim(), false));
      else if (m[5]) parent.append(mathNode(m[5].slice(1, -1).trim(), false));
      else if (m[6]) parent.append(document.createTextNode('$'));
      else if (m[7]) {
        const label = m[8];
        const url = m[9];
        if (/^https?:\/\//i.test(url)) {
          const a = el('a', 'md-link');
          appendInline(a, label);
          a.href = url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          parent.append(a);
        } else {
          const clean = label.startsWith('`') && label.endsWith('`') && label.length > 2 ? label.slice(1, -1) : label;
          const chip = el('code', 'code md-file', clean);
          chip.title = url.replace(/^file:\/\//i, '');
          parent.append(chip);
        }
      } else if (m[10]) {
        const s = el('strong', '');
        appendInline(s, m[11]);
        parent.append(s);
      } else if (m[12]) {
        const d = el('del', '');
        appendInline(d, m[13]);
        parent.append(d);
      } else if (m[14]) {
        const em = el('em', '');
        appendInline(em, m[15]);
        parent.append(em);
      }
      last = m.index + m[0].length;
    }
    if (last < src.length) appendMentions(parent, src.slice(last));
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

      // Fenced code block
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

      // Display math $$ ... $$ or \[ ... \] (both single-line and multi-line)
      const trimmed = line.trim();
      if (trimmed.startsWith('$$')) {
        const rest = trimmed.slice(2);
        const endIdx = rest.indexOf('$$');
        if (endIdx >= 0) {
          parent.append(mathNode(rest.slice(0, endIdx).trim(), true));
          const tail = rest.slice(endIdx + 2).trim();
          if (tail) {
            const p = el('p', 'md-p');
            appendInline(p, tail);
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
        parent.append(mathNode(buf.join('\n').trim(), true));
        continue;
      }
      if (trimmed.startsWith('\\[')) {
        const rest = trimmed.slice(2);
        const endIdx = rest.indexOf('\\]');
        if (endIdx >= 0) {
          parent.append(mathNode(rest.slice(0, endIdx).trim(), true));
          const tail = rest.slice(endIdx + 2).trim();
          if (tail) {
            const p = el('p', 'md-p');
            appendInline(p, tail);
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
        parent.append(mathNode(buf.join('\n').trim(), true));
        continue;
      }

      // Horizontal rule
      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
        parent.append(el('hr', 'md-hr'));
        i++;
        continue;
      }

      // Heading
      const hm = line.match(/^(#{1,6})\s+(.*)$/);
      if (hm) {
        const lvl = Math.min(4, hm[1].length);
        const h = el('h' + lvl, 'md-h');
        appendInline(h, hm[2]);
        parent.append(h);
        i++;
        continue;
      }

      // Markdown table
      if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
        const headers = splitTableRow(line);
        i += 2;
        const tbody = el('tbody', '');
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          const tr = el('tr', '');
          for (const cell of splitTableRow(lines[i])) {
            const td = el('td', '');
            appendInline(td, cell);
            tr.append(td);
          }
          tbody.append(tr);
          i++;
        }
        const thead = el('thead', '', el('tr', '', ...headers.map((h) => {
          const th = el('th', '');
          appendInline(th, h);
          return th;
        })));
        parent.append(el('div', 'md-table-wrap', el('table', 'md-table', thead, tbody)));
        continue;
      }

      // Blockquote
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

      // Unordered list
      if (/^\s*[-*+]\s+/.test(line)) {
        const ul = el('ul', 'md-list');
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          const li = el('li', '');
          appendInline(li, lines[i].replace(/^\s*[-*+]\s+/, ''));
          ul.append(li);
          i++;
        }
        parent.append(ul);
        continue;
      }

      // Ordered list
      if (/^\s*\d+\.\s+/.test(line)) {
        const ol = el('ol', 'md-list');
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          const li = el('li', '');
          appendInline(li, lines[i].replace(/^\s*\d+\.\s+/, ''));
          ol.append(li);
          i++;
        }
        parent.append(ol);
        continue;
      }

      // Paragraph (always consumes at least 1 line so the loop can never stall)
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
        appendInline(p, pl);
      });
      parent.append(p);
    }
  }

  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
  }

  function fmtDeliveryState(state) {
    if (state === 'queued_offline') return 'queued';
    return String(state || 'sent').replace('_', ' ');
  }

  function isNearBottom() {
    return (document.documentElement.scrollHeight - window.scrollY - window.innerHeight) < 140;
  }

  function renderSingleMessage(msg) {
    try {
      const mine = String(msg.from || '').toLowerCase() === 'deepak';
      const bodyStr = String(msg.body || '');
      const subjStr = String(msg.subject || '');
      const showSubj = subjStr.trim() && !subjStr.trim().startsWith(bodyStr.trim().slice(0, 20));
      const subjEl = showSubj ? el('div', 'subj') : null;
      if (subjEl) {
        try {
          appendInline(subjEl, subjStr);
        } catch (err) {
          subjEl.textContent = subjStr;
          reportJsError('Subject render fallback #' + msg.id + ': ' + err);
        }
      }
      const bodyEl = el('div', 'body');
      let fallbackUsed = false;
      try {
        appendMarkdown(bodyEl, bodyStr);
      } catch (err) {
        fallbackUsed = true;
        bodyEl.replaceChildren(el('pre', 'md-fallback', bodyStr));
        reportJsError('Markdown fallback #' + msg.id + ': ' + err);
      }
      const refsEl = Array.isArray(msg.refs) && msg.refs.length
        ? el('div', 'refs', 'Refs: ' + msg.refs.join(', '))
        : null;
      const reply = el('button', 'reply-btn', 'Reply');
      reply.type = 'button';
      reply.onclick = () => {
        if (window.AndroidBridge && window.AndroidBridge.onReply) {
          window.AndroidBridge.onReply(Number(msg.id) || 0, String(msg.from || ''), subjStr);
        }
      };
      const delivs = Array.isArray(msg.deliveries) ? msg.deliveries : [];
      const delivStrip = delivs.length
        ? el('div', 'deliv-strip', ...delivs.map((d) => {
            const st = d.state || 'sent';
            const target = d.agent || d.instance_id || '?';
            const pill = el('span', 'deliv ' + st, target + ': ' + fmtDeliveryState(st));
            pill.setAttribute('role', 'button');
            if (d.error) pill.title = d.error;
            pill.onclick = () => {
              if (window.AndroidBridge && window.AndroidBridge.onDeliveryTap) {
                window.AndroidBridge.onDeliveryTap(String(target), String(st), String(d.error || ''));
              }
            };
            return pill;
          }))
        : null;
      return {
        fallback: fallbackUsed,
        node: el('div', 'row' + (mine ? ' mine' : ''),
          el('div', 'bubble',
            el('div', 'meta',
              el('span', 'author', String(msg.from || '?')),
              el('span', '', '→ ' + String(msg.to || '')),
              el('span', 'kind ' + String(msg.kind || 'note'), String(msg.kind || 'note')),
              el('span', '', '#' + String(msg.id || '?'))
            ),
            subjEl,
            bodyEl,
            refsEl
          ),
          delivStrip,
          el('div', 'foot', el('span', '', fmtTime(msg.createdAt)), reply)
        ),
      };
    } catch (err) {
      reportJsError('Message row fallback #' + (msg && msg.id) + ': ' + err);
      return {
        fallback: true,
        node: el('div', 'row',
          el('div', 'bubble',
            el('div', 'meta', el('span', 'author', String((msg && msg.from) || '?')), el('span', '', '#' + String((msg && msg.id) || '?'))),
            el('div', 'body', el('pre', 'md-fallback', String((msg && msg.body) || '')))
          )
        ),
      };
    }
  }

  window.renderMessages = function(msgs, scrollMode) {
    try {
      const shouldAuto = scrollMode === 'auto' && isNearBottom();
      const prevCount = lastMessages.length;
      lastMessages = Array.isArray(msgs) ? msgs : [];
      const feed = document.getElementById('feed');
      if (!feed) return JSON.stringify({ ok: false, error: 'Missing #feed element' });
      if (!lastMessages.length) {
        feed.replaceChildren(el('div', 'empty', 'No messages yet. Write below to start this conversation.'));
        return JSON.stringify({ ok: true, count: 0, failed: 0 });
      }
      let failed = 0;
      const rows = lastMessages.map((msg) => {
        const res = renderSingleMessage(msg || {});
        if (res.fallback) failed++;
        return res.node;
      });
      feed.replaceChildren(...rows);
      if (scrollMode === true || (shouldAuto && lastMessages.length > prevCount)) {
        requestAnimationFrame(() => window.scrollTo(0, document.body.scrollHeight));
      }
      return JSON.stringify({ ok: true, count: rows.length, failed });
    } catch (err) {
      reportJsError('renderMessages failed: ' + err);
      return JSON.stringify({ ok: false, error: String(err) });
    }
  };

  window.renderFromBridge = function(scrollMode) {
    try {
      if (!window.AndroidBridge || typeof window.AndroidBridge.getMessagesJson !== 'function') {
        return JSON.stringify({ ok: false, error: 'AndroidBridge.getMessagesJson unavailable' });
      }
      const raw = window.AndroidBridge.getMessagesJson();
      const msgs = JSON.parse(raw || '[]');
      return window.renderMessages(msgs, scrollMode);
    } catch (err) {
      reportJsError('renderFromBridge failed: ' + err);
      return JSON.stringify({ ok: false, error: String(err) });
    }
  };

  // Load KaTeX asynchronously so offline/slow CDN can never block initial chat rendering.
  function loadKatexAsync() {
    try {
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = 'https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/katex.min.css';
      css.crossOrigin = 'anonymous';
      document.head.appendChild(css);

      const js = document.createElement('script');
      js.id = 'katex-js';
      js.async = true;
      js.src = 'https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/katex.min.js';
      js.crossOrigin = 'anonymous';
      js.addEventListener('load', () => {
        if (lastMessages.length) window.renderMessages(lastMessages, false);
      });
      document.head.appendChild(js);
    } catch (_) {}
  }

  try {
    if (window.AndroidBridge && typeof window.AndroidBridge.onPageReady === 'function') {
      window.AndroidBridge.onPageReady();
    }
  } catch (_) {}
  setTimeout(loadKatexAsync, 0);
</script>
</body>
</html>"""
}
