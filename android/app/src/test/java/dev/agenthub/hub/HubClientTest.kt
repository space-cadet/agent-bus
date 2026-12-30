package dev.agenthub.hub

import org.json.JSONArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HubClientTest {
    @Test
    fun normalizeServerPreservesSubpathAndScheme() {
        assertEquals(
            "https://quantumofgravity.com/agent-hub",
            AgentHubClient.normalizeServer("https://quantumofgravity.com/agent-hub/"),
        )
        assertEquals(
            "https://quantumofgravity.com",
            AgentHubClient.normalizeServer("quantumofgravity.com"),
        )
        assertEquals(
            "http://192.168.1.42:8766",
            AgentHubClient.normalizeServer("192.168.1.42"),
        )
        assertEquals(
            "http://localhost:9000/hub",
            AgentHubClient.normalizeServer("http://localhost:9000/hub/"),
        )
        assertNull(AgentHubClient.normalizeServer("   "))
    }

    @Test
    fun extractApiErrorHandlesV3StructuredHints() {
        val body = """
            {
              "error": {
                "code": "invalid_recipients",
                "message": "Invalid or unauthorized recipient(s): gemini",
                "suggestions": {"gemini": "neon"},
                "allowed_recipients": [{"id": "neon"}, {"id": "deepak"}]
              }
            }
        """.trimIndent()
        val msg = AgentHubClient.extractApiError(400, body)
        assertTrue(msg.contains("gemini"))
        assertTrue(msg.contains("@gemini → @neon"))
        assertTrue(msg.contains("Allowed: @neon, @deepak"))
        assertEquals("legacy error", AgentHubClient.extractApiError(400, """{"error":"legacy error"}"""))
    }

    @Test
    fun parseSnapshotParsesV3OverviewDirectoryProjectsHostsChatsAndTelemetry() {
        val raw = """
            {
              "overview": {
                "project_count": 2,
                "chat_count": 3,
                "unread_count": 5,
                "attention": [{"job_id": "J1", "chat_id": "C1", "agent_id": "claude", "state": "failed", "error_class": "auth_required"}]
              },
              "directory": {
                "agents": [
                  {"id": "neon", "kind": "agent", "display_name": "Neon", "is_cloud": false, "active": true, "online": true, "aliases": ["gemini"]},
                  {"id": "dot", "kind": "agent", "display_name": "Emmy", "is_cloud": true, "active": true, "online": false, "aliases": ["emmy"]}
                ]
              },
              "projects": {
                "projects": [{
                  "project_id": "timesarrow",
                  "slug": "timesarrow",
                  "title": "TimesArrow",
                  "host_id": "deepak-mac",
                  "kind": "workspace",
                  "archived": false,
                  "available": true,
                  "host_online": true,
                  "max_mode": "read_only",
                  "default_team": ["codex", "neon"],
                  "workspace_auth": {"codex": "read_write", "neon": "read_only"},
                  "effective_workspace_auth": {"codex": "read_only", "neon": "read_only"},
                  "chat_count": 2
                }]
              },
              "hosts": {
                "hosts": [{
                  "host_id": "deepak-mac",
                  "label": "Mac",
                  "max_mode": "read_only",
                  "online": true,
                  "workspaces": [{"slug": "timesarrow", "name": "TimesArrow", "available": true, "max_mode": "read_only"}]
                }]
              },
              "chats": {
                "chats": [{
                  "chat_id": "C1",
                  "project_id": "timesarrow",
                  "title": "Section 10 review",
                  "membership_mode": "inherit",
                  "effective_members": ["codex", "neon"],
                  "autonomy": "auto",
                  "unread_count": 5,
                  "last_seq": 12,
                  "last_read_seq": 7,
                  "pinned": true
                }]
              },
              "telemetry": {
                "workers": [{
                  "worker_id": "codex@mac:room1",
                  "agent_id": "codex",
                  "host_id": "deepak-mac",
                  "location": "mac",
                  "state": "busy",
                  "online": true,
                  "age_sec": 2.5,
                  "auth_required": false,
                  "telemetry": {
                    "plan": "plus",
                    "default_model": "gpt-6.3-astra",
                    "models": ["gpt-6.3-astra", "gpt-6.2-sol"],
                    "quotas": [{"label": "5h window", "used_percent": 42.0, "resets_at": 1800000000.0}],
                    "last_turn": {"status": "ok", "duration_sec": 4.2, "usage": {"total_tokens": 900}}
                  }
                }],
                "active_jobs": [{"job_id": "J2", "chat_id": "C1", "project_id": "timesarrow", "agent_id": "codex", "worker_id": "codex@mac:room1", "state": "running", "workspace_access": "read_only", "progress_note": "reading draft"}],
                "queued_by_agent": {"neon": 1}
              }
            }
        """.trimIndent()
        val snap = HubCache.parseSnapshot(raw, 1000L)
        assertEquals(2, snap.counts.projects)
        assertEquals(5, snap.counts.unread)
        assertEquals(1, snap.counts.onlineWorkers)
        assertEquals(1, snap.counts.activeJobs)
        assertEquals(1, snap.attention.size)
        assertEquals("auth_required", snap.attention[0].errorClass)
        assertEquals(listOf("gemini"), snap.agents[0].aliases)
        assertTrue(snap.agents[1].isCloud)
        assertEquals("read_only", snap.projects[0].effectiveAuthFor("codex"))
        assertEquals("chat_only", snap.projects[0].effectiveAuthFor("dot"))
        assertEquals("C1", snap.chats[0].chatId)
        assertTrue(snap.chats[0].pinned)
        assertEquals(42.0, snap.workers[0].telemetry?.quotas?.get(0)?.usedPercent ?: 0.0, 0.01)
        assertEquals(900, snap.workers[0].telemetry?.lastTurn?.totalTokens)
        assertEquals(1, snap.queuedByAgent["neon"])
    }

    @Test
    fun parseMessagesJobsAppChatsAndCommandResult() {
        val msgs = HubCache.parseMessages(
            JSONArray("""[{"message_id":"M1","chat_id":"C1","seq":1,"sender_id":"deepak","kind":"chat","subject":"","recipients":["neon"],"body":"Hi @neon","created_at":1798500000.5}]""")
        )
        assertEquals("M1", msgs[0].messageId)
        assertEquals(1, msgs[0].seq)

        val jobs = HubCache.parseJobs(
            JSONArray("""[{"job_id":"J1","chat_id":"C1","message_id":"M1","agent_id":"neon","sender_id":"deepak","state":"deferred","error_class":"rate_limited","error_code":"429"}]""")
        )
        assertEquals("deferred", jobs[0].state)
        assertEquals("429", jobs[0].errorCode)

        val appChatsRaw = """
            {
              "hosts": [{
                "host_id": "deepak-mac",
                "label": "Mac",
                "max_mode": "read_write",
                "data": {
                  "status": {"codex": {"available": true, "count": 1, "error": ""}},
                  "apps": {"codex": [{"id": "t1", "title": "Fix test", "status": "idle", "updated_at": 1798500000.0}]}
                }
              }]
            }
        """.trimIndent()
        val hosts = HubCache.parseAppChats(appChatsRaw, listOf(HostInfo("deepak-mac", "Mac", "read_write", online = true)))
        assertEquals(1, hosts.size)
        assertTrue(hosts[0].hostOnline)
        assertEquals("t1", hosts[0].chats[0].id)

        val cmdRes = HubCache.parseCommandResult(
            """{"command":{"command_id":7,"state":"succeeded","result":{"turns":[{"sender":"user","content":"hello"}],"reply":"world"}}}"""
        )
        assertEquals("succeeded", cmdRes.state)
        assertEquals(1, cmdRes.messages.size)
        assertEquals("hello", cmdRes.messages[0].text)
        assertEquals("world", cmdRes.reply)
    }

    @Test
    fun roomDefaultsAndChatHtmlResilience() {
        val proj = ProjectSummary(projectId = "p1", slug = "p1", title = "P1", defaultTeam = listOf("claude", "codex"))
        assertEquals("inherit", RoomDefaults.defaultMembership(proj))
        assertEquals("custom", RoomDefaults.defaultMembership(null))
        assertEquals(setOf("claude", "codex"), RoomDefaults.defaultCustomParticipants(proj, listOf("claude", "codex", "neon")))
        assertEquals(emptySet<String>(), RoomDefaults.defaultCustomParticipants(null, listOf("claude", "codex")))

        val head = ChatHtml.TEMPLATE.substringBefore("</head>")
        assertTrue(!head.contains("cdn.jsdelivr.net"))
        assertTrue(ChatHtml.TEMPLATE.contains("window.renderFromBridge"))
        assertTrue(ChatHtml.TEMPLATE.contains("onPageReady"))
        assertTrue(ChatHtml.TEMPLATE.contains("onJobTap"))
        assertTrue(ChatHtml.TEMPLATE.contains("system-event"))
        assertTrue(ChatHtml.TEMPLATE.contains("md-fallback"))
    }
}
