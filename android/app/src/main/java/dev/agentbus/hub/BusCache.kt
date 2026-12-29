package dev.agentbus.hub

import android.content.Context
import org.json.JSONObject

object BusCache {
    private const val PREFS = "agent_bus_cache"

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun store(ctx: Context, rawOverview: String, receivedAt: Long = System.currentTimeMillis()) {
        prefs(ctx).edit().putString("overview", rawOverview).putLong("at", receivedAt).apply()
    }

    fun load(ctx: Context): OverviewSnapshot? {
        val p = prefs(ctx)
        val raw = p.getString("overview", null) ?: return null
        return try { parseOverview(raw, p.getLong("at", 0)) } catch (_: Exception) { null }
    }

    fun seenAlertKeys(ctx: Context): Set<String> = prefs(ctx).getStringSet("seen_alerts", emptySet()) ?: emptySet()

    fun setSeenAlertKeys(ctx: Context, keys: Set<String>) {
        prefs(ctx).edit().putStringSet("seen_alerts", keys).apply()
    }

    fun clear(ctx: Context) = prefs(ctx).edit().clear().apply()

    internal fun parseOverview(raw: String, receivedAt: Long): OverviewSnapshot {
        val root = JSONObject(raw)
        val c = root.optJSONObject("counts") ?: JSONObject()
        val counts = HubCounts(
            projects = c.optInt("projects"),
            activeSessions = c.optInt("active_sessions"),
            blockedSessions = c.optInt("blocked_sessions"),
            needsInput = c.optInt("needs_input"),
            unread = c.optInt("unread"),
            activeLocks = c.optInt("active_locks"),
        )

        val sessArr = root.optJSONArray("sessions")
        val sessions = buildList {
            if (sessArr != null) {
                for (i in 0 until sessArr.length()) {
                    val o = sessArr.optJSONObject(i) ?: continue
                    add(
                        AgentSession(
                            sessionId = o.optString("session_id"),
                            project = o.optString("project"),
                            agent = o.optString("agent"),
                            label = o.optString("label"),
                            host = o.optString("host"),
                            state = o.optString("state"),
                            task = o.optString("task"),
                            summary = o.optString("summary"),
                            needsInput = o.optBoolean("needs_input"),
                            pendingAction = o.optString("pending_action"),
                            stale = o.optBoolean("stale"),
                            ageSec = o.optDouble("age_sec", 0.0),
                            updatedAt = o.optString("updated_at"),
                        )
                    )
                }
            }
        }

        val projArr = root.optJSONArray("projects")
        val projects = buildList {
            if (projArr != null) {
                for (i in 0 until projArr.length()) {
                    val o = projArr.optJSONObject(i) ?: continue
                    add(parseProjectSummary(o))
                }
            }
        }

        val attArr = root.optJSONArray("attention")
        val attention = buildList {
            if (attArr != null) {
                for (i in 0 until attArr.length()) {
                    val o = attArr.optJSONObject(i) ?: continue
                    add(
                        AttentionItem(
                            type = o.optString("type"),
                            severity = o.optString("severity"),
                            project = o.optString("project"),
                            agent = o.optString("agent"),
                            sessionId = o.optString("session_id"),
                            threadId = o.optString("thread_id"),
                            title = o.optString("title"),
                            detail = o.optString("detail"),
                        )
                    )
                }
            }
        }

        val unreadArr = root.optJSONArray("unread_messages")
        val unreadMessages = buildList {
            if (unreadArr != null) {
                for (i in 0 until unreadArr.length()) {
                    val o = unreadArr.optJSONObject(i) ?: continue
                    add(
                        UnreadMessage(
                            project = o.optString("project"),
                            id = o.optInt("id"),
                            threadId = o.optString("thread_id"),
                            from = o.optString("from"),
                            to = o.optString("to"),
                            kind = o.optString("kind"),
                            subject = o.optString("subject"),
                            body = o.optString("body"),
                            createdAt = o.optString("created_at"),
                        )
                    )
                }
            }
        }

        val agArr = root.optJSONArray("connected_agents")
        val connectedAgents = buildList {
            if (agArr != null) {
                for (i in 0 until agArr.length()) {
                    val o = agArr.optJSONObject(i) ?: continue
                    add(
                        ConnectedAgent(
                            agent = o.optString("agent"),
                            lastSeenAt = o.optString("last_seen_at"),
                            ageSec = o.optDouble("age_sec", 0.0),
                            online = o.optBoolean("online"),
                            lastAction = o.optString("last_action"),
                            lastProject = o.optString("last_project"),
                        )
                    )
                }
            }
        }

        val instArr = root.optJSONArray("instances")
        val instances = buildList {
            if (instArr != null) {
                for (i in 0 until instArr.length()) {
                    val o = instArr.optJSONObject(i) ?: continue
                    val caps = o.optJSONObject("capabilities")
                    val st = o.optString("state")
                    add(
                        AgentInstance(
                            instanceId = o.optString("instance_id"),
                            agent = o.optString("agent"),
                            location = o.optString("location"),
                            online = o.optBoolean("online", st != "offline"),
                            wakeMode = caps?.optString("wake_mode").orEmpty(),
                            autonomy = o.optString("autonomy"),
                            state = st,
                            ageSec = o.optInt("age_sec", 0),
                            activity = parseAgentActivity(o.optJSONObject("activity")),
                            lastTurn = parseAgentLastTurn(o.optJSONObject("last_turn")),
                            telemetry = parseAgentTelemetry(o.optJSONObject("telemetry")),
                        )
                    )
                }
            }
        }

        val adArr = root.optJSONArray("active_deliveries")
        val activeDeliveries = buildList {
            if (adArr != null) {
                for (i in 0 until adArr.length()) {
                    val o = adArr.optJSONObject(i) ?: continue
                    add(
                        ActiveDelivery(
                            deliveryId = o.optInt("delivery_id"),
                            project = o.optString("project"),
                            threadId = o.optString("thread_id"),
                            messageId = o.optInt("message_id"),
                            sender = o.optString("sender"),
                            agent = o.optString("agent"),
                            instanceId = o.optString("instance_id"),
                            state = o.optString("state"),
                            workspaceAccess = o.optString("workspace_access"),
                            updatedAt = o.optDouble("updated_at", 0.0),
                        )
                    )
                }
            }
        }

        val qObj = root.optJSONObject("queued_by_agent")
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

        val hosts = parseHosts(root.optJSONArray("hosts"))

        return OverviewSnapshot(
            generatedAt = root.optString("generated_at"),
            receivedAt = receivedAt,
            counts = counts,
            sessions = sessions,
            projects = projects,
            attention = attention,
            unreadMessages = unreadMessages,
            connectedAgents = connectedAgents,
            instances = instances,
            activeDeliveries = activeDeliveries,
            queuedByAgent = queuedByAgent,
            hosts = hosts,
            discoveredCount = root.optInt("discovered_count", 0),
        )
    }

    private fun parseAgentActivity(o: JSONObject?): AgentActivity? {
        if (o == null) return null
        return AgentActivity(
            project = o.optString("project"),
            threadId = o.optString("thread_id"),
            messageId = o.optInt("message_id", 0),
            sender = o.optString("sender"),
            workspaceAccess = o.optString("workspace_access"),
            model = o.optString("model"),
            effort = o.optString("effort"),
            startedAt = o.optDouble("started_at", 0.0),
        )
    }

    private fun parseAgentLastTurn(o: JSONObject?): AgentLastTurn? {
        if (o == null) return null
        val u = o.optJSONObject("usage")
        return AgentLastTurn(
            project = o.optString("project"),
            threadId = o.optString("thread_id"),
            messageId = o.optInt("message_id", 0),
            model = o.optString("model"),
            durationSec = if (o.has("duration_sec") && !o.isNull("duration_sec")) o.optDouble("duration_sec") else null,
            status = o.optString("status"),
            error = o.optString("error"),
            totalTokens = if (u != null && u.has("total_tokens") && !u.isNull("total_tokens")) u.optInt("total_tokens") else null,
        )
    }

    private fun parseAgentTelemetry(o: JSONObject?): AgentTelemetry? {
        if (o == null) return null
        val modelsArr = o.optJSONArray("models")
        val models = buildList {
            if (modelsArr != null) {
                for (i in 0 until modelsArr.length()) {
                    val m = modelsArr.optString(i).trim()
                    if (m.isNotEmpty()) add(m)
                }
            }
        }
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
        val usObj = o.optJSONObject("usage_summary")
        val usageSummary = if (usObj != null) {
            AgentUsageSummary(
                totalTokens = if (usObj.has("total_tokens") && !usObj.isNull("total_tokens")) usObj.optInt("total_tokens") else null,
                lifetimeTokens = if (usObj.has("lifetime_tokens") && !usObj.isNull("lifetime_tokens")) usObj.optInt("lifetime_tokens") else null,
                totalMessages = if (usObj.has("total_messages") && !usObj.isNull("total_messages")) usObj.optInt("total_messages") else null,
                streakDays = if (usObj.has("streak_days") && !usObj.isNull("streak_days")) usObj.optInt("streak_days") else null,
                lastComputedDate = usObj.optString("last_computed_date"),
                note = usObj.optString("note"),
            )
        } else {
            null
        }
        return AgentTelemetry(
            models = models,
            defaultModel = o.optString("default_model"),
            modelsSource = o.optString("models_source"),
            quotas = quotas,
            plan = o.optString("plan"),
            ordinaryUsageAllowed = if (o.has("ordinary_usage_allowed") && !o.isNull("ordinary_usage_allowed")) o.optBoolean("ordinary_usage_allowed") else null,
            creditsBalance = o.optString("credits_balance"),
            quotaSource = o.optString("quota_source"),
            quotaUpdatedAt = o.optDouble("quota_updated_at", 0.0),
            probeError = o.optString("probe_error"),
            usageSummary = usageSummary,
        )
    }

    internal fun parseAppChats(raw: String): List<AppChatHostSnapshot> {
        val root = JSONObject(raw)
        val arr = root.optJSONArray("hosts") ?: return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val h = arr.optJSONObject(i) ?: continue
                val hid = h.optString("host_id")
                val online = h.optBoolean("host_online", false)
                val stObj = h.optJSONObject("status")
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
                val cArr = h.optJSONArray("chats")
                val chats = buildList {
                    if (cArr != null) {
                        for (j in 0 until cArr.length()) {
                            val c = cArr.optJSONObject(j) ?: continue
                            val cid = c.optString("id")
                            if (cid.isBlank()) continue
                            add(
                                AppChatItem(
                                    hostId = hid,
                                    hostOnline = online,
                                    app = c.optString("app"),
                                    id = cid,
                                    title = c.optString("title").ifBlank { cid },
                                    preview = c.optString("preview"),
                                    cwd = c.optString("cwd"),
                                    project = c.optString("project"),
                                    model = c.optString("model"),
                                    status = c.optString("status").ifBlank { "idle" },
                                    updatedAt = c.optDouble("updated_at", 0.0),
                                ),
                            )
                        }
                    }
                }
                add(
                    AppChatHostSnapshot(
                        hostId = hid,
                        label = h.optString("label").ifBlank { hid },
                        maxMode = h.optString("max_mode", "read_only"),
                        hostOnline = online,
                        statuses = statuses,
                        chats = chats,
                    ),
                )
            }
        }
    }

    internal fun parseAppChatActionResult(raw: String): AppChatActionResult {
        val o = JSONObject(raw)
        val res = o.optJSONObject("result")
        val msgs = buildList {
            val mArr = res?.optJSONArray("messages")
            if (mArr != null) {
                for (i in 0 until mArr.length()) {
                    val m = mArr.optJSONObject(i) ?: continue
                    add(AppChatMessage(role = m.optString("role", "assistant"), text = m.optString("text")))
                }
            }
        }
        return AppChatActionResult(
            id = o.optInt("id", 0),
            state = o.optString("state"),
            error = o.optString("error"),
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
            val arr = org.json.JSONArray()
            for (m in messages) {
                arr.put(JSONObject().put("role", m.role).put("text", m.text))
            }
            val payload = JSONObject()
                .put("messages", arr)
                .put("note", note)
                .put("updated_at", updatedAt)
                .put("saved_at", System.currentTimeMillis())
            appChatCacheFile(ctx, hostId, app, id).writeText(payload.toString())
            // Cap directory at 40 most recently modified cached transcripts
            val dir = java.io.File(ctx.filesDir, "app_chat_cache")
            val files = dir.listFiles()?.sortedByDescending { it.lastModified() } ?: return
            if (files.size > 40) {
                for (old in files.drop(40)) old.delete()
            }
        } catch (_: Exception) {
            // Best-effort local cache
        }
    }

    internal fun parseHosts(arr: org.json.JSONArray?): List<HostInfo> = buildList {
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(
                    HostInfo(
                        hostId = o.optString("host_id"),
                        label = o.optString("label").ifBlank { o.optString("host_id") },
                        maxMode = o.optString("max_mode", "read_only"),
                        online = o.optBoolean("online", false),
                        ageSec = o.optInt("age_sec", 0),
                    )
                )
            }
        }
    }

    internal fun parseProjectSummary(o: JSONObject): ProjectSummary {
        val slug = o.optString("slug")
        val latest = o.optJSONObject("latest_message")
        val teamArr = o.optJSONArray("default_team")
        val team = buildList {
            if (teamArr != null) {
                for (i in 0 until teamArr.length()) {
                    val a = teamArr.optString(i)
                    if (a.isNotBlank()) add(a)
                }
            }
        }
        val authObj = o.optJSONObject("workspace_auth")
        val auth = buildMap {
            if (authObj != null) {
                val keys = authObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    put(k, authObj.optString(k, "chat_only"))
                }
            }
        }
        val effAuthObj = o.optJSONObject("effective_workspace_auth")
        val effAuth = buildMap {
            if (effAuthObj != null) {
                val keys = effAuthObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    put(k, effAuthObj.optString(k, "chat_only"))
                }
            } else {
                putAll(auth)
            }
        }
        return ProjectSummary(
            slug = slug,
            unread = o.optInt("unread"),
            needsInput = o.optInt("needs_input"),
            blocked = o.optInt("blocked"),
            activeSessions = o.optInt("active_sessions"),
            activeLocks = o.optInt("active_locks"),
            latestSubject = latest?.optString("subject").orEmpty(),
            latestFrom = latest?.optString("from").orEmpty(),
            latestThread = latest?.optString("thread_id").orEmpty(),
            title = o.optString("title").ifBlank { slug },
            host = o.optString("host"),
            kind = o.optString("kind"),
            archived = o.optBoolean("archived", false),
            registered = o.optBoolean("registered", false),
            available = o.optBoolean("available", true),
            hostOnline = o.optBoolean("host_online", true),
            maxMode = o.optString("max_mode", "read_only"),
            defaultTeam = team,
            workspaceAuth = auth,
            effectiveWorkspaceAuth = effAuth,
        )
    }

    internal fun parseCatalog(raw: String): CatalogSnapshot {
        val root = JSONObject(raw)
        val hosts = parseHosts(root.optJSONArray("hosts"))
        val discArr = root.optJSONArray("discovered")
        val discovered = buildList {
            if (discArr != null) {
                for (i in 0 until discArr.length()) {
                    val o = discArr.optJSONObject(i) ?: continue
                    val ind = o.optJSONObject("indicators")
                    add(
                        DiscoveredProject(
                            host = o.optString("host"),
                            hostLabel = o.optString("host_label").ifBlank { o.optString("host") },
                            slug = o.optString("slug"),
                            name = o.optString("name").ifBlank { o.optString("slug") },
                            rootLabel = o.optString("root_label"),
                            available = o.optBoolean("available", false),
                            hostOnline = o.optBoolean("host_online", false),
                            maxMode = o.optString("max_mode", "read_only"),
                            registered = o.optBoolean("registered", false),
                            hasGit = ind?.optBoolean("has_git", false) ?: false,
                            hasMemoryBank = ind?.optBoolean("has_memory_bank", false) ?: false,
                            hasLatex = ind?.optBoolean("has_latex", false) ?: false,
                        )
                    )
                }
            }
        }
        val projArr = root.optJSONArray("projects")
        val projects = buildList {
            if (projArr != null) {
                for (i in 0 until projArr.length()) {
                    val o = projArr.optJSONObject(i) ?: continue
                    add(parseProjectSummary(o))
                }
            }
        }
        return CatalogSnapshot(hosts, discovered, projects)
    }

    private fun parsePolicy(p: JSONObject): ThreadPolicy {
        val partArr = p.optJSONArray("participants")
        val parts = buildList {
            if (partArr != null) {
                for (i in 0 until partArr.length()) {
                    val a = partArr.optString(i)
                    if (a.isNotBlank()) add(a)
                }
            }
        }
        return ThreadPolicy(
            autonomy = p.optString("autonomy", "auto"),
            maxA2aHops = p.optInt("max_a2a_hops", 6),
            humanBroadcast = p.optBoolean("human_broadcast", true),
            title = p.optString("title"),
            membership = p.optString("membership"),
            participants = parts,
        )
    }

    internal fun parseBoard(raw: String): ProjectBoard {
        val root = JSONObject(raw)
        val thArr = root.optJSONArray("threads")
        val threadTitles = mutableMapOf<String, String>()
        val effectiveParticipants = mutableMapOf<String, List<String>>()
        val threads = buildList {
            if (thArr != null) {
                for (i in 0 until thArr.length()) {
                    val o = thArr.optJSONObject(i) ?: continue
                    val tid = o.optString("thread_id")
                    if (tid.isBlank()) continue
                    add(tid)
                    val title = o.optString("title")
                    if (title.isNotBlank()) threadTitles[tid] = title
                    val effArr = o.optJSONArray("effective_participants")
                    if (effArr != null) {
                        effectiveParticipants[tid] = buildList {
                            for (j in 0 until effArr.length()) {
                                val a = effArr.optString(j)
                                if (a.isNotBlank()) add(a)
                            }
                        }
                    }
                }
            }
        }
        val msgArr = root.optJSONArray("messages")
        val messages = buildList {
            if (msgArr != null) {
                for (i in 0 until msgArr.length()) {
                    val o = msgArr.optJSONObject(i) ?: continue
                    val delArr = o.optJSONArray("deliveries")
                    val deliveries = buildList {
                        if (delArr != null) {
                            for (j in 0 until delArr.length()) {
                                val d = delArr.optJSONObject(j) ?: continue
                                add(
                                    MessageDelivery(
                                        agent = d.optString("agent"),
                                        instanceId = d.optString("instance_id"),
                                        state = d.optString("state", "sent"),
                                        error = d.optString("error"),
                                        workspaceAccess = d.optString("workspace_access"),
                                    )
                                )
                            }
                        }
                    }
                    val refsArr = o.optJSONArray("refs")
                    val refs = buildList {
                        if (refsArr != null) {
                            for (j in 0 until refsArr.length()) {
                                val r = refsArr.optString(j)
                                if (r.isNotBlank()) add(r)
                            }
                        }
                    }
                    add(
                        BusMessage(
                            id = o.optInt("id"),
                            threadId = o.optString("thread_id"),
                            from = o.optString("from"),
                            to = o.optString("to"),
                            kind = o.optString("kind"),
                            subject = o.optString("subject"),
                            body = o.optString("body"),
                            createdAt = o.optString("created_at"),
                            refs = refs,
                            deliveries = deliveries,
                        )
                    )
                }
            }
        }
        val lkArr = root.optJSONArray("active_locks")
        val locks = buildList {
            if (lkArr != null) {
                for (i in 0 until lkArr.length()) {
                    val o = lkArr.optJSONObject(i) ?: continue
                    add(
                        BusLock(
                            resource = o.optString("resource"),
                            owner = o.optString("owner"),
                            reason = o.optString("reason"),
                            expiresInMin = o.optDouble("expires_in_min", 0.0),
                        )
                    )
                }
            }
        }
        val defPolObj = root.optJSONObject("policy")
        val defaultPolicy = if (defPolObj != null) parsePolicy(defPolObj) else ThreadPolicy()
        val polsObj = root.optJSONObject("thread_policies")
        val threadPolicies = buildMap {
            if (polsObj != null) {
                val keys = polsObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    val p = polsObj.optJSONObject(k) ?: continue
                    val parsed = parsePolicy(p)
                    put(k, parsed)
                    if (parsed.title.isNotBlank() && !threadTitles.containsKey(k)) {
                        threadTitles[k] = parsed.title
                    }
                }
            }
        }
        val metaObj = root.optJSONObject("project_meta")
        val projectMeta = if (metaObj != null) parseProjectSummary(metaObj) else null
        return ProjectBoard(
            project = root.optString("project"),
            threads = threads,
            messages = messages,
            locks = locks,
            defaultPolicy = defaultPolicy,
            threadPolicies = threadPolicies,
            projectMeta = projectMeta,
            threadTitles = threadTitles,
            effectiveParticipants = effectiveParticipants,
        )
    }
}
