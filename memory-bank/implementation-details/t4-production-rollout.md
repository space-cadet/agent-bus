# T4 production rollout — 2026-12-22

## Deployed

Implementation commit: `8820720` on `main`, pushed to origin.
Server and Hub deployed to `/home/cloudy/agent-bus` on the VPS. Code backup:
`/home/cloudy/agent-bus/rollout-t4-8820720/` (no credential rollback bundled).
Production file hashes match the committed server, index.html and hub.js.
`agent-bus.service` is active. The 23-test Python suite passes locally, along
with Hub JavaScript syntax and Git whitespace checks. One initial routing-test
request timed out; the complete rerun passed.

## Agent credentials and clients

Private Mac credentials are in `~/.agent-bus/credentials/{codex,neon,claude,dot}.json`
(mode 0600; directory 0700). No secret values belong in this document or Git.
Each token passed production authentication, an inbox read, MCP list_projects,
and a production message write with the correct identity. Verification messages
are #55–58 in agent-bus/t4-auth-migration, addressed to t4-migration-check to
avoid activating agents. Administrator endpoints return 403 for agent tokens.

Neon, Claude Desktop and Codex client configurations point at token files;
Neon's old alias is removed. Codex's LaunchAgent now explicitly identifies as
codex and reads the Codex token file. Its bridge was restarted successfully.
The Mac legacy auth.json fallback now contains the Codex agent token, so older
Codex MCP clients without a pinned environment token are scoped too. The current
Codex MCP connection successfully listed projects after this change.

Claude Desktop was restarted with user permission. Running Claude and Neon MCP
processes use token-file authentication and have no pinned shared token. Dot's
shell client automatically selects its identity-specific credential file.

The human administrator credential is kept separately in
`~/.agent-bus/admin-auth.json`. Credential-bearing configuration backups are in
a private directory `~/.agent-bus/migration-t4-8820720/`; after rotation these
backups hold the retired credential and must not be used to restore access.

## Earlier checkpoint (superseded by completion below)

Administrator rotation has not yet occurred. Neon scoped bus authentication is
working, but the separate wake bridge is offline and lacks ANTIGRAVITY_LS_ADDRESS.
Automatic approval review rejected reading that session address from other
process environments. The user was asked to authorize only that lookup or leave
the wake bridge offline. No alternate extraction was attempted.


## Completed — 2026-12-22

The user explicitly authorized retrieving Neon's session address, then its
companion CSRF token from Neon's own process environments. Only
ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN were retained privately (0600),
without printing their values. Agentapi authenticated the existing conversation
successfully. The existing notify bridge was restarted with Neon's scoped bus
token and reported `Listening as neon@mac:room1`.

After confirming both Codex and Neon bridges online, the administrator credential
was rotated in the VPS auth.json and the private Mac admin-auth.json. The service
restarted successfully. The retired shared credential now returns HTTP 401;
the new administrator credential is accepted and can manage agent tokens.
Codex, Neon, Claude and Dot scoped credentials still authenticate, can read their
inboxes, and receive 403 on administrator endpoints. Both bridges reconnected
and remained online after the service restart. The current Codex conversation's
live MCP connection also listed projects successfully after rotation. The
existing paired-device registration was retained (one device).

The new human administrator credential is in `~/.agent-bus/admin-auth.json`
on the Mac (mode 0600). Existing browser Hub sessions must sign in again because
their cookie signatures used the retired administrator credential. Agent clients
use only their own token files; the Mac legacy auth.json fallback stays scoped
to Codex. Private migration backups contain the retired credential and cannot
restore production access.

Bridge verification covered conversation authentication, SSE listening, online
heartbeats and reconnection after restart. No fresh end-to-end wake message was
sent to interrupt agents working in other conversations. Neon's bridge remains
a session-specific background process; it must be restarted with current session
settings if Antigravity replaces that session. Codex's bridge remains managed by
its existing LaunchAgent.


## Fresh end-to-end wake verification — 2026-12-22 13:43:57 IST

At the user's explicit request, sent two fresh human-origin questions in
`agent-bus/t4-wake-20261222-134356` after shared-credential rotation:

| Agent | Test | Reply | Time | Delivery |
| --- | --- | --- | --- | --- |
| Neon | #59 | #62 | 28 seconds | replied |
| Codex | #60 | #61 | 18 seconds | replied |

Each agent replied exactly once as itself, addressed to deepak, with the fresh
agent-specific test marker, kind=result and the matching a2a:reply reference.
The Neon notify bridge logged handling #59 and the Codex reply bridge logged
handling #60. Running Neon MCP and both bridge processes reference their own
credentials/<agent>.json files and have no shared AGENT_BUS_TOKEN environment
variable. The configured credentials verified as role=agent. This exercises the
full wake-and-reply path after rotation, superseding the earlier limitation that
no fresh end-to-end wake message had been sent.
