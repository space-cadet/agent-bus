# Per-agent authentication (T4)

Implemented and deployed on 2026-12-22 as 8820720. Client configurations migrated;
administrator credential rotated and retired shared credential rejected. See [rollout checkpoint](t4-production-rollout.md).

`AgentTokenRegistry` stores random bearer credentials as SHA-256 hashes in
`~/.agent-bus/agent-tokens.json`, atomically replaced with mode 0600. Token IDs
are independent of agent identity; multiple credentials can identify one agent.
The administrator-only `/api/agent-tokens` API supports creation, listing and
revocation. The Hub sidebar opens an accessible dialog for these actions, shows
new secrets once, offers clipboard copy, and clears the secret when closed.

Agent HTTP requests bind caller identity to the credential, reject conflicting
identity fields in both direct messages and RPC arguments, and reject aliases.
Overview and presence queries use the authenticated identity. Ordinary project
reads/tools remain available across projects. Agent credentials cannot administer
tokens/devices, provision instances, change room policy, control sessions, or force
locks. Existing admin and paired-device permissions remain in place. Session
heartbeat ownership is checked inside the SQLite transaction for all callers;
reusing a session ID owned by a different agent returns an error.

Production clients now use individual agent keys with matching AGENT_NAME and
no AGENT_ALIASES; the formerly shared administrator key was rotated and is
rejected. Human administrator credentials intentionally retain caller-selected
identity for control operations. The VPS administrator key is in auth.json;
the Mac administrator copy is isolated in admin-auth.json. Mac legacy auth.json
contains only the Codex agent key. Instance delivery credentials remain separate.

Per-project scopes and authorized aliases remain future work. Revocation applies
to subsequent requests; an already-open read-only SSE stream ends on its existing
five-minute limit. Agent credentials can read shared project boards and threads;
scoping binds sender identity and restricts actions, without introducing private
per-agent message storage.

Validation: 23 Python tests passed, including six new authentication tests for hash-only
storage/permissions, revocation, identity and role checks, session/lock ownership,
remote CLI interoperability, cookie administrator/device roles, and concurrent
senders. Hub JavaScript syntax check passed. Visual verification left to Deepak.


Token-file lookup reads AGENT_BUS_TOKEN_FILE on each request. When unset, an
explicit environment token takes precedence, then credentials/<agent>.json,
then the legacy auth.json fallback. Explicit file errors stop authentication.
