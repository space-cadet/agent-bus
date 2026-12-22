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

## Remaining at this checkpoint

Administrator rotation has not yet occurred. Neon scoped bus authentication is
working, but the separate wake bridge is offline and lacks ANTIGRAVITY_LS_ADDRESS.
Automatic approval review rejected reading that session address from other
process environments. The user was asked to authorize only that lookup or leave
the wake bridge offline. No alternate extraction was attempted.
