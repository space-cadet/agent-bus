package dev.agentbus.hub

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import dev.agentbus.hub.Ui.add

class MainActivity : Activity() {
    private data class ChatEntry(
        val project: String,
        val threadId: String,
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
    private lateinit var tabSessions: TextView
    private lateinit var tabProjects: TextView
    private lateinit var listBox: LinearLayout

    private var activeTab = "chats"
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
        tabSessions = makeTab("Sessions") { activeTab = "sessions"; renderCurrentTab() }
        tabProjects = makeTab("Projects") { activeTab = "projects"; renderCurrentTab() }
        tabBar.addView(tabChats, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabSessions, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabProjects, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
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
            val board = AgentBusClient.fetchBoard(applicationContext, p.slug).getOrNull() ?: continue
            val grouped = board.messages.groupBy { it.threadId }
            for ((tid, msgs) in grouped) {
                val latest = msgs.maxByOrNull { it.id } ?: continue
                entries.add(
                    ChatEntry(
                        project = p.slug,
                        threadId = tid,
                        count = msgs.size,
                        latestFrom = latest.from,
                        latestPreview = latest.subject.ifBlank { latest.body },
                        latestAt = latest.createdAt,
                    )
                )
            }
        }
        return entries.sortedByDescending { it.latestAt }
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
        tabSessions.text = "Sessions (${snap.sessions.size})"
        tabProjects.text = "Projects (${snap.projects.size})"
        renderCurrentTab()
    }

    private fun renderCurrentTab() {
        val snap = lastSnapshot ?: return
        styleTab(tabChats, activeTab == "chats")
        styleTab(tabSessions, activeTab == "sessions")
        styleTab(tabProjects, activeTab == "projects")
        listBox.removeAllViews()
        when (activeTab) {
            "chats" -> renderChats(snap)
            "sessions" -> renderSessions(snap)
            else -> renderProjects(snap)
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
                        Ui.text(context, c.threadId, 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, c.project, R.color.app_accent))
                }
                add(topRow)
                add(Ui.text(context, "${c.latestFrom}: ${c.latestPreview}", 12.5f, R.color.app_dim, maxLines = 1), top = 5)
                val ts = fmtRelativeIso(c.latestAt)
                val foot = if (ts.isNotBlank()) "${c.count} msg${if (c.count == 1) "" else "s"} · $ts" else "${c.count} msg${if (c.count == 1) "" else "s"}"
                add(Ui.text(context, foot, 11f, R.color.app_dim), top = 4)
                setOnClickListener { openChat(c.project, c.threadId) }
            }
            listBox.add(card, top = if (listBox.childCount == 0) 0 else 8)
        }
    }

    private fun renderSessions(snap: OverviewSnapshot) {
        if (snap.sessions.isEmpty()) {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No ongoing sessions reported yet.", 13f, R.color.app_dim)) })
            return
        }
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

    private fun renderProjects(snap: OverviewSnapshot) {
        if (snap.projects.isEmpty()) {
            listBox.add(Ui.card(this).apply { add(Ui.text(context, "No projects yet.", 13f, R.color.app_dim)) })
            return
        }
        for (p in snap.projects) {
            val badgeLabel = when {
                p.blocked > 0 -> "${p.blocked} blocked"
                p.unread > 0 -> "${p.unread} unread"
                p.activeSessions > 0 -> "${p.activeSessions} active"
                else -> "idle"
            }
            val badgeColor = when {
                p.blocked > 0 -> R.color.app_red
                p.unread > 0 -> R.color.app_amber
                p.activeSessions > 0 -> R.color.app_green
                else -> R.color.app_dim
            }
            val card = Ui.card(this).apply {
                val topRow = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(
                        Ui.text(context, p.slug, 15f, bold = true, maxLines = 1),
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = Ui.dp(context, 8) },
                    )
                    addView(Ui.pill(context, badgeLabel, badgeColor))
                }
                add(topRow)
                val sub = if (p.latestSubject.isNotBlank()) "${p.latestFrom}: ${p.latestSubject}" else "${p.activeSessions} sessions · ${p.activeLocks} locks"
                add(Ui.text(context, sub, 12.5f, R.color.app_dim, maxLines = 1), top = 5)
                setOnClickListener { openChat(p.slug, p.latestThread) }
            }
            listBox.add(card, top = if (listBox.childCount == 0) 0 else 8)
        }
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

    private fun showNewChatDialog() {
        val projects = lastSnapshot?.projects?.map { it.slug }?.takeIf { it.isNotEmpty() } ?: listOf("agent-bus", "default")
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val projSpin = Spinner(this).apply {
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, projects)
        }
        val threadInput = EditText(this).apply {
            hint = "Chat / Thread ID"
            setText("chat-${(System.currentTimeMillis() / 1000L).toString(36).takeLast(4)}")
        }
        box.addView(Ui.text(this, "Project", 12f, R.color.app_dim))
        box.addView(projSpin)
        box.addView(Ui.text(this, "Thread ID", 12f, R.color.app_dim))
        box.addView(threadInput)
        AlertDialog.Builder(this)
            .setTitle("New chat")
            .setView(box)
            .setPositiveButton("Open") { _, _ ->
                val proj = projSpin.selectedItem as String
                val tid = threadInput.text.toString().trim().ifBlank { "general" }
                openChat(proj, tid)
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
