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
}
