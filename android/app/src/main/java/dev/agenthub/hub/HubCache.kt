package dev.agenthub.hub

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

object HubCache {
    private const val PREFS = "agent_hub_cache"

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun store(ctx: Context, rawSnapshot: String, receivedAt: Long = System.currentTimeMillis()) {
        prefs(ctx).edit().putString("snapshot", rawSnapshot).putLong("at", receivedAt).apply()
    }

    fun load(ctx: Context): HubSnapshot? {
        val p = prefs(ctx)
        val raw = p.getString("snapshot", null) ?: return null
        return try { parseSnapshot(raw, p.getLong("at", 0)) } catch (_: Exception) { null }
    }

    fun seenAlertKeys(ctx: Context): Set<String> = prefs(ctx).getStringSet("seen_alerts", emptySet()) ?: emptySet()

    fun setSeenAlertKeys(ctx: Context, keys: Set<String>) {
        prefs(ctx).edit().putStringSet("seen_alerts", keys).apply()
    }

    fun clear(ctx: Context) = prefs(ctx).edit().clear().apply()

    internal fun parseSnapshot(raw: String, receivedAt: Long): HubSnapshot {
        val root = JSONObject(raw)
        val ov = root.optJSONObject("overview") ?: JSONObject()
        val dirObj = root.optJSONObject("directory") ?: JSONObject()
        val projObj = root.optJSONObject("projects") ?: JSONObject()
        val hostsObj = root.optJSONObject("hosts") ?: JSONObject()
        val chatsObj = root.optJSONObject("chats") ?: JSONObject()
        val telObj = root.optJSONObject("telemetry") ?: JSONObject()

        val agents = parseDirectory(dirObj.optJSONArray("agents"))
        val projects = parseProjects(projObj.optJSONArray("projects"))
        val hosts = parseHosts(hostsObj.optJSONArray("hosts"))
        val chats = parseChats(chatsObj.optJSONArray("chats"))
        val workers = parseWorkers(telObj.optJSONArray("workers"))
        val activeJobs = parseActiveJobs(telObj.optJSONArray("active_jobs"))

        val qObj = telObj.optJSONObject("queued_by_agent")
        val queuedByAgent = buildMap {
            if (qObj != null) {
                val it = qObj.keys()
                while (it.hasNext()) {
                    val k = it.next()
                    val v = qObj.optInt(k, 0)
                    if (v > 0) put(k, v)
                }
            }
        }

        val attArr = ov.optJSONArray("attention")
        val attention = buildList {
            if (attArr != null) {
                for (i in 0 until attArr.length()) {
                    val o = attArr.optJSONObject(i) ?: continue
                    add(
                        AttentionItem(
                            jobId = o.optString("job_id"),
                            chatId = o.optString("chat_id"),
                            agentId = o.optString("agent_id"),
                            state = o.optString("state"),
                            errorClass = o.optString("error_class"),
                        )
                    )
                }
            }
        }

        val totalUnread = ov.optInt("unread_count", chats.sumOf { it.unreadCount })
        val totalQueued = queuedByAgent.values.sum()
        val counts = HubCounts(
            projects = ov.optInt("project_count", projects.count { !it.archived }),
            chats = ov.optInt("chat_count", chats.size),
            unread = totalUnread,
            activeJobs = activeJobs.size,
            attentionCount = attention.size,
            queuedJobs = totalQueued,
            onlineWorkers = workers.count { it.online },
            activeLocks = 0,
        )

        return HubSnapshot(
            receivedAt = receivedAt,
            counts = counts,
            attention = attention,
            agents = agents,
            projects = projects,
            hosts = hosts,
            chats = chats,
            workers = workers,
            activeJobs = activeJobs,
            queuedByAgent = queuedByAgent,
        )
    }

    internal fun parseDirectory(arr: JSONArray?): List<DirectoryAgent> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val id = o.optString("id")
                if (id.isBlank()) continue
                add(
                    DirectoryAgent(
                        id = id,
                        kind = o.optString("kind", "agent"),
                        displayName = o.optString("display_name").ifBlank { id },
                        description = o.optString("description"),
                        isCloud = o.optBoolean("is_cloud", false),
                        active = o.optBoolean("active", true),
                        online = o.optBoolean("online", false),
                        aliases = parseStringList(o.optJSONArray("aliases")),
                    )
                )
            }
        }
    }

    internal fun parseProjects(arr: JSONArray?): List<ProjectSummary> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(parseProjectSummary(o))
            }
        }
    }

    internal fun parseProjectSummary(o: JSONObject): ProjectSummary {
        val pid = o.optString("project_id").ifBlank { o.optString("slug") }
        val authMap = parseStringMap(o.optJSONObject("workspace_auth"))
        val effObj = o.optJSONObject("effective_workspace_auth")
        val effMap = if (effObj != null) parseStringMap(effObj) else authMap
        return ProjectSummary(
            projectId = pid,
            slug = o.optString("slug").ifBlank { pid },
            title = o.optString("title").ifBlank { pid },
            hostId = if (o.isNull("host_id")) "" else o.optString("host_id"),
            kind = o.optString("kind", "discussion"),
            archived = o.optBoolean("archived", false),
            available = o.optBoolean("available", true),
            hostOnline = o.optBoolean("host_online", true),
            maxMode = o.optString("max_mode", "read_only"),
            defaultTeam = parseStringList(o.optJSONArray("default_team")),
            workspaceAuth = authMap,
            effectiveWorkspaceAuth = effMap,
            authEpoch = o.optInt("auth_epoch", 1),
            chatCount = o.optInt("chat_count", 0),
            indicators = parseStringList(o.optJSONArray("indicators")),
        )
    }

    internal fun parseHosts(arr: JSONArray?): List<HostInfo> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val hid = o.optString("host_id")
                val wsArr = o.optJSONArray("workspaces")
                val workspaces = buildList {
                    if (wsArr != null) {
                        for (j in 0 until wsArr.length()) {
                            val w = wsArr.optJSONObject(j) ?: continue
                            add(
                                HostWorkspace(
                                    slug = w.optString("slug"),
                                    name = w.optString("name").ifBlank { w.optString("slug") },
                                    rootLabel = w.optString("root_label"),
                                    indicators = parseStringList(w.optJSONArray("indicators")),
                                    available = w.optBoolean("available", false),
                                    maxMode = w.optString("max_mode", "read_only"),
                                )
                            )
                        }
                    }
                }
                add(
                    HostInfo(
                        hostId = hid,
                        label = o.optString("label").ifBlank { hid },
                        maxMode = o.optString("max_mode", "read_only"),
                        online = o.optBoolean("online", false),
                        lastSeenAt = o.optDouble("last_seen_at", 0.0),
                        workspaces = workspaces,
                    )
                )
            }
        }
    }

    internal fun parseChats(arr: JSONArray?): List<ChatSummary> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(parseChatSummary(o))
            }
        }
    }

    internal fun parseChatSummary(o: JSONObject): ChatSummary {
        val cid = o.optString("chat_id")
        val pid = if (o.isNull("project_id")) null else o.optString("project_id").ifBlank { null }
        val slug = if (o.isNull("slug")) null else o.optString("slug").ifBlank { null }
        val epObj = o.optJSONObject("session_epochs")
        val epochs = buildMap {
            if (epObj != null) {
                val keys = epObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    put(k, epObj.optInt(k, 0))
                }
            }
        }
        return ChatSummary(
            chatId = cid,
            projectId = pid,
            slug = slug,
            title = o.optString("title").ifBlank { slug ?: cid },
            membershipMode = o.optString("membership_mode", "inherit"),
            participants = parseStringList(o.optJSONArray("participants")),
            effectiveMembers = parseStringList(o.optJSONArray("effective_members")),
            sessionEpochs = epochs,
            autonomy = o.optString("autonomy", "auto"),
            humanBroadcast = o.optBoolean("human_broadcast", true),
            maxA2aHops = o.optInt("max_a2a_hops", 6),
            status = o.optString("status", "open"),
            pinned = o.optBoolean("pinned", false),
            archived = o.optBoolean("archived", false),
            lastSeq = o.optInt("last_seq", 0),
            lastReadSeq = o.optInt("last_read_seq", 0),
            unreadCount = o.optInt("unread_count", 0),
            lastMessageAt = if (o.isNull("last_message_at")) 0.0 else o.optDouble("last_message_at", 0.0),
            updatedAt = o.optDouble("updated_at", 0.0),
        )
    }

    internal fun parseMessages(arr: JSONArray?): List<HubMessage> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(
                    HubMessage(
                        messageId = o.optString("message_id"),
                        chatId = o.optString("chat_id"),
                        seq = o.optInt("seq", 0),
                        senderId = o.optString("sender_id"),
                        kind = o.optString("kind", "chat"),
                        subject = o.optString("subject"),
                        replyToMessageId = if (o.isNull("reply_to_message_id")) null else o.optString("reply_to_message_id").ifBlank { null },
                        recipients = parseStringList(o.optJSONArray("recipients")),
                        mentions = parseStringList(o.optJSONArray("mentions")),
                        body = o.optString("body"),
                        refs = parseStringList(o.optJSONArray("refs")),
                        createdAt = o.optDouble("created_at", 0.0),
                    )
                )
            }
        }
    }

    internal fun parseJobs(arr: JSONArray?): List<HubJob> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(
                    HubJob(
                        jobId = o.optString("job_id"),
                        chatId = o.optString("chat_id"),
                        projectId = if (o.isNull("project_id")) null else o.optString("project_id").ifBlank { null },
                        messageId = o.optString("message_id"),
                        agentId = o.optString("agent_id"),
                        senderId = o.optString("sender_id"),
                        state = o.optString("state", "queued"),
                        workerId = if (o.isNull("worker_id")) null else o.optString("worker_id").ifBlank { null },
                        attempt = o.optInt("attempt", 0),
                        maxAttempts = o.optInt("max_attempts", 3),
                        workspaceAccessCap = o.optString("workspace_access_cap", "chat_only"),
                        effectiveWorkspaceAccess = if (o.isNull("effective_workspace_access")) null else o.optString("effective_workspace_access").ifBlank { null },
                        progressNote = o.optString("progress_note"),
                        errorClass = o.optString("error_class"),
                        errorCode = o.optString("error_code"),
                        errorMessage = o.optString("error_message"),
                        cancelReason = o.optString("cancel_reason"),
                        retryAfter = if (o.has("retry_after") && !o.isNull("retry_after")) o.optDouble("retry_after") else null,
                        startedAt = if (o.has("started_at") && !o.isNull("started_at")) o.optDouble("started_at") else null,
                        createdAt = o.optDouble("created_at", 0.0),
                        updatedAt = o.optDouble("updated_at", 0.0),
                    )
                )
            }
        }
    }

    internal fun parseLocks(arr: JSONArray?): List<HubLock> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(
                    HubLock(
                        projectId = o.optString("project_id"),
                        resource = o.optString("resource"),
                        ownerAgentId = o.optString("owner_agent_id"),
                        reason = o.optString("reason"),
                        expiresAt = o.optDouble("expires_at", 0.0),
                    )
                )
            }
        }
    }

    internal fun parseWorkers(arr: JSONArray?): List<WorkerInfo> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(
                    WorkerInfo(
                        workerId = o.optString("worker_id"),
                        agentId = o.optString("agent_id"),
                        hostId = if (o.isNull("host_id")) null else o.optString("host_id").ifBlank { null },
                        location = o.optString("location", "local"),
                        state = o.optString("state", "idle"),
                        online = o.optBoolean("online", false),
                        ageSec = if (o.has("age_sec") && !o.isNull("age_sec")) o.optDouble("age_sec") else null,
                        activeJobId = if (o.isNull("active_job_id")) null else o.optString("active_job_id").ifBlank { null },
                        authRequired = o.optBoolean("auth_required", false),
                        authError = o.optString("auth_error"),
                        lastHeartbeatAt = o.optDouble("last_heartbeat_at", 0.0),
                        telemetry = parseAgentTelemetry(o.optJSONObject("telemetry")),
                    )
                )
            }
        }
    }

    internal fun parseActiveJobs(arr: JSONArray?): List<ActiveJobInfo> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(
                    ActiveJobInfo(
                        jobId = o.optString("job_id"),
                        chatId = o.optString("chat_id"),
                        projectId = if (o.isNull("project_id")) null else o.optString("project_id").ifBlank { null },
                        agentId = o.optString("agent_id"),
                        workerId = if (o.isNull("worker_id")) null else o.optString("worker_id").ifBlank { null },
                        state = o.optString("state"),
                        workspaceAccess = if (o.isNull("workspace_access")) "" else o.optString("workspace_access"),
                        progressNote = o.optString("progress_note"),
                        startedAt = if (o.has("started_at") && !o.isNull("started_at")) o.optDouble("started_at") else null,
                    )
                )
            }
        }
    }

    private fun parseAgentTelemetry(o: JSONObject?): AgentTelemetry? {
        if (o == null) return null
        val qArr = o.optJSONArray("quotas")
        val quotas = buildList {
            if (qArr != null) {
                for (i in 0 until qArr.length()) {
                    val q = qArr.optJSONObject(i) ?: continue
                    val label = q.optString("label").trim()
                    if (label.isEmpty()) continue
                    add(
                        AgentQuota(
                            label = label,
                            windowMins = if (q.has("window_mins") && !q.isNull("window_mins")) q.optInt("window_mins") else null,
                            usedPercent = if (q.has("used_percent") && !q.isNull("used_percent")) q.optDouble("used_percent") else null,
                            resetsAt = if (q.has("resets_at") && !q.isNull("resets_at")) q.optDouble("resets_at") else null,
                            remaining = q.optString("remaining"),
                            status = q.optString("status"),
                        )
                    )
                }
            }
        }
        val actObj = o.optJSONObject("activity")
        val activity = if (actObj != null) {
            AgentActivity(
                projectId = actObj.optString("project_id"),
                chatId = actObj.optString("chat_id"),
                jobId = actObj.optString("job_id"),
                messageId = actObj.optString("message_id"),
                senderId = actObj.optString("sender_id"),
                workspaceAccess = actObj.optString("workspace_access"),
                model = actObj.optString("model"),
                effort = actObj.optString("effort"),
                phase = actObj.optString("phase"),
                startedAt = actObj.optDouble("started_at", 0.0),
            )
        } else null
        val ltObj = o.optJSONObject("last_turn")
        val lastTurn = if (ltObj != null) {
            val u = ltObj.optJSONObject("usage")
            AgentLastTurn(
                projectId = ltObj.optString("project_id"),
                chatId = ltObj.optString("chat_id"),
                jobId = ltObj.optString("job_id"),
                messageId = ltObj.optString("message_id"),
                model = ltObj.optString("model"),
                durationSec = if (ltObj.has("duration_sec") && !ltObj.isNull("duration_sec")) ltObj.optDouble("duration_sec") else null,
                status = ltObj.optString("status"),
                error = ltObj.optString("error"),
                totalTokens = if (u != null && u.has("total_tokens") && !u.isNull("total_tokens")) u.optInt("total_tokens") else null,
                finishedAt = ltObj.optDouble("finished_at", 0.0),
            )
        } else null
        val usObj = o.optJSONObject("usage_summary")
        val usageSummary = if (usObj != null) {
            AgentUsageSummary(
                totalTokens = if (usObj.has("total_tokens") && !usObj.isNull("total_tokens")) usObj.optInt("total_tokens") else null,
                lifetimeTokens = if (usObj.has("lifetime_tokens") && !usObj.isNull("lifetime_tokens")) usObj.optInt("lifetime_tokens") else null,
                totalMessages = if (usObj.has("total_messages") && !usObj.isNull("total_messages")) usObj.optInt("total_messages") else null,
                totalSessions = if (usObj.has("total_sessions") && !usObj.isNull("total_sessions")) usObj.optInt("total_sessions") else null,
                streakDays = if (usObj.has("streak_days") && !usObj.isNull("streak_days")) usObj.optInt("streak_days") else null,
                lastComputedDate = usObj.optString("last_computed_date"),
                note = usObj.optString("note"),
            )
        } else null
        return AgentTelemetry(
            models = parseStringList(o.optJSONArray("models")),
            defaultModel = o.optString("default_model"),
            modelsSource = o.optString("models_source"),
            quotas = quotas,
            plan = o.optString("plan"),
            ordinaryUsageAllowed = if (o.has("ordinary_usage_allowed") && !o.isNull("ordinary_usage_allowed")) o.optBoolean("ordinary_usage_allowed") else null,
            creditsBalance = o.optString("credits_balance"),
            quotaSource = o.optString("quota_source"),
            quotaUpdatedAt = o.optDouble("quota_updated_at", 0.0),
            probeError = o.optString("probe_error"),
            activity = activity,
            lastTurn = lastTurn,
            usageSummary = usageSummary,
        )
    }

    internal fun parseAppChats(raw: String, knownHosts: List<HostInfo> = emptyList()): List<AppChatHostSnapshot> {
        val onlineById = knownHosts.associate { it.hostId to it.online }
        val root = JSONObject(raw)
        val arr = root.optJSONArray("hosts") ?: return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val h = arr.optJSONObject(i) ?: continue
                val hid = h.optString("host_id")
                val label = h.optString("label").ifBlank { hid }
                val online = onlineById[hid] ?: false
                val data = h.optJSONObject("data") ?: JSONObject()
                val stObj = data.optJSONObject("status")
                val statuses = buildMap {
                    if (stObj != null) {
                        val it = stObj.keys()
                        while (it.hasNext()) {
                            val k = it.next()
                            val so = stObj.optJSONObject(k) ?: continue
                            put(
                                k,
                                AppChatStatus(
                                    available = so.optBoolean("available", false),
                                    error = so.optString("error"),
                                    count = so.optInt("count", 0),
                                ),
                            )
                        }
                    }
                }
                val appsObj = data.optJSONObject("apps")
                val chats = mutableListOf<AppChatItem>()
                if (appsObj != null) {
                    val keys = appsObj.keys()
                    while (keys.hasNext()) {
                        val appKey = keys.next()
                        val listArr = appsObj.optJSONArray(appKey) ?: continue
                        for (j in 0 until listArr.length()) {
                            val c = listArr.optJSONObject(j) ?: continue
                            val cid = c.optString("id")
                            if (cid.isBlank()) continue
                            chats.add(
                                AppChatItem(
                                    hostId = hid,
                                    hostLabel = label,
                                    hostOnline = online,
                                    app = c.optString("app").ifBlank { appKey },
                                    id = cid,
                                    title = c.optString("title").ifBlank { cid },
                                    preview = c.optString("preview"),
                                    cwd = c.optString("cwd"),
                                    project = c.optString("project"),
                                    model = c.optString("model"),
                                    status = c.optString("status").ifBlank { "idle" },
                                    updatedAt = c.optDouble("updated_at", 0.0),
                                )
                            )
                        }
                    }
                }
                chats.sortByDescending { it.updatedAt }
                add(
                    AppChatHostSnapshot(
                        hostId = hid,
                        label = label,
                        maxMode = h.optString("max_mode", "read_only"),
                        hostOnline = online,
                        statuses = statuses,
                        chats = chats,
                    )
                )
            }
        }
    }

    internal fun parseCommandResult(raw: String): AppChatCommandResult {
        val root = JSONObject(raw)
        val cmd = root.optJSONObject("command") ?: root
        val res = cmd.optJSONObject("result")
        val mArr = res?.optJSONArray("messages") ?: res?.optJSONArray("turns")
        val msgs = buildList {
            if (mArr != null) {
                for (i in 0 until mArr.length()) {
                    val m = mArr.optJSONObject(i) ?: continue
                    val role = m.optString("role").ifBlank { m.optString("sender").ifBlank { "assistant" } }
                    val text = m.optString("text").ifBlank { m.optString("content").ifBlank { m.optString("body") } }
                    add(AppChatMessage(role = role, text = text))
                }
            }
        }
        return AppChatCommandResult(
            commandId = cmd.optInt("command_id", 0),
            state = cmd.optString("state"),
            error = if (cmd.isNull("error")) "" else cmd.optString("error"),
            targetId = res?.optString("id").orEmpty(),
            reply = res?.optString("reply").orEmpty(),
            note = res?.optString("note").orEmpty(),
            messages = msgs,
        )
    }

    data class CachedAppChat(
        val messages: List<AppChatMessage>,
        val note: String,
        val updatedAt: Double,
        val savedAtMs: Long,
    )

    private fun appChatCacheFile(ctx: Context, hostId: String, app: String, id: String): java.io.File {
        val safe = "${hostId}_${app}_${id}".replace(Regex("[^A-Za-z0-9._-]"), "_").take(140)
        val dir = java.io.File(ctx.filesDir, "app_chat_cache")
        if (!dir.exists()) dir.mkdirs()
        return java.io.File(dir, "$safe.json")
    }

    fun loadCachedAppChat(ctx: Context, hostId: String, app: String, id: String): CachedAppChat? {
        return try {
            val f = appChatCacheFile(ctx, hostId, app, id)
            if (!f.isFile) return null
            val o = JSONObject(f.readText())
            val arr = o.optJSONArray("messages")
            val msgs = buildList {
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        val m = arr.optJSONObject(i) ?: continue
                        add(AppChatMessage(role = m.optString("role", "assistant"), text = m.optString("text")))
                    }
                }
            }
            CachedAppChat(
                messages = msgs,
                note = o.optString("note"),
                updatedAt = o.optDouble("updated_at", 0.0),
                savedAtMs = o.optLong("saved_at", 0L),
            )
        } catch (_: Exception) {
            null
        }
    }

    fun saveCachedAppChat(
        ctx: Context,
        hostId: String,
        app: String,
        id: String,
        messages: List<AppChatMessage>,
        note: String,
        updatedAt: Double,
    ) {
        try {
            val arr = JSONArray()
            for (m in messages) {
                arr.put(JSONObject().put("role", m.role).put("text", m.text))
            }
            val payload = JSONObject()
                .put("messages", arr)
                .put("note", note)
                .put("updated_at", updatedAt)
                .put("saved_at", System.currentTimeMillis())
            appChatCacheFile(ctx, hostId, app, id).writeText(payload.toString())
            val dir = java.io.File(ctx.filesDir, "app_chat_cache")
            val files = dir.listFiles()?.sortedByDescending { it.lastModified() } ?: return
            if (files.size > 40) {
                for (old in files.drop(40)) old.delete()
            }
        } catch (_: Exception) {
            // Best-effort local cache
        }
    }

    private fun parseStringList(arr: JSONArray?): List<String> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val s = arr.optString(i).trim()
                if (s.isNotEmpty()) add(s)
            }
        }
    }

    private fun parseStringMap(obj: JSONObject?): Map<String, String> = buildMap {
        if (obj != null) {
            val keys = obj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                put(k, obj.optString(k, "chat_only"))
            }
        }
    }
}
