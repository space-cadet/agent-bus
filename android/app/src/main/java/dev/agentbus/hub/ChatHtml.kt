package dev.agentbus.hub

/**
 * Generates the dark-mode chat stream HTML rendered inside ProjectActivity's WebView.
 * Uses KaTeX 0.16.22 from CDN with graceful raw-text fallback when offline.
 * All message content is inserted strictly via DOM text nodes (no innerHTML) and KaTeX trust:false.
 */
object ChatHtml {
    const val TEMPLATE: String = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/katex.min.css" crossorigin="anonymous">
<script id="katex-js" defer src="https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/katex.min.js" crossorigin="anonymous"></script>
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
    line-height: 1.45;
  }
  #feed {
    display: flex; flex-direction: column; gap: 10px;
    padding: 12px 12px 18px;
  }
  .empty {
    margin: 48px auto; text-align: center;
    color: var(--muted); font-size: 14px; max-width: 280px;
  }
  .row { display: flex; flex-direction: column; max-width: 92%; align-self: flex-start; }
  .row.mine { align-self: flex-end; align-items: flex-end; }
  .bubble {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px; border-top-left-radius: 4px;
    padding: 9px 12px; max-width: 100%;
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
  .subj { font-size: 13.5px; font-weight: 600; margin-bottom: 3px; color: var(--text); }
  .body { font-size: 14px; white-space: pre-wrap; word-break: break-word; color: var(--soft); }
  .refs { font-size: 10.5px; color: var(--muted); margin-top: 4px; }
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
  const MATH_RE = /(`[^`\n]+`)|(\$\$[\s\S]+?\$\$)|(\\\[[\s\S]+?\\\])|(\\\([\s\S]+?\\\))|(\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$(?!\d))|(\\\$)/g;
  let lastMessages = [];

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

  function appendRich(parent, text) {
    const src = String(text || '');
    MATH_RE.lastIndex = 0;
    let last = 0, m;
    while ((m = MATH_RE.exec(src)) !== null) {
      if (m.index > last) appendMentions(parent, src.slice(last, m.index));
      if (m[1]) parent.append(el('code', 'code', m[1].slice(1, -1)));
      else if (m[2]) parent.append(mathNode(m[2].slice(2, -2).trim(), true));
      else if (m[3]) parent.append(mathNode(m[3].slice(2, -2).trim(), true));
      else if (m[4]) parent.append(mathNode(m[4].slice(2, -2).trim(), false));
      else if (m[5]) parent.append(mathNode(m[5].slice(1, -1).trim(), false));
      else if (m[6]) parent.append(document.createTextNode('$'));
      last = m.index + m[0].length;
    }
    if (last < src.length) appendMentions(parent, src.slice(last));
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

  window.renderMessages = function(msgs, scrollMode) {
    const shouldAuto = scrollMode === 'auto' && isNearBottom();
    const prevCount = lastMessages.length;
    lastMessages = msgs || [];
    const feed = document.getElementById('feed');
    if (!lastMessages.length) {
      feed.replaceChildren(el('div', 'empty', 'No messages yet. Write below to start this conversation.'));
      return;
    }
    feed.replaceChildren(...lastMessages.map((msg) => {
      const mine = String(msg.from || '').toLowerCase() === 'deepak';
      const showSubj = msg.subject && msg.subject.trim() && !msg.subject.trim().startsWith(String(msg.body || '').trim().slice(0, 20));
      const subjEl = showSubj ? el('div', 'subj') : null;
      if (subjEl) appendRich(subjEl, msg.subject);
      const bodyEl = el('div', 'body');
      appendRich(bodyEl, msg.body);
      const refsEl = Array.isArray(msg.refs) && msg.refs.length
        ? el('div', 'refs', 'Refs: ' + msg.refs.join(', '))
        : null;
      const reply = el('button', 'reply-btn', 'Reply');
      reply.type = 'button';
      reply.onclick = () => {
        if (window.AndroidBridge && window.AndroidBridge.onReply) {
          window.AndroidBridge.onReply(msg.id, String(msg.from || ''), String(msg.subject || ''));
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
      return el('div', 'row' + (mine ? ' mine' : ''),
        el('div', 'bubble',
          el('div', 'meta',
            el('span', 'author', msg.from),
            el('span', '', '→ ' + msg.to),
            el('span', 'kind ' + msg.kind, msg.kind),
            el('span', '', '#' + msg.id)
          ),
          subjEl,
          bodyEl,
          refsEl
        ),
        delivStrip,
        el('div', 'foot', el('span', '', fmtTime(msg.createdAt)), reply)
      );
    }));
    if (scrollMode === true || (shouldAuto && lastMessages.length > prevCount)) {
      requestAnimationFrame(() => window.scrollTo(0, document.body.scrollHeight));
    }
  };

  const k = document.getElementById('katex-js');
  if (k) k.addEventListener('load', () => { if (lastMessages.length) window.renderMessages(lastMessages, false); });
</script>
</body>
</html>"""
}
