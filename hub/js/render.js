// XSS-safe DOM helpers, Markdown + KaTeX renderer, and formatting utilities.

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  if (attrs && typeof attrs === 'object') {
    for (const [key, val] of Object.entries(attrs)) {
      if (val === undefined || val === null || val === false) continue;
      if (key === 'className' || key === 'class') {
        node.className = String(val);
      } else if (key === 'text') {
        node.textContent = String(val);
      } else if (key === 'dataset' && typeof val === 'object') {
        for (const [dk, dv] of Object.entries(val)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (key.startsWith('on') && typeof val === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (key === 'checked' || key === 'disabled' || key === 'hidden' || key === 'selected' || key === 'required' || key === 'readOnly') {
        node[key] = Boolean(val);
      } else if (key === 'value') {
        node.value = String(val);
      } else {
        node.setAttribute(key, val === true ? '' : String(val));
      }
    }
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function clear(node) {
  if (node) node.replaceChildren();
}

export function escapeRegExp(str) {
  return String(str || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function fmtTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  if (Number.isNaN(d.getTime())) return '';
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (sameDay) {
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) +
    ' ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function fmtAge(ts) {
  if (!ts) return 'never';
  const diff = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (diff < 10) return 'just now';
  if (diff < 60) return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

export function fmtResetEta(ts) {
  if (!ts) return '';
  const diff = Math.round(ts - Date.now() / 1000);
  if (diff <= 0) return 'now';
  if (diff < 60) return `in ${diff}s`;
  const mins = Math.floor(diff / 60);
  if (mins < 60) return `in ${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  if (hrs < 48) return remM ? `in ${hrs}h ${remM}m` : `in ${hrs}h`;
  const days = Math.floor(hrs / 24);
  return `in ${days}d`;
}

export function fmtTokens(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '';
  const num = Number(n);
  if (num >= 1_000_000_000) return `${(num / 1_000_000_000).toFixed(num >= 10_000_000_000 ? 1 : 2)}B`;
  if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(num >= 10_000_000 ? 1 : 2)}M`;
  if (num >= 1_000) return `${(num / 1_000).toFixed(num >= 100_000 ? 0 : 1)}k`;
  return String(Math.round(num));
}

function isSafeHttpUrl(raw) {
  try {
    const u = new URL(raw, location.href);
    return u.protocol === 'https:' || u.protocol === 'http:';
  } catch {
    return false;
  }
}

function renderMathNode(tex, displayMode) {
  const host = el(displayMode ? 'div' : 'span', {
    className: displayMode ? 'msg-math-display' : 'msg-math-inline',
  });
  if (window.katex && typeof window.katex.render === 'function') {
    try {
      window.katex.render(tex, host, {
        displayMode,
        throwOnError: false,
        trust: false,
        strict: 'ignore',
      });
      return host;
    } catch {
      // Fallback to raw text below.
    }
  }
  host.textContent = displayMode ? `$$${tex}$$` : `$${tex}$`;
  return host;
}

function appendMentionsAndText(parent, text) {
  const re = /(^|[\s(])(@[a-z][a-z0-9._-]{0,79})/g;
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    const start = m.index;
    const prefix = m[1];
    const mention = m[2];
    if (start > last) {
      parent.appendChild(document.createTextNode(text.slice(last, start)));
    }
    if (prefix) {
      parent.appendChild(document.createTextNode(prefix));
    }
    parent.appendChild(el('span', { className: 'msg-mention', text: mention }));
    last = start + prefix.length + mention.length;
  }
  if (last < text.length) {
    parent.appendChild(document.createTextNode(text.slice(last)));
  }
}

const INLINE_TOKEN_RE =
  /(`[^`\n]+`|\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?!\s)([^$\n]+?)(?<!\s)\$|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|(https?:\/\/[^\s<>)\]]+))/g;

function appendInline(parent, text) {
  let last = 0;
  let m;
  INLINE_TOKEN_RE.lastIndex = 0;
  while ((m = INLINE_TOKEN_RE.exec(text)) !== null) {
    if (m.index > last) {
      appendMentionsAndText(parent, text.slice(last, m.index));
    }
    const tok = m[0];
    if (tok.startsWith('`') && tok.endsWith('`')) {
      parent.appendChild(el('code', { className: 'msg-code', text: tok.slice(1, -1) }));
    } else if (tok.startsWith('$$') && tok.endsWith('$$')) {
      parent.appendChild(renderMathNode(tok.slice(2, -2).trim(), true));
    } else if (tok.startsWith('\\[') && tok.endsWith('\\]')) {
      parent.appendChild(renderMathNode(tok.slice(2, -2).trim(), true));
    } else if (tok.startsWith('\\(') && tok.endsWith('\\)')) {
      parent.appendChild(renderMathNode(tok.slice(2, -2).trim(), false));
    } else if (m[2] !== undefined) {
      parent.appendChild(renderMathNode(m[2], false));
    } else if (m[3] !== undefined && m[4] !== undefined) {
      if (isSafeHttpUrl(m[4])) {
        parent.appendChild(
          el('a', {
            className: 'md-link',
            href: m[4],
            target: '_blank',
            rel: 'noopener noreferrer',
            text: m[3],
          }),
        );
      } else {
        parent.appendChild(document.createTextNode(m[3]));
      }
    } else if (m[5] !== undefined) {
      const strong = el('strong');
      appendInline(strong, m[5]);
      parent.appendChild(strong);
    } else if (m[6] !== undefined) {
      const em = el('em');
      appendInline(em, m[6]);
      parent.appendChild(em);
    } else if (m[7] !== undefined) {
      const url = m[7].replace(/[.,;:!?]+$/, '');
      const trail = m[7].slice(url.length);
      if (isSafeHttpUrl(url)) {
        parent.appendChild(
          el('a', {
            className: 'md-link',
            href: url,
            target: '_blank',
            rel: 'noopener noreferrer',
            text: url,
          }),
        );
      } else {
        parent.appendChild(document.createTextNode(url));
      }
      if (trail) parent.appendChild(document.createTextNode(trail));
    } else {
      parent.appendChild(document.createTextNode(tok));
    }
    last = m.index + tok.length;
  }
  if (last < text.length) {
    appendMentionsAndText(parent, text.slice(last));
  }
}

export function appendMarkdown(parent, rawText) {
  const src = String(rawText || '').replace(/\r\n/g, '\n');
  const lines = src.split('\n');
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block
    if (line.trim().startsWith('```')) {
      const codeLines = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      parent.appendChild(el('pre', { className: 'md-pre', text: codeLines.join('\n') }));
      continue;
    }

    // Standalone display math $$...$$ or \[...\]
    const trimmed = line.trim();
    if (trimmed === '$$' || (trimmed.startsWith('$$') && trimmed.endsWith('$$') && trimmed.length > 4)) {
      if (trimmed.length > 4) {
        parent.appendChild(renderMathNode(trimmed.slice(2, -2).trim(), true));
        i += 1;
      } else {
        const mathLines = [];
        i += 1;
        while (i < lines.length && lines[i].trim() !== '$$') {
          mathLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        parent.appendChild(renderMathNode(mathLines.join('\n').trim(), true));
      }
      continue;
    }
    if (trimmed === '\\[' || (trimmed.startsWith('\\[') && trimmed.endsWith('\\]') && trimmed.length > 4)) {
      if (trimmed.length > 4) {
        parent.appendChild(renderMathNode(trimmed.slice(2, -2).trim(), true));
        i += 1;
      } else {
        const mathLines = [];
        i += 1;
        while (i < lines.length && lines[i].trim() !== '\\]') {
          mathLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        parent.appendChild(renderMathNode(mathLines.join('\n').trim(), true));
      }
      continue;
    }

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      parent.appendChild(el('hr', { className: 'md-hr' }));
      i += 1;
      continue;
    }

    // Headings
    const hMatch = /^(#{1,4})\s+(.+)$/.exec(line);
    if (hMatch) {
      const level = hMatch[1].length;
      const h = el(`h${level}`, { className: 'md-h' });
      appendInline(h, hMatch[2]);
      parent.appendChild(h);
      i += 1;
      continue;
    }

    // Blockquote
    if (line.trimStart().startsWith('> ')) {
      const qLines = [];
      while (i < lines.length && lines[i].trimStart().startsWith('>')) {
        qLines.push(lines[i].trimStart().replace(/^>\s?/, ''));
        i += 1;
      }
      const q = el('blockquote', { className: 'md-quote' });
      appendMarkdown(q, qLines.join('\n'));
      parent.appendChild(q);
      continue;
    }

    // Unordered list
    if (/^\s*[-*]\s+/.test(line)) {
      const ul = el('ul', { className: 'md-list' });
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = el('li');
        appendInline(li, lines[i].replace(/^\s*[-*]\s+/, ''));
        ul.appendChild(li);
        i += 1;
      }
      parent.appendChild(ul);
      continue;
    }

    // Ordered list
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const ol = el('ol', { className: 'md-list' });
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        const li = el('li');
        appendInline(li, lines[i].replace(/^\s*\d+[.)]\s+/, ''));
        ol.appendChild(li);
        i += 1;
      }
      parent.appendChild(ol);
      continue;
    }

    // Paragraph (collapse consecutive plain lines with <br>)
    const p = el('p', { className: 'md-p' });
    let first = true;
    while (i < lines.length) {
      const cur = lines[i];
      const curTrim = cur.trim();
      if (
        !curTrim ||
        curTrim.startsWith('```') ||
        curTrim === '$$' ||
        curTrim === '\\[' ||
        /^#{1,4}\s+/.test(cur) ||
        cur.trimStart().startsWith('> ') ||
        /^\s*[-*]\s+/.test(cur) ||
        /^\s*\d+[.)]\s+/.test(cur) ||
        /^(-{3,}|\*{3,}|_{3,})$/.test(curTrim)
      ) {
        break;
      }
      if (!first) p.appendChild(el('br'));
      appendInline(p, cur);
      first = false;
      i += 1;
    }
    parent.appendChild(p);
  }
}
