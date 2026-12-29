package dev.agentbus.hub

import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.os.Build
import android.util.Base64
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.SecureRandom

object AgentBusClient {
    private const val PREFS = "agent_bus_auth"
    private const val JOB_ID = 5821
    private const val USER_AGENT = "agent-bus-android/1.0"
    const val DEFAULT_SERVER_URL = "https://quantumofgravity.com/agent-bus"
    const val BACKGROUND_INTERVAL_MS = 15 * 60 * 1000L

    data class NotifyPrefs(
        val enabled: Boolean = true,
        val blocked: Boolean = true,
        val needsInput: Boolean = true,
        val questions: Boolean = true,
        val allUnread: Boolean = true,
        val stale: Boolean = true,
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
            blocked = p.getBoolean("notify_blocked", true),
            needsInput = p.getBoolean("notify_needs_input", true),
            questions = p.getBoolean("notify_questions", true),
            allUnread = p.getBoolean("notify_all_unread", true),
            stale = p.getBoolean("notify_stale", true),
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

    /** Preserves explicit scheme, port, and subpath (e.g. https://quantumofgravity.com/agent-bus-hub). */
    fun normalizeServer(input: String): String? {
        var s = input.trim().trimEnd('/')
        if (s.isEmpty()) return null
        if (!s.startsWith("http://", true) && !s.startsWith("https://", true)) {
            s = (if (isLocalLike(s)) "http://" else "https://") + s
        }
        val url = try { URL(s) } catch (_: Exception) { return null }
        if (url.host.isNullOrBlank()) return null
        val port = if (url.port == -1 && url.protocol == "http" && isLocalLike(url.host)) 8765 else url.port
        val path = url.path.trimEnd('/')
        return "${url.protocol}://${url.host}${if (port == -1) "" else ":$port"}$path"
    }

    private fun isLocalLike(hostOrAddr: String): Boolean {
        val host = hostOrAddr.substringBefore('/').substringBefore(':').lowercase()
        if (host == "localhost" || host == "10.0.2.2") return true
        if (host.all { it.isDigit() || it == '.' }) return true
        return listOf(".local", ".lan", ".home", ".internal", ".ts.net").any { host.endsWith(it) }
    }

    fun pair(ctx: Context, serverInput: String, code: String): Result<String> {
        val server = normalizeServer(serverInput) ?: return Result.failure(IOException("Invalid server URL"))
        val body = JSONObject()
            .put("id", deviceId(ctx))
            .put("name", "${Build.MANUFACTURER.replaceFirstChar { it.uppercase() }} ${Build.MODEL}")
            .put("platform", "android")
            .put("version", "Android ${Build.VERSION.RELEASE} · app 1.0")
            .put("pairCode", code.trim().uppercase().replace("-", "").replace(" ", ""))
        return try {
            val (status, text) = request("POST", "$server/api/devices/register", body.toString(), null)
            val json = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
            if (status != 200) {
                Result.failure(IOException(json.optString("error").ifBlank { "HTTP $status" }))
            } else {
                val key = json.optString("deviceKey").ifBlank {
                    return Result.failure(IOException("No device key in reply"))
                }
                val finalUrl = normalizeServer(json.optString("serverUrl").ifBlank { server }) ?: server
                prefs(ctx).edit()
                    .putString("server_url", finalUrl)
                    .putString("token", key)
                    .remove("last_error")
                    .putLong("last_sync", 0)
                    .apply()
                scheduleBackgroundJob(ctx)
                Result.success(finalUrl)
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun unpair(ctx: Context) {
        prefs(ctx).edit().remove("server_url").remove("token").remove("last_error").remove("last_sync").apply()
        BusCache.clear(ctx)
        (ctx.getSystemService(Context.JOB_SCHEDULER_SERVICE) as JobScheduler).cancel(JOB_ID)
    }

    fun fetchOverview(ctx: Context): Result<OverviewSnapshot> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("GET", "$server/api/overview", null, token)
            when (status) {
                200 -> {
                    val snap = BusCache.parseOverview(text, System.currentTimeMillis())
                    BusCache.store(ctx, text, snap.receivedAt)
                    prefs(ctx).edit().putLong("last_sync", snap.receivedAt).remove("last_error").apply()
                    Result.success(snap)
                }
                401 -> {
                    val msg = "Device revoked or unauthorized. Pair again."
                    prefs(ctx).edit().putString("last_error", msg).apply()
                    Result.failure(IOException(msg))
                }
                else -> {
                    val msg = "HTTP $status: ${text.take(100)}"
                    prefs(ctx).edit().putString("last_error", msg).apply()
                    Result.failure(IOException(msg))
                }
            }
        } catch (e: Exception) {
            val msg = "Can't reach hub: ${e.message}"
            prefs(ctx).edit().putString("last_error", msg).apply()
            Result.failure(e)
        }
    }

    fun fetchBoard(ctx: Context, project: String): Result<ProjectBoard> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val slug = URLEncoder.encode(project, "UTF-8")
        return try {
            val (status, text) = request("GET", "$server/api/projects/$slug/board", null, token)
            if (status != 200) return Result.failure(IOException("HTTP $status: ${text.take(100)}"))
            Result.success(BusCache.parseBoard(text))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun controlSession(ctx: Context, project: String, sessionId: String, action: String, note: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val slug = URLEncoder.encode(project, "UTF-8")
        val sid = URLEncoder.encode(sessionId, "UTF-8")
        val body = JSONObject().put("agent", "deepak").put("action", action).put("note", note)
        return try {
            val (status, text) = request("POST", "$server/api/projects/$slug/sessions/$sid/control", body.toString(), token)
            if (status != 200) Result.failure(IOException("HTTP $status: ${text.take(100)}")) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun postMessage(ctx: Context, project: String, to: String, threadId: String, kind: String, subject: String, bodyText: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val slug = URLEncoder.encode(project, "UTF-8")
        val body = JSONObject()
            .put("agent", "deepak")
            .put("to", to)
            .put("thread_id", threadId)
            .put("kind", kind)
            .put("subject", subject)
            .put("body", bodyText)
        return try {
            val (status, text) = request("POST", "$server/api/projects/$slug/messages", body.toString(), token)
            if (status != 200) Result.failure(IOException("HTTP $status: ${text.take(100)}")) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun fetchCatalog(ctx: Context): Result<CatalogSnapshot> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("GET", "$server/api/catalog", null, token)
            if (status != 200) return Result.failure(IOException("HTTP $status: ${text.take(100)}"))
            Result.success(BusCache.parseCatalog(text))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun registerProject(
        ctx: Context,
        kind: String,
        slug: String?,
        host: String?,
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
            .put("default_team", org.json.JSONArray(defaultTeam))
        if (!slug.isNullOrBlank()) body.put("slug", slug)
        if (!host.isNullOrBlank()) body.put("host", host)
        if (kind == "workspace") {
            val authObj = JSONObject()
            for ((k, v) in workspaceAuth) authObj.put(k, v)
            body.put("workspace_auth", authObj)
        }
        return try {
            val (status, text) = request("POST", "$server/api/projects/register", body.toString(), token)
            val json = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
            if (status !in 200..299) {
                Result.failure(IOException(json.optString("error").ifBlank { "HTTP $status" }))
            } else {
                Result.success(BusCache.parseProjectSummary(json))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateProject(
        ctx: Context,
        slug: String,
        title: String,
        archived: Boolean,
        defaultTeam: List<String>,
        workspaceAuth: Map<String, String>?,
    ): Result<ProjectSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val enc = URLEncoder.encode(slug, "UTF-8")
        val body = JSONObject()
            .put("title", title)
            .put("archived", archived)
            .put("default_team", org.json.JSONArray(defaultTeam))
        if (workspaceAuth != null) {
            val authObj = JSONObject()
            for ((k, v) in workspaceAuth) authObj.put(k, v)
            body.put("workspace_auth", authObj)
        }
        return try {
            val (status, text) = request("PATCH", "$server/api/projects/$enc", body.toString(), token)
            val json = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
            if (status !in 200..299) {
                Result.failure(IOException(json.optString("error").ifBlank { "HTTP $status" }))
            } else {
                Result.success(BusCache.parseProjectSummary(json))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateProjectWorkspaceAuth(
        ctx: Context,
        slug: String,
        workspaceAuth: Map<String, String>,
    ): Result<ProjectSummary> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val enc = URLEncoder.encode(slug, "UTF-8")
        val authObj = JSONObject()
        for ((k, v) in workspaceAuth) authObj.put(k, v)
        val body = JSONObject().put("workspace_auth", authObj)
        return try {
            val (status, text) = request("PATCH", "$server/api/projects/$enc", body.toString(), token)
            val json = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
            if (status !in 200..299) {
                Result.failure(IOException(json.optString("error").ifBlank { "HTTP $status" }))
            } else {
                Result.success(BusCache.parseProjectSummary(json))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun unregisterProject(ctx: Context, slug: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val enc = URLEncoder.encode(slug, "UTF-8")
        return try {
            val (status, text) = request("DELETE", "$server/api/projects/$enc", null, token)
            if (status !in 200..299) Result.failure(IOException("HTTP $status: ${text.take(100)}")) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun createThread(
        ctx: Context,
        project: String,
        title: String,
        membership: String,
        participants: List<String>? = null,
        autonomy: String = "auto",
    ): Result<String> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val enc = URLEncoder.encode(project, "UTF-8")
        val body = JSONObject()
            .put("title", title)
            .put("membership", membership)
            .put("autonomy", autonomy)
        if (participants != null) body.put("participants", org.json.JSONArray(participants))
        return try {
            val (status, text) = request("POST", "$server/api/projects/$enc/threads", body.toString(), token)
            val json = try { JSONObject(text) } catch (_: Exception) { JSONObject() }
            if (status !in 200..299) {
                Result.failure(IOException(json.optString("error").ifBlank { "HTTP $status" }))
            } else {
                Result.success(json.optString("thread_id"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateThreadPolicy(
        ctx: Context,
        project: String,
        threadId: String,
        autonomy: String,
        maxA2aHops: Int,
        humanBroadcast: Boolean,
        title: String? = null,
        membership: String? = null,
        participants: List<String>? = null,
    ): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val slug = URLEncoder.encode(project, "UTF-8")
        val tid = URLEncoder.encode(threadId, "UTF-8")
        val body = JSONObject()
            .put("autonomy", autonomy)
            .put("max_a2a_hops", maxA2aHops.coerceIn(1, 50))
            .put("human_broadcast", humanBroadcast)
        if (title != null) body.put("title", title)
        if (!membership.isNullOrBlank()) body.put("membership", membership)
        if (participants != null) body.put("participants", org.json.JSONArray(participants))
        return try {
            val (status, text) = request("PATCH", "$server/api/projects/$slug/threads/$tid/policy", body.toString(), token)
            if (status !in 200..299) Result.failure(IOException("HTTP $status: ${text.take(100)}")) else Result.success(Unit)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun fetchAppChats(ctx: Context): Result<List<AppChatHostSnapshot>> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        return try {
            val (status, text) = request("GET", "$server/api/app-chats", null, token)
            if (status != 200) return Result.failure(IOException("HTTP $status: ${text.take(120)}"))
            Result.success(BusCache.parseAppChats(text))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun appChatAction(
        ctx: Context,
        hostId: String,
        body: JSONObject,
    ): Result<AppChatActionResult> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val encHost = URLEncoder.encode(hostId, "UTF-8")
        return try {
            val (status, text) = request(
                "POST",
                "$server/api/hosts/$encHost/app-chats/action",
                body.toString(),
                token,
                readTimeoutMs = 60_000,
            )
            if (status in 200..299 || status == 502) {
                val parsed = BusCache.parseAppChatActionResult(text)
                if (status == 502 && parsed.error.isNotBlank()) {
                    Result.failure(IOException(parsed.error))
                } else {
                    Result.success(parsed)
                }
            } else {
                Result.failure(IOException("HTTP $status: ${text.take(120)}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun forceUnlock(ctx: Context, project: String, resource: String): Result<Unit> {
        val st = state(ctx)
        val server = st.serverUrl ?: return Result.failure(IOException("Not paired"))
        val token = st.token ?: return Result.failure(IOException("Not paired"))
        val slug = URLEncoder.encode(project, "UTF-8")
        val body = JSONObject().put("agent", "deepak").put("resource", resource).put("force", true)
        return try {
            val (status, text) = request("POST", "$server/api/projects/$slug/unlock", body.toString(), token)
            if (status != 200) Result.failure(IOException("HTTP $status: ${text.take(100)}")) else Result.success(Unit)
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
            android.util.Log.w("AgentBus", "Failed to schedule background sync job", t)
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
            conn.setRequestProperty("X-Agent-Bus-Hub", "1")
            if (bearer != null) conn.setRequestProperty("Authorization", "Bearer $bearer")
            if (body != null) {
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.outputStream.use { it.write(body.toByteArray()) }
            }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader()?.use { it.readText().take(256 * 1024) } ?: ""
            return status to text
        } finally {
            conn.disconnect()
        }
    }
}
