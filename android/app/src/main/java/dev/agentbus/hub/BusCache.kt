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
                    val latest = o.optJSONObject("latest_message")
                    add(
                        ProjectSummary(
                            slug = o.optString("slug"),
                            unread = o.optInt("unread"),
                            needsInput = o.optInt("needs_input"),
                            blocked = o.optInt("blocked"),
                            activeSessions = o.optInt("active_sessions"),
                            activeLocks = o.optInt("active_locks"),
                            latestSubject = latest?.optString("subject").orEmpty(),
                            latestFrom = latest?.optString("from").orEmpty(),
                            latestThread = latest?.optString("thread_id").orEmpty(),
                        )
                    )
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
                        )
                    )
                }
            }
        }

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
        )
    }

    internal fun parseBoard(raw: String): ProjectBoard {
        val root = JSONObject(raw)
        val thArr = root.optJSONArray("threads")
        val threads = buildList {
            if (thArr != null) {
                for (i in 0 until thArr.length()) {
                    val o = thArr.optJSONObject(i) ?: continue
                    add(o.optString("thread_id"))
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
        val defaultPolicy = if (defPolObj != null) {
            ThreadPolicy(
                autonomy = defPolObj.optString("autonomy", "auto"),
                maxA2aHops = defPolObj.optInt("max_a2a_hops", 6),
                humanBroadcast = defPolObj.optBoolean("human_broadcast", true),
            )
        } else ThreadPolicy()
        val polsObj = root.optJSONObject("thread_policies")
        val threadPolicies = buildMap {
            if (polsObj != null) {
                val keys = polsObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    val p = polsObj.optJSONObject(k) ?: continue
                    put(
                        k,
                        ThreadPolicy(
                            autonomy = p.optString("autonomy", "auto"),
                            maxA2aHops = p.optInt("max_a2a_hops", 6),
                            humanBroadcast = p.optBoolean("human_broadcast", true),
                        ),
                    )
                }
            }
        }
        return ProjectBoard(root.optString("project"), threads, messages, locks, defaultPolicy, threadPolicies)
    }
}
