# Per-agent authentication (T4)

Implemented locally on 2026-12-22; deployment and client migration pending.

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

The shared administrator credential still allows caller-selected identity. Full
production sender binding requires deployment, switching every agent to its own
token with a matching AGENT_NAME (no AGENT_ALIASES), and rotating the previously
shared administrator credential. No real credentials were created or changed in
this implementation session. Per-project scopes and authorized aliases remain
future work. Revocation applies to subsequent requests; an already-open read-only
SSE stream ends on its existing five-minute limit.

Validation: 22 Python tests passed, including five new HTTP tests for hash-only
storage/permissions, revocation, identity and role checks, session/lock ownership,
remote CLI interoperability, cookie administrator/device roles, and concurrent
senders. Hub JavaScript syntax check passed. Visual verification left to Deepak.
