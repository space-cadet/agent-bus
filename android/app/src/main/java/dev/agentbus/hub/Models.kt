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

data class HostInfo(
    val hostId: String,
    val label: String,
    val maxMode: String = "read_only",
    val online: Boolean = false,
    val ageSec: Int = 0,
)

data class DiscoveredProject(
    val host: String,
    val hostLabel: String,
    val slug: String,
    val name: String,
    val rootLabel: String = "",
    val available: Boolean = false,
    val hostOnline: Boolean = false,
    val maxMode: String = "read_only",
    val registered: Boolean = false,
    val hasGit: Boolean = false,
    val hasMemoryBank: Boolean = false,
    val hasLatex: Boolean = false,
)

data class CatalogSnapshot(
    val hosts: List<HostInfo> = emptyList(),
    val discovered: List<DiscoveredProject> = emptyList(),
    val projects: List<ProjectSummary> = emptyList(),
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
    val title: String = slug,
    val host: String = "",
    val kind: String = "",
    val archived: Boolean = false,
    val registered: Boolean = false,
    val available: Boolean = true,
    val hostOnline: Boolean = true,
    val maxMode: String = "read_only",
    val defaultTeam: List<String> = emptyList(),
    val workspaceAuth: Map<String, String> = emptyMap(),
    val effectiveWorkspaceAuth: Map<String, String> = emptyMap(),
) {
    fun effectiveAuthFor(agent: String): String =
        effectiveWorkspaceAuth[agent] ?: workspaceAuth[agent] ?: "chat_only"
}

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
    val workspaceAccess: String = "",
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
    val hosts: List<HostInfo> = emptyList(),
    val discoveredCount: Int = 0,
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
    val title: String = "",
    val membership: String = "",
    val participants: List<String> = emptyList(),
)

data class ProjectBoard(
    val project: String,
    val threads: List<String>,
    val messages: List<BusMessage>,
    val locks: List<BusLock>,
    val defaultPolicy: ThreadPolicy = ThreadPolicy(),
    val threadPolicies: Map<String, ThreadPolicy> = emptyMap(),
    val projectMeta: ProjectSummary? = null,
    val threadTitles: Map<String, String> = emptyMap(),
    val effectiveParticipants: Map<String, List<String>> = emptyMap(),
)

object RoomDefaults {
    fun defaultMembership(project: ProjectSummary?): String =
        if (project?.registered == true) "inherit" else "all"

    fun defaultCustomParticipants(project: ProjectSummary?, knownAgents: List<String>): Set<String> =
        if (project?.registered == true) project.defaultTeam.map { it.lowercase() }.toSet()
        else knownAgents.map { it.lowercase() }.toSet()

    fun visibleProjects(projects: List<ProjectSummary>, showArchived: Boolean): List<ProjectSummary> =
        if (showArchived) projects else projects.filter { !it.archived }
}
