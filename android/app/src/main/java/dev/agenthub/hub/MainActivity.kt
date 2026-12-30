package dev.agenthub.hub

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
import dev.agenthub.hub.Ui.add
import org.json.JSONObject

class MainActivity : Activity() {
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
    private var selectedProjectId: String? = null
    private var wsDraftProjectId: String? = null
    private var wsDraftTeam: MutableSet<String>? = null
    private var wsDraftAuth: MutableMap<String, String>? = null
    private var wsDraftDirty = false
    private val expandedModels = mutableSetOf<String>()
    private var appChatHosts: List<AppChatHostSnapshot> = emptyList()
    private var appChatFilter = "all"
    private var appChatsLoading = false
    private var lastSnapshot: HubSnapshot? = null
    private var didInitialSync = false
    private var syncInFlight = false
    private val pollHandler = Handler(Looper.getMainLooper())
    private val pollIntervalMs = 8000L
    private val pollRunnable = object : Runnable {
        override fun run() {
            if (AgentHubClient.isPaired(this@MainActivity)) syncAndRender(silent = true)
            pollHandler.postDelayed(this, pollIntervalMs)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (col, bar) = Ui.screen(this, "Agent Hub", back = false)
        bar.addView(Ui.iconButton(this, "+") { showNewChatDialog() })
        bar.addView(Ui.iconButton(this, "⟳") { syncAndRender() })
        bar.addView(
            Ui.button(this, "Setup") { startActivity(Intent(this, SetupActivity::class.java)) },
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@MainActivity, 4) },
        )

        statusLine = Ui.text(this, size = 12f, color = R.color.app_dim)
        col.add(statusLine)

        connectCard = Ui.card(this).apply {
            add(Ui.text(context, "Pair with Agent Hub", 16f, bold = true))
            add(Ui.text(context, "Unified chats, resilient workers, LaTeX math, job controls, and workspace permissions.", 13f, R.color.app_dim), top = 6)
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

        render(HubCache.load(this))
        if (AgentHubClient.isPaired(this)) {
            AgentHubClient.scheduleBackgroundJob(applicationContext)
            if (!Alerts.hasPermission(this) && !AgentHubClient.promptedNotifications(this)) {
                AgentHubClient.markPromptedNotifications(this)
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
        render(HubCache.load(this))
        pollHandler.removeCallbacks(pollRunnable)
        pollHandler.postDelayed(pollRunnable, pollIntervalMs)
        if (AgentHubClient.isPaired(this)) {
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
        if (activeTab == "projects" && selectedProjectId != null) {
            clearWorkspaceDraft()
            selectedProjectId = null
            renderCurrentTab()
            return
        }
        super.onBackPressed()
    }

    private fun clearWorkspaceDraft() {
        wsDraftProjectId = null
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
        if (!AgentHubClient.isPaired(this)) {
            render(null)
            return
        }
        if (syncInFlight && silent) return
        syncInFlight = true
        if (!silent) statusLine.text = "Syncing…"
        Thread {
            val res = AgentHubClient.fetchSnapshot(applicationContext)
            val snap = res.getOrNull()
            runOnUiThread {
                syncInFlight = false
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (snap != null) {
                    Alerts.checkAndNotify(applicationContext, snap)
                    WidgetRenderer.updateAll(applicationContext, snap)
                    render(snap)
                } else {
                    render(HubCache.load(applicationContext))
                }
            }
        }.start()
    }

    private fun render(snap: HubSnapshot?) {
        lastSnapshot = snap
        val st = AgentHubClient.state(this)
        val paired = AgentHubClient.isPaired(this)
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
        if (c.onlineWorkers > 0) addStat("${c.onlineWorkers} live", R.color.app_green)
        if (c.activeJobs > 0) addStat("${c.activeJobs} active", R.color.app_accent)
        if (c.attentionCount > 0) addStat("${c.attentionCount} attention", R.color.app_amber, filled = true)
        addStat("${c.unread} unread", if (c.unread > 0) R.color.app_amber else R.color.app_dim)

        if (snap.workers.isNotEmpty()) {
            agentsLine.text = snap.workers.joinToString("  ·  ") { w ->
                val glyph = when {
                    w.authRequired -> "⚠"
                    !w.online -> "○"
                    w.state == "busy" -> "◐"
                    else -> "●"
                }
                "$glyph\u00A0@${w.agentId}"
            }
            agentsLine.visibility = View.VISIBLE
        } else {
            agentsLine.visibility = View.GONE
        }

        if (snap.attention.isNotEmpty()) {
            val card = Ui.card(this, R.color.app_amber).apply {
                add(Ui.text(context, "Needs attention (${snap.attention.size})", 13f, R.color.app_amber, bold = true))
                for (a in snap.attention.take(3)) {
                    val errBit = if (a.errorClass.isNotBlank()) " (${a.errorClass})" else ""
                    add(
                        Ui.text(context, "@${a.agentId} · ${a.state}$errBit", 12.5f, maxLines = 1).apply {
                            setOnClickListener { openChat(a.chatId) }
                        },
                        top = 4,
                    )
                }
            }
            attentionBox.add(card)
            attentionBox.visibility = View.VISIBLE
        } else {
            attentionBox.visibility = View.GONE
        }

        val activeChatsCount = snap.chats.count { !it.archived }
        tabChats.text = "Chats ($activeChatsCount)"
        tabProjects.text = "Projects (${snap.projects.count { !it.archived }})"
        tabAgents.text = "Agents (${snap.workers.size})"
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

    private fun openChat(chatId: String, title: String = "") {
        val i = Intent(this, ChatActivity::class.java).putExtra("chat_id", chatId)
        if (title.isNotBlank()) i.putExtra("title", title)
        startActivity(i)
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
        return snap.workers.firstOrNull { it.agentId == wantAgent && it.telemetry?.models?.isNotEmpty() == true }
            ?.telemetry?.models ?: emptyList()
    }

    private fun fetchAppChatsAsync(force: Boolean) {
        if (appChatsLoading && !force) return
        appChatsLoading = true
        val hosts = lastSnapshot?.hosts.orEmpty()
        Thread {
            if (force) {
                val hid = appChatHosts.firstOrNull()?.hostId ?: hosts.firstOrNull()?.hostId
                if (!hid.isNullOrBlank()) {
                    AgentHubClient.runHostCommand(applicationContext, hid, "codex", "refresh", JSONObject(), timeoutMs = 30_000L)
                }
            }
            val res = AgentHubClient.fetchAppChats(applicationContext, hosts)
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

    private fun renderAppChats(snap: HubSnapshot) {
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
                ).apply { setOnClickListener { appChatFilter = k; renderCurrentTab() } }
            )
        }
        listBox.add(filterFlow, top = 8)

        val allChats = appChatHosts.flatMap { it.chats }
        val filtered = if (appChatFilter == "all") allChats else allChats.filter { it.app == appChatFilter }
        if (filtered.isEmpty()) {
            val msg = if (appChatsLoading) "Loading app chats from host…" else if (allChats.isEmpty()) "No app chats synced yet." else "No chats for this filter."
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
                    c.project.ifBlank { c.cwd.ifBlank { c.hostLabel } },
                    c.model.ifBlank { null },
                    if (c.updatedAt > 0.0) "${fmtAgeSec(System.currentTimeMillis() / 1000.0 - c.updatedAt)} ago" else null,
                ).joinToString(" · ")
                add(Ui.text(context, meta, 11.5f, R.color.app_dim, maxLines = 1), top = 4)
                if (c.preview.isNotBlank()) add(Ui.text(context, c.preview, 12f, R.color.app_text, maxLines = 2), top = 4)
                setOnClickListener {
                    startActivity(
                        Intent(this@MainActivity, AppChatActivity::class.java)
                            .putExtra("host_id", c.hostId)
                            .putExtra("app", c.app)
                            .putExtra("id", c.id)
                            .putExtra("title", c.title)
                            .putExtra("project", c.project)
                            .putExtra("model", c.model)
                            .putExtra("cwd", c.cwd)
                            .putExtra("updated_at", c.updatedAt)
                    )
                }
            }
            listBox.add(card, top = 8)
        }
    }

    private fun showNewAppChatDialog(snap: HubSnapshot) {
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
            adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, listOf("Scratch folder (no repo)") + wsProjs.map { it.title })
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
            val payload = JSONObject()
                .put("prompt", prompt)
                .put("mode", if (writeBox.isChecked) "read_write" else "read_only")
            if (projSlug.isNotBlank()) payload.put("project", projSlug)
            if (model.isNotBlank()) payload.put("model", model)
            val btn = dlg.getButton(AlertDialog.BUTTON_POSITIVE)
            btn.isEnabled = false
            Thread {
                val res = AgentHubClient.runHostCommand(applicationContext, hid, appKey, "start", payload)
                runOnUiThread {
                    btn.isEnabled = true
                    res.onSuccess {
                        dlg.dismiss()
                        fetchAppChatsAsync(force = false)
                        Toast.makeText(this, "Started ${appLabel(appKey)} chat", Toast.LENGTH_SHORT).show()
                    }.onFailure { err ->
                        Toast.makeText(this, err.message ?: "Failed", Toast.LENGTH_LONG).show()
                    }
                }
            }.start()
        }
    }

    private fun renderChats(snap: HubSnapshot) {
        val visibleChats = snap.chats.filter { !it.archived }
        if (visibleChats.isEmpty()) {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No chats yet. Tap + to start one.", 13f, R.color.app_dim)) })
            return
        }
        val projTitles = snap.projects.associate { it.projectId to it.title }
        for (c in visibleChats) {
            val badgeText = c.projectId?.let { projTitles[it] ?: it } ?: "Standalone"
            val badgeColor = if (c.projectId != null) R.color.app_accent else R.color.app_dim
            val card = Ui.card(this).apply {
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(
                        Ui.text(context, "${if (c.pinned) "📌 " else ""}${c.title}", 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    if (c.unreadCount > 0) {
                        addView(
                            Ui.pill(context, "${c.unreadCount}", R.color.app_amber, filled = true),
                            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { rightMargin = Ui.dp(context, 6) },
                        )
                    }
                    addView(Ui.pill(context, badgeText, badgeColor))
                }
                add(topRow)
                val members = if (c.effectiveMembers.isNotEmpty()) c.effectiveMembers.joinToString(", ") { "@$it" } else "No agents"
                val ts = if (c.lastMessageAt > 0.0) "${fmtAgeSec(System.currentTimeMillis() / 1000.0 - c.lastMessageAt)} ago" else ""
                val foot = listOfNotNull("#${c.lastSeq}", members, c.autonomy.takeIf { it != "auto" }, ts.ifBlank { null }).joinToString(" · ")
                add(Ui.text(context, foot, 11.5f, R.color.app_dim, maxLines = 1), top = 5)
                setOnClickListener { openChat(c.chatId, c.title) }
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
        return "resets ${diff / 86400L}d"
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

    private fun renderAgents(snap: HubSnapshot) {
        if (snap.workers.isEmpty()) {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No workers enrolled yet.", 13f, R.color.app_dim)) })
        } else {
            val activeByWorker = snap.activeJobs.filter { !it.workerId.isNullOrBlank() }.associateBy { it.workerId!! }
            for (w in snap.workers) {
                val activeJob = activeByWorker[w.workerId]
                val isBusy = w.online && (w.state == "busy" || activeJob != null)
                val queued = snap.queuedByAgent[w.agentId] ?: 0
                val tel = w.telemetry
                val statusLabel = when {
                    w.authRequired -> "AUTH REQUIRED"
                    !w.online -> "OFFLINE"
                    isBusy -> "BUSY"
                    else -> "IDLE"
                }
                val statusColor = when {
                    w.authRequired -> R.color.app_red
                    !w.online -> R.color.app_dim
                    isBusy -> R.color.app_accent
                    else -> R.color.app_green
                }
                val card = Ui.card(this, if (w.authRequired) R.color.app_red else if (isBusy) R.color.app_accent else R.color.app_border).apply {
                    if (!w.online && !w.authRequired) alpha = 0.72f
                    val topRow = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.TOP
                        val titleCol = LinearLayout(context).apply {
                            orientation = LinearLayout.VERTICAL
                            add(Ui.text(context, "@${w.agentId}", 16f, bold = true, maxLines = 1))
                            add(Ui.text(context, "${w.workerId} · ${w.hostId ?: w.location}", 11.5f, R.color.app_dim, maxLines = 1), top = 1)
                        }
                        addView(titleCol, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) })
                        addView(Ui.pill(context, statusLabel, statusColor))
                    }
                    add(topRow)

                    if (w.authRequired && w.authError.isNotBlank()) {
                        add(Ui.text(context, "⚠ ${w.authError}", 12f, R.color.app_red), top = 6)
                    }

                    val tagFlow = Ui.flowLayout(context, hGapDp = 5, vGapDp = 5).apply {
                        if (queued > 0) addView(Ui.chip(context, "$queued queued", R.color.app_amber, R.color.app_amber))
                        if (tel != null && tel.plan.isNotBlank()) addView(Ui.chip(context, "plan: ${tel.plan}", R.color.app_green, R.color.app_green))
                        if (tel != null && tel.defaultModel.isNotBlank()) addView(Ui.chip(context, "model: ${tel.defaultModel}"))
                    }
                    if (tagFlow.childCount > 0) add(tagFlow, top = 8)

                    if (activeJob != null) {
                        val doingBits = listOfNotNull(
                            activeJob.projectId ?: "standalone",
                            activeJob.workspaceAccess.ifBlank { null },
                            activeJob.progressNote.ifBlank { null },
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
                            setOnClickListener { openChat(activeJob.chatId) }
                        }
                        add(actBox, top = 8)
                    }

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
                                if (pct != null) add(Ui.quotaBar(context, pct, toneColor), top = 4)
                            }
                        }
                        add(qBox, top = 8)
                    }

                    if (tel != null && tel.probeError.isNotBlank()) {
                        add(Ui.text(context, "⚠ ${tel.probeError}", 11.5f, R.color.app_amber, maxLines = 2), top = 6)
                    }

                    tel?.usageSummary?.let { us ->
                        val uBits = listOfNotNull(
                            us.lifetimeTokens?.let { "${fmtCompactNum(it)} lifetime tok" } ?: us.totalTokens?.let { "${fmtCompactNum(it)} tok" },
                            us.totalMessages?.let { "${fmtCompactNum(it)} msgs" },
                            us.streakDays?.let { "${it}d streak" },
                        ).joinToString(" · ")
                        if (uBits.isNotBlank()) add(Ui.text(context, "Usage: $uBits", 11.5f, R.color.app_dim, maxLines = 2), top = 6)
                    }

                    tel?.lastTurn?.let { lt ->
                        val lBits = listOfNotNull(
                            lt.status.ifBlank { "ok" },
                            lt.model.ifBlank { null },
                            lt.durationSec?.let { "${it}s" },
                            lt.totalTokens?.let { "${fmtCompactNum(it)} tok" },
                            lt.error.ifBlank { null },
                        ).joinToString(" · ")
                        add(Ui.text(context, "Last turn: $lBits", 11.5f, R.color.app_dim, maxLines = 2), top = 4)
                    }

                    if (tel != null && tel.models.isNotEmpty()) {
                        val isExpanded = w.workerId in expandedModels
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
                            "${if (isExpanded) "▾" else "▸"} Available models (${tel.models.size})",
                            12f,
                            R.color.app_dim,
                            bold = true,
                        ).apply {
                            setPadding(0, Ui.dp(context, 4), 0, Ui.dp(context, 2))
                            setOnClickListener {
                                val nowOpen = w.workerId !in expandedModels
                                if (nowOpen) expandedModels.add(w.workerId) else expandedModels.remove(w.workerId)
                                toggle.text = "${if (nowOpen) "▾" else "▸"} Available models (${tel.models.size})"
                                modelsWrap.visibility = if (nowOpen) View.VISIBLE else View.GONE
                            }
                        }
                        add(toggle, top = 6)
                        add(modelsWrap, top = 4)
                    }

                    val hbText = w.ageSec?.let { "HB ${fmtAgeSec(it)} ago" } ?: "No heartbeat yet"
                    add(Ui.text(context, hbText, 11.5f, R.color.app_dim), top = 6)
                }
                listBox.add(card, top = if (listBox.childCount == 0) 0 else 10)
            }
        }

        val dirAgents = snap.agents.filter { it.kind != "human" }
        if (dirAgents.isNotEmpty()) {
            listBox.add(Ui.text(this, "CANONICAL DIRECTORY", 11.5f, R.color.app_dim, bold = true), top = 16)
            for (a in dirAgents) {
                val card = Ui.card(this).apply {
                    val topRow = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.CENTER_VERTICAL
                        addView(
                            Ui.text(context, "@${a.id} · ${a.displayName}", 14f, bold = true, maxLines = 1),
                            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
                        )
                        addView(Ui.pill(context, if (a.online) "ONLINE" else "OFFLINE", if (a.online) R.color.app_green else R.color.app_dim))
                    }
                    add(topRow)
                    val meta = buildList {
                        if (a.isCloud) add("cloud (chat_only)")
                        if (a.aliases.isNotEmpty()) add("aliases: " + a.aliases.joinToString(", ") { "@$it" })
                    }.joinToString(" · ")
                    if (meta.isNotBlank()) add(Ui.text(context, meta, 11.5f, R.color.app_dim), top = 4)
                }
                listBox.add(card, top = 6)
            }
        }
    }

    private fun nonHumanAgents(snap: HubSnapshot): List<DirectoryAgent> =
        snap.agents.filter { it.kind != "human" && it.active }

    private fun accessLabel(mode: String?): String = when (mode) {
        "read_write" -> "✎ Write"
        "read_only" -> "Read"
        else -> "Chat"
    }

    private fun renderProjects(snap: HubSnapshot) {
        val selId = selectedProjectId
        if (selId != null) {
            val target = snap.projects.firstOrNull { it.projectId == selId }
            if (target != null) {
                renderProjectWorkspace(snap, target)
                return
            }
            selectedProjectId = null
        }

        val topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            val hostSummary = if (snap.hosts.isNotEmpty()) {
                snap.hosts.joinToString(" · ") { "${if (it.online) "●" else "○"} ${it.label} (${it.workspaces.size})" }
            } else {
                "No host connected"
            }
            addView(
                Ui.text(context, hostSummary, 12f, R.color.app_dim, maxLines = 1),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
            )
            addView(Ui.button(context, "+ Add project", primary = true) { showAddProjectChoiceDialog(snap) })
        }
        listBox.add(topBar)

        val archivedCount = snap.projects.count { it.archived }
        if (archivedCount > 0 || showArchivedProjects) {
            listBox.add(
                CheckBox(this).apply {
                    text = "Show archived ($archivedCount)"
                    setTextColor(getColor(R.color.app_dim))
                    textSize = 12.5f
                    isChecked = showArchivedProjects
                    setOnCheckedChangeListener { _, checked ->
                        showArchivedProjects = checked
                        renderCurrentTab()
                    }
                },
                top = 4,
            )
        }

        val visible = RoomDefaults.visibleProjects(snap.projects, showArchivedProjects)
        if (visible.isEmpty()) {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No active projects yet.", 13f, R.color.app_dim)) }, top = 8)
            return
        }
        for (p in visible) {
            val statusLabel = when {
                p.archived -> "archived"
                p.kind == "workspace" && !p.available -> if (p.hostOnline) "unmounted" else "host offline"
                p.kind == "workspace" -> "● ${p.hostId}"
                else -> "discussion"
            }
            val statusColor = when {
                p.archived -> R.color.app_amber
                p.kind == "workspace" && !p.available -> R.color.app_amber
                p.kind == "workspace" -> R.color.app_green
                else -> R.color.app_dim
            }
            val card = Ui.card(this).apply {
                alpha = if (p.archived) 0.72f else 1f
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(
                        Ui.text(context, p.title, 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, statusLabel, statusColor))
                }
                add(topRow)
                val teamText = if (p.defaultTeam.isNotEmpty()) {
                    "Team: " + p.defaultTeam.joinToString(", ") { a -> "@$a (${accessLabel(p.effectiveAuthFor(a))})" }
                } else {
                    "Default team: (empty)"
                }
                add(Ui.text(context, teamText, 12.5f, R.color.app_dim, maxLines = 2), top = 5)
                add(Ui.text(context, "${p.chatCount} chat${if (p.chatCount == 1) "" else "s"}  ·  Open workspace ›", 11.5f, R.color.app_accent), top = 6)
                setOnClickListener {
                    if (selectedProjectId != p.projectId) clearWorkspaceDraft()
                    selectedProjectId = p.projectId
                    renderCurrentTab()
                }
            }
            listBox.add(card, top = 8)
        }
    }

    private fun renderProjectWorkspace(snap: HubSnapshot, p: ProjectSummary) {
        val headerRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(Ui.button(context, "‹ Projects") {
                clearWorkspaceDraft()
                selectedProjectId = null
                renderCurrentTab()
            })
            addView(
                Ui.text(context, p.title, 16f, bold = true, maxLines = 1),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply {
                    leftMargin = Ui.dp(context, 10)
                    rightMargin = Ui.dp(context, 8)
                },
            )
            addView(Ui.button(context, "Settings") { showProjectSettingsDialog(snap, p) })
        }
        listBox.add(headerRow)

        val statusDesc = when {
            p.kind == "discussion" -> "${p.projectId} · Discussion-only project"
            p.available -> "${p.projectId} · ● ${p.hostId} ceiling: ${p.maxMode}"
            p.hostOnline -> "${p.projectId} · ⚠ Workspace directory unavailable"
            else -> "${p.projectId} · ○ Host ${p.hostId} offline"
        }
        listBox.add(Ui.text(this, statusDesc, 12f, if (p.kind == "workspace" && !p.available) R.color.app_amber else R.color.app_dim), top = 6)

        val agents = nonHumanAgents(snap)
        val isWs = p.kind == "workspace"
        val allowWrite = isWs && p.maxMode == "read_write"
        val useDraft = wsDraftDirty && wsDraftProjectId == p.projectId
        val teamChecks = mutableMapOf<String, CheckBox>()
        val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
        val unsavedLabel = Ui.text(this, if (useDraft) "Unsaved changes" else "", 11.5f, R.color.app_amber, bold = true)

        fun captureDraft() {
            wsDraftProjectId = p.projectId
            wsDraftTeam = agents.filter { teamChecks[it.id]?.isChecked == true }.map { it.id }.toMutableSet()
            wsDraftAuth = if (isWs) {
                agents.associate { a -> a.id to (if (a.isCloud) "chat_only" else (accessPickers[a.id]?.mode ?: "chat_only")) }.toMutableMap()
            } else mutableMapOf()
            wsDraftDirty = true
            unsavedLabel.text = "Unsaved changes"
        }

        val teamCard = Ui.card(this).apply {
            add(Ui.text(context, "Folder Access & Team", 14f, bold = true))
            add(Ui.text(context, "Default team and workspace Read / ✎ Write permissions are strictly independent.", 11.5f, R.color.app_dim), top = 3)
            for (a in agents) {
                val row = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
                val initChecked = if (useDraft) a.id in wsDraftTeam.orEmpty() else a.id in p.defaultTeam
                val initMode = if (useDraft) wsDraftAuth?.get(a.id) ?: "chat_only" else p.effectiveAuthFor(a.id)
                val cb = CheckBox(context).apply {
                    text = "@${a.id}"
                    setTextColor(context.getColor(R.color.app_text))
                    isChecked = initChecked
                    setOnCheckedChangeListener { _, _ -> captureDraft() }
                }
                teamChecks[a.id] = cb
                row.addView(cb, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
                if (isWs) {
                    if (a.isCloud) {
                        row.addView(Ui.text(context, "chat_only (cloud)", 11.5f, R.color.app_dim))
                    } else {
                        val picker = Ui.accessPicker(context, initMode, allowWrite) { captureDraft() }
                        accessPickers[a.id] = picker
                        row.addView(picker.view)
                    }
                }
                add(row, top = 4)
            }
            val actionRow = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val saveBtn = Ui.button(context, "Save team & permissions", primary = true) {
                val team = agents.filter { teamChecks[it.id]?.isChecked == true }.map { it.id }
                val auth = if (isWs) {
                    agents.associate { a -> a.id to (if (a.isCloud) "chat_only" else (accessPickers[a.id]?.mode ?: "chat_only")) }
                } else null
                Thread {
                    val res = AgentHubClient.updateProject(applicationContext, p.projectId, p.title, p.archived, team, auth)
                    runOnUiThread {
                        res.onSuccess {
                            clearWorkspaceDraft()
                            Toast.makeText(this@MainActivity, "Saved", Toast.LENGTH_SHORT).show()
                            syncAndRender()
                        }.onFailure {
                            Toast.makeText(this@MainActivity, "Save failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            actionRow.addView(saveBtn)
            actionRow.addView(unsavedLabel, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(context, 10) })
            add(actionRow, top = 10)
        }
        listBox.add(teamCard, top = 10)

        val projChats = snap.chats.filter { it.projectId == p.projectId && !it.archived }
        val chatsHead = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(Ui.text(context, "Chats (${projChats.size})", 14f, bold = true), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            addView(Ui.button(context, "+ New chat", primary = true) { showNewChatDialog(p.projectId) })
        }
        listBox.add(chatsHead, top = 14)

        if (projChats.isEmpty()) {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No chats in this project yet.", 13f, R.color.app_dim)) }, top = 8)
            return
        }
        for (c in projChats) {
            val card = Ui.card(this).apply {
                add(Ui.text(context, "${if (c.pinned) "📌 " else ""}${c.title}", 15f, bold = true, maxLines = 1))
                val ts = if (c.lastMessageAt > 0.0) "${fmtAgeSec(System.currentTimeMillis() / 1000.0 - c.lastMessageAt)} ago" else ""
                add(Ui.text(context, listOfNotNull("#${c.lastSeq}", ts.ifBlank { null }).joinToString(" · "), 11.5f, R.color.app_dim), top = 3)
                setOnClickListener { openChat(c.chatId, c.title) }
            }
            listBox.add(card, top = 8)
        }
    }

    private fun showAddProjectChoiceDialog(snap: HubSnapshot) {
        AlertDialog.Builder(this)
            .setTitle("Add project")
            .setItems(arrayOf("Browse discovered host workspaces", "Create discussion-only project")) { _, which ->
                if (which == 0) showCatalogPickerDialog(snap) else showDiscussionProjectDialog(snap)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showCatalogPickerDialog(snap: HubSnapshot) {
        val registeredIds = snap.projects.map { it.projectId }.toSet()
        val entries = snap.hosts.flatMap { h -> h.workspaces.map { ws -> h to ws } }
        if (entries.isEmpty()) {
            Toast.makeText(this, "No workspaces discovered by any host yet.", Toast.LENGTH_LONG).show()
            return
        }
        val pad = Ui.dp(this, 14)
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val search = EditText(this).apply { hint = "Filter workspaces…" }
        val scroll = ScrollView(this)
        val rows = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        scroll.addView(rows)
        root.addView(search)
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 360)).apply { topMargin = Ui.dp(this@MainActivity, 8) })

        var dlg: AlertDialog? = null
        fun rebuild(q: String) {
            rows.removeAllViews()
            val needle = q.trim().lowercase()
            val matches = entries.filter { (h, ws) ->
                needle.isEmpty() || ws.name.lowercase().contains(needle) || ws.slug.lowercase().contains(needle) || h.hostId.lowercase().contains(needle)
            }.take(60)
            for ((h, ws) in matches) {
                val isReg = ws.slug in registeredIds
                val item = Ui.card(this).apply {
                    add(Ui.text(context, ws.name, 14f, bold = true, maxLines = 1))
                    add(Ui.text(context, "${ws.slug} · ${h.hostId} · ${if (isReg) "registered" else ws.maxMode}", 11.5f, R.color.app_dim, maxLines = 1), top = 2)
                    alpha = if (isReg) 0.5f else 1f
                    setOnClickListener {
                        if (!isReg) {
                            dlg?.dismiss()
                            showRegisterWorkspaceDialog(snap, h, ws)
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
            .setTitle("Browse host workspaces (${entries.size})")
            .setView(root)
            .setNegativeButton("Close", null)
            .show()
    }

    private fun showRegisterWorkspaceDialog(snap: HubSnapshot, h: HostInfo, ws: HostWorkspace) {
        val agents = nonHumanAgents(snap)
        val allowWrite = ws.maxMode == "read_write"
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val titleIn = EditText(this).apply { setText(ws.name) }
        box.addView(Ui.text(this, "Display title", 12f, R.color.app_dim))
        box.addView(titleIn)
        box.addView(Ui.text(this, "Default team & folder access (separate)", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 4) })
        val teamChecks = mutableMapOf<String, CheckBox>()
        val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
        for (a in agents) {
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val cb = CheckBox(this).apply { text = "@${a.id}"; isChecked = false }
            teamChecks[a.id] = cb
            row.addView(cb, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            if (a.isCloud) {
                row.addView(Ui.text(this, "chat_only (cloud)", 11.5f, R.color.app_dim))
            } else {
                val picker = Ui.accessPicker(this, "chat_only", allowWrite)
                accessPickers[a.id] = picker
                row.addView(picker.view)
            }
            box.addView(row, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = Ui.dp(this@MainActivity, 4) })
        }
        AlertDialog.Builder(this)
            .setTitle("Register ${ws.name}")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Add project") { _, _ ->
                val team = agents.filter { teamChecks[it.id]?.isChecked == true }.map { it.id }
                val auth = agents.associate { a -> a.id to (if (a.isCloud) "chat_only" else (accessPickers[a.id]?.mode ?: "chat_only")) }
                Thread {
                    val res = AgentHubClient.registerProject(applicationContext, "workspace", ws.slug, h.hostId, titleIn.text.toString().trim().ifBlank { ws.name }, team, auth)
                    runOnUiThread {
                        res.onSuccess {
                            selectedProjectId = it.projectId
                            syncAndRender()
                        }.onFailure { Toast.makeText(this, "Register failed: ${it.message}", Toast.LENGTH_LONG).show() }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showDiscussionProjectDialog(snap: HubSnapshot) {
        val agents = nonHumanAgents(snap)
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val titleIn = EditText(this).apply { hint = "e.g. Physics Ideas" }
        box.addView(Ui.text(this, "Project title", 12f, R.color.app_dim))
        box.addView(titleIn)
        val teamChecks = agents.associate { a ->
            a.id to CheckBox(this).apply { text = "@${a.id}"; isChecked = false }.also { box.addView(it) }
        }
        AlertDialog.Builder(this)
            .setTitle("New discussion project")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Create") { _, _ ->
                val title = titleIn.text.toString().trim()
                if (title.isEmpty()) return@setPositiveButton
                val team = agents.filter { teamChecks[it.id]?.isChecked == true }.map { it.id }
                Thread {
                    val res = AgentHubClient.registerProject(applicationContext, "discussion", null, null, title, team, emptyMap())
                    runOnUiThread {
                        res.onSuccess { syncAndRender() }
                            .onFailure { Toast.makeText(this, "Create failed: ${it.message}", Toast.LENGTH_LONG).show() }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showProjectSettingsDialog(snap: HubSnapshot, p: ProjectSummary) {
        val titleIn = EditText(this).apply { setText(p.title) }
        val archCheck = CheckBox(this).apply { text = "Archive project"; isChecked = p.archived }
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad / 2, pad, 0)
            addView(Ui.text(context, "Display title", 12f, R.color.app_dim))
            addView(titleIn)
            addView(archCheck)
        }
        AlertDialog.Builder(this)
            .setTitle(p.projectId)
            .setView(box)
            .setPositiveButton("Save") { _, _ ->
                Thread {
                    val res = AgentHubClient.updateProject(applicationContext, p.projectId, titleIn.text.toString().trim().ifBlank { p.projectId }, archCheck.isChecked, p.defaultTeam, null)
                    runOnUiThread {
                        res.onSuccess { syncAndRender() }
                            .onFailure { Toast.makeText(this, "Save failed: ${it.message}", Toast.LENGTH_LONG).show() }
                    }
                }.start()
            }
            .setNeutralButton("Remove") { _, _ ->
                AlertDialog.Builder(this)
                    .setTitle("Remove ${p.title}?")
                    .setMessage("Removes the project from Agent Hub. Local files are untouched.")
                    .setPositiveButton("Remove") { _, _ ->
                        Thread {
                            val res = AgentHubClient.deleteProject(applicationContext, p.projectId)
                            runOnUiThread {
                                res.onSuccess {
                                    clearWorkspaceDraft()
                                    selectedProjectId = null
                                    syncAndRender()
                                }.onFailure { Toast.makeText(this, "Remove failed: ${it.message}", Toast.LENGTH_LONG).show() }
                            }
                        }.start()
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showNewChatDialog(presetProjectId: String? = null) {
        val snap = lastSnapshot ?: return
        val visibleProjs = snap.projects.filter { !it.archived }
        val projOptions = listOf<Pair<String?, String>>(null to "Standalone (no project)") +
            visibleProjs.map { it.projectId to it.title }
        val agents = nonHumanAgents(snap)
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val projSpin = Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, projOptions.map { it.second })
            val idx = projOptions.indexOfFirst { it.first == presetProjectId }.coerceAtLeast(0)
            setSelection(idx)
        }
        val titleInput = EditText(this).apply { hint = "e.g. Section 10 review" }
        val memModes = listOf("inherit", "custom", "all")
        val memLabels = listOf("Use project team (inherit)", "Customize participants", "All active agents")
        val memSpin = Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, memLabels)
        }
        val customBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; visibility = View.GONE }
        val customChecks = agents.associate { a ->
            a.id to CheckBox(this).apply { text = "@${a.id}" }.also { customBox.addView(it) }
        }
        fun applyDefaults(pos: Int) {
            val pid = projOptions.getOrNull(pos)?.first
            val pObj = pid?.let { id -> visibleProjs.firstOrNull { it.projectId == id } }
            val defMode = RoomDefaults.defaultMembership(pObj)
            memSpin.setSelection(memModes.indexOf(defMode).coerceAtLeast(0))
            val pre = RoomDefaults.defaultCustomParticipants(pObj, agents.map { it.id })
            for ((aid, cb) in customChecks) cb.isChecked = aid in pre
            customBox.visibility = if (defMode == "custom") View.VISIBLE else View.GONE
        }
        applyDefaults(projSpin.selectedItemPosition.coerceAtLeast(0))
        projSpin.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) = applyDefaults(pos)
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
                val pid = projOptions.getOrNull(projSpin.selectedItemPosition)?.first
                val title = titleInput.text.toString().trim().ifBlank { "New chat" }
                val mode = memModes.getOrElse(memSpin.selectedItemPosition) { "custom" }
                val participants = if (mode == "custom") agents.filter { customChecks[it.id]?.isChecked == true }.map { it.id } else null
                Thread {
                    val res = AgentHubClient.createChat(applicationContext, pid, title, mode, participants)
                    runOnUiThread {
                        res.onSuccess { chat -> openChat(chat.chatId, chat.title) }
                            .onFailure { Toast.makeText(this, "Create failed: ${it.message}", Toast.LENGTH_LONG).show() }
                    }
                }.start()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }
}
