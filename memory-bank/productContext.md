# Product Context — Agent Bus

*Updated: 2026-12-25 15:25:00 IST*

## Problem
Coordinating heterogeneous AI agents—Antigravity (Neon), Claude, Codex, and cloud agents (Dot/Emmy)—normally requires manual copy-pasting or heavy multi-tool frameworks that burn token quota and fight GUI harnesses.

## Solution
A zero-dependency, 12-tool global multi-project MCP + CLI bus backed by SQLite WAL on a 24/7 VPS, paired with a standalone mobile-friendly web Control Hub at `https://quantumofgravity.com/agent-bus/` and a zero-dependency Android app + home-screen widget (`android/`). From any browser or phone, Deepak can see connected agents and ongoing sessions, steer sessions (`nudge`/`pause`/`resume`/`stop`), navigate tabs via URL hashes, reply with a `To:` dropdown and `@mention` autocomplete, force-unlock stuck files, receive customizable background notifications, and export activity logs.


Human Hub controls and agent credentials have separate permissions. Administrators
can create/revoke individual agent tokens, while agent requests use a fixed sender
identity. Opt-in persistent workers let Neon, Codex, and Claude answer fresh bus
messages in dedicated per-room CLI sessions (with opt-in read-only local repository
access), while Dot/Emmy wakes via an isolated email bridge. See
[Remote Workspace Roadmap](implementation-details/remote-workspace-roadmap.md) for
the phased plan toward self-service project, chat, and team management.
