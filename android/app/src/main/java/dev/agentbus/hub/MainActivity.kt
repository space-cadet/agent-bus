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
    private lateinit var listBox: LinearLayout

    private var activeTab = "chats"
    private var showArchivedProjects = false
    private var selectedProjectSlug: String? = null
    private var wsDraftSlug: String? = null
    private var wsDraftTeam: MutableSet<String>? = null
    private var wsDraftAuth: MutableMap<String, String>? = null
    private var wsDraftDirty = false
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
        tabBar.addView(tabChats, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabProjects, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabAgents, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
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
        textSize = 12.5f
        gravity = Gravity.CENTER
        setPadding(Ui.dp(context, 8), Ui.dp(context, 8), Ui.dp(context, 8), Ui.dp(context, 8))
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
            agentsLine.text = snap.instances.joinToString("  ·  ") {
                val label = if (it.location.isNotBlank()) "${it.agent}@${it.location}" else it.agent
                "${if (it.online) "●" else "○"} $label"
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
        renderCurrentTab()
    }

    private fun renderCurrentTab() {
        val snap = lastSnapshot ?: return
        styleTab(tabChats, activeTab == "chats")
        styleTab(tabProjects, activeTab == "projects")
        styleTab(tabAgents, activeTab == "agents")
        listBox.removeAllViews()
        when (activeTab) {
            "chats" -> renderChats(snap)
            "projects" -> renderProjects(snap)
            else -> renderAgents(snap)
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

    private fun renderAgents(snap: OverviewSnapshot) {
        if (snap.instances.isNotEmpty()) {
            for (inst in snap.instances) {
                val statusLabel = when {
                    !inst.online -> "OFFLINE"
                    inst.wakeMode == "email" -> "ON WAKE"
                    else -> "ONLINE"
                }
                val statusColor = when {
                    !inst.online -> R.color.app_dim
                    inst.wakeMode == "email" -> R.color.app_amber
                    else -> R.color.app_green
                }
                val assigned = snap.projects.filter { !it.archived && inst.agent in it.defaultTeam }
                val card = Ui.card(this).apply {
                    val topRow = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.CENTER_VERTICAL
                        addView(
                            Ui.text(context, inst.agent, 15f, bold = true, maxLines = 1),
                            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                        )
                        addView(Ui.pill(context, statusLabel, statusColor))
                    }
                    add(topRow)
                    val hostMeta = listOfNotNull(
                        inst.location.ifBlank { null },
                        inst.wakeMode.ifBlank { null }?.let { "wake: $it" },
                        inst.autonomy.ifBlank { null }?.let { "autonomy: $it" },
                    ).joinToString(" · ")
                    add(Ui.text(context, hostMeta.ifBlank { inst.instanceId }, 12f, R.color.app_dim, maxLines = 1), top = 4)
                    if (assigned.isNotEmpty()) {
                        val projStr = assigned.joinToString(", ") { p ->
                            val req = p.workspaceAuth[inst.agent] ?: "chat_only"
                            val eff = p.effectiveAuthFor(inst.agent)
                            val m = when (eff) {
                                "read_write" -> "✎ Write"
                                "read_only" -> if (req == "read_write") "Read (capped)" else "Read"
                                else -> "Chat"
                            }
                            "${p.title.ifBlank { p.slug }} ($m)"
                        }
                        add(Ui.text(context, "Projects: $projStr", 12.5f, R.color.app_text, maxLines = 2), top = 5)
                    }
                }
                listBox.add(card, top = if (listBox.childCount == 0) 0 else 8)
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
