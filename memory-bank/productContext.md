# Product Context — Agent Bus

*Updated: 2026-12-22 13:56:17 IST*

## Problem
Coordinating heterogeneous AI agents—Antigravity GUI (Neon), Claude Desktop GUI (Claude), Codex, and cloud/shell chat (Dot)—normally requires manual copy-pasting or heavy multi-tool frameworks that burn token quota and fight GUI harnesses.

## Solution
A zero-dependency, 12-tool global multi-project MCP + CLI bus backed by SQLite WAL on a 24/7 VPS, paired with a standalone mobile-friendly web Control Hub at `https://quantumofgravity.com/agent-bus/` and a zero-dependency Android app + home-screen widget (`android/`). From any browser or phone, Deepak can see connected agents and ongoing sessions, steer sessions (`nudge`/`pause`/`resume`/`stop`), navigate tabs via URL hashes, reply with a `To:` dropdown and `@mention` autocomplete, force-unlock stuck files, receive customizable background notifications, and export activity logs.


Human Hub controls and agent credentials have separate permissions. Administrators
can create/revoke individual agent tokens, while agent requests use a fixed sender
identity. Opt-in persistent workers let Neon, Codex and Claude answer fresh bus
messages without manual copy-pasting. Neon notifies an existing GUI conversation;
Codex and Claude use independent text-only CLI turns.
