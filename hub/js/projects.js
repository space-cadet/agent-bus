// Projects view, hosts strip, decoupled team + workspace Read/Write editor, and Add Project dialog.

import { api } from './api.js';
import { openNewChatDialog } from './chat.js';
import { clear, el, fmtAge } from './render.js';

let addState = {
  tab: 'browse',
  selected: null,
  teamEditor: null,
};

export function buildDecoupledTeamEditor({
  container,
  agents,
  defaultTeam = [],
  workspaceAuth = {},
  effectiveAuth = {},
  maxMode = 'read_only',
  isWorkspace = true,
}) {
  clear(container);
  const teamSet = new Set(defaultTeam || []);
  const authMap = { ...(workspaceAuth || {}) };
  const nonHuman = (agents || []).filter((a) => a.kind !== 'human');
  const controls = new Map();

  container.appendChild(
    el(
      'div',
      { className: 'team-head' },
      el('span', { text: 'Default team member' }),
      el('span', { text: isWorkspace ? `Workspace access (ceiling: ${maxMode})` : 'Discussion-only (chat_only)' }),
    ),
  );

  for (const a of nonHuman) {
    const isCloud = Boolean(a.is_cloud);
    const teamCb = el('input', { type: 'checkbox', checked: teamSet.has(a.id) });
    const mode = isWorkspace && !isCloud ? (authMap[a.id] || 'chat_only') : 'chat_only';
    const readDisabled = !isWorkspace || isCloud || maxMode === 'chat_only';
    const writeDisabled = !isWorkspace || isCloud || maxMode !== 'read_write';
    const readCb = el('input', {
      type: 'checkbox',
      checked: !readDisabled && (mode === 'read_only' || mode === 'read_write'),
      disabled: readDisabled,
    });
    const writeCb = el('input', {
      type: 'checkbox',
      checked: !writeDisabled && mode === 'read_write',
      disabled: writeDisabled,
    });
    const readLbl = el('label', { className: `perm-check${readCb.checked ? ' is-read' : ''}${readDisabled ? ' disabled' : ''}` }, readCb, document.createTextNode('Read'));
    const writeLbl = el('label', { className: `perm-check${writeCb.checked ? ' is-write' : ''}${writeDisabled ? ' disabled' : ''}` }, writeCb, document.createTextNode('✎ Write'));

    const syncStyles = () => {
      readLbl.classList.toggle('is-read', readCb.checked);
      writeLbl.classList.toggle('is-write', writeCb.checked);
    };
    readCb.addEventListener('change', () => {
      if (!readCb.checked) writeCb.checked = false;
      syncStyles();
    });
    writeCb.addEventListener('change', () => {
      if (writeCb.checked) readCb.checked = true;
      syncStyles();
    });

    const eff = effectiveAuth ? effectiveAuth[a.id] : null;
    const effNote = eff && eff !== mode ? el('span', { className: 'perm-effective', text: `eff: ${eff}` }) : null;

    container.appendChild(
      el(
        'div',
        { className: 'team-row' },
        el('label', {}, teamCb, document.createTextNode(`@${a.id}`), a.online ? el('span', { className: 'dot-on', text: '●' }) : null),
        isCloud
          ? el('span', { className: 'mini-tag', text: 'chat_only (cloud)' })
          : isWorkspace
            ? el('span', { className: 'perm-checks' }, readLbl, writeLbl, effNote)
            : el('span', { className: 'mini-tag', text: 'chat_only' }),
      ),
    );
    controls.set(a.id, { teamCb, readCb, writeCb, isCloud });
  }

  return {
    getValue() {
      const nextTeam = [];
      const nextAuth = {};
      for (const [aid, c] of controls.entries()) {
        if (c.teamCb.checked) nextTeam.push(aid);
        if (isWorkspace && !c.isCloud) {
          if (c.writeCb.checked) nextAuth[aid] = 'read_write';
          else if (c.readCb.checked) nextAuth[aid] = 'read_only';
          else nextAuth[aid] = 'chat_only';
        } else {
          nextAuth[aid] = 'chat_only';
        }
      }
      return { default_team: nextTeam, workspace_auth: nextAuth };
    },
  };
}

function renderHostsStrip(ctx) {
  const strip = document.getElementById('hosts-strip');
  if (!strip) return;
  clear(strip);
  if (!ctx.state.hosts.length) {
    strip.appendChild(el('span', { className: 'muted-xs', text: 'No hosts enrolled yet.' }));
    return;
  }
  for (const h of ctx.state.hosts) {
    strip.appendChild(
      el(
        'div',
        { className: `host-pill${h.online ? ' online' : ''}` },
        el('span', { className: 'dot' }),
        el('strong', { text: h.label || h.host_id }),
        el('span', { className: 'muted-xs', text: `${h.max_mode} · ${(h.workspaces || []).length} ws · ${fmtAge(h.last_seen_at)}` }),
      ),
    );
  }
}

function renderProjectDetail(ctx, proj) {
  const listPane = document.getElementById('projects-list-pane');
  const detailPane = document.getElementById('project-detail-pane');
  const backBtn = document.getElementById('project-back-btn');
  const heading = document.getElementById('projects-heading');
  const sub = document.getElementById('projects-sub');

  listPane.hidden = true;
  detailPane.hidden = false;
  backBtn.hidden = false;
  heading.textContent = proj.title;
  sub.textContent = proj.kind === 'workspace'
    ? `${proj.project_id} · host: ${proj.host_id || 'none'} · ceiling: ${proj.max_mode} · ${proj.available ? 'available' : 'unavailable'}`
    : `${proj.project_id} · discussion-only`;

  clear(detailPane);
  const titleInput = el('input', { type: 'text', value: proj.title, maxlength: '120', required: true });
  const teamContainer = el('div', { className: 'team-rows' });
  const editor = buildDecoupledTeamEditor({
    container: teamContainer,
    agents: ctx.state.agents,
    defaultTeam: proj.default_team || [],
    workspaceAuth: proj.workspace_auth || {},
    effectiveAuth: proj.effective_workspace_auth || {},
    maxMode: proj.max_mode || 'chat_only',
    isWorkspace: proj.kind === 'workspace',
  });
  const saveErr = el('p', { className: 'error', role: 'alert' });
  const saveMsg = el('span', { className: 'muted-xs' });

  const left = el(
    'div',
    { className: 'proj-detail-section' },
    el(
      'div',
      { className: 'proj-detail-head' },
      el('h2', { text: 'Team & Workspace Access' }),
      el('div', { className: 'catalog-tags' },
        el('span', { className: `mini-tag ${proj.kind === 'workspace' ? (proj.available ? 'ok' : 'warn') : ''}`, text: proj.kind }),
        proj.archived ? el('span', { className: 'mini-tag warn', text: 'archived' }) : null,
      ),
    ),
    el(
      'form',
      {
        className: 'insp-policy-form',
        onSubmit: async (e) => {
          e.preventDefault();
          saveErr.textContent = '';
          saveMsg.textContent = 'Saving…';
          const vals = editor.getValue();
          try {
            await api(`projects/${encodeURIComponent(proj.project_id)}`, {
              method: 'PATCH',
              body: {
                title: titleInput.value.trim(),
                default_team: vals.default_team,
                workspace_auth: vals.workspace_auth,
              },
            });
            saveMsg.textContent = 'Saved';
            await ctx.refreshAll();
          } catch (err) {
            saveMsg.textContent = '';
            saveErr.textContent = err.message;
          }
        },
      },
      el('label', {}, document.createTextNode('Display title'), titleInput),
      el('span', { className: 'micro-label', text: 'Default team & workspace access (empty team allowed)' }),
      teamContainer,
      saveErr,
      el(
        'div',
        { className: 'dialog-actions between' },
        el('div', { className: 'card-actions' },
          el('button', { type: 'submit', className: 'btn small primary', text: 'Save project' }),
          saveMsg,
        ),
        el('div', { className: 'card-actions' },
          el('button', {
            type: 'button',
            className: 'btn small ghost',
            text: proj.archived ? 'Unarchive' : 'Archive',
            onClick: async () => {
              await api(`projects/${encodeURIComponent(proj.project_id)}`, {
                method: 'PATCH',
                body: { archived: !proj.archived },
              });
              await ctx.refreshAll();
            },
          }),
          el('button', {
            type: 'button',
            className: 'btn small danger',
            text: 'Remove',
            onClick: async () => {
              if (!window.confirm(`Remove project "${proj.title}" from Agent Hub?`)) return;
              await api(`projects/${encodeURIComponent(proj.project_id)}`, { method: 'DELETE' });
              ctx.state.selectedProjectId = null;
              await ctx.refreshAll();
            },
          }),
        ),
      ),
    ),
  );

  const projChats = ctx.state.chats.filter((c) => c.project_id === proj.project_id);
  const chatList = el('div', { className: 'stack-list compact' });
  if (!projChats.length) {
    chatList.appendChild(el('p', { className: 'muted-xs', text: 'No chats in this project yet.' }));
  } else {
    for (const c of projChats) {
      chatList.appendChild(
        el(
          'button',
          {
            type: 'button',
            className: 'row-item compact clickable',
            onClick: () => ctx.selectChat(c.chat_id),
          },
          el('span', { text: c.title || c.slug || c.chat_id }),
          el('span', { className: 'muted-xs', text: `#${c.last_seq || 0}` }),
        ),
      );
    }
  }
  const right = el(
    'div',
    { className: 'proj-detail-section' },
    el(
      'div',
      { className: 'proj-detail-head' },
      el('h2', { text: `Chats (${projChats.length})` }),
      el('button', {
        type: 'button',
        className: 'btn small primary',
        text: '+ New chat',
        onClick: () => openNewChatDialog(ctx, proj.project_id),
      }),
    ),
    chatList,
  );

  detailPane.appendChild(el('div', { className: 'proj-detail-layout' }, left, right));
}

export function renderProjectsView(ctx) {
  const showArchived = Boolean(document.getElementById('show-archived-projects')?.checked);
  const badge = document.getElementById('nav-projects-badge');
  if (badge) badge.textContent = String(ctx.state.projects.filter((p) => !p.archived).length);

  renderHostsStrip(ctx);

  const selected = ctx.state.selectedProjectId
    ? ctx.state.projects.find((p) => p.project_id === ctx.state.selectedProjectId)
    : null;
  if (selected) {
    renderProjectDetail(ctx, selected);
    return;
  }

  document.getElementById('projects-list-pane').hidden = false;
  document.getElementById('project-detail-pane').hidden = true;
  document.getElementById('project-back-btn').hidden = true;
  document.getElementById('projects-heading').textContent = 'Projects';
  document.getElementById('projects-sub').textContent = 'Hosts, discovered workspaces, decoupled default teams, and read/write permissions.';

  const grid = document.getElementById('projects-grid');
  clear(grid);
  const list = ctx.state.projects.filter((p) => showArchived || !p.archived);
  if (!list.length) {
    grid.appendChild(el('p', { className: 'muted', text: 'No projects registered yet.' }));
    return;
  }

  for (const p of list) {
    const team = p.default_team || [];
    const eff = p.effective_workspace_auth || {};
    const accessTags = el('div', { className: 'catalog-tags' });
    accessTags.appendChild(el('span', { className: `mini-tag ${p.kind === 'workspace' ? (p.available ? 'ok' : 'warn') : ''}`, text: p.kind === 'workspace' ? `${p.host_id || 'host'}: ${p.max_mode}` : 'discussion' }));
    if (p.archived) accessTags.appendChild(el('span', { className: 'mini-tag warn', text: 'archived' }));
    for (const [aid, mode] of Object.entries(eff)) {
      if (mode === 'chat_only') continue;
      accessTags.appendChild(el('span', { className: `mini-tag ${mode === 'read_write' ? 'warn' : 'ok'}`, text: `${aid}:${mode === 'read_write' ? 'rw' : 'ro'}` }));
    }
    grid.appendChild(
      el(
        'article',
        {
          className: `card clickable${p.archived ? ' stale' : ''}`,
          onClick: () => {
            ctx.state.selectedProjectId = p.project_id;
            history.replaceState(null, '', `#projects?project=${encodeURIComponent(p.project_id)}`);
            renderProjectsView(ctx);
          },
        },
        el(
          'div',
          { className: 'card-top' },
          el('div', {},
            el('h3', { text: p.title }),
            el('p', { className: 'muted-xs', text: p.project_id }),
          ),
          el('span', { className: 'pill-count', text: `${p.chat_count || 0} chats` }),
        ),
        accessTags,
        el('p', { className: 'muted-xs', text: team.length ? `Default team: ${team.map((a) => `@${a}`).join(', ')}` : 'Default team: (empty)' }),
      ),
    );
  }
}

function renderCatalogList(ctx) {
  const listEl = document.getElementById('ap-catalog-list');
  const summaryEl = document.getElementById('ap-selected-summary');
  const q = (document.getElementById('ap-search')?.value || '').trim().toLowerCase();
  const registered = new Set(ctx.state.projects.map((p) => p.project_id));
  const items = [];
  for (const h of ctx.state.hosts) {
    for (const ws of h.workspaces || []) {
      const hay = `${ws.slug} ${ws.name || ''} ${ws.root_label || ''} ${h.host_id}`.toLowerCase();
      if (q && !hay.includes(q)) continue;
      items.push({ host: h, ws, isReg: registered.has(ws.slug) });
    }
  }
  clear(listEl);
  if (!items.length) {
    listEl.appendChild(el('p', { className: 'muted-xs', text: 'No discovered workspaces match.' }));
    return;
  }
  for (const entry of items) {
    const { host, ws, isReg } = entry;
    const isSel = addState.selected && addState.selected.host_id === host.host_id && addState.selected.slug === ws.slug;
    listEl.appendChild(
      el(
        'button',
        {
          type: 'button',
          className: `catalog-item${isSel ? ' selected' : ''}${isReg ? ' registered' : ''}`,
          disabled: isReg,
          onClick: () => {
            addState.selected = { host_id: host.host_id, slug: ws.slug, name: ws.name || ws.slug, max_mode: ws.max_mode || host.max_mode };
            document.getElementById('ap-title').value = ws.name || ws.slug;
            summaryEl.textContent = `Selected: ${ws.slug} on ${host.label || host.host_id} (ceiling: ${ws.max_mode || host.max_mode})`;
            addState.teamEditor = buildDecoupledTeamEditor({
              container: document.getElementById('ap-team-list'),
              agents: ctx.state.agents,
              defaultTeam: [],
              workspaceAuth: {},
              maxMode: ws.max_mode || host.max_mode,
              isWorkspace: true,
            });
            renderCatalogList(ctx);
          },
        },
        el('span', {},
          el('strong', { text: ws.name || ws.slug }),
          el('span', { className: 'muted-xs', text: ` · ${ws.slug}` }),
        ),
        el('span', { className: 'mini-tag', text: isReg ? 'registered' : `${host.host_id}:${ws.max_mode || host.max_mode}` }),
      ),
    );
  }
}

export function openAddProjectDialog(ctx) {
  const dlg = document.getElementById('add-project-dialog');
  document.getElementById('ap-error').textContent = '';
  document.getElementById('ap-title').value = '';
  document.getElementById('ap-slug').value = '';
  document.getElementById('ap-selected-summary').textContent = '';
  addState.selected = null;
  setAddTab(ctx, 'browse');
  dlg.showModal();
}

function setAddTab(ctx, tab) {
  addState.tab = tab;
  const browseBtn = document.getElementById('ap-tab-browse');
  const discBtn = document.getElementById('ap-tab-discussion');
  const browsePane = document.getElementById('ap-browse-pane');
  const slugWrap = document.getElementById('ap-slug-wrap');
  browseBtn.classList.toggle('active', tab === 'browse');
  discBtn.classList.toggle('active', tab === 'discussion');
  browseBtn.setAttribute('aria-selected', String(tab === 'browse'));
  discBtn.setAttribute('aria-selected', String(tab === 'discussion'));
  browsePane.hidden = tab !== 'browse';
  slugWrap.hidden = tab === 'browse';
  addState.teamEditor = buildDecoupledTeamEditor({
    container: document.getElementById('ap-team-list'),
    agents: ctx.state.agents,
    defaultTeam: [],
    workspaceAuth: {},
    maxMode: tab === 'browse' ? (addState.selected?.max_mode || 'read_only') : 'chat_only',
    isWorkspace: tab === 'browse',
  });
  if (tab === 'browse') renderCatalogList(ctx);
}

export function bindProjectHandlers(ctx) {
  document.getElementById('show-archived-projects')?.addEventListener('change', async () => {
    await ctx.refreshAll();
  });
  document.getElementById('project-back-btn')?.addEventListener('click', () => {
    ctx.state.selectedProjectId = null;
    history.replaceState(null, '', '#projects');
    renderProjectsView(ctx);
  });
  document.getElementById('add-project-btn')?.addEventListener('click', () => openAddProjectDialog(ctx));
  document.getElementById('ap-tab-browse')?.addEventListener('click', () => setAddTab(ctx, 'browse'));
  document.getElementById('ap-tab-discussion')?.addEventListener('click', () => setAddTab(ctx, 'discussion'));
  document.getElementById('ap-search')?.addEventListener('input', () => renderCatalogList(ctx));
  document.getElementById('ap-refresh-btn')?.addEventListener('click', async () => {
    await ctx.refreshHosts();
    renderCatalogList(ctx);
  });
  document.getElementById('ap-cancel')?.addEventListener('click', () => {
    document.getElementById('add-project-dialog').close();
  });
  document.getElementById('add-project-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = document.getElementById('ap-error');
    errEl.textContent = '';
    const title = document.getElementById('ap-title').value.trim();
    const vals = addState.teamEditor ? addState.teamEditor.getValue() : { default_team: [], workspace_auth: {} };
    let body;
    if (addState.tab === 'browse') {
      if (!addState.selected) {
        errEl.textContent = 'Select a discovered workspace first.';
        return;
      }
      body = {
        kind: 'workspace',
        host_id: addState.selected.host_id,
        slug: addState.selected.slug,
        title: title || addState.selected.name,
        default_team: vals.default_team,
        workspace_auth: vals.workspace_auth,
      };
    } else {
      body = {
        kind: 'discussion',
        title,
        slug: document.getElementById('ap-slug').value.trim() || undefined,
        default_team: vals.default_team,
        workspace_auth: {},
      };
    }
    try {
      const res = await api('projects', { method: 'POST', body });
      document.getElementById('add-project-dialog').close();
      ctx.state.selectedProjectId = res?.project?.project_id || null;
      await ctx.refreshAll();
    } catch (err) {
      errEl.textContent = err.message;
    }
  });
}
