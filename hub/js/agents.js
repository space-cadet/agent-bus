// Agents & Workers telemetry, canonical directory & aliases, Locks, Search, Credentials, and Pair Phone modals.

import { api } from './api.js';
import { clear, el, fmtAge, fmtResetEta, fmtTime, fmtTokens } from './render.js';

export function renderAgentsStrip(ctx) {
  const strip = document.getElementById('agents-strip');
  const countEl = document.getElementById('online-count');
  if (!strip) return;
  clear(strip);

  const workers = ctx.state.telemetry?.workers || [];
  const byAgent = new Map();
  for (const w of workers) {
    const prev = byAgent.get(w.agent_id);
    if (!prev || (w.online && !prev.online) || (w.auth_required && !prev.auth_required)) {
      byAgent.set(w.agent_id, w);
    }
  }

  let onlineCount = 0;
  for (const a of ctx.state.agents) {
    if (a.kind === 'human') continue;
    const w = byAgent.get(a.id);
    const cls = w?.auth_required
      ? 'auth_required'
      : w?.state === 'busy' && w.online
        ? 'busy'
        : a.online || w?.online
          ? 'online'
          : '';
    if (a.online || w?.online) onlineCount += 1;
    strip.appendChild(
      el(
        'span',
        {
          className: `agent-dot-chip ${cls}`.trim(),
          title: w ? `${w.worker_id} · ${w.state}${w.auth_required ? ' (auth required)' : ''}` : `@${a.id}`,
        },
        el('span', { className: 'dot' }),
        document.createTextNode(a.id),
      ),
    );
  }
  if (countEl) countEl.textContent = `${onlineCount} online`;
}

function quotaFillClass(pct) {
  if (pct === null || pct === undefined) return 'ok';
  if (pct >= 90) return 'bad';
  if (pct >= 70) return 'warn';
  return 'ok';
}

export function renderAgentsView(ctx) {
  const { state } = ctx;
  const workers = state.telemetry?.workers || [];
  const activeJobs = state.telemetry?.active_jobs || [];
  const queuedByAgent = state.telemetry?.queued_by_agent || {};
  const attention = state.overview?.attention || [];

  const badge = document.getElementById('nav-agents-badge');
  if (badge) {
    const online = workers.filter((w) => w.online).length;
    badge.textContent = String(online);
  }

  // Attention banner
  const attnStrip = document.getElementById('attention-strip');
  if (attnStrip) {
    if (!attention.length) {
      attnStrip.hidden = true;
    } else {
      clear(attnStrip);
      attnStrip.hidden = false;
      attnStrip.appendChild(el('strong', { text: `${attention.length} job(s) need attention` }));
      const list = el('div', { className: 'attention-list' });
      for (const item of attention) {
        list.appendChild(
          el('button', {
            type: 'button',
            className: `attention-chip${item.state === 'failed' || item.state === 'timed_out' ? ' blocked' : ''}`,
            text: `@${item.agent_id} · ${item.state}${item.error_class ? ` (${item.error_class})` : ''}`,
            onClick: () => ctx.selectChat(item.chat_id),
          }),
        );
      }
      attnStrip.appendChild(list);
    }
  }

  // Stats row
  const statsRow = document.getElementById('agents-stats-row');
  if (statsRow) {
    clear(statsRow);
    const totalQueued = Object.values(queuedByAgent).reduce((a, b) => a + (Number(b) || 0), 0);
    const authNeeded = workers.filter((w) => w.auth_required).length;
    const onlineW = workers.filter((w) => w.online).length;
    statsRow.appendChild(el('div', { className: 'stat-card' }, el('strong', { text: String(onlineW) }), el('span', { className: 'muted-xs', text: `of ${workers.length} workers online` })));
    statsRow.appendChild(el('div', { className: 'stat-card' }, el('strong', { text: String(activeJobs.length) }), el('span', { className: 'muted-xs', text: 'active jobs' })));
    statsRow.appendChild(el('div', { className: `stat-card${totalQueued > 0 ? ' warn' : ''}` }, el('strong', { text: String(totalQueued) }), el('span', { className: 'muted-xs', text: 'queued jobs' })));
    statsRow.appendChild(el('div', { className: `stat-card${authNeeded + attention.length > 0 ? ' bad' : ''}` }, el('strong', { text: String(authNeeded + attention.length) }), el('span', { className: 'muted-xs', text: 'auth / attention' })));
  }

  // Workers & telemetry grid
  const wGrid = document.getElementById('workers-grid');
  clear(wGrid);
  if (!workers.length) {
    wGrid.appendChild(el('p', { className: 'muted', text: 'No workers enrolled yet.' }));
  } else {
    const activeByWorker = new Map();
    for (const aj of activeJobs) {
      if (aj.worker_id) activeByWorker.set(aj.worker_id, aj);
    }
    for (const w of workers) {
      const tel = w.telemetry || {};
      const st = w.auth_required ? 'auth_required' : (w.online ? w.state : 'offline');
      const queued = Number(queuedByAgent[w.agent_id] || 0);
      const activeJob = activeByWorker.get(w.worker_id) || null;
      const card = el('article', { className: `card${w.auth_required ? ' blocked' : (!w.online ? ' stale' : '')}` });

      card.appendChild(
        el(
          'div',
          { className: 'card-top' },
          el('div', {},
            el('h3', { text: w.worker_id }),
            el('p', { className: 'muted-xs', text: `@${w.agent_id} · ${w.host_id || w.location || 'cloud'} · seen ${fmtAge(w.last_heartbeat_at)}` }),
          ),
          el('div', { className: 'catalog-tags' },
            w.auth_required ? el('span', { className: 'auth-warn-pill', text: 'Auth required' }) : null,
            queued > 0 ? el('span', { className: 'mini-tag warn', text: `${queued} queued` }) : null,
            el('span', { className: `status-tag status-${st}`, text: st }),
          ),
        ),
      );

      if (w.auth_error) {
        card.appendChild(el('p', { className: 'agent-probe-err', text: w.auth_error }));
      }

      if (activeJob || tel.activity) {
        const act = tel.activity || {};
        const note = activeJob?.progress_note || act.phase || activeJob?.state || 'working';
        const where = activeJob?.project_id || act.project_id || 'standalone';
        const mode = activeJob?.workspace_access || act.workspace_access || '';
        card.appendChild(
          el(
            'div',
            { className: 'agent-activity-box' },
            el('strong', { text: 'Doing now: ' }),
            document.createTextNode(`${note} · ${where}${mode ? ` (${mode})` : ''}`),
          ),
        );
      }

      // Quotas
      const quotas = Array.isArray(tel.quotas) ? tel.quotas : [];
      if (quotas.length) {
        const qBox = el('div', { className: 'agent-quotas' });
        for (const q of quotas) {
          const pct = typeof q.used_percent === 'number' ? q.used_percent : null;
          const rightParts = [];
          if (pct !== null) rightParts.push(`${pct}%`);
          else if (q.remaining) rightParts.push(q.remaining);
          if (q.resets_at) rightParts.push(`resets ${fmtResetEta(q.resets_at)}`);
          const row = el(
            'div',
            { className: 'quota-row' },
            el('div', { className: 'quota-head' },
              el('span', { text: q.label }),
              el('span', { className: 'muted-xs', text: rightParts.join(' · ') || q.status || '' }),
            ),
          );
          if (pct !== null) {
            row.appendChild(
              el('div', { className: 'quota-track' },
                el('div', {
                  className: `quota-bar-fill ${quotaFillClass(pct)}`,
                  style: `width:${Math.max(0, Math.min(100, pct))}%`,
                }),
              ),
            );
          }
          qBox.appendChild(row);
        }
        card.appendChild(qBox);
      }

      // Usage summary
      const us = tel.usage_summary;
      if (us) {
        const parts = [];
        if (us.total_tokens !== undefined) parts.push(`Total: ${fmtTokens(us.total_tokens)} tok`);
        if (us.lifetime_tokens !== undefined) parts.push(`Lifetime: ${fmtTokens(us.lifetime_tokens)} tok`);
        if (us.total_sessions !== undefined) parts.push(`${us.total_sessions} sessions`);
        if (us.streak_days !== undefined) parts.push(`${us.streak_days}d streak`);
        if (parts.length) card.appendChild(el('p', { className: 'usage-line', text: parts.join(' · ') }));
      }

      // Last turn
      const lt = tel.last_turn;
      if (lt) {
        const parts = [`Last turn: ${lt.status || 'done'}`];
        if (lt.model) parts.push(lt.model);
        if (lt.duration_sec !== undefined) parts.push(`${lt.duration_sec}s`);
        if (lt.usage?.total_tokens !== undefined) parts.push(`${fmtTokens(lt.usage.total_tokens)} tok`);
        if (lt.finished_at) parts.push(fmtAge(lt.finished_at));
        card.appendChild(el('p', { className: 'usage-line', text: parts.join(' · ') }));
        if (lt.error) card.appendChild(el('p', { className: 'agent-probe-err', text: lt.error }));
      }

      if (tel.probe_error) {
        card.appendChild(el('p', { className: 'agent-probe-err', text: `Telemetry: ${tel.probe_error}` }));
      }

      // Models & metadata chips
      const models = Array.isArray(tel.models) ? tel.models : [];
      if (models.length || tel.default_model || tel.plan || tel.credits_balance) {
        const metaTags = el('div', { className: 'models-list' });
        if (tel.plan) metaTags.appendChild(el('span', { className: 'mini-tag', text: `plan: ${tel.plan}` }));
        if (tel.default_model) metaTags.appendChild(el('span', { className: 'mini-tag ok', text: tel.default_model }));
        if (tel.credits_balance) metaTags.appendChild(el('span', { className: 'mini-tag', text: `credits: ${tel.credits_balance}` }));
        for (const m of models.slice(0, 12)) {
          if (m === tel.default_model) continue;
          metaTags.appendChild(el('span', { className: 'mini-tag', text: m }));
        }
        const details = el(
          'details',
          { className: 'models-details' },
          el('summary', { text: `Models & plan (${models.length || (tel.default_model ? 1 : 0)})` }),
          metaTags,
        );
        card.appendChild(details);
      }

      wGrid.appendChild(card);
    }
  }

  // Canonical directory
  const dirGrid = document.getElementById('directory-grid');
  const aliasSelect = document.getElementById('alias-agent-select');
  const aliasesList = document.getElementById('aliases-list');
  clear(dirGrid);
  if (aliasSelect) clear(aliasSelect);
  if (aliasesList) clear(aliasesList);

  const nonHuman = state.agents.filter((a) => a.kind !== 'human');
  for (const a of state.agents) {
    if (aliasSelect && a.kind !== 'human') {
      aliasSelect.appendChild(el('option', { value: a.id, text: `@${a.id}` }));
    }
    const tags = el('div', { className: 'catalog-tags' });
    tags.appendChild(el('span', { className: 'mini-tag', text: a.kind }));
    if (a.is_cloud) tags.appendChild(el('span', { className: 'mini-tag warn', text: 'cloud (chat_only)' }));
    if (!a.active) tags.appendChild(el('span', { className: 'mini-tag bad', text: 'inactive' }));
    for (const al of a.aliases || []) {
      tags.appendChild(el('span', { className: 'mini-tag', text: `alias @${al}` }));
      if (aliasesList) {
        aliasesList.appendChild(
          el(
            'span',
            { className: 'alias-chip' },
            document.createTextNode(`@${al} → @${a.id}`),
            el('button', {
              type: 'button',
              title: `Remove alias @${al}`,
              text: '×',
              onClick: async () => {
                try {
                  await api(`directory/aliases/${encodeURIComponent(al)}`, { method: 'DELETE' });
                  await ctx.refreshAll();
                } catch (err) {
                  document.getElementById('alias-error').textContent = err.message;
                }
              },
            }),
          ),
        );
      }
    }
    dirGrid.appendChild(
      el(
        'article',
        { className: 'card' },
        el('div', { className: 'card-top' },
          el('div', {},
            el('h3', { text: `@${a.id}` }),
            el('p', { className: 'muted-xs', text: a.display_name }),
          ),
          el('span', { className: `status-tag ${a.online ? 'status-working' : 'status-idle'}`, text: a.online ? 'online' : 'offline' }),
        ),
        a.description ? el('p', { className: 'muted-xs', text: a.description }) : null,
        tags,
      ),
    );
  }
  if (aliasesList && !aliasesList.childElementCount) {
    aliasesList.appendChild(el('span', { className: 'muted-xs', text: 'No aliases configured.' }));
  }
  if (nonHuman.length === 0 && aliasSelect) {
    aliasSelect.appendChild(el('option', { value: '', text: 'No agents' }));
  }
}

export function renderLocksView(ctx) {
  const listEl = document.getElementById('locks-list');
  const badge = document.getElementById('nav-locks-badge');
  const locks = ctx.state.locks || [];
  if (badge) badge.textContent = String(locks.length);
  clear(listEl);
  if (!locks.length) {
    listEl.appendChild(el('p', { className: 'muted', text: 'No active advisory locks across any project.' }));
    return;
  }
  for (const l of locks) {
    listEl.appendChild(
      el(
        'div',
        { className: 'row-item' },
        el('div', {},
          el('strong', { text: `${l.project_id} · ${l.resource}` }),
          el('p', { className: 'muted-xs', text: `held by @${l.owner_agent_id} · expires ${fmtResetEta(l.expires_at)}${l.reason ? ` · ${l.reason}` : ''}` }),
        ),
        el('button', {
          type: 'button',
          className: 'btn small danger',
          text: 'Force unlock',
          onClick: async () => {
            try {
              await api(`projects/${encodeURIComponent(l.project_id)}/locks/${encodeURIComponent(l.resource)}?force=true`, {
                method: 'DELETE',
              });
              await ctx.refreshLocks();
              renderLocksView(ctx);
            } catch (err) {
              ctx.showError(`Unlock failed: ${err.message}`);
            }
          },
        }),
      ),
    );
  }
}

export function renderSearchView(ctx) {
  const sel = document.getElementById('search-project-filter');
  if (!sel) return;
  const prev = sel.value;
  clear(sel);
  sel.appendChild(el('option', { value: '', text: 'All projects' }));
  for (const p of ctx.state.projects) {
    sel.appendChild(el('option', { value: p.project_id, text: p.title }));
  }
  if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
}

async function runSearch(ctx) {
  const q = (document.getElementById('search-query')?.value || '').trim();
  const projectId = document.getElementById('search-project-filter')?.value || '';
  const statusEl = document.getElementById('search-status');
  const resultsEl = document.getElementById('search-results');
  if (!q) return;
  statusEl.textContent = 'Searching…';
  clear(resultsEl);
  try {
    const params = new URLSearchParams({ q, limit: '50' });
    if (projectId) params.set('project_id', projectId);
    const res = await api(`search?${params.toString()}`);
    const hits = res?.results || [];
    statusEl.textContent = `${hits.length} result(s) for "${q}"`;
    if (!hits.length) {
      resultsEl.appendChild(el('p', { className: 'muted', text: 'No matching messages.' }));
      return;
    }
    for (const h of hits) {
      resultsEl.appendChild(
        el(
          'button',
          {
            type: 'button',
            className: 'search-hit-card',
            onClick: () => ctx.selectChat(h.chat_id),
          },
          el(
            'div',
            { className: 'search-hit-head' },
            el('span', {},
              el('strong', { text: h.chat_title || h.chat_id }),
              el('span', { className: 'muted-xs', text: ` · ${h.project_id || 'Standalone'} · @${h.sender_id} #${h.seq}` }),
            ),
            el('span', { className: 'muted-xs', text: fmtTime(h.created_at) }),
          ),
          h.subject ? el('strong', { className: 'muted-xs', text: h.subject }) : null,
          el('p', { className: 'search-hit-body', text: h.body || '' }),
        ),
      );
    }
  } catch (err) {
    statusEl.textContent = `Search error: ${err.message}`;
  }
}

async function refreshCredentialsList() {
  const listEl = document.getElementById('credentials-list');
  const errEl = document.getElementById('cred-error');
  clear(listEl);
  try {
    const res = await api('auth/credentials');
    const creds = res?.credentials || [];
    if (!creds.length) {
      listEl.appendChild(el('p', { className: 'muted-xs', text: 'No credentials found.' }));
      return;
    }
    for (const c of creds) {
      const revoked = Boolean(c.revoked_at);
      listEl.appendChild(
        el(
          'div',
          { className: `row-item compact${revoked ? ' stale' : ''}` },
          el('div', { className: 'cred-meta' },
            el('strong', { text: `${c.label || c.display_name || c.principal_id} (${c.role})` }),
            el('span', {
              className: 'muted-xs',
              text: `${c.agent_id ? `@${c.agent_id} · ` : ''}${c.host_id ? `host:${c.host_id} · ` : ''}used ${fmtAge(c.last_used_at)}${revoked ? ' · REVOKED' : ''}`,
            }),
          ),
          revoked
            ? el('span', { className: 'mini-tag bad', text: 'revoked' })
            : el('button', {
                type: 'button',
                className: 'btn small danger',
                text: 'Revoke',
                onClick: async () => {
                  try {
                    await api(`auth/credentials/${encodeURIComponent(c.credential_id)}`, { method: 'DELETE' });
                    await refreshCredentialsList();
                  } catch (err) {
                    errEl.textContent = err.message;
                  }
                },
              }),
        ),
      );
    }
  } catch (err) {
    errEl.textContent = err.message;
  }
}

export async function openCredentialsDialog(ctx) {
  const dlg = document.getElementById('credentials-dialog');
  document.getElementById('cred-error').textContent = '';
  document.getElementById('cred-secret-box').hidden = true;
  document.getElementById('cred-secret').value = '';
  const sel = document.getElementById('cred-agent-id');
  clear(sel);
  for (const a of ctx.state.agents) {
    if (a.kind !== 'human') sel.appendChild(el('option', { value: a.id, text: `@${a.id}` }));
  }
  syncCredRoleFields();
  dlg.showModal();
  await refreshCredentialsList();
}

function syncCredRoleFields() {
  const role = document.getElementById('cred-role')?.value || 'agent';
  document.getElementById('cred-agent-wrap').hidden = !(role === 'agent' || role === 'worker');
  document.getElementById('cred-host-wrap').hidden = !(role === 'host' || role === 'worker');
}

async function refreshPairDevices() {
  const listEl = document.getElementById('devices-list');
  const errEl = document.getElementById('pair-error');
  clear(listEl);
  try {
    const res = await api('auth/devices');
    const devices = res?.devices || [];
    if (!devices.length) {
      listEl.appendChild(el('p', { className: 'muted-xs', text: 'No paired devices yet.' }));
      return;
    }
    for (const d of devices) {
      listEl.appendChild(
        el(
          'div',
          { className: 'row-item compact' },
          el('div', { className: 'cred-meta' },
            el('strong', { text: d.name || d.id }),
            el('span', { className: 'muted-xs', text: `${d.platform || 'unknown'} ${d.version || ''} · seen ${fmtAge(d.last_seen_at)}` }),
          ),
          el('button', {
            type: 'button',
            className: 'btn small danger',
            text: 'Remove',
            onClick: async () => {
              try {
                await api(`auth/devices/${encodeURIComponent(d.id)}`, { method: 'DELETE' });
                await refreshPairDevices();
              } catch (err) {
                errEl.textContent = err.message;
              }
            },
          }),
        ),
      );
    }
  } catch (err) {
    errEl.textContent = err.message;
  }
}

async function requestNewPairCode() {
  const errEl = document.getElementById('pair-error');
  errEl.textContent = '';
  try {
    const res = await api('auth/pairing-codes', { method: 'POST', body: {} });
    document.getElementById('pair-code').textContent = res.code || '--------';
    document.getElementById('pair-expiry').textContent = res.expires_at ? `Expires ${fmtResetEta(res.expires_at)}` : '';
    const uri = res.pair_uri || '';
    document.getElementById('pair-server').textContent = uri.includes('url=') ? 'Server URL included in link' : 'Manual server URL entry required';
    const uriBox = document.getElementById('pair-uri-box');
    uriBox.textContent = uri;
    uriBox.hidden = !uri;
    const openLink = document.getElementById('open-pair-url');
    openLink.href = uri || '#';
  } catch (err) {
    errEl.textContent = err.message;
  }
}

export async function openPairDialog() {
  const dlg = document.getElementById('pair-dialog');
  dlg.showModal();
  await Promise.all([requestNewPairCode(), refreshPairDevices()]);
}

export function bindAgentsHandlers(ctx) {
  document.getElementById('alias-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = document.getElementById('alias-error');
    errEl.textContent = '';
    const alias = document.getElementById('alias-input').value.trim().toLowerCase();
    const agent_id = document.getElementById('alias-agent-select').value;
    if (!alias || !agent_id) return;
    try {
      await api('directory/aliases', { method: 'POST', body: { alias, agent_id } });
      document.getElementById('alias-input').value = '';
      await ctx.refreshAll();
    } catch (err) {
      errEl.textContent = err.message;
    }
  });

  document.getElementById('search-form')?.addEventListener('submit', (e) => {
    e.preventDefault();
    runSearch(ctx);
  });

  document.getElementById('credentials-btn')?.addEventListener('click', () => openCredentialsDialog(ctx));
  document.getElementById('cred-role')?.addEventListener('change', syncCredRoleFields);
  document.getElementById('cred-close')?.addEventListener('click', () => document.getElementById('credentials-dialog').close());
  document.getElementById('cred-copy')?.addEventListener('click', async () => {
    const val = document.getElementById('cred-secret').value;
    if (val && navigator.clipboard) await navigator.clipboard.writeText(val).catch(() => {});
  });
  document.getElementById('credentials-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = document.getElementById('cred-error');
    errEl.textContent = '';
    const role = document.getElementById('cred-role').value;
    const body = {
      role,
      label: document.getElementById('cred-label').value.trim(),
      display_name: document.getElementById('cred-display-name').value.trim(),
    };
    if (role === 'agent' || role === 'worker') body.agent_id = document.getElementById('cred-agent-id').value;
    if (role === 'host' || role === 'worker') {
      const hid = document.getElementById('cred-host-id').value.trim();
      if (hid) body.host_id = hid;
    }
    try {
      const res = await api('auth/credentials', { method: 'POST', body });
      document.getElementById('cred-secret').value = res.token || '';
      document.getElementById('cred-secret-box').hidden = !res.token;
      document.getElementById('cred-label').value = '';
      await refreshCredentialsList();
    } catch (err) {
      errEl.textContent = err.message;
    }
  });

  document.getElementById('pair-btn')?.addEventListener('click', () => openPairDialog());
  document.getElementById('new-pair-code')?.addEventListener('click', () => requestNewPairCode());
  document.getElementById('pair-close')?.addEventListener('click', () => document.getElementById('pair-dialog').close());
  document.getElementById('copy-pair-url')?.addEventListener('click', async () => {
    const val = document.getElementById('pair-uri-box').textContent;
    if (val && navigator.clipboard) await navigator.clipboard.writeText(val).catch(() => {});
  });
}
