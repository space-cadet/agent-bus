-- Agent Hub v3 unified SQLite schema (0001_initial)

CREATE TABLE IF NOT EXISTS principals (
    principal_id TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK(role IN ('admin', 'device', 'agent', 'worker', 'host')),
    display_name TEXT NOT NULL,
    agent_id TEXT,
    host_id TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}',
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    last_seen_at REAL
);
CREATE INDEX IF NOT EXISTS idx_principals_role ON principals(role);
CREATE INDEX IF NOT EXISTS idx_principals_agent ON principals(agent_id) WHERE agent_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS credentials (
    credential_id TEXT PRIMARY KEY,
    principal_id TEXT NOT NULL REFERENCES principals(principal_id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    scopes_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL
);
CREATE INDEX IF NOT EXISTS idx_credentials_principal ON credentials(principal_id);

CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'agent' CHECK(kind IN ('human', 'agent', 'system')),
    display_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    is_cloud INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_aliases (
    alias TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_aliases_agent ON agent_aliases(agent_id);

CREATE TABLE IF NOT EXISTS hosts (
    host_id TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    max_mode TEXT NOT NULL DEFAULT 'read_only' CHECK(max_mode IN ('chat_only', 'read_only', 'read_write')),
    last_seen_at REAL NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS host_workspaces (
    host_id TEXT NOT NULL REFERENCES hosts(host_id) ON DELETE CASCADE,
    slug TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    root_label TEXT NOT NULL DEFAULT '',
    indicators_json TEXT NOT NULL DEFAULT '[]',
    available INTEGER NOT NULL DEFAULT 1,
    max_mode TEXT NOT NULL DEFAULT 'read_only' CHECK(max_mode IN ('chat_only', 'read_only', 'read_write')),
    updated_at REAL NOT NULL,
    PRIMARY KEY(host_id, slug)
);

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    host_id TEXT REFERENCES hosts(host_id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT 'workspace' CHECK(kind IN ('workspace', 'discussion')),
    archived INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0,
    auth_epoch INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS project_members (
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id) ON DELETE CASCADE,
    in_default_team INTEGER NOT NULL DEFAULT 0,
    workspace_access TEXT NOT NULL DEFAULT 'chat_only' CHECK(workspace_access IN ('chat_only', 'read_only', 'read_write')),
    updated_at REAL NOT NULL,
    PRIMARY KEY(project_id, agent_id)
);

CREATE TABLE IF NOT EXISTS chats (
    chat_id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(project_id) ON DELETE SET NULL,
    slug TEXT,
    title TEXT NOT NULL DEFAULT '',
    membership_mode TEXT NOT NULL DEFAULT 'inherit' CHECK(membership_mode IN ('inherit', 'custom', 'all')),
    autonomy TEXT NOT NULL DEFAULT 'auto' CHECK(autonomy IN ('auto', 'ask', 'manual')),
    human_broadcast INTEGER NOT NULL DEFAULT 1,
    max_a2a_hops INTEGER NOT NULL DEFAULT 6,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'resolved', 'parked')),
    pinned INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    last_seq INTEGER NOT NULL DEFAULT 0,
    last_message_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chats_project_slug
    ON chats(project_id, slug) WHERE project_id IS NOT NULL AND slug IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_chats_project ON chats(project_id, deleted, last_message_at DESC);

CREATE TABLE IF NOT EXISTS chat_members (
    chat_id TEXT NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id) ON DELETE CASCADE,
    is_member INTEGER NOT NULL DEFAULT 1,
    session_epoch INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY(chat_id, agent_id)
);

CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    sender_id TEXT NOT NULL REFERENCES agents(agent_id),
    kind TEXT NOT NULL DEFAULT 'chat' CHECK(kind IN (
        'chat', 'handoff', 'question', 'result', 'system_event',
        'proposal', 'critique', 'instruction', 'note'
    )),
    subject TEXT NOT NULL DEFAULT '',
    reply_to_message_id TEXT REFERENCES messages(message_id) ON DELETE SET NULL,
    recipients_json TEXT NOT NULL DEFAULT '[]',
    mentions_json TEXT NOT NULL DEFAULT '[]',
    body TEXT NOT NULL,
    refs_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}',
    legacy_source_key TEXT UNIQUE,
    created_at REAL NOT NULL,
    UNIQUE(chat_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_messages_chat_seq ON messages(chat_id, seq);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    body,
    subject,
    content='messages',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS trg_messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, body, subject) VALUES (new.rowid, new.body, new.subject);
END;

CREATE TRIGGER IF NOT EXISTS trg_messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, body, subject) VALUES('delete', old.rowid, old.body, old.subject);
END;

CREATE TRIGGER IF NOT EXISTS trg_messages_au AFTER UPDATE OF body, subject ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, body, subject) VALUES('delete', old.rowid, old.body, old.subject);
    INSERT INTO messages_fts(rowid, body, subject) VALUES (new.rowid, new.body, new.subject);
END;

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    project_id TEXT REFERENCES projects(project_id) ON DELETE SET NULL,
    message_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    sender_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued', 'claimed', 'running', 'succeeded',
        'deferred', 'failed', 'timed_out', 'cancelled', 'skipped'
    )),
    worker_id TEXT,
    lease_token TEXT,
    lease_expires_at REAL,
    queue_expires_at REAL NOT NULL,
    run_timeout_sec INTEGER NOT NULL,
    started_at REAL,
    finished_at REAL,
    retry_after REAL,
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    hops INTEGER NOT NULL DEFAULT 0,
    workspace_access_cap TEXT NOT NULL DEFAULT 'chat_only'
        CHECK(workspace_access_cap IN ('chat_only', 'read_only', 'read_write')),
    effective_workspace_access TEXT
        CHECK(effective_workspace_access IN ('chat_only', 'read_only', 'read_write')),
    auth_epoch INTEGER NOT NULL DEFAULT 1,
    session_epoch INTEGER NOT NULL DEFAULT 0,
    progress_note TEXT NOT NULL DEFAULT '',
    result_message_id TEXT REFERENCES messages(message_id) ON DELETE SET NULL,
    retry_of_job_id TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,
    error_class TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancel_reason TEXT NOT NULL DEFAULT '',
    cancel_notified INTEGER NOT NULL DEFAULT 0,
    system_event_posted INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_msg_agent_primary
    ON jobs(message_id, agent_id) WHERE retry_of_job_id IS NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_claim ON jobs(agent_id, state, retry_after, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_chat ON jobs(chat_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_project_rw ON jobs(project_id, state, effective_workspace_access);
CREATE INDEX IF NOT EXISTS idx_jobs_lease ON jobs(state, lease_expires_at);

CREATE TABLE IF NOT EXISTS workers (
    worker_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    host_id TEXT REFERENCES hosts(host_id) ON DELETE SET NULL,
    principal_id TEXT REFERENCES principals(principal_id) ON DELETE SET NULL,
    location TEXT NOT NULL DEFAULT 'local',
    state TEXT NOT NULL DEFAULT 'idle' CHECK(state IN ('idle', 'busy', 'offline', 'auth_required', 'error')),
    active_job_id TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,
    auth_required INTEGER NOT NULL DEFAULT 0,
    auth_error TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    projects_json TEXT NOT NULL DEFAULT '["*"]',
    telemetry_json TEXT NOT NULL DEFAULT '{}',
    last_heartbeat_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS read_cursors (
    principal_id TEXT NOT NULL REFERENCES principals(principal_id) ON DELETE CASCADE,
    chat_id TEXT NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    last_read_seq INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY(principal_id, chat_id)
);

CREATE TABLE IF NOT EXISTS locks (
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    resource TEXT NOT NULL,
    owner_agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    reason TEXT NOT NULL DEFAULT '',
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY(project_id, resource)
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    project_id TEXT,
    chat_id TEXT,
    actor_id TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'chat' CHECK(visibility IN ('admin', 'chat', 'project', 'global')),
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_events_id ON audit_events(event_id);

CREATE TABLE IF NOT EXISTS host_app_chats (
    host_id TEXT PRIMARY KEY REFERENCES hosts(host_id) ON DELETE CASCADE,
    data_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS host_commands (
    command_id INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id TEXT NOT NULL REFERENCES hosts(host_id) ON DELETE CASCADE,
    app TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL CHECK(state IN ('queued', 'running', 'succeeded', 'failed')),
    result_json TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_host_commands_poll ON host_commands(host_id, state, command_id);
