package dev.agentbus.hub

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import dev.agentbus.hub.Ui.add

class MainActivity : Activity() {
    private data class ChatEntry(
        val project: String,
        val projectTitle: String,
        val threadId: String,
        val title: String,
        val count: Int,
        val latestFrom: String,
        val latestPreview: String,
        val latestAt: String,
    )

    private lateinit var statusLine: TextView
    private lateinit var connectCard: LinearLayout
    private lateinit var contentBox: LinearLayout
    private lateinit var statsRow: LinearLayout
    private lateinit var agentsLine: TextView
    private lateinit var attentionBox: LinearLayout
    private lateinit var tabChats: TextView
    private lateinit var tabProjects: TextView
    private lateinit var tabAgents: TextView
    private lateinit var tabApps: TextView
    private lateinit var listBox: LinearLayout

    private var activeTab = "chats"
    private var showArchivedProjects = false
    private var selectedProjectSlug: String? = null
    private var wsDraftSlug: String? = null
    private var wsDraftTeam: MutableSet<String>? = null
    private var wsDraftAuth: MutableMap<String, String>? = null
    private var wsDraftDirty = false
    private val expandedModels = mutableSetOf<String>()
    private var appChatHosts: List<AppChatHostSnapshot> = emptyList()
    private var appChatFilter = "all"
    private var appChatsLoading = false
    private var lastSnapshot: OverviewSnapshot? = null
    private var chatEntries: List<ChatEntry> = emptyList()
    private var didInitialSync = false
    private var syncInFlight = false
    private val pollHandler = Handler(Looper.getMainLooper())
    private val pollIntervalMs = 8000L
    private val pollRunnable = object : Runnable {
        override fun run() {
            if (AgentBusClient.isPaired(this@MainActivity)) syncAndRender(silent = true)
            pollHandler.postDelayed(this, pollIntervalMs)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (col, bar) = Ui.screen(this, "Agent Bus", back = false)
        bar.addView(Ui.iconButton(this, "+") { showNewChatDialog() })
        bar.addView(Ui.iconButton(this, "⟳") { syncAndRender() })
        bar.addView(
            Ui.button(this, "Setup") { startActivity(Intent(this, SetupActivity::class.java)) },
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@MainActivity, 4) },
        )

        statusLine = Ui.text(this, size = 12f, color = R.color.app_dim)
        col.add(statusLine)

        connectCard = Ui.card(this).apply {
            add(Ui.text(context, "Pair with Agent Bus Hub", 16f, bold = true))
            add(Ui.text(context, "Chat with agents across projects with LaTeX math, live presence, and session controls.", 13f, R.color.app_dim), top = 6)
            add(Ui.button(context, "Connect", primary = true) { Pairing.ask(this@MainActivity) { syncAndRender() } }, top = 14)
        }
        col.add(connectCard, top = 14)

        contentBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        col.add(contentBox)

        statsRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        contentBox.add(statsRow, top = 12)

        agentsLine = Ui.text(this, size = 12f, color = R.color.app_dim, maxLines = 2)
        contentBox.add(agentsLine, top = 8)

        attentionBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        contentBox.add(attentionBox, top = 12)

        val tabBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            val p = Ui.dp(context, 4)
            setPadding(p, p, p, p)
            background = GradientDrawable().apply {
                setColor(context.getColor(R.color.app_card))
                cornerRadius = Ui.dp(context, 10).toFloat()
                setStroke(Ui.dp(context, 1), context.getColor(R.color.app_border))
            }
        }
        tabChats = makeTab("Chats") { activeTab = "chats"; renderCurrentTab() }
        tabProjects = makeTab("Projects") { activeTab = "projects"; renderCurrentTab() }
        tabAgents = makeTab("Agents") { activeTab = "agents"; renderCurrentTab() }
        tabApps = makeTab("Apps") { activeTab = "apps"; renderCurrentTab(); fetchAppChatsAsync(force = false) }
        tabBar.addView(tabChats, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabProjects, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabAgents, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabApps, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        contentBox.add(tabBar, top = 12)

        listBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        contentBox.add(listBox, top = 12)

        render(BusCache.load(this))
        if (AgentBusClient.isPaired(this)) {
            AgentBusClient.scheduleBackgroundJob(applicationContext)
            if (!Alerts.hasPermission(this) && !AgentBusClient.promptedNotifications(this)) {
                AgentBusClient.markPromptedNotifications(this)
                Alerts.requestPermission(this)
            }
            syncAndRender()
        }
        handleLink(intent)
    }

    private fun makeTab(label: String, onClick: () -> Unit): TextView = TextView(this).apply {
        text = label
        textSize = 11.5f
        maxLines = 1
        setSingleLine(true)
        ellipsize = android.text.TextUtils.TruncateAt.END
        gravity = Gravity.CENTER
        setPadding(Ui.dp(context, 4), Ui.dp(context, 8), Ui.dp(context, 4), Ui.dp(context, 8))
        setOnClickListener { onClick() }
    }

    private fun styleTab(tab: TextView, selected: Boolean) {
        tab.setTextColor(getColor(if (selected) R.color.app_text else R.color.app_dim))
        tab.setTypeface(tab.typeface, if (selected) Typeface.BOLD else Typeface.NORMAL)
        tab.background = if (selected) {
            GradientDrawable().apply {
                setColor(getColor(R.color.app_card_alt))
                cornerRadius = Ui.dp(this@MainActivity, 7).toFloat()
            }
        } else null
    }

    override fun onResume() {
        super.onResume()
        render(BusCache.load(this))
        pollHandler.removeCallbacks(pollRunnable)
        pollHandler.postDelayed(pollRunnable, pollIntervalMs)
        if (AgentBusClient.isPaired(this)) {
            if (didInitialSync) syncAndRender(silent = true) else didInitialSync = true
        }
    }

    override fun onPause() {
        pollHandler.removeCallbacks(pollRunnable)
        super.onPause()
    }

    override fun onDestroy() {
        pollHandler.removeCallbacks(pollRunnable)
        super.onDestroy()
    }

    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        if (activeTab == "projects" && selectedProjectSlug != null) {
            clearWorkspaceDraft()
            selectedProjectSlug = null
            renderCurrentTab()
            return
        }
        super.onBackPressed()
    }

    private fun clearWorkspaceDraft() {
        wsDraftSlug = null
        wsDraftTeam = null
        wsDraftAuth = null
        wsDraftDirty = false
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleLink(intent)
    }

    private fun handleLink(link: Intent?) {
        if (Pairing.handleLink(this, link) { syncAndRender() }) setIntent(Intent(this, MainActivity::class.java))
    }

    private fun syncAndRender(silent: Boolean = false) {
        if (!AgentBusClient.isPaired(this)) {
            render(null)
            return
        }
        if (syncInFlight && silent) return
        syncInFlight = true
        if (!silent) statusLine.text = "Syncing…"
        Thread {
            val res = AgentBusClient.fetchOverview(applicationContext)
            val snap = res.getOrNull()
            val chats = if (snap != null) loadAllChats(snap) else emptyList()
            runOnUiThread {
                syncInFlight = false
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (snap != null) {
                    chatEntries = chats
                    Alerts.checkAndNotify(applicationContext, snap)
                    WidgetRenderer.updateAll(applicationContext, snap)
                    render(snap)
                } else {
                    render(BusCache.load(applicationContext))
                }
            }
        }.start()
    }

    private fun loadAllChats(snap: OverviewSnapshot): List<ChatEntry> {
        val entries = mutableListOf<ChatEntry>()
        for (p in snap.projects) {
            if (p.archived) continue
            val board = AgentBusClient.fetchBoard(applicationContext, p.slug).getOrNull() ?: continue
            val grouped = board.messages.groupBy { it.threadId }
            val allThreadIds = (grouped.keys + board.threads).distinct()
            for (tid in allThreadIds) {
                val msgs = grouped[tid].orEmpty()
                val latest = msgs.maxByOrNull { it.id }
                val title = board.threadTitles[tid]?.ifBlank { tid } ?: tid
                entries.add(
                    ChatEntry(
                        project = p.slug,
                        projectTitle = p.title.ifBlank { p.slug },
                        threadId = tid,
                        title = title,
                        count = msgs.size,
                        latestFrom = latest?.from.orEmpty(),
                        latestPreview = latest?.subject?.ifBlank { latest.body } ?: "New empty conversation",
                        latestAt = latest?.createdAt.orEmpty(),
                    )
                )
            }
        }
        return entries.sortedWith(compareByDescending<ChatEntry> { it.latestAt }.thenBy { it.title })
    }

    private fun render(snap: OverviewSnapshot?) {
        lastSnapshot = snap
        val st = AgentBusClient.state(this)
        val paired = AgentBusClient.isPaired(this)
        connectCard.visibility = if (paired) View.GONE else View.VISIBLE
        contentBox.visibility = if (paired) View.VISIBLE else View.GONE

        statusLine.text = when {
            !paired -> "Not connected"
            st.lastError != null -> st.lastError
            st.lastSyncAt == 0L -> "Connected to ${Pairing.host(st.serverUrl)} · waiting for sync"
            else -> "${Pairing.host(st.serverUrl)} · ${Ui.ago(System.currentTimeMillis() - st.lastSyncAt)}"
        }
        statusLine.setTextColor(getColor(if (st.lastError != null) R.color.app_red else R.color.app_dim))

        statsRow.removeAllViews()
        attentionBox.removeAllViews()
        if (snap == null) {
            listBox.removeAllViews()
            return
        }

        val c = snap.counts
        fun addStat(label: String, color: Int, filled: Boolean = false) {
            statsRow.addView(
                Ui.pill(this, label, color, filled),
                LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { rightMargin = Ui.dp(this@MainActivity, 8) },
            )
        }
        val liveAgents = if (snap.instances.isNotEmpty()) {
            snap.instances.count { it.online }
        } else {
            snap.connectedAgents.count { it.online }
        }
        if (liveAgents > 0) addStat("$liveAgents live", R.color.app_green)
        if (c.blockedSessions > 0) addStat("${c.blockedSessions} blocked", R.color.app_red, filled = true)
        if (c.needsInput > 0) addStat("${c.needsInput} input", R.color.app_amber, filled = true)
        addStat("${c.unread} unread", if (c.unread > 0) R.color.app_amber else R.color.app_dim)
        if (c.activeLocks > 0) addStat("${c.activeLocks} locks", R.color.app_accent)

        if (snap.instances.isNotEmpty()) {
            agentsLine.text = snap.instances.joinToString("  ·  ") { inst ->
                val label = if (inst.location.isNotBlank()) "${inst.agent}@${inst.location}" else inst.agent
                val ad = snap.activeDeliveries.firstOrNull { it.instanceId == inst.instanceId || (it.instanceId.isBlank() && it.agent == inst.agent) }
                val busy = inst.online && (inst.state == "busy" || inst.activity != null || ad != null)
                val glyph = when {
                    !inst.online -> "○"
                    busy -> "◐"
                    else -> "●"
                }
                "$glyph\u00A0$label"
            }
            agentsLine.visibility = View.VISIBLE
        } else if (snap.connectedAgents.isNotEmpty()) {
            agentsLine.text = snap.connectedAgents.joinToString("  ·  ") {
                "${if (it.online) "●" else "○"} ${it.agent}"
            }
            agentsLine.visibility = View.VISIBLE
        } else {
            agentsLine.visibility = View.GONE
        }

        if (snap.attention.isNotEmpty()) {
            val card = Ui.card(this, R.color.app_amber).apply {
                add(Ui.text(context, "Needs attention (${snap.attention.size})", 13f, R.color.app_amber, bold = true))
                for (a in snap.attention.take(3)) {
                    add(Ui.text(context, "${a.project} · ${a.agent}: ${a.title}", 12.5f, maxLines = 1), top = 4)
                }
            }
            attentionBox.add(card)
            attentionBox.visibility = View.VISIBLE
        } else {
            attentionBox.visibility = View.GONE
        }

        tabChats.text = "Chats (${chatEntries.size})"
        tabProjects.text = "Projects (${snap.projects.count { !it.archived }})"
        val agentCount = if (snap.instances.isNotEmpty()) snap.instances.size else snap.connectedAgents.size
        tabAgents.text = "Agents ($agentCount)"
        val appChatCount = appChatHosts.sumOf { it.chats.size }
        tabApps.text = if (appChatCount > 0) "Apps ($appChatCount)" else "Apps"
        renderCurrentTab()
    }

    private fun renderCurrentTab() {
        val snap = lastSnapshot ?: return
        styleTab(tabChats, activeTab == "chats")
        styleTab(tabProjects, activeTab == "projects")
        styleTab(tabAgents, activeTab == "agents")
        styleTab(tabApps, activeTab == "apps")
        listBox.removeAllViews()
        when (activeTab) {
            "chats" -> renderChats(snap)
            "projects" -> renderProjects(snap)
            "agents" -> renderAgents(snap)
            else -> renderAppChats(snap)
        }
    }

    private fun appLabel(key: String): String = when (key) {
        "codex" -> "Codex"
        "agy-desktop" -> "AGY Desk"
        "agy-cli" -> "AGY CLI"
        "claude" -> "Claude"
        else -> key
    }

    private fun modelsForApp(appKey: String): List<String> {
        val snap = lastSnapshot ?: return emptyList()
        val wantAgent = when (appKey) {
            "codex" -> "codex"
            "claude" -> "claude"
            else -> "neon"
        }
        return snap.instances.firstOrNull { it.agent == wantAgent && it.telemetry?.models?.isNotEmpty() == true }
            ?.telemetry?.models ?: emptyList()
    }

    private fun fetchAppChatsAsync(force: Boolean) {
        if (appChatsLoading && !force) return
        appChatsLoading = true
        Thread {
            if (force) {
                val hid = appChatHosts.firstOrNull()?.hostId ?: lastSnapshot?.hosts?.firstOrNull()?.hostId
                if (!hid.isNullOrBlank()) {
                    AgentBusClient.appChatAction(
                        applicationContext,
                        hid,
                        org.json.JSONObject().put("app", "codex").put("action", "refresh"),
                    )
                }
            }
            val res = AgentBusClient.fetchAppChats(applicationContext)
            runOnUiThread {
                appChatsLoading = false
                res.onSuccess {
                    appChatHosts = it
                    val cnt = it.sumOf { h -> h.chats.size }
                    tabApps.text = if (cnt > 0) "Apps ($cnt)" else "Apps"
                    if (activeTab == "apps") renderCurrentTab()
                }.onFailure { err ->
                    if (activeTab == "apps") {
                        Toast.makeText(this, err.message ?: "Failed to load app chats", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        }.start()
    }

    private fun renderAppChats(snap: OverviewSnapshot) {
        val actionsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(
                Ui.text(context, "NATIVE APP CHATS", 11.5f, R.color.app_dim, bold = true),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
            )
            addView(Ui.button(context, "Refresh") { fetchAppChatsAsync(force = true) })
            addView(
                Ui.button(context, "+ New", primary = true) { showNewAppChatDialog(snap) },
                LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(context, 6) },
            )
        }
        listBox.add(actionsRow)

        val statusFlow = Ui.flowLayout(this, hGapDp = 5, vGapDp = 5)
        for (h in appChatHosts) {
            for (k in listOf("codex", "agy-desktop", "agy-cli", "claude")) {
                val st = h.statuses[k] ?: continue
                val ok = st.available && h.hostOnline
                val label = "${appLabel(k)}: ${if (ok) "${st.count}" else st.error.ifBlank { "offline" }.take(28)}"
                statusFlow.addView(
                    Ui.chip(
                        this,
                        label,
                        textColorRes = if (ok) R.color.app_green else R.color.app_amber,
                        borderColorRes = if (ok) R.color.app_green else R.color.app_amber,
                    )
                )
            }
        }
        if (statusFlow.childCount > 0) listBox.add(statusFlow, top = 8)

        val filterFlow = Ui.flowLayout(this, hGapDp = 5, vGapDp = 5)
        for ((k, lbl) in listOf("all" to "All", "codex" to "Codex", "agy-desktop" to "AGY Desk", "agy-cli" to "AGY CLI", "claude" to "Claude")) {
            val active = appChatFilter == k
            filterFlow.addView(
                Ui.chip(
                    this,
                    lbl,
                    textColorRes = if (active) R.color.app_bg else R.color.app_text,
                    borderColorRes = if (active) R.color.app_accent else R.color.app_border,
                    bgColorRes = if (active) R.color.app_accent else R.color.app_card_alt,
                ).apply {
                    setOnClickListener { appChatFilter = k; renderCurrentTab() }
                }
            )
        }
        listBox.add(filterFlow, top = 8)

        val allChats = appChatHosts.flatMap { it.chats }
        val filtered = if (appChatFilter == "all") allChats else allChats.filter { it.app == appChatFilter }
        if (filtered.isEmpty()) {
            val msg = if (appChatsLoading) "Loading app chats from Mac host…" else if (allChats.isEmpty()) "No app chats synced yet." else "No chats for this filter."
            listBox.add(Ui.card(this).apply { add(Ui.text(context, msg, 13f, R.color.app_dim)) }, top = 10)
            return
        }
        for (c in filtered) {
            val stColor = when (c.status) {
                "running" -> R.color.app_green
                "idle" -> R.color.app_accent
                else -> R.color.app_dim
            }
            val card = Ui.card(this).apply {
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.TOP
                    addView(
                        Ui.text(context, c.title, 14f, bold = true, maxLines = 2),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, c.status.uppercase(), stColor))
                }
                add(topRow)
                val meta = listOfNotNull(
                    appLabel(c.app),
                    c.project.ifBlank { c.cwd.ifBlank { c.hostId } },
                    c.model.ifBlank { null },
                    if (c.updatedAt > 0.0) "${fmtAgeSec(System.currentTimeMillis() / 1000.0 - c.updatedAt)} ago" else null,
                ).joinToString(" · ")
                add(Ui.text(context, meta, 11.5f, R.color.app_dim, maxLines = 1), top = 4)
                if (c.preview.isNotBlank()) {
                    add(Ui.text(context, c.preview, 12f, R.color.app_text, maxLines = 2), top = 4)
                }
                setOnClickListener { openAppChat(c) }
            }
            listBox.add(card, top = 8)
        }
    }

    private fun openAppChat(chat: AppChatItem) {
        val i = Intent(this, AppChatActivity::class.java)
            .putExtra("host_id", chat.hostId)
            .putExtra("app", chat.app)
            .putExtra("id", chat.id)
            .putExtra("title", chat.title)
            .putExtra("project", chat.project)
            .putExtra("model", chat.model)
            .putExtra("cwd", chat.cwd)
            .putExtra("updated_at", chat.updatedAt)
        startActivity(i)
    }

    private fun showAppChatDialog(chat: AppChatItem) {
        val dlg = android.app.Dialog(this)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val p = Ui.dp(context, 16)
            setPadding(p, Ui.dp(context, 14), p, Ui.dp(context, 14))
            background = GradientDrawable().apply {
                cornerRadius = Ui.dp(context, 16).toFloat()
                setColor(context.getColor(R.color.app_card))
                setStroke(Ui.dp(context, 1), context.getColor(R.color.app_border))
            }
        }
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(
                Ui.text(context, chat.title, 15f, R.color.app_text, bold = true, maxLines = 2),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
            )
            addView(Ui.iconButton(context, "×") { dlg.dismiss() })
        }
        root.add(header)
        val metaLine = listOfNotNull(
            appLabel(chat.app),
            chat.project.ifBlank { chat.cwd.ifBlank { chat.hostId } },
            chat.model.ifBlank { null },
        ).joinToString(" · ")
        root.add(Ui.text(this, metaLine, 11f, R.color.app_dim, maxLines = 1), top = 2)

        val msgCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(Ui.dp(context, 8), Ui.dp(context, 8), Ui.dp(context, 8), Ui.dp(context, 8))
            add(Ui.text(context, "Loading from Mac host…", 12f, R.color.app_dim))
        }
        val scroll = ScrollView(this).apply {
            background = GradientDrawable().apply {
                cornerRadius = Ui.dp(context, 10).toFloat()
                setColor(context.getColor(R.color.app_bg))
                setStroke(Ui.dp(context, 1), context.getColor(R.color.app_border))
            }
            addView(msgCol, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        }
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 320)).apply { topMargin = Ui.dp(this@MainActivity, 10) })

        fun addBubble(role: String, text: String) {
            val isUser = role == "user"
            val isTool = role == "tool"
            val bubble = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(Ui.dp(context, 9), Ui.dp(context, 7), Ui.dp(context, 9), Ui.dp(context, 7))
                background = GradientDrawable().apply {
                    cornerRadius = Ui.dp(context, 8).toFloat()
                    setColor(if (isUser) 0x2660A5FA else context.getColor(R.color.app_card_alt))
                    setStroke(Ui.dp(context, 1), if (isUser) 0x5560A5FA else context.getColor(R.color.app_border))
                }
                add(Ui.text(context, role.uppercase(), 10f, if (isUser) R.color.app_accent else R.color.app_dim, bold = true))
                val bodyTv = Ui.text(context, text, if (isTool) 11f else 12.5f, if (isTool) R.color.app_dim else R.color.app_text)
                if (isTool) bodyTv.typeface = Typeface.MONOSPACE
                add(bodyTv, top = 2)
            }
            msgCol.add(bubble, top = if (msgCol.childCount == 0) 0 else 7)
        }

        val promptInput = EditText(this).apply {
            hint = "Send follow-up message…"
            textSize = 13f
            setTextColor(getColor(R.color.app_text))
            setHintTextColor(getColor(R.color.app_dim))
            setPadding(Ui.dp(context, 10), Ui.dp(context, 8), Ui.dp(context, 10), Ui.dp(context, 8))
            background = GradientDrawable().apply {
                cornerRadius = Ui.dp(context, 8).toFloat()
                setColor(context.getColor(R.color.app_bg))
                setStroke(Ui.dp(context, 1), context.getColor(R.color.app_border))
            }
            minLines = 2
            maxLines = 4
        }
        root.add(promptInput, top = 10)
        val writeBox = CheckBox(this).apply {
            text = "Allow write / edits (default: read-only)"
            textSize = 12f
            setTextColor(getColor(R.color.app_text))
        }
        root.add(writeBox, top = 4)

        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val stopBtn = Ui.button(this, "Stop") {
            Thread {
                val res = AgentBusClient.appChatAction(
                    applicationContext,
                    chat.hostId,
                    org.json.JSONObject().put("app", chat.app).put("action", "stop").put("id", chat.id),
                )
                runOnUiThread {
                    Toast.makeText(this, if (res.isSuccess) "Stop sent" else (res.exceptionOrNull()?.message ?: "Stop failed"), Toast.LENGTH_SHORT).show()
                }
            }.start()
        }
        val sendBtn = Ui.button(this, "Send", primary = true) { }
        btnRow.addView(stopBtn)
        btnRow.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
        btnRow.addView(Ui.button(this, "Close") { dlg.dismiss() })
        btnRow.addView(sendBtn, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@MainActivity, 6) })
        root.add(btnRow, top = 8)

        dlg.setContentView(root)
        dlg.window?.let { w ->
            w.setBackgroundDrawableResource(android.R.color.transparent)
            val width = (resources.displayMetrics.widthPixels * 0.94).toInt()
            w.setLayout(width, WRAP_CONTENT)
        }
        dlg.show()

        Thread {
            val res = AgentBusClient.appChatAction(
                applicationContext,
                chat.hostId,
                org.json.JSONObject().put("app", chat.app).put("action", "read").put("id", chat.id),
            )
            runOnUiThread {
                msgCol.removeAllViews()
                res.onSuccess { r ->
                    if (r.messages.isNotEmpty()) {
                        for (m in r.messages) addBubble(m.role, m.text)
                    }
                    if (r.note.isNotBlank()) {
                        msgCol.add(Ui.text(this, r.note, 11.5f, R.color.app_dim), top = if (msgCol.childCount == 0) 0 else 6)
                    }
                    if (msgCol.childCount == 0) {
                        msgCol.add(Ui.text(this, "No messages returned.", 12f, R.color.app_dim))
                    }
                    scroll.post { scroll.fullScroll(View.FOCUS_DOWN) }
                }.onFailure { err ->
                    msgCol.add(Ui.text(this, "Error: ${err.message}", 12f, R.color.app_amber))
                }
            }
        }.start()

        sendBtn.setOnClickListener {
            val msg = promptInput.text.toString().trim()
            if (msg.isEmpty()) return@setOnClickListener
            sendBtn.isEnabled = false
            sendBtn.text = "Sending…"
            val body = org.json.JSONObject()
                .put("app", chat.app)
                .put("action", "send")
                .put("id", chat.id)
                .put("prompt", msg)
                .put("mode", if (writeBox.isChecked) "read_write" else "read_only")
            if (chat.project.isNotBlank()) body.put("project", chat.project)
            Thread {
                val res = AgentBusClient.appChatAction(applicationContext, chat.hostId, body)
                runOnUiThread {
                    sendBtn.isEnabled = true
                    sendBtn.text = "Send"
                    res.onSuccess { r ->
                        promptInput.setText("")
                        addBubble("user", msg)
                        if (r.reply.isNotBlank()) addBubble("assistant", r.reply)
                        scroll.post { scroll.fullScroll(View.FOCUS_DOWN) }
                        fetchAppChatsAsync(force = false)
                    }.onFailure { err ->
                        Toast.makeText(this, err.message ?: "Send failed", Toast.LENGTH_LONG).show()
                    }
                }
            }.start()
        }
    }

    private fun showNewAppChatDialog(snap: OverviewSnapshot) {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(Ui.dp(context, 18), Ui.dp(context, 10), Ui.dp(context, 18), 0)
        }
        val apps = listOf("codex" to "Codex (Desktop + CLI)", "agy-cli" to "Antigravity CLI (agy)", "agy-desktop" to "Antigravity Desktop", "claude" to "Claude Code")
        val appSpin = Spinner(this).apply {
            adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, apps.map { it.second })
        }
        val wsProjs = snap.projects.filter { it.kind == "workspace" && !it.archived }
        val projSpin = Spinner(this).apply {
            adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, listOf("Scratch folder (no repo)") + wsProjs.map { it.title.ifBlank { it.slug } })
        }
        val modelSpin = Spinner(this)
        fun syncModels(appKey: String) {
            val ms = listOf("Default model") + modelsForApp(appKey)
            modelSpin.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, ms)
        }
        syncModels(apps[0].first)
        appSpin.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) = syncModels(apps[pos].first)
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }
        val promptInput = EditText(this).apply {
            hint = "What should the agent do?"
            setTextColor(getColor(R.color.app_text))
            setHintTextColor(getColor(R.color.app_dim))
            minLines = 3
        }
        val writeBox = CheckBox(this).apply {
            text = "Allow write / edits (default: read-only)"
            textSize = 12f
            setTextColor(getColor(R.color.app_text))
        }
        box.add(Ui.text(this, "App", 12f, R.color.app_dim))
        box.add(appSpin, top = 2)
        box.add(Ui.text(this, "Workspace", 12f, R.color.app_dim), top = 8)
        box.add(projSpin, top = 2)
        box.add(Ui.text(this, "Model", 12f, R.color.app_dim), top = 8)
        box.add(modelSpin, top = 2)
        box.add(promptInput, top = 8)
        box.add(writeBox, top = 4)

        val dlg = AlertDialog.Builder(this)
            .setTitle("New App Chat")
            .setView(box)
            .setPositiveButton("Start", null)
            .setNegativeButton("Cancel", null)
            .create()
        dlg.show()

        dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val prompt = promptInput.text.toString().trim()
            if (prompt.isEmpty()) return@setOnClickListener
            val hid = appChatHosts.firstOrNull()?.hostId ?: snap.hosts.firstOrNull()?.hostId ?: "deepak-mac"
            val appKey = apps[appSpin.selectedItemPosition].first
            val projSlug = if (projSpin.selectedItemPosition > 0) wsProjs[projSpin.selectedItemPosition - 1].slug else ""
            val model = if (modelSpin.selectedItemPosition > 0) modelSpin.selectedItem.toString() else ""
            val body = org.json.JSONObject()
                .put("app", appKey)
                .put("action", "start")
                .put("prompt", prompt)
                .put("mode", if (writeBox.isChecked) "read_write" else "read_only")
            if (projSlug.isNotBlank()) body.put("project", projSlug)
            if (model.isNotBlank()) body.put("model", model)
            val btn = dlg.getButton(AlertDialog.BUTTON_POSITIVE)
            btn.isEnabled = false
            Thread {
                val res = AgentBusClient.appChatAction(applicationContext, hid, body)
                runOnUiThread {
                    btn.isEnabled = true
                    res.onSuccess { r ->
                        if (r.state == "done") {
                            dlg.dismiss()
                            fetchAppChatsAsync(force = false)
                            Toast.makeText(this, "Started ${appLabel(appKey)} chat", Toast.LENGTH_SHORT).show()
                        } else {
                            Toast.makeText(this, r.error.ifBlank { "State: ${r.state}" }, Toast.LENGTH_LONG).show()
                        }
                    }.onFailure { err ->
                        Toast.makeText(this, err.message ?: "Failed", Toast.LENGTH_LONG).show()
                    }
                }
            }.start()
        }
    }

    private fun openChat(project: String, thread: String = "") {
        val i = Intent(this, ProjectActivity::class.java).putExtra("project", project)
        if (thread.isNotBlank()) i.putExtra("thread", thread)
        startActivity(i)
    }

    private fun renderChats(snap: OverviewSnapshot) {
        if (chatEntries.isEmpty()) {
            if (snap.projects.isEmpty()) {
                listBox.add(Ui.card(this).apply { add(Ui.text(context, "No chats yet. Tap + to start one.", 13f, R.color.app_dim)) })
            } else {
                renderProjects(snap)
            }
            return
        }
        for (c in chatEntries) {
            val card = Ui.card(this).apply {
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(
                        Ui.text(context, c.title, 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, c.projectTitle, R.color.app_accent))
                }
                add(topRow)
                val previewLine = if (c.latestFrom.isNotBlank()) "${c.latestFrom}: ${c.latestPreview}" else c.latestPreview
                add(Ui.text(context, previewLine, 12.5f, R.color.app_dim, maxLines = 1), top = 5)
                val ts = fmtRelativeIso(c.latestAt)
                val foot = if (ts.isNotBlank()) "${c.count} msg${if (c.count == 1) "" else "s"} · $ts" else "${c.count} msg${if (c.count == 1) "" else "s"}"
                add(Ui.text(context, foot, 11f, R.color.app_dim), top = 4)
                setOnClickListener { openChat(c.project, c.threadId) }
            }
            listBox.add(card, top = if (listBox.childCount == 0) 0 else 8)
        }
    }

    private fun fmtResetEta(unixSec: Double?): String {
        if (unixSec == null || unixSec <= 0.0) return ""
        val diff = (unixSec - System.currentTimeMillis() / 1000.0).toLong()
        if (diff <= 0L) return "resets now"
        if (diff < 60L) return "resets ${diff}s"
        if (diff < 3600L) return "resets ${diff / 60L}m"
        if (diff < 86400L) {
            val h = diff / 3600L
            val m = (diff % 3600L) / 60L
            return if (m > 0L) "resets ${h}h ${m}m" else "resets ${h}h"
        }
        val d = diff / 86400L
        return "resets ${d}d"
    }

    private fun fmtCompactNum(n: Int?): String {
        if (n == null) return ""
        val v = n.toDouble()
        return when {
            v >= 1_000_000_000.0 -> String.format("%.1fB", v / 1_000_000_000.0)
            v >= 1_000_000.0 -> String.format("%.1fM", v / 1_000_000.0)
            v >= 1_000.0 -> String.format("%.1fk", v / 1_000.0)
            else -> n.toString()
        }
    }

    private fun fmtAgeSec(sec: Double): String {
        val s = sec.coerceAtLeast(0.0).toLong()
        return when {
            s < 60L -> "${s}s"
            s < 3600L -> "${s / 60L}m"
            s < 86400L -> "${s / 3600L}h"
            else -> "${s / 86400L}d"
        }
    }

    private fun renderAgents(snap: OverviewSnapshot) {
        if (snap.instances.isNotEmpty()) {
            for (inst in snap.instances) {
                val ad = snap.activeDeliveries.firstOrNull {
                    it.instanceId == inst.instanceId || (it.instanceId.isBlank() && it.agent == inst.agent)
                }
                val act = inst.activity ?: ad?.let {
                    AgentActivity(
                        project = it.project,
                        threadId = it.threadId,
                        messageId = it.messageId,
                        sender = it.sender,
                        workspaceAccess = it.workspaceAccess,
                    )
                }
                val isBusy = inst.online && (inst.state == "busy" || act != null)
                val queued = snap.queuedByAgent[inst.agent] ?: 0
                val tel = inst.telemetry
                val statusLabel = when {
                    !inst.online -> "OFFLINE"
                    isBusy -> "BUSY"
                    inst.wakeMode == "email" -> "ON WAKE"
                    else -> "IDLE"
                }
                val statusColor = when {
                    !inst.online -> R.color.app_dim
                    isBusy -> R.color.app_accent
                    inst.wakeMode == "email" -> R.color.app_amber
                    else -> R.color.app_green
                }
                val assigned = snap.projects.filter { !it.archived && inst.agent in it.defaultTeam }
                val card = Ui.card(this, if (isBusy) R.color.app_accent else R.color.app_border).apply {
                    if (!inst.online) alpha = 0.72f

                    // 1. Header: agent name + subtitle on left, status pill on right
                    val topRow = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.TOP
                        val titleCol = LinearLayout(context).apply {
                            orientation = LinearLayout.VERTICAL
                            add(Ui.text(context, inst.agent, 16f, bold = true, maxLines = 1))
                            val sub = listOfNotNull(
                                inst.location.ifBlank { null },
                                inst.instanceId.ifBlank { null },
                            ).joinToString(" · ")
                            if (sub.isNotBlank()) {
                                add(Ui.text(context, sub, 11.5f, R.color.app_dim, maxLines = 1), top = 1)
                            }
                        }
                        addView(
                            titleCol,
                            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                        )
                        addView(Ui.pill(context, statusLabel, statusColor))
                    }
                    add(topRow)

                    // 2. Wrapping capability/plan/model chips (matches Web Hub .catalog-tags)
                    val tagFlow = Ui.flowLayout(context, hGapDp = 5, vGapDp = 5).apply {
                        if (inst.wakeMode.isNotBlank()) addView(Ui.chip(context, "wake: ${inst.wakeMode}"))
                        if (inst.autonomy.isNotBlank()) addView(Ui.chip(context, "autonomy: ${inst.autonomy}"))
                        if (queued > 0) addView(Ui.chip(context, "$queued queued", R.color.app_amber, R.color.app_amber))
                        if (tel != null && tel.plan.isNotBlank()) {
                            addView(Ui.chip(context, "plan: ${tel.plan}", R.color.app_green, R.color.app_green))
                        }
                        if (tel != null && tel.defaultModel.isNotBlank()) {
                            addView(Ui.chip(context, "model: ${tel.defaultModel}"))
                        }
                    }
                    if (tagFlow.childCount > 0) add(tagFlow, top = 8)

                    // 3. Doing now callout box (matches Web Hub .agent-activity-box)
                    if (isBusy && act != null) {
                        val doingBits = listOfNotNull(
                            "${act.project.ifBlank { "?" }}/${act.threadId.ifBlank { "?" }}" + (if (act.messageId > 0) " #${act.messageId}" else ""),
                            act.sender.ifBlank { null }?.let { "from $it" },
                            act.workspaceAccess.ifBlank { null },
                            act.model.ifBlank { null },
                            if (act.startedAt > 0.0) fmtAgeSec(System.currentTimeMillis() / 1000.0 - act.startedAt) else null,
                        ).joinToString(" · ")
                        val actBox = LinearLayout(context).apply {
                            orientation = LinearLayout.VERTICAL
                            setPadding(Ui.dp(context, 10), Ui.dp(context, 7), Ui.dp(context, 10), Ui.dp(context, 7))
                            background = GradientDrawable().apply {
                                cornerRadius = Ui.dp(context, 8).toFloat()
                                setColor(0x1E60A5FA)
                                setStroke(Ui.dp(context, 1), 0x6660A5FA)
                            }
                            add(Ui.text(context, "Doing now: $doingBits", 12f, R.color.app_text, maxLines = 3))
                        }
                        add(actBox, top = 8)
                    }

                    // 4. Quotas box with real progress bars (matches Web Hub .agent-quotas)
                    if (tel != null && tel.quotas.isNotEmpty()) {
                        val qBox = LinearLayout(context).apply {
                            orientation = LinearLayout.VERTICAL
                            setPadding(Ui.dp(context, 10), Ui.dp(context, 9), Ui.dp(context, 10), Ui.dp(context, 9))
                            background = GradientDrawable().apply {
                                cornerRadius = Ui.dp(context, 9).toFloat()
                                setColor(context.getColor(R.color.app_card_alt))
                                setStroke(Ui.dp(context, 1), context.getColor(R.color.app_border))
                            }
                            for ((idx, q) in tel.quotas.withIndex()) {
                                val pct = q.usedPercent
                                val toneColor = when {
                                    pct == null -> R.color.app_dim
                                    pct >= 90.0 -> R.color.app_red
                                    pct >= 65.0 -> R.color.app_amber
                                    else -> R.color.app_green
                                }
                                val rightBits = listOfNotNull(
                                    pct?.let { "${it.toInt()}%" },
                                    q.remaining.ifBlank { fmtResetEta(q.resetsAt) }.ifBlank { null },
                                ).joinToString(" · ")
                                val headRow = LinearLayout(context).apply {
                                    orientation = LinearLayout.HORIZONTAL
                                    gravity = Gravity.CENTER_VERTICAL
                                    addView(
                                        Ui.text(context, q.label, 12f, R.color.app_text, maxLines = 1),
                                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                                    )
                                    addView(Ui.text(context, rightBits, 11f, R.color.app_dim, maxLines = 1))
                                }
                                add(headRow, top = if (idx == 0) 0 else 8)
                                if (pct != null) {
                                    add(Ui.quotaBar(context, pct, toneColor), top = 4)
                                }
                            }
                            val qMeta = listOfNotNull(
                                if (tel.ordinaryUsageAllowed == false) "⚠ usage blocked" else null,
                                tel.creditsBalance.takeIf { it.isNotBlank() && it != "0" }?.let { "credits: $it" },
                                tel.quotaSource.ifBlank { null },
                                if (tel.quotaUpdatedAt > 0.0) "${fmtAgeSec(System.currentTimeMillis() / 1000.0 - tel.quotaUpdatedAt)} ago" else null,
                            ).joinToString(" · ")
                            if (qMeta.isNotBlank()) {
                                add(Ui.text(context, qMeta, 11f, R.color.app_dim, maxLines = 2), top = 7)
                            }
                        }
                        add(qBox, top = 8)
                    }

                    // 5. Probe error warning
                    if (tel != null && tel.probeError.isNotBlank()) {
                        add(Ui.text(context, "⚠ ${tel.probeError}", 11.5f, R.color.app_amber, maxLines = 2), top = 6)
                    }

                    // 6. Usage summary (cumulative stats)
                    tel?.usageSummary?.let { us ->
                        val uBits = listOfNotNull(
                            us.lifetimeTokens?.let { "${fmtCompactNum(it)} lifetime tok" }
                                ?: us.totalTokens?.let { "${fmtCompactNum(it)} tok" },
                            us.totalMessages?.let { "${fmtCompactNum(it)} msgs" },
                            us.streakDays?.let { "${it}d streak" },
                            us.lastComputedDate.ifBlank { null }?.let { "thru $it" },
                        ).joinToString(" · ")
                        if (uBits.isNotBlank()) {
                            val noteSuffix = if (us.note.isNotBlank()) " (${us.note})" else ""
                            add(Ui.text(context, "Usage: $uBits$noteSuffix", 11.5f, R.color.app_dim, maxLines = 2), top = 6)
                        }
                    }

                    // 7. Last turn summary
                    inst.lastTurn?.let { lt ->
                        val lBits = listOfNotNull(
                            lt.status.ifBlank { "ok" },
                            if (lt.project.isNotBlank()) {
                                "${lt.project}/${lt.threadId}" + (if (lt.messageId > 0) " #${lt.messageId}" else "")
                            } else null,
                            lt.model.ifBlank { null },
                            lt.durationSec?.let { "${it}s" },
                            lt.totalTokens?.let { "${fmtCompactNum(it)} tok" },
                            lt.error.ifBlank { null },
                        ).joinToString(" · ")
                        add(Ui.text(context, "Last turn: $lBits", 11.5f, R.color.app_dim, maxLines = 2), top = 4)
                    }

                    // 8. Collapsible available models chip cloud (matches Web Hub <details>)
                    if (tel != null && tel.models.isNotEmpty()) {
                        val isExpanded = inst.instanceId in expandedModels
                        val srcSuffix = if (tel.modelsSource.isNotBlank()) " · ${tel.modelsSource}" else ""
                        val modelsWrap = Ui.flowLayout(context, hGapDp = 5, vGapDp = 5).apply {
                            visibility = if (isExpanded) View.VISIBLE else View.GONE
                            for (m in tel.models) {
                                val isDef = m == tel.defaultModel && tel.defaultModel.isNotBlank()
                                addView(
                                    Ui.chip(
                                        context,
                                        m,
                                        textColorRes = if (isDef) R.color.app_green else R.color.app_text,
                                        borderColorRes = if (isDef) R.color.app_green else R.color.app_border,
                                    )
                                )
                            }
                        }
                        lateinit var toggle: TextView
                        toggle = Ui.text(
                            context,
                            "${if (isExpanded) "▾" else "▸"} Available models (${tel.models.size}$srcSuffix)",
                            12f,
                            R.color.app_dim,
                            bold = true,
                        ).apply {
                            setPadding(0, Ui.dp(context, 4), 0, Ui.dp(context, 2))
                            setOnClickListener {
                                val nowOpen = inst.instanceId !in expandedModels
                                if (nowOpen) expandedModels.add(inst.instanceId) else expandedModels.remove(inst.instanceId)
                                toggle.text = "${if (nowOpen) "▾" else "▸"} Available models (${tel.models.size}$srcSuffix)"
                                modelsWrap.visibility = if (nowOpen) View.VISIBLE else View.GONE
                            }
                        }
                        add(toggle, top = 6)
                        add(modelsWrap, top = 4)
                    }

                    // 9. Assigned projects + heartbeat age footer
                    val projStr = if (assigned.isNotEmpty()) {
                        "Assigned: " + assigned.joinToString(", ") { p -> p.title.ifBlank { p.slug } } + " · "
                    } else ""
                    add(Ui.text(context, "${projStr}HB ${fmtAgeSec(inst.ageSec.toDouble())} ago", 11.5f, R.color.app_dim, maxLines = 2), top = 6)
                }
                listBox.add(card, top = if (listBox.childCount == 0) 0 else 10)
            }
        } else if (snap.connectedAgents.isNotEmpty()) {
            for (a in snap.connectedAgents) {
                val card = Ui.card(this).apply {
                    val topRow = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.CENTER_VERTICAL
                        addView(
                            Ui.text(context, a.agent, 15f, bold = true, maxLines = 1),
                            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
                        )
                        addView(Ui.pill(context, if (a.online) "ONLINE" else "SEEN", if (a.online) R.color.app_green else R.color.app_dim))
                    }
                    add(topRow)
                    add(Ui.text(context, "${a.lastAction} · ${a.lastProject}", 12f, R.color.app_dim, maxLines = 1), top = 4)
                }
                listBox.add(card, top = if (listBox.childCount == 0) 0 else 8)
            }
        } else {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No agents connected yet.", 13f, R.color.app_dim)) })
        }

        if (snap.sessions.isNotEmpty()) {
            listBox.add(Ui.text(this, "ACTIVE BACKGROUND HEARTBEATS", 11.5f, R.color.app_dim, bold = true), top = 14)
            renderManualSessions(snap)
        }
    }

    private fun renderManualSessions(snap: OverviewSnapshot) {
        for (s in snap.sessions) {
            val border = when {
                s.state == "blocked" -> R.color.app_red
                s.needsInput -> R.color.app_amber
                else -> R.color.app_border
            }
            val pillColor = when {
                s.state == "blocked" -> R.color.app_red
                s.needsInput || s.state == "paused" -> R.color.app_amber
                s.stale -> R.color.app_dim
                s.state == "working" -> R.color.app_green
                else -> R.color.app_accent
            }
            val pillLabel = when {
                s.needsInput && s.state != "blocked" -> "INPUT"
                s.stale -> "STALE"
                else -> s.state.uppercase()
            }
            val meta = listOfNotNull(s.agent, s.project, if (s.ageSec > 0) Ui.ago((s.ageSec * 1000).toLong()) else null).joinToString(" · ")
            val card = Ui.card(this, border).apply {
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(
                        Ui.text(context, s.label.ifBlank { s.sessionId }, 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, pillLabel, pillColor))
                }
                add(topRow)
                add(Ui.text(context, meta, 12f, R.color.app_dim, maxLines = 1), top = 4)
                if (s.summary.isNotBlank()) add(Ui.text(context, s.summary, 13f, R.color.app_text, maxLines = 2), top = 6)
                val links = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    addView(Ui.link(context, "Control") { showControlDialog(s) })
                    addView(Ui.link(context, "Open chat ›", R.color.app_dim) {
                        val known = chatEntries.any { it.project == s.project && it.threadId == s.task }
                        val target = when {
                            known -> s.task
                            else -> chatEntries.firstOrNull { it.project == s.project }?.threadId.orEmpty()
                        }
                        openChat(s.project, target)
                    })
                }
                add(links, top = 8)
                setOnClickListener { showControlDialog(s) }
            }
            listBox.add(card, top = if (listBox.childCount == 0) 0 else 8)
        }
    }

    private fun knownAgents(): List<String> {
        val set = linkedSetOf<String>()
        lastSnapshot?.instances?.forEach { if (it.agent.isNotBlank()) set.add(it.agent.lowercase()) }
        lastSnapshot?.connectedAgents?.forEach { if (it.agent.isNotBlank()) set.add(it.agent.lowercase()) }
        lastSnapshot?.projects?.forEach { p ->
            p.defaultTeam.forEach { set.add(it.lowercase()) }
            p.workspaceAuth.keys.forEach { set.add(it.lowercase()) }
        }
        set.remove("deepak")
        set.remove("all")
        if (set.isEmpty()) set.addAll(listOf("claude", "codex", "neon"))
        return set.sorted()
    }

    private fun hostMaxModeFor(hostId: String, projectMaxMode: String = ""): String {
        if (projectMaxMode == "read_write" || projectMaxMode == "read_only" || projectMaxMode == "chat_only") {
            return projectMaxMode
        }
        return lastSnapshot?.hosts?.firstOrNull { it.hostId == hostId }?.maxMode ?: "read_only"
    }

    private fun accessLabel(mode: String?): String = when (mode) {
        "read_write" -> "✎ Write"
        "read_only" -> "Read"
        else -> "Chat"
    }

    private fun renderProjects(snap: OverviewSnapshot) {
        val selSlug = selectedProjectSlug
        if (selSlug != null) {
            val target = snap.projects.firstOrNull { it.slug == selSlug }
            if (target != null) {
                renderProjectWorkspace(snap, target)
                return
            }
            selectedProjectSlug = null
        }

        val topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            val hostSummary = if (snap.hosts.isNotEmpty()) {
                snap.hosts.joinToString(" · ") {
                    "${if (it.online) "●" else "○"} ${it.label} (${snap.discoveredCount})"
                }
            } else {
                "No host connected"
            }
            addView(
                Ui.text(context, hostSummary, 12f, R.color.app_dim, maxLines = 1),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
            )
            addView(Ui.button(context, "+ Add project", primary = true) { showAddProjectChoiceDialog() })
        }
        listBox.add(topBar)

        val archivedCount = snap.projects.count { it.archived }
        if (archivedCount > 0 || showArchivedProjects) {
            val archToggle = CheckBox(this).apply {
                text = "Show archived ($archivedCount)"
                setTextColor(getColor(R.color.app_dim))
                textSize = 12.5f
                isChecked = showArchivedProjects
                setOnCheckedChangeListener { _, checked ->
                    showArchivedProjects = checked
                    renderCurrentTab()
                }
            }
            listBox.add(archToggle, top = 4)
        }

        val visible = RoomDefaults.visibleProjects(snap.projects, showArchivedProjects)
        if (visible.isEmpty()) {
            listBox.add(
                Ui.card(this).apply {
                    add(Ui.text(context, "No active projects yet. Tap \"+ Add project\" to browse Mac projects or create a discussion project.", 13f, R.color.app_dim))
                },
                top = 8,
            )
            return
        }
        for (p in visible) {
            val chatCount = chatEntries.count { it.project == p.slug }
            val statusLabel = when {
                p.archived -> "archived"
                p.registered && p.kind == "workspace" && !p.available -> if (p.hostOnline) "unmounted" else "host offline"
                p.registered && p.kind == "workspace" -> "● ${p.host}"
                p.registered && p.kind == "discussion" -> "discussion"
                p.blocked > 0 -> "${p.blocked} blocked"
                p.unread > 0 -> "${p.unread} unread"
                else -> "legacy"
            }
            val statusColor = when {
                p.archived -> R.color.app_amber
                p.registered && p.kind == "workspace" && !p.available -> R.color.app_amber
                p.registered && p.kind == "workspace" -> R.color.app_green
                p.blocked > 0 -> R.color.app_red
                p.unread > 0 -> R.color.app_amber
                else -> R.color.app_dim
            }
            val card = Ui.card(this).apply {
                alpha = if (p.archived) 0.72f else 1f
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(
                        Ui.text(context, p.title.ifBlank { p.slug }, 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, statusLabel, statusColor))
                }
                add(topRow)
                val teamText = if (p.defaultTeam.isNotEmpty()) {
                    "Team: " + p.defaultTeam.joinToString(", ") { a ->
                        val req = p.workspaceAuth[a] ?: "chat_only"
                        val eff = p.effectiveAuthFor(a)
                        val lbl = if (eff == "read_only" && req == "read_write") "Read (capped)" else accessLabel(eff)
                        "$a ($lbl)"
                    }
                } else {
                    "$chatCount chat${if (chatCount == 1) "" else "s"} · tap to manage"
                }
                add(Ui.text(context, teamText, 12.5f, R.color.app_dim, maxLines = 2), top = 5)
                val foot = "$chatCount chat${if (chatCount == 1) "" else "s"}" +
                    if (p.unread > 0) " · ${p.unread} unread" else ""
                add(Ui.text(context, "$foot  ·  Open workspace ›", 11.5f, R.color.app_accent), top = 6)
                setOnClickListener {
                    if (selectedProjectSlug != p.slug) clearWorkspaceDraft()
                    selectedProjectSlug = p.slug
                    renderCurrentTab()
                }
            }
            listBox.add(card, top = 8)
        }
    }

    private fun renderProjectWorkspace(snap: OverviewSnapshot, p: ProjectSummary) {
        val headerRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(Ui.button(context, "‹ Projects") {
                clearWorkspaceDraft()
                selectedProjectSlug = null
                renderCurrentTab()
            })
            addView(
                Ui.text(context, p.title.ifBlank { p.slug }, 16f, bold = true, maxLines = 1),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply {
                    leftMargin = Ui.dp(context, 10)
                    rightMargin = Ui.dp(context, 8)
                },
            )
            if (p.registered) {
                addView(Ui.button(context, "Settings") { showProjectSettingsDialog(p) })
            }
        }
        listBox.add(headerRow)

        val statusDesc = when {
            !p.registered && p.kind == "workspace" && p.host.isNotBlank() ->
                "${p.slug} · Matched Mac folder (${p.host}) — tap Save below to manage permissions"
            !p.registered -> "${p.slug} · Legacy bus project"
            p.kind == "discussion" -> "${p.slug} · Discussion-only project"
            p.available -> "${p.slug} · ● Mac (${p.host}) workspace available"
            p.hostOnline -> "${p.slug} · ⚠ Workspace directory unavailable"
            else -> "${p.slug} · ○ Host ${p.host} offline"
        }
        listBox.add(Ui.text(this, statusDesc, 12f, if (p.kind == "workspace" && !p.available) R.color.app_amber else R.color.app_dim), top = 6)

        // Inline Team & Folder Access editor card (works for both registered AND Mac-matched legacy projects)
        val hasMacWorkspace = p.kind == "workspace" && p.host.isNotBlank()
        if (p.registered || hasMacWorkspace) {
            val agents = knownAgents()
            val isWs = hasMacWorkspace
            val allowWrite = isWs && hostMaxModeFor(p.host, p.maxMode) == "read_write"
            val useDraft = wsDraftDirty && wsDraftSlug == p.slug
            val teamChecks = mutableMapOf<String, CheckBox>()
            val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
            val unsavedLabel = Ui.text(this, if (useDraft) "Unsaved changes" else "", 11.5f, R.color.app_amber, bold = true)

            fun captureDraft() {
                wsDraftSlug = p.slug
                wsDraftTeam = agents.filter { teamChecks[it]?.isChecked == true }.toMutableSet()
                wsDraftAuth = if (isWs) {
                    agents.associateWith { a -> accessPickers[a]?.mode ?: "chat_only" }.toMutableMap()
                } else mutableMapOf()
                wsDraftDirty = true
                unsavedLabel.text = "Unsaved changes"
            }

            val teamCard = Ui.card(this).apply {
                add(Ui.text(context, "Folder Access & Team", 14f, bold = true))
                add(
                    Ui.text(
                        context,
                        when {
                            !p.registered && isWs ->
                                "Team membership and folder permissions are separate. Check only what you want, then tap Save."
                            isWs ->
                                "Team membership and Read / ✎ Write access are independent. Revoking access cancels active turns."
                            else ->
                                "Discussion-only project (no local folder access)."
                        },
                        11.5f,
                        R.color.app_dim,
                    ),
                    top = 3,
                )
                val colHead = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(Ui.text(context, "DEFAULT TEAM", 10.5f, R.color.app_dim, bold = true), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
                    if (isWs) addView(Ui.text(context, "FOLDER ACCESS", 10.5f, R.color.app_dim, bold = true))
                }
                add(colHead, top = 8)
                for (a in agents) {
                    val row = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.CENTER_VERTICAL
                    }
                    val initChecked = if (useDraft) {
                        a in wsDraftTeam.orEmpty()
                    } else if (p.registered) {
                        a in p.defaultTeam
                    } else {
                        false
                    }
                    val initMode = if (useDraft) {
                        wsDraftAuth?.get(a) ?: "chat_only"
                    } else if (p.registered) {
                        p.effectiveAuthFor(a)
                    } else {
                        "chat_only"
                    }
                    val cb = CheckBox(context).apply {
                        text = a
                        setTextColor(context.getColor(R.color.app_text))
                        isChecked = initChecked
                        setOnCheckedChangeListener { _, _ -> captureDraft() }
                    }
                    teamChecks[a] = cb
                    row.addView(cb, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
                    if (isWs) {
                        val picker = Ui.accessPicker(context, initMode, allowWrite) {
                            captureDraft()
                        }
                        accessPickers[a] = picker
                        row.addView(picker.view, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
                    }
                    add(row, top = 4)
                }
                val actionRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                }
                val saveBtn = Ui.button(
                    context,
                    if (p.registered) "Save team & permissions" else "Enable & save permissions",
                    primary = true,
                ) {
                    val team = agents.filter { teamChecks[it]?.isChecked == true }
                    val auth = if (isWs) {
                        agents.associateWith { a -> accessPickers[a]?.mode ?: "chat_only" }
                    } else emptyMap()
                    Thread {
                        val res = if (p.registered) {
                            AgentBusClient.updateProject(
                                applicationContext, p.slug, p.title.ifBlank { p.slug }, p.archived, team, if (isWs) auth else null
                            )
                        } else {
                            AgentBusClient.registerProject(
                                applicationContext, "workspace", p.slug, p.host, p.title.ifBlank { p.slug }, team, auth
                            )
                        }
                        runOnUiThread {
                            res.onSuccess {
                                clearWorkspaceDraft()
                                Toast.makeText(this@MainActivity, "Folder permissions saved", Toast.LENGTH_SHORT).show()
                                syncAndRender()
                            }.onFailure {
                                Toast.makeText(this@MainActivity, "Save failed: ${it.message}", Toast.LENGTH_LONG).show()
                            }
                        }
                    }.start()
                }
                actionRow.addView(saveBtn)
                actionRow.addView(
                    unsavedLabel,
                    LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(context, 10) },
                )
                add(actionRow, top = 10)
            }
            listBox.add(teamCard, top = 10)
        } else {
            val linkCard = Ui.card(this).apply {
                add(Ui.text(context, "Folder Access & Team", 14f, bold = true))
                add(
                    Ui.text(
                        context,
                        "This legacy project isn’t linked to a discovered Mac folder yet. Browse Mac projects to register its folder and manage Read/Write access.",
                        12f,
                        R.color.app_dim,
                    ),
                    top = 4,
                )
                add(Ui.button(context, "Browse Mac folders", primary = true) { showBrowseMacProjectsDialog() }, top = 8)
            }
            listBox.add(linkCard, top = 10)
        }

        // Chats in this project + New chat button
        val projChats = chatEntries.filter { it.project == p.slug }
        val chatsHead = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(
                Ui.text(context, "Chats (${projChats.size})", 14f, bold = true),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
            )
            addView(Ui.button(context, "+ New chat", primary = true) { showNewChatDialog(p.slug) })
        }
        listBox.add(chatsHead, top = 14)

        if (projChats.isEmpty()) {
            listBox.add(
                Ui.card(this).apply {
                    add(Ui.text(context, "No chats in this project yet. Tap \"+ New chat\" to start one.", 13f, R.color.app_dim))
                },
                top = 8,
            )
            return
        }
        for (c in projChats) {
            val card = Ui.card(this).apply {
                add(Ui.text(context, c.title, 15f, bold = true, maxLines = 1))
                val previewLine = if (c.latestFrom.isNotBlank()) "${c.latestFrom}: ${c.latestPreview}" else c.latestPreview
                add(Ui.text(context, previewLine, 12.5f, R.color.app_dim, maxLines = 1), top = 4)
                val ts = fmtRelativeIso(c.latestAt)
                val foot = if (ts.isNotBlank()) "${c.count} msg${if (c.count == 1) "" else "s"} · $ts" else "${c.count} msg${if (c.count == 1) "" else "s"}"
                add(Ui.text(context, foot, 11f, R.color.app_dim), top = 3)
                setOnClickListener { openChat(p.slug, c.threadId) }
            }
            listBox.add(card, top = 8)
        }
    }

    private fun showAddProjectChoiceDialog() {
        AlertDialog.Builder(this)
            .setTitle("Add project")
            .setItems(arrayOf("Browse existing Mac projects", "Create discussion-only project")) { _, which ->
                if (which == 0) showBrowseMacProjectsDialog() else showDiscussionProjectDialog()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showBrowseMacProjectsDialog() {
        val loading = AlertDialog.Builder(this)
            .setTitle("Mac Projects")
            .setMessage("Loading discovered projects…")
            .setCancelable(true)
            .show()
        Thread {
            val res = AgentBusClient.fetchCatalog(applicationContext)
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                loading.dismiss()
                res.onFailure {
                    Toast.makeText(this, "Catalog load failed: ${it.message}", Toast.LENGTH_LONG).show()
                }.onSuccess { cat ->
                    if (cat.discovered.isEmpty()) {
                        Toast.makeText(this, "No projects discovered by Mac host yet.", Toast.LENGTH_LONG).show()
                        return@onSuccess
                    }
                    showCatalogPickerDialog(cat.discovered)
                }
            }
        }.start()
    }

    private fun showCatalogPickerDialog(allDiscovered: List<DiscoveredProject>) {
        val pad = Ui.dp(this, 14)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad / 2, pad, 0)
        }
        val search = EditText(this).apply {
            hint = "Search (e.g. TimesArrow, arxivite, memory)…"
        }
        val scroll = ScrollView(this)
        val rows = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        scroll.addView(rows)
        root.addView(search)
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 360)).apply { topMargin = Ui.dp(this@MainActivity, 8) })

        var dlg: AlertDialog? = null
        fun rebuild(q: String) {
            rows.removeAllViews()
            val needle = q.trim().lowercase()
            val matches = allDiscovered.filter { d ->
                needle.isEmpty() ||
                    d.name.lowercase().contains(needle) ||
                    d.slug.lowercase().contains(needle) ||
                    d.rootLabel.lowercase().contains(needle)
            }.take(60)
            if (matches.isEmpty()) {
                rows.addView(Ui.text(this, "No matching projects.", 13f, R.color.app_dim))
                return
            }
            for (d in matches) {
                val tags = buildList {
                    if (d.rootLabel.isNotBlank()) add(d.rootLabel)
                    if (d.hasMemoryBank) add("MB")
                    if (d.hasGit) add("git")
                    if (d.hasLatex) add("LaTeX")
                    add(if (d.registered) "Registered" else if (d.available) "Available" else "Offline")
                }.joinToString(" · ")
                val item = Ui.card(this).apply {
                    add(Ui.text(context, d.name, 14f, bold = true, maxLines = 1))
                    add(Ui.text(context, "${d.slug} · $tags", 11.5f, R.color.app_dim, maxLines = 1), top = 2)
                    alpha = if (d.registered) 0.5f else 1f
                    setOnClickListener {
                        if (d.registered) {
                            Toast.makeText(this@MainActivity, "${d.name} is already registered.", Toast.LENGTH_SHORT).show()
                        } else {
                            dlg?.dismiss()
                            showConfigureRegisterDialog(d)
                        }
                    }
                }
                rows.add(item, top = 6)
            }
        }
        rebuild("")
        search.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(s: Editable?) { rebuild(s?.toString().orEmpty()) }
        })
        dlg = AlertDialog.Builder(this)
            .setTitle("Browse Mac projects (${allDiscovered.size})")
            .setView(root)
            .setNegativeButton("Close", null)
            .show()
    }

    private fun showConfigureRegisterDialog(d: DiscoveredProject) {
        val agents = knownAgents()
        val defaultSelected = agents.filter { it in setOf("claude", "codex", "neon") }.ifEmpty { agents }.toSet()
        val allowWrite = d.maxMode == "read_write"
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val titleIn = EditText(this).apply { setText(d.name); hint = "Display title" }
        box.addView(Ui.text(this, "Display title", 12f, R.color.app_dim))
        box.addView(titleIn)
        box.addView(Ui.text(this, "Default team & folder access (separate checkboxes)", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 4) })

        val teamChecks = mutableMapOf<String, CheckBox>()
        val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
        for (a in agents) {
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val cb = CheckBox(this).apply { text = a; isChecked = a in defaultSelected }
            val picker = Ui.accessPicker(this, "chat_only", allowWrite)
            teamChecks[a] = cb
            accessPickers[a] = picker
            row.addView(cb, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            row.addView(picker.view)
            box.addView(row, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = Ui.dp(this@MainActivity, 4) })
        }

        val scroll = ScrollView(this).apply { addView(box) }
        AlertDialog.Builder(this)
            .setTitle("Register ${d.name}")
            .setView(scroll)
            .setPositiveButton("Add project") { _, _ ->
                val title = titleIn.text.toString().trim().ifBlank { d.name }
                val team = agents.filter { teamChecks[it]?.isChecked == true }
                val auth = agents.associateWith { a -> accessPickers[a]?.mode ?: "chat_only" }
                Thread {
                    val res = AgentBusClient.registerProject(applicationContext, "workspace", d.slug, d.host, title, team, auth)
                    runOnUiThread {
                        res.onSuccess {
                            Toast.makeText(this, "Added $title", Toast.LENGTH_SHORT).show()
                            selectedProjectSlug = d.slug
                            syncAndRender()
                        }.onFailure {
                            Toast.makeText(this, "Register failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showDiscussionProjectDialog() {
        val agents = knownAgents()
        val defaultSelected = agents.filter { it in setOf("claude", "codex", "neon") }.toSet()
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val titleIn = EditText(this).apply { hint = "e.g. Physics Ideas" }
        box.addView(Ui.text(this, "Project title", 12f, R.color.app_dim))
        box.addView(titleIn)
        box.addView(Ui.text(this, "Default team (discussion-only)", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 4) })
        val teamChecks = agents.associateWith { a ->
            CheckBox(this).apply { text = a; isChecked = a in defaultSelected }.also { box.addView(it) }
        }
        AlertDialog.Builder(this)
            .setTitle("New discussion project")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Create") { _, _ ->
                val title = titleIn.text.toString().trim()
                if (title.isEmpty()) return@setPositiveButton
                val team = agents.filter { teamChecks[it]?.isChecked == true }
                Thread {
                    val res = AgentBusClient.registerProject(applicationContext, "discussion", null, null, title, team, emptyMap())
                    runOnUiThread {
                        res.onSuccess {
                            Toast.makeText(this, "Created $title", Toast.LENGTH_SHORT).show()
                            syncAndRender()
                        }.onFailure {
                            Toast.makeText(this, "Create failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showProjectSettingsDialog(p: ProjectSummary) {
        val agents = knownAgents()
        val isWs = p.kind == "workspace"
        val allowWrite = isWs && hostMaxModeFor(p.host, p.maxMode) == "read_write"
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val titleIn = EditText(this).apply { setText(p.title.ifBlank { p.slug }) }
        val archCheck = CheckBox(this).apply { text = "Archive project"; isChecked = p.archived }
        box.addView(Ui.text(this, "Display title", 12f, R.color.app_dim))
        box.addView(titleIn)
        box.addView(archCheck)
        box.addView(Ui.text(this, "Default team${if (isWs) " & folder access" else ""}", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 4) })

        val teamChecks = mutableMapOf<String, CheckBox>()
        val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
        for (a in agents) {
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val cb = CheckBox(this).apply { text = a; isChecked = a in p.defaultTeam }
            teamChecks[a] = cb
            row.addView(cb, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            if (isWs) {
                val picker = Ui.accessPicker(this, p.effectiveAuthFor(a), allowWrite)
                accessPickers[a] = picker
                row.addView(picker.view)
            }
            box.addView(row, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = Ui.dp(this@MainActivity, 4) })
        }
        AlertDialog.Builder(this)
            .setTitle("${p.title.ifBlank { p.slug }} (${p.slug})")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Save") { _, _ ->
                val title = titleIn.text.toString().trim().ifBlank { p.slug }
                val team = agents.filter { teamChecks[it]?.isChecked == true }
                val auth = if (isWs) {
                    agents.associateWith { a -> accessPickers[a]?.mode ?: "chat_only" }
                } else null
                Thread {
                    val res = AgentBusClient.updateProject(applicationContext, p.slug, title, archCheck.isChecked, team, auth)
                    runOnUiThread {
                        res.onSuccess {
                            Toast.makeText(this, "Saved", Toast.LENGTH_SHORT).show()
                            syncAndRender()
                        }.onFailure {
                            Toast.makeText(this, "Save failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            .setNeutralButton("Remove") { _, _ ->
                AlertDialog.Builder(this)
                    .setTitle("Remove ${p.title.ifBlank { p.slug }}?")
                    .setMessage("Removes the project from Agent Hub. Your Mac files and message history will NOT be deleted.")
                    .setPositiveButton("Remove") { _, _ ->
                        Thread {
                            val res = AgentBusClient.unregisterProject(applicationContext, p.slug)
                            runOnUiThread {
                                res.onSuccess {
                                    clearWorkspaceDraft()
                                    selectedProjectSlug = null
                                    Toast.makeText(this, "Removed from Hub", Toast.LENGTH_SHORT).show()
                                    syncAndRender()
                                }.onFailure {
                                    Toast.makeText(this, "Remove failed: ${it.message}", Toast.LENGTH_LONG).show()
                                }
                            }
                        }.start()
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun fmtRelativeIso(iso: String): String {
        if (iso.isBlank()) return ""
        return try {
            val ms = java.time.Instant.parse(iso).toEpochMilli()
            Ui.ago((System.currentTimeMillis() - ms).coerceAtLeast(0L))
        } catch (_: Throwable) {
            iso.take(16).replace('T', ' ')
        }
    }

    private fun showNewChatDialog(presetProject: String = "") {
        val visible = lastSnapshot?.projects?.filter { !it.archived }.orEmpty()
        val slugs = visible.map { it.slug }.ifEmpty { listOf("agent-bus", "default") }
        val labels = visible.map { if (it.title.isNotBlank() && it.title != it.slug) "${it.title} (${it.slug})" else it.slug }
            .ifEmpty { slugs }
        val agents = knownAgents()
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val projSpin = Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, labels)
            val idx = slugs.indexOf(presetProject)
            if (idx >= 0) setSelection(idx)
        }
        val titleInput = EditText(this).apply { hint = "e.g. Section 10 review" }
        val memModes = listOf("inherit", "custom", "all")
        val memLabels = listOf("Use project team (inherit)", "Customize participants", "All eligible agents")
        val memSpin = Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, memLabels)
        }
        val customBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; visibility = View.GONE }
        val customChecks = agents.associateWith { a ->
            CheckBox(this).apply { text = a }.also { customBox.addView(it) }
        }
        fun applyProjectDefaults(pos: Int) {
            val selectedProj = visible.getOrNull(pos)
            val defMem = RoomDefaults.defaultMembership(selectedProj)
            memSpin.setSelection(memModes.indexOf(defMem).coerceAtLeast(0))
            val pre = RoomDefaults.defaultCustomParticipants(selectedProj, agents)
            for ((a, cb) in customChecks) cb.isChecked = a in pre
            customBox.visibility = if (defMem == "custom") View.VISIBLE else View.GONE
        }
        applyProjectDefaults(projSpin.selectedItemPosition.coerceAtLeast(0))
        projSpin.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) {
                applyProjectDefaults(pos)
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }
        memSpin.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) {
                customBox.visibility = if (memModes.getOrNull(pos) == "custom") View.VISIBLE else View.GONE
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }
        box.addView(Ui.text(this, "Project", 12f, R.color.app_dim))
        box.addView(projSpin)
        box.addView(Ui.text(this, "Chat title", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
        box.addView(titleInput)
        box.addView(Ui.text(this, "Participants", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
        box.addView(memSpin)
        box.addView(customBox)

        AlertDialog.Builder(this)
            .setTitle("New chat")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Create") { _, _ ->
                val proj = slugs.getOrElse(projSpin.selectedItemPosition) { slugs.first() }
                val title = titleInput.text.toString().trim().ifBlank { "New chat" }
                val membership = memModes.getOrElse(memSpin.selectedItemPosition) { "inherit" }
                val participants = if (membership == "custom") agents.filter { customChecks[it]?.isChecked == true } else null
                Thread {
                    val res = AgentBusClient.createThread(applicationContext, proj, title, membership, participants)
                    runOnUiThread {
                        res.onSuccess { tid ->
                            openChat(proj, tid)
                        }.onFailure {
                            Toast.makeText(this, "Create failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showControlDialog(s: AgentSession) {
        val actions = arrayOf("nudge", "pause", "resume", "stop", "clear")
        val labels = arrayOf("Nudge (send note)", "Pause session", "Resume session", "Stop (mark ended)", "Clear needs-input flag")
        var selected = if (s.state == "paused") 2 else 0
        val note = EditText(this).apply { hint = "Optional note for agent" }
        val wrap = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = Ui.dp(this@MainActivity, 16)
            setPadding(pad, pad / 2, pad, 0)
            addView(note)
        }
        AlertDialog.Builder(this)
            .setTitle("${s.label.ifBlank { s.sessionId }} (${s.project})")
            .setSingleChoiceItems(labels, selected) { _, which -> selected = which }
            .setView(wrap)
            .setPositiveButton("Send") { _, _ ->
                val action = actions[selected]
                val txt = note.text.toString().trim()
                Thread {
                    val res = AgentBusClient.controlSession(applicationContext, s.project, s.sessionId, action, txt)
                    runOnUiThread {
                        res.onSuccess {
                            Toast.makeText(this, "Sent: $action", Toast.LENGTH_SHORT).show()
                            syncAndRender()
                        }.onFailure {
                            Toast.makeText(this, "Failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }
}
