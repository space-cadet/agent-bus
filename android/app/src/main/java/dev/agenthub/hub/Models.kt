package dev.agenthub.hub

data class HubCounts(
    val projects: Int,
    val chats: Int,
    val unread: Int,
    val activeJobs: Int,
    val attentionCount: Int,
    val queuedJobs: Int,
    val onlineWorkers: Int,
    val activeLocks: Int,
)

data class DirectoryAgent(
    val id: String,
    val kind: String,
    val displayName: String,
    val description: String = "",
    val isCloud: Boolean = false,
    val active: Boolean = true,
    val online: Boolean = false,
    val aliases: List<String> = emptyList(),
)

data class HostWorkspace(
    val slug: String,
    val name: String,
    val rootLabel: String = "",
    val indicators: List<String> = emptyList(),
    val available: Boolean = false,
    val maxMode: String = "read_only",
)

data class HostInfo(
    val hostId: String,
    val label: String,
    val maxMode: String = "read_only",
    val online: Boolean = false,
    val lastSeenAt: Double = 0.0,
    val workspaces: List<HostWorkspace> = emptyList(),
)

data class ProjectSummary(
    val projectId: String,
    val slug: String,
    val title: String = slug,
    val hostId: String = "",
    val kind: String = "workspace",
    val archived: Boolean = false,
    val available: Boolean = true,
    val hostOnline: Boolean = true,
    val maxMode: String = "read_only",
    val defaultTeam: List<String> = emptyList(),
    val workspaceAuth: Map<String, String> = emptyMap(),
    val effectiveWorkspaceAuth: Map<String, String> = emptyMap(),
    val authEpoch: Int = 1,
    val chatCount: Int = 0,
    val indicators: List<String> = emptyList(),
) {
    fun effectiveAuthFor(agent: String): String =
        effectiveWorkspaceAuth[agent] ?: workspaceAuth[agent] ?: "chat_only"
}

data class ChatSummary(
    val chatId: String,
    val projectId: String? = null,
    val slug: String? = null,
    val title: String,
    val membershipMode: String = "inherit",
    val participants: List<String> = emptyList(),
    val effectiveMembers: List<String> = emptyList(),
    val sessionEpochs: Map<String, Int> = emptyMap(),
    val autonomy: String = "auto",
    val humanBroadcast: Boolean = true,
    val maxA2aHops: Int = 6,
    val status: String = "open",
    val pinned: Boolean = false,
    val archived: Boolean = false,
    val lastSeq: Int = 0,
    val lastReadSeq: Int = 0,
    val unreadCount: Int = 0,
    val lastMessageAt: Double = 0.0,
    val updatedAt: Double = 0.0,
)

data class HubMessage(
    val messageId: String,
    val chatId: String,
    val seq: Int,
    val senderId: String,
    val kind: String,
    val subject: String,
    val replyToMessageId: String? = null,
    val recipients: List<String> = emptyList(),
    val mentions: List<String> = emptyList(),
    val body: String,
    val refs: List<String> = emptyList(),
    val createdAt: Double = 0.0,
)

data class HubJob(
    val jobId: String,
    val chatId: String,
    val projectId: String? = null,
    val messageId: String,
    val agentId: String,
    val senderId: String,
    val state: String,
    val workerId: String? = null,
    val attempt: Int = 0,
    val maxAttempts: Int = 3,
    val workspaceAccessCap: String = "chat_only",
    val effectiveWorkspaceAccess: String? = null,
    val progressNote: String = "",
    val errorClass: String = "",
    val errorCode: String = "",
    val errorMessage: String = "",
    val cancelReason: String = "",
    val retryAfter: Double? = null,
    val startedAt: Double? = null,
    val createdAt: Double = 0.0,
    val updatedAt: Double = 0.0,
)

data class HubLock(
    val projectId: String,
    val resource: String,
    val ownerAgentId: String,
    val reason: String,
    val expiresAt: Double = 0.0,
)

data class AttentionItem(
    val jobId: String,
    val chatId: String,
    val agentId: String,
    val state: String,
    val errorClass: String = "",
)

data class AgentQuota(
    val label: String,
    val windowMins: Int? = null,
    val usedPercent: Double? = null,
    val resetsAt: Double? = null,
    val remaining: String = "",
    val status: String = "",
)

data class AgentActivity(
    val projectId: String = "",
    val chatId: String = "",
    val jobId: String = "",
    val messageId: String = "",
    val senderId: String = "",
    val workspaceAccess: String = "",
    val model: String = "",
    val effort: String = "",
    val phase: String = "",
    val startedAt: Double = 0.0,
)

data class AgentLastTurn(
    val projectId: String = "",
    val chatId: String = "",
    val jobId: String = "",
    val messageId: String = "",
    val model: String = "",
    val durationSec: Double? = null,
    val status: String = "",
    val error: String = "",
    val totalTokens: Int? = null,
    val finishedAt: Double = 0.0,
)

data class AgentUsageSummary(
    val totalTokens: Int? = null,
    val lifetimeTokens: Int? = null,
    val totalMessages: Int? = null,
    val totalSessions: Int? = null,
    val streakDays: Int? = null,
    val lastComputedDate: String = "",
    val note: String = "",
)

data class AgentTelemetry(
    val models: List<String> = emptyList(),
    val defaultModel: String = "",
    val modelsSource: String = "",
    val quotas: List<AgentQuota> = emptyList(),
    val plan: String = "",
    val ordinaryUsageAllowed: Boolean? = null,
    val creditsBalance: String = "",
    val quotaSource: String = "",
    val quotaUpdatedAt: Double = 0.0,
    val probeError: String = "",
    val activity: AgentActivity? = null,
    val lastTurn: AgentLastTurn? = null,
    val usageSummary: AgentUsageSummary? = null,
)

data class WorkerInfo(
    val workerId: String,
    val agentId: String,
    val hostId: String? = null,
    val location: String = "local",
    val state: String = "idle",
    val online: Boolean = false,
    val ageSec: Double? = null,
    val activeJobId: String? = null,
    val authRequired: Boolean = false,
    val authError: String = "",
    val lastHeartbeatAt: Double = 0.0,
    val telemetry: AgentTelemetry? = null,
)

data class ActiveJobInfo(
    val jobId: String,
    val chatId: String,
    val projectId: String? = null,
    val agentId: String,
    val workerId: String? = null,
    val state: String,
    val workspaceAccess: String = "",
    val progressNote: String = "",
    val startedAt: Double? = null,
)

data class AppChatStatus(
    val available: Boolean,
    val error: String = "",
    val count: Int = 0,
)

data class AppChatItem(
    val hostId: String,
    val hostLabel: String,
    val hostOnline: Boolean,
    val app: String,
    val id: String,
    val title: String,
    val preview: String = "",
    val cwd: String = "",
    val project: String = "",
    val model: String = "",
    val status: String = "idle",
    val updatedAt: Double = 0.0,
)

data class AppChatHostSnapshot(
    val hostId: String,
    val label: String,
    val maxMode: String = "read_only",
    val hostOnline: Boolean = false,
    val statuses: Map<String, AppChatStatus> = emptyMap(),
    val chats: List<AppChatItem> = emptyList(),
)

data class AppChatMessage(
    val role: String,
    val text: String,
)

data class AppChatCommandResult(
    val commandId: Int,
    val state: String,
    val error: String = "",
    val targetId: String = "",
    val reply: String = "",
    val note: String = "",
    val messages: List<AppChatMessage> = emptyList(),
)

data class HubSnapshot(
    val receivedAt: Long,
    val counts: HubCounts,
    val attention: List<AttentionItem> = emptyList(),
    val agents: List<DirectoryAgent> = emptyList(),
    val projects: List<ProjectSummary> = emptyList(),
    val hosts: List<HostInfo> = emptyList(),
    val chats: List<ChatSummary> = emptyList(),
    val workers: List<WorkerInfo> = emptyList(),
    val activeJobs: List<ActiveJobInfo> = emptyList(),
    val queuedByAgent: Map<String, Int> = emptyMap(),
)

data class ChatFeedData(
    val chat: ChatSummary,
    val project: ProjectSummary? = null,
    val messages: List<HubMessage> = emptyList(),
    val jobs: List<HubJob> = emptyList(),
    val locks: List<HubLock> = emptyList(),
)

object RoomDefaults {
    fun defaultMembership(project: ProjectSummary?): String =
        if (project != null) "inherit" else "custom"

    fun defaultCustomParticipants(project: ProjectSummary?, knownAgents: List<String>): Set<String> =
        project?.defaultTeam?.map { it.lowercase() }?.toSet() ?: emptySet()

    fun visibleProjects(projects: List<ProjectSummary>, showArchived: Boolean): List<ProjectSummary> =
        if (showArchived) projects else projects.filter { !it.archived }
}
