package dev.agentbus.hub

data class HubCounts(
    val projects: Int,
    val activeSessions: Int,
    val blockedSessions: Int,
    val needsInput: Int,
    val unread: Int,
    val activeLocks: Int,
)

data class AgentSession(
    val sessionId: String,
    val project: String,
    val agent: String,
    val label: String,
    val host: String,
    val state: String,
    val task: String,
    val summary: String,
    val needsInput: Boolean,
    val pendingAction: String,
    val stale: Boolean,
    val ageSec: Double,
    val updatedAt: String,
)

data class ProjectSummary(
    val slug: String,
    val unread: Int,
    val needsInput: Int,
    val blocked: Int,
    val activeSessions: Int,
    val activeLocks: Int,
    val latestSubject: String,
    val latestFrom: String,
    val latestThread: String,
)

data class AttentionItem(
    val type: String,
    val severity: String,
    val project: String,
    val agent: String,
    val sessionId: String,
    val threadId: String,
    val title: String,
    val detail: String,
)

data class UnreadMessage(
    val project: String,
    val id: Int,
    val threadId: String,
    val from: String,
    val to: String,
    val kind: String,
    val subject: String,
    val body: String,
    val createdAt: String,
)

data class ConnectedAgent(
    val agent: String,
    val lastSeenAt: String,
    val ageSec: Double,
    val online: Boolean,
    val lastAction: String,
    val lastProject: String,
)

data class AgentInstance(
    val instanceId: String,
    val agent: String,
    val location: String,
    val online: Boolean,
    val wakeMode: String,
    val autonomy: String,
)

data class MessageDelivery(
    val agent: String,
    val instanceId: String,
    val state: String,
    val error: String,
)

data class OverviewSnapshot(
    val generatedAt: String,
    val receivedAt: Long,
    val counts: HubCounts,
    val sessions: List<AgentSession>,
    val projects: List<ProjectSummary>,
    val attention: List<AttentionItem>,
    val unreadMessages: List<UnreadMessage> = emptyList(),
    val connectedAgents: List<ConnectedAgent> = emptyList(),
    val instances: List<AgentInstance> = emptyList(),
)

data class BusMessage(
    val id: Int,
    val threadId: String,
    val from: String,
    val to: String,
    val kind: String,
    val subject: String,
    val body: String,
    val createdAt: String,
    val refs: List<String> = emptyList(),
    val deliveries: List<MessageDelivery> = emptyList(),
)

data class BusLock(
    val resource: String,
    val owner: String,
    val reason: String,
    val expiresInMin: Double,
)

data class ThreadPolicy(
    val autonomy: String = "auto",
    val maxA2aHops: Int = 6,
    val humanBroadcast: Boolean = true,
)

data class ProjectBoard(
    val project: String,
    val threads: List<String>,
    val messages: List<BusMessage>,
    val locks: List<BusLock>,
    val defaultPolicy: ThreadPolicy = ThreadPolicy(),
    val threadPolicies: Map<String, ThreadPolicy> = emptyMap(),
)
