package dev.agenthub.hub

import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.os.Build
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.SecureRandom
import java.util.concurrent.Executors
import java.util.concurrent.Future

object AgentHubClient {
    private const val PREFS = "agent_hub_auth"
    private const val JOB_ID = 5831
    private const val USER_AGENT = "agent-hub-android/3.0"
    const val DEFAULT_SERVER_URL = "https://quantumofgravity.com/agent-hub"
    const val BACKGROUND_INTERVAL_MS = 15 * 60 * 1000L

    data class NotifyPrefs(
        val enabled: Boolean = true,
        val jobFailures: Boolean = true,
        val jobDeferred: Boolean = true,
        val unreadChats: Boolean = true,
    )

    data class State(
        val serverUrl: String?,
        val deviceId: String,
        val token: String?,
        val lastSyncAt: Long,
        val lastError: String?,
        val notifyEnabled: Boolean,
    )

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun state(ctx: Context): State {
        val p = prefs(ctx)
        return State(
            serverUrl = p.getString("server_url", null),
            deviceId = deviceId(ctx),
            token = p.getString("token", null),
            lastSyncAt = p.getLong("last_sync", 0),
            lastError = p.getString("last_error", null),
            notifyEnabled = p.getBoolean("notify_enabled", true),
        )
    }

    fun isPaired(ctx: Context) = !state(ctx).token.isNullOrBlank() && !state(ctx).serverUrl.isNullOrBlank()

    fun setNotifyEnabled(ctx: Context, enabled: Boolean) {
        prefs(ctx).edit().putBoolean("notify_enabled", enabled).apply()
    }

    fun notifyPrefs(ctx: Context): NotifyPrefs {
        val p = prefs(ctx)
        return NotifyPrefs(
            enabled = p.getBoolean("notify_enabled", true),
            jobFailures = p.getBoolean("notify_job_failures", true),
            jobDeferred = p.getBoolean("notify_job_deferred", true),
            unreadChats = p.getBoolean("notify_unread_chats", true),
        )
    }

    fun setNotifyPref(ctx: Context, key: String, value: Boolean) {
        prefs(ctx).edit().putBoolean(key, value).apply()
    }

    fun promptedNotifications(ctx: Context): Boolean = prefs(ctx).getBoolean("prompted_notifications", false)

    fun markPromptedNotifications(ctx: Context) {
        prefs(ctx).edit().putBoolean("prompted_notifications", true).apply()
    }

    private fun deviceId(ctx: Context): String {
        val p = prefs(ctx)
        p.getString("device_id", null)?.let { return it }
        val bytes = ByteArray(12).also { SecureRandom().nextBytes(it) }
        val id = "android-" + Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
        p.edit().putString("device_id", id).apply()
        return id
    }

    /** Preserves explicit scheme, port, and subpath (e.g. https://quantumofgravity.com/agent-hub). */
    fun normalizeServer(input: String): String? {
        var s = input.trim().trimEnd('/')
        if (s.isEmpty()) return null
        if (!s.startsWith("http://", true) && !s.startsWith("https://", true)) {
            s = (if (isLocalLike(s)) "http://" else "https://") + s
        }
        val url = try { URL(s) } catch (_: Exception) { return null }
        if (url.host.isNullOrBlank()) return null
        val port = if (url.port == -1 && url.protocol == "http" && isLocalLike(url.host)) 8766 else url.port
        val path = url.path.trimEnd('/')
        return "${url.protocol}://${url.host}${if (port == -1) "" else ":$port"}$path"
    }

    private fun isLocalLike(hostOrAddr: String): Boolean {
        val host = hostOrAddr.substringBefore('/').substringBefore(':').lowercase()
        if (host == "localhost" || host == "10.0.2.2") return true
        if (host.all { it.isDigit() || it == '.' }) return true
        return listOf(".local", ".lan", ".home", ".internal", ".ts.net").any { host.endsWith(it) }
    }

    internal fun extractApiError(status: Int, text: String): String {
        val trimmed = text.trim()
        val json = try { JSONObject(trimmed) } catch (_: Exception) { null }
        if (json != null) {
            val errObj = json.optJSONObject("error")
            if (errObj != null) {
                val base = errObj.optString("message").ifBlank { errObj.optString("code") }.ifBlank { "HTTP $status" }
                val hints = mutableListOf<String>()
                val sug = errObj.optJSONObject("suggestions")
                if (sug != null && sug.length() > 0) {
                    val keys = sug.keys()
                    while (keys.hasNext()) {
                        val k = keys.next()
                        hints.add("@$k → @${sug.optString(k)}")
                    }
                }
                val allowedArr = errObj.optJSONArray("allowed_recipients")
                if (allowedArr != null && allowedArr.length() > 0) {
                    val ids = mutableListOf<String>()
                    for (i in 0 until allowedArr.length()) {
                        val ao = allowedArr.optJSONObject(i) ?: continue
                        val aid = ao.optString("id")
                        if (aid.isNotBlank()) ids.add("@$aid")
                    }
                    if (ids.isNotEmpty()) hints.add("Allowed: ${ids.joinToString(", ")}")
                }
                return if (hints.isNotEmpty()) "$base (${hints.joinToString("; ")})" else base
            }
            val errStr = json.optString("error")
            if (errStr.isNotBlank()) return errStr
            val detail = json.optString("detail")
            if (detail.isNotBlank()) return detail
        }
        return if (trimmed.isNotBlank()) "HTTP $status: ${trimmed.take(140)}" else "HTTP $status"
    }

    private fun encodeSegment(seg: String): String =
        URLEncoder.encode(seg, "UTF-8").replace("+", "%20")

    private fun encodePath(resource: String): String =
        resource.split('/').joinToString("/") { encodeSegment(it) }

    fun pair(ctx: Context, serverInput: String, code: String): Result<String> {
        val server = normalizeServer(serverInput) ?: return Result.failure(IOException("Invalid server URL"))
        val body = JSONObject()
            .put("device_id", deviceId(ctx))
            .put("name", "${Build.MANUFACTURER.replaceFirstChar { it.uppercase() }} ${Build.MODEL}")
            .put("platform", "android")
            .put("version", "Android ${Build.VERSION.RELEASE} · app 3.0")
            .put("code", code.trim().uppercase().replace("-", "").replace(" ", ""))
        return try {
            val (status, text) = request("POST", "$server/api/v2/auth/devices/register", body.toString(), null)
            if (status !in 200..299) {
                Result.failure(IOException(extractApiError(status, text)))
            } else {
                val json = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
                val key = json.optString("token").ifBlank {
                    return Result.failure(IOException("No device token in reply"))
                }
                prefs(ctx).edit()
                    .putString("server_url", server)
                    .putString("token", key)
                    .remove("last_error")
                    .putLong("last_sync", 0)
                    .apply()
                scheduleBackgroundJob(ctx)
                Result.success(server)
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun unpair(ctx: Context) {
        prefs(ctx).edit().remove("server_url").remove("token").remove("last_error").remove("last_sync").apply()
        HubCache.clear(ctx)
        (ctx.getSystemService(Context.JOB_SCHEDULER_SERVICE) as JobScheduler).cancel(JOB_ID)
    }

    fun fetchSnapshot(ctx: Context): Result<HubSnapshot> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val pool = Executors.newFixedThreadPool(6)
        return try {
            fun submitGet(path: String): Future<Pair<Int, String>> =
                pool.submit<Pair<Int, String>> { request("GET", "$server$path", null, token) }

            val fOv = submitGet("/api/v2/overview")
            val fDir = submitGet("/api/v2/directory?include_inactive=true")
            val fProj = submitGet("/api/v2/projects?include_archived=true")
            val fHosts = submitGet("/api/v2/hosts")
            val fChats = submitGet("/api/v2/chats?limit=200")
            val fTel = submitGet("/api/v2/telemetry")

            val results = listOf(
                "overview" to fOv.get(),
                "directory" to fDir.get(),
                "projects" to fProj.get(),
                "hosts" to fHosts.get(),
                "chats" to fChats.get(),
                "telemetry" to fTel.get(),
            )
            for ((_, pair) in results) {
                if (pair.first == 401) {
                    val msg = "Device revoked or unauthorized. Pair again."
                    prefs(ctx).edit().putString("last_error", msg).apply()
                    return Result.failure(IOException(msg))
                }
            }
            val composite = JSONObject()
            for ((key, pair) in results) {
                if (pair.first !in 200..299) {
                    val msg = extractApiError(pair.first, pair.second)
                    prefs(ctx).edit().putString("last_error", msg).apply()
                    return Result.failure(IOException(msg))
                }
                composite.put(key, try { JSONObject(pair.second) } catch (_: Exception) { JSONObject() })
            }
            val raw = composite.toString()
            val now = System.currentTimeMillis()
            val snap = HubCache.parseSnapshot(raw, now)
            HubCache.store(ctx, raw, now)
            prefs(ctx).edit().putLong("last_sync", now).remove("last_error").apply()
            Result.success(snap)
        } catch (e: Exception) {
            val msg = "Can't reach hub: ${e.message}"
            prefs(ctx).edit().putString("last_error", msg).apply()
            Result.failure(IOException(msg, e))
        } finally {
            pool.shutdownNow()
        }
    }

    fun fetchChatFeed(ctx: Context, chatId: String): Result<ChatFeedData> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val encChat = encodeSegment(chatId)
        return try {
            val (cs, ct) = request("GET", "$server/api/v2/chats/$encChat", null, token)
            if (cs !in 200..299) return Result.failure(IOException(extractApiError(cs, ct)))
            val chat = HubCache.parseChatSummary(JSONObject(ct).getJSONObject("chat"))

            val (ms, mt) = request("GET", "$server/api/v2/chats/$encChat/messages?limit=250", null, token)
            if (ms !in 200..299) return Result.failure(IOException(extractApiError(ms, mt)))
            val messages = HubCache.parseMessages(JSONObject(mt).optJSONArray("messages"))

            val (js, jt) = request("GET", "$server/api/v2/jobs?chat_id=$encChat&limit=250", null, token)
            val jobs = if (js in 200..299) HubCache.parseJobs(JSONObject(jt).optJSONArray("jobs")) else emptyList()

            var project: ProjectSummary? = null
            var locks: List<HubLock> = emptyList()
            val pid = chat.projectId
            if (!pid.isNullOrBlank()) {
                val encProj = encodeSegment(pid)
                val (ps, pt) = request("GET", "$server/api/v2/projects/$encProj", null, token)
                if (ps in 200..299) {
                    val po = JSONObject(pt).optJSONObject("project")
                    if (po != null) project = HubCache.parseProjectSummary(po)
                }
                val (ls, lt) = request("GET", "$server/api/v2/projects/$encProj/locks", null, token)
                if (ls in 200..299) {
                    locks = HubCache.parseLocks(JSONObject(lt).optJSONArray("locks"))
                }
            }
            Result.success(ChatFeedData(chat = chat, project = project, messages = messages, jobs = jobs, locks = locks))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun markRead(ctx: Context, chatId: String, seq: Int): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val encChat = encodeSegment(chatId)
        val body = JSONObject().put("seq", seq.coerceAtLeast(0))
        return try {
            val (status, text) = request("POST", "$server/api/v2/chats/$encChat/read", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun postMessage(
        ctx: Context,
        chatId: String,
        to: String,
        kind: String,
        subject: String,
        bodyText: String,
        replyToMessageId: String? = null,
    ): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val encChat = encodeSegment(chatId)
        val body = JSONObject()
            .put("to", to)
            .put("kind", kind)
            .put("subject", subject)
            .put("body", bodyText)
        if (!replyToMessageId.isNullOrBlank()) body.put("reply_to_message_id", replyToMessageId)
        return try {
            val (status, text) = request("POST", "$server/api/v2/chats/$encChat/messages", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun cancelJob(ctx: Context, jobId: String, reason: String = "Cancelled from Android"): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val body = JSONObject().put("reason", reason)
        return try {
            val (status, text) = request("POST", "$server/api/v2/jobs/${encodeSegment(jobId)}/cancel", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun retryJob(ctx: Context, jobId: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("POST", "$server/api/v2/jobs/${encodeSegment(jobId)}/retry", "{}", token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun createChat(
        ctx: Context,
        projectId: String?,
        title: String,
        membershipMode: String,
        participants: List<String>? = null,
        autonomy: String = "auto",
    ): Result<ChatSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val body = JSONObject()
            .put("title", title)
            .put("membership_mode", membershipMode)
            .put("autonomy", autonomy)
        if (!projectId.isNullOrBlank()) body.put("project_id", projectId)
        if (participants != null) body.put("participants", JSONArray(participants))
        return try {
            val (status, text) = request("POST", "$server/api/v2/chats", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text)))
            else Result.success(HubCache.parseChatSummary(JSONObject(text).getJSONObject("chat")))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateChat(ctx: Context, chatId: String, patch: JSONObject): Result<ChatSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("PATCH", "$server/api/v2/chats/${encodeSegment(chatId)}", patch.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text)))
            else Result.success(HubCache.parseChatSummary(JSONObject(text).getJSONObject("chat")))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun deleteChat(ctx: Context, chatId: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("DELETE", "$server/api/v2/chats/${encodeSegment(chatId)}", null, token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun resetContext(ctx: Context, chatId: String, agentId: String? = null): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val body = JSONObject()
        if (!agentId.isNullOrBlank()) body.put("agent_id", agentId)
        return try {
            val (status, text) = request("POST", "$server/api/v2/chats/${encodeSegment(chatId)}/reset-context", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun registerProject(
        ctx: Context,
        kind: String,
        slug: String?,
        hostId: String?,
        title: String,
        defaultTeam: List<String>,
        workspaceAuth: Map<String, String>,
    ): Result<ProjectSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val body = JSONObject()
            .put("kind", kind)
            .put("title", title)
            .put("default_team", JSONArray(defaultTeam))
        if (!slug.isNullOrBlank()) body.put("slug", slug)
        if (!hostId.isNullOrBlank()) body.put("host_id", hostId)
        if (kind == "workspace") {
            val authObj = JSONObject()
            for ((k, v) in workspaceAuth) authObj.put(k, v)
            body.put("workspace_auth", authObj)
        }
        return try {
            val (status, text) = request("POST", "$server/api/v2/projects", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text)))
            else Result.success(HubCache.parseProjectSummary(JSONObject(text).getJSONObject("project")))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateProject(
        ctx: Context,
        projectId: String,
        title: String,
        archived: Boolean,
        defaultTeam: List<String>,
        workspaceAuth: Map<String, String>?,
    ): Result<ProjectSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val body = JSONObject()
            .put("title", title)
            .put("archived", archived)
            .put("default_team", JSONArray(defaultTeam))
        if (workspaceAuth != null) {
            val authObj = JSONObject()
            for ((k, v) in workspaceAuth) authObj.put(k, v)
            body.put("workspace_auth", authObj)
        }
        return try {
            val (status, text) = request("PATCH", "$server/api/v2/projects/${encodeSegment(projectId)}", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text)))
            else Result.success(HubCache.parseProjectSummary(JSONObject(text).getJSONObject("project")))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateProjectWorkspaceAuth(
        ctx: Context,
        projectId: String,
        workspaceAuth: Map<String, String>,
    ): Result<ProjectSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val authObj = JSONObject()
        for ((k, v) in workspaceAuth) authObj.put(k, v)
        val body = JSONObject().put("workspace_auth", authObj)
        return try {
            val (status, text) = request("PATCH", "$server/api/v2/projects/${encodeSegment(projectId)}", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text)))
            else Result.success(HubCache.parseProjectSummary(JSONObject(text).getJSONObject("project")))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun deleteProject(ctx: Context, projectId: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("DELETE", "$server/api/v2/projects/${encodeSegment(projectId)}", null, token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun forceUnlock(ctx: Context, projectId: String, resource: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val url = "$server/api/v2/projects/${encodeSegment(projectId)}/locks/${encodePath(resource)}?force=true"
        return try {
            val (status, text) = request("DELETE", url, null, token)
            if (status !in 200..299) Result.failure(IOException(extractApiError(status, text))) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun fetchAppChats(ctx: Context, knownHosts: List<HostInfo>): Result<List<AppChatHostSnapshot>> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("GET", "$server/api/v2/host/app-chats", null, token)
            if (status !in 200..299) return Result.failure(IOException(extractApiError(status, text)))
            Result.success(HubCache.parseAppChats(text, knownHosts))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun runHostCommand(
        ctx: Context,
        hostId: String,
        app: String,
        action: String,
        payload: JSONObject = JSONObject(),
        timeoutMs: Long = 60_000L,
    ): Result<AppChatCommandResult> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val body = JSONObject()
            .put("host_id", hostId)
            .put("app", app)
            .put("action", action)
            .put("payload", payload)
        return try {
            val (status, text) = request("POST", "$server/api/v2/host/commands", body.toString(), token, readTimeoutMs = 20_000)
            if (status !in 200..299) return Result.failure(IOException(extractApiError(status, text)))
            val cmdId = JSONObject(text).optJSONObject("command")?.optInt("command_id", 0) ?: 0
            if (cmdId <= 0) return Result.failure(IOException("Host command did not return command_id"))

            val deadline = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < deadline) {
                Thread.sleep(600L)
                val (ps, pt) = request("GET", "$server/api/v2/host/commands/$cmdId", null, token, readTimeoutMs = 15_000)
                if (ps !in 200..299) return Result.failure(IOException(extractApiError(ps, pt)))
                val res = HubCache.parseCommandResult(pt)
                if (res.state == "succeeded") return Result.success(res)
                if (res.state == "failed") return Result.failure(IOException(res.error.ifBlank { "Host command failed" }))
            }
            Result.failure(IOException("Timed out waiting for host response"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun scheduleBackgroundJob(ctx: Context) {
        try {
            val js = ctx.getSystemService(Context.JOB_SCHEDULER_SERVICE) as JobScheduler
            val job = JobInfo.Builder(JOB_ID, ComponentName(ctx, SyncJobService::class.java))
                .setPeriodic(BACKGROUND_INTERVAL_MS)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build()
            js.schedule(job)
        } catch (t: Throwable) {
            android.util.Log.w("AgentHub", "Failed to schedule background sync job", t)
        }
    }

    internal fun request(
        method: String,
        url: String,
        body: String?,
        bearer: String?,
        readTimeoutMs: Int = 12_000,
    ): Pair<Int, String> {
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = method
            conn.connectTimeout = 7_000
            conn.readTimeout = readTimeoutMs
            conn.setRequestProperty("User-Agent", USER_AGENT)
            conn.setRequestProperty("X-Agent-Hub", "1")
            if (bearer != null) conn.setRequestProperty("Authorization", "Bearer $bearer")
            if (body != null) {
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.outputStream.use { it.write(body.toByteArray()) }
            }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader()?.use { it.readText().take(512 * 1024) } ?: ""
            return status to text
        } finally {
            conn.disconnect()
        }
    }
}
