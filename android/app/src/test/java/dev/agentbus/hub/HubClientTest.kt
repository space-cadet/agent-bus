package dev.agentbus.hub

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HubClientTest {
    @Test
    fun normalizeServerPreservesSubpathAndScheme() {
        assertEquals(
            "https://quantumofgravity.com/agent-bus-hub",
            AgentBusClient.normalizeServer("https://quantumofgravity.com/agent-bus-hub/"),
        )
        assertEquals(
            "https://quantumofgravity.com",
            AgentBusClient.normalizeServer("quantumofgravity.com"),
        )
        assertEquals(
            "http://192.168.1.42:8765",
            AgentBusClient.normalizeServer("192.168.1.42"),
        )
        assertEquals(
            "http://localhost:9000/hub",
            AgentBusClient.normalizeServer("http://localhost:9000/hub/"),
        )
        assertNull(AgentBusClient.normalizeServer("   "))
    }

    @Test
    fun parseOverviewParsesCountsSessionsAndAttention() {
        val sample = """
            {
              "generated_at": "2026-12-20T19:45:00+05:30",
              "counts": {
                "projects": 2,
                "active_sessions": 1,
                "blocked_sessions": 1,
                "needs_input": 1,
                "unread": 3,
                "active_locks": 1
              },
              "sessions": [{
                "session_id": "s1",
                "project": "demo",
                "agent": "neon",
                "label": "Build hub",
                "host": "macbook",
                "state": "blocked",
                "task": "T3",
                "summary": "Waiting on review",
                "needs_input": true,
                "pending_action": "nudge",
                "stale": false,
                "age_sec": 12.5,
                "updated_at": "2026-12-20T19:44:48+05:30"
              }],
              "projects": [{
                "slug": "demo",
                "unread": 3,
                "needs_input": 1,
                "blocked": 1,
                "active_sessions": 1,
                "active_locks": 1,
                "latest_message": { "subject": "Need input", "from": "neon", "thread_id": "T3" }
              }],
              "attention": [{
                "type": "session",
                "severity": "blocked",
                "project": "demo",
                "agent": "neon",
                "session_id": "s1",
                "title": "Build hub",
                "detail": "Waiting on review"
              }],
              "unread_messages": [{
                "project": "demo",
                "id": 7,
                "thread_id": "T3",
                "from": "claude",
                "to": "deepak",
                "kind": "result",
                "subject": "All checks passed",
                "body": "Summary ready.",
                "created_at": "2026-12-20T19:45:00+05:30"
              }],
              "connected_agents": [{
                "agent": "codex",
                "last_seen_at": "2026-12-21T11:40:00+05:30",
                "age_sec": 12.0,
                "online": true,
                "last_action": "check_inbox",
                "last_project": "demo"
              }]
            }
        """.trimIndent()
        val snap = BusCache.parseOverview(sample, 1000L)
        assertEquals(2, snap.counts.projects)
        assertEquals(1, snap.counts.blockedSessions)
        assertEquals(3, snap.counts.unread)
        assertEquals(1, snap.sessions.size)
        assertEquals("neon", snap.sessions[0].agent)
        assertTrue(snap.sessions[0].needsInput)
        assertEquals("demo", snap.projects[0].slug)
        assertEquals("Need input", snap.projects[0].latestSubject)
        assertNotNull(snap.attention.firstOrNull())
        assertEquals(1, snap.unreadMessages.size)
        assertEquals("All checks passed", snap.unreadMessages[0].subject)
        assertEquals(1, snap.connectedAgents.size)
        assertEquals("codex", snap.connectedAgents[0].agent)
        assertTrue(snap.connectedAgents[0].online)
    }

    @Test
    fun parseCatalogAndBoardMetadata() {
        val catJson = """
            {
              "hosts": [{"host_id": "deepak-mac", "label": "Mac", "max_mode": "read_only", "online": true, "age_sec": 3}],
              "discovered": [{
                "host": "deepak-mac",
                "host_label": "Mac",
                "slug": "timesarrow-articles",
                "name": "TimesArrow",
                "root_label": "articles",
                "available": true,
                "host_online": true,
                "max_mode": "read_only",
                "registered": false,
                "indicators": {"has_git": true, "has_memory_bank": true, "has_latex": true}
              }],
              "projects": []
            }
        """.trimIndent()
        val cat = BusCache.parseCatalog(catJson)
        assertEquals(1, cat.hosts.size)
        assertTrue(cat.hosts[0].online)
        assertEquals("timesarrow-articles", cat.discovered[0].slug)
        assertEquals("articles", cat.discovered[0].rootLabel)
        assertTrue(cat.discovered[0].hasMemoryBank)
        assertTrue(cat.discovered[0].hasLatex)

        val boardJson = """
            {
              "project": "timesarrow-articles",
              "project_meta": {
                "slug": "timesarrow-articles",
                "title": "TimesArrow",
                "host": "deepak-mac",
                "kind": "workspace",
                "registered": true,
                "available": false,
                "host_online": true,
                "default_team": ["claude", "codex", "neon"],
                "workspace_auth": {"claude": "read_only", "codex": "read_only", "neon": "chat_only"}
              },
              "threads": [{
                "thread_id": "chat-a1b2c3d4",
                "title": "Section 10 review",
                "effective_participants": ["claude", "codex"]
              }],
              "thread_policies": {
                "chat-a1b2c3d4": {
                  "title": "Section 10 review",
                  "membership": "custom",
                  "participants": ["claude", "codex"],
                  "autonomy": "auto",
                  "max_a2a_hops": 6,
                  "human_broadcast": true
                }
              },
              "messages": [],
              "active_locks": []
            }
        """.trimIndent()
        val board = BusCache.parseBoard(boardJson)
        assertEquals("TimesArrow", board.projectMeta?.title)
        assertEquals(false, board.projectMeta?.available)
        assertEquals("Section 10 review", board.threadTitles["chat-a1b2c3d4"])
        assertEquals(listOf("claude", "codex"), board.effectiveParticipants["chat-a1b2c3d4"])
        assertEquals("custom", board.threadPolicies["chat-a1b2c3d4"]?.membership)
    }

    @Test
    fun roomDefaultsAndArchivedVisibility() {
        val regProj = ProjectSummary(
            slug = "timesarrow-articles", unread = 0, needsInput = 0, blocked = 0,
            activeSessions = 0, activeLocks = 0, latestSubject = "", latestFrom = "", latestThread = "",
            title = "TimesArrow", registered = true, archived = false,
            defaultTeam = listOf("claude", "codex"),
        )
        val legacyProj = ProjectSummary(
            slug = "agent-bus", unread = 0, needsInput = 0, blocked = 0,
            activeSessions = 0, activeLocks = 0, latestSubject = "", latestFrom = "", latestThread = "",
            title = "agent-bus", registered = false, archived = false,
        )
        val archivedProj = regProj.copy(slug = "old-paper", title = "Old Paper", archived = true)
        val agents = listOf("claude", "codex", "neon")

        // Registered projects inherit team; legacy projects default to all eligible agents
        assertEquals("inherit", RoomDefaults.defaultMembership(regProj))
        assertEquals("all", RoomDefaults.defaultMembership(legacyProj))
        assertEquals("all", RoomDefaults.defaultMembership(null))

        // Custom participant defaults initialize from project team vs all known agents
        assertEquals(setOf("claude", "codex"), RoomDefaults.defaultCustomParticipants(regProj, agents))
        assertEquals(setOf("claude", "codex", "neon"), RoomDefaults.defaultCustomParticipants(legacyProj, agents))

        // Empty registered team yields empty custom default (does not auto-select all)
        assertEquals(emptySet<String>(), RoomDefaults.defaultCustomParticipants(regProj.copy(defaultTeam = emptyList()), agents))

        // Archived visibility toggle hides archived by default and reveals them for unarchiving
        val all = listOf(regProj, legacyProj, archivedProj)
        assertEquals(listOf("timesarrow-articles", "agent-bus"), RoomDefaults.visibleProjects(all, false).map { it.slug })
        assertEquals(listOf("timesarrow-articles", "agent-bus", "old-paper"), RoomDefaults.visibleProjects(all, true).map { it.slug })
    }

    @Test
    fun parseEffectiveWorkspaceAuthAndChatHtmlResilience() {
        val projJson = """
            {
              "slug": "lab",
              "title": "Lab",
              "host": "deepak-mac",
              "kind": "workspace",
              "registered": true,
              "available": true,
              "host_online": true,
              "max_mode": "read_only",
              "default_team": [],
              "workspace_auth": {"claude": "read_write", "codex": "read_only"},
              "effective_workspace_auth": {"claude": "read_only", "codex": "read_only"}
            }
        """.trimIndent()
        val p = BusCache.parseProjectSummary(org.json.JSONObject(projJson))
        assertTrue(p.defaultTeam.isEmpty())
        assertEquals("read_write", p.workspaceAuth["claude"])
        assertEquals("read_only", p.effectiveAuthFor("claude"))
        assertEquals("chat_only", p.effectiveAuthFor("neon"))

        // ChatHtml must not block initial render on remote KaTeX tags in <head>,
        // and must include bridge readiness, per-message fallback, and JS error reporting.
        val head = ChatHtml.TEMPLATE.substringBefore("</head>")
        assertTrue(!head.contains("cdn.jsdelivr.net"))
        assertTrue(ChatHtml.TEMPLATE.contains("window.renderFromBridge"))
        assertTrue(ChatHtml.TEMPLATE.contains("onPageReady"))
        assertTrue(ChatHtml.TEMPLATE.contains("onJsError"))
        assertTrue(ChatHtml.TEMPLATE.contains("md-fallback"))
    }

    @Test
    fun parseInstanceTelemetryActivityAndDeliveries() {
        val raw = """
            {
              "generated_at": "2026-12-27T22:20:00+05:30",
              "counts": {"projects": 1, "active_sessions": 0, "blocked_sessions": 0, "needs_input": 0, "unread": 0, "active_locks": 0},
              "sessions": [],
              "projects": [],
              "attention": [],
              "instances": [{
                "instance_id": "codex@mac:room1",
                "agent": "codex",
                "location": "mac",
                "online": true,
                "state": "busy",
                "age_sec": 3,
                "autonomy": "auto",
                "capabilities": {"wake_mode": "cli"},
                "activity": {
                  "project": "agent-bus",
                  "thread_id": "room-1",
                  "message_id": 42,
                  "sender": "deepak",
                  "workspace_access": "read_only",
                  "model": "gpt-6.3-astra"
                },
                "last_turn": {
                  "status": "ok",
                  "model": "gpt-6.3-astra",
                  "duration_sec": 5.4,
                  "usage": {"total_tokens": 1200}
                },
                "telemetry": {
                  "default_model": "gpt-6.3-astra",
                  "models": ["gpt-6.3-astra", "gpt-6.2-sol"],
                  "models_source": "codex_app_server",
                  "plan": "plus",
                  "quotas": [{"label": "5h window", "window_mins": 300, "used_percent": 67.0, "resets_at": 1798398357.0}],
                  "quota_source": "codex_app_server",
                  "quota_updated_at": 1798390000.0
                }
              }],
              "active_deliveries": [{
                "delivery_id": 7,
                "project": "agent-bus",
                "thread_id": "room-1",
                "message_id": 42,
                "sender": "deepak",
                "agent": "codex",
                "instance_id": "codex@mac:room1",
                "state": "processing",
                "workspace_access": "read_only"
              }],
              "queued_by_agent": {"neon": 2}
            }
        """.trimIndent()
        val snap = BusCache.parseOverview(raw, 1000L)
        assertEquals(1, snap.instances.size)
        val inst = snap.instances[0]
        assertEquals("busy", inst.state)
        assertEquals("room-1", inst.activity?.threadId)
        assertEquals(42, inst.activity?.messageId)
        assertEquals(1200, inst.lastTurn?.totalTokens)
        assertEquals("plus", inst.telemetry?.plan)
        assertEquals(2, inst.telemetry?.models?.size)
        assertEquals(67.0, inst.telemetry?.quotas?.get(0)?.usedPercent ?: 0.0, 0.01)
        assertEquals(1, snap.activeDeliveries.size)
        assertEquals(2, snap.queuedByAgent["neon"])
    }

    @Test
    fun parseAppChatsAndActionResult() {
        val raw = """
            {
              "hosts": [{
                "host_id": "deepak-mac",
                "label": "Mac",
                "max_mode": "read_write",
                "host_online": true,
                "status": {
                  "codex": {"available": true, "count": 2, "error": ""},
                  "agy-desktop": {"available": false, "count": 0, "error": "hook not refreshed"}
                },
                "chats": [{
                  "app": "codex",
                  "id": "thr-1",
                  "title": "Fix bug",
                  "preview": "checking logs",
                  "project": "agent-bus",
                  "model": "gpt-6.3-astra",
                  "status": "running",
                  "updated_at": 1798527950.0
                }]
              }]
            }
        """.trimIndent()
        val hosts = BusCache.parseAppChats(raw)
        assertEquals(1, hosts.size)
        assertEquals(2, hosts[0].statuses["codex"]?.count)
        assertEquals(false, hosts[0].statuses["agy-desktop"]?.available)
        assertEquals("thr-1", hosts[0].chats[0].id)
        assertEquals("running", hosts[0].chats[0].status)

        val act = BusCache.parseAppChatActionResult(
            """{"id": 9, "state": "done", "result": {"id": "thr-1", "reply": "All set", "messages": [{"role": "user", "text": "hi"}]}}"""
        )
        assertEquals("done", act.state)
        assertEquals("All set", act.reply)
        assertEquals(1, act.messages.size)
    }
}
