package dev.agentbus.hub

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import dev.agentbus.hub.Ui.add

class MainActivity : Activity() {
    private lateinit var statusLine: TextView
    private lateinit var connectCard: LinearLayout
    private lateinit var contentBox: LinearLayout
    private lateinit var statsRow: LinearLayout
    private lateinit var agentsLine: TextView
    private lateinit var attentionBox: LinearLayout
    private lateinit var tabSessions: TextView
    private lateinit var tabProjects: TextView
    private lateinit var listBox: LinearLayout

    private var activeTab = "sessions"
    private var lastSnapshot: OverviewSnapshot? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (col, bar) = Ui.screen(this, "Agent Bus", back = false)
        bar.addView(Ui.iconButton(this, "⟳") { syncAndRender() })
        bar.addView(
            Ui.button(this, "Setup") { startActivity(Intent(this, SetupActivity::class.java)) },
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@MainActivity, 4) },
        )

        statusLine = Ui.text(this, size = 12f, color = R.color.app_dim)
        col.add(statusLine)

        connectCard = Ui.card(this).apply {
            add(Ui.text(context, "Pair with Agent Bus Hub", 16f, bold = true))
            add(Ui.text(context, "Monitor ongoing sessions, reply to threads, and control agents across projects.", 13f, R.color.app_dim), top = 6)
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
        contentBox.add(attentionBox, top = 14)

        // Clean segmented tab switcher (Sessions | Projects)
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
        tabSessions = makeTab("Sessions") { activeTab = "sessions"; renderCurrentTab() }
        tabProjects = makeTab("Projects") { activeTab = "projects"; renderCurrentTab() }
        tabBar.addView(tabSessions, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        tabBar.addView(tabProjects, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        contentBox.add(tabBar, top = 14)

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
        textSize = 13f
        gravity = Gravity.CENTER
        setPadding(Ui.dp(context, 10), Ui.dp(context, 8), Ui.dp(context, 10), Ui.dp(context, 8))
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
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleLink(intent)
    }

    private fun handleLink(link: Intent?) {
        if (Pairing.handleLink(this, link) { syncAndRender() }) setIntent(Intent(this, MainActivity::class.java))
    }

    private fun syncAndRender() {
        if (!AgentBusClient.isPaired(this)) {
            render(null)
            return
        }
        statusLine.text = "Syncing…"
        Thread {
            val res = AgentBusClient.fetchOverview(applicationContext)
            runOnUiThread {
                res.onSuccess { snap ->
                    Alerts.checkAndNotify(applicationContext, snap)
                    WidgetRenderer.updateAll(applicationContext, snap)
                    if (!Alerts.hasPermission(this) && !AgentBusClient.promptedNotifications(this)) {
                        AgentBusClient.markPromptedNotifications(this)
                        Alerts.requestPermission(this)
                    }
                    render(snap)
                }.onFailure {
                    render(BusCache.load(applicationContext))
                }
            }
        }.start()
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
        addStat("${c.activeSessions} active", if (c.activeSessions > 0) R.color.app_green else R.color.app_dim)
        if (c.blockedSessions > 0) addStat("${c.blockedSessions} blocked", R.color.app_red, filled = true)
        if (c.needsInput > 0) addStat("${c.needsInput} input", R.color.app_amber, filled = true)
        addStat("${c.unread} unread", if (c.unread > 0) R.color.app_amber else R.color.app_dim)
        if (c.activeLocks > 0) addStat("${c.activeLocks} locks", R.color.app_accent)

        if (snap.connectedAgents.isNotEmpty()) {
            agentsLine.text = "Agents: " + snap.connectedAgents.joinToString("  ·  ") {
                val dot = if (it.online) "●" else "○"
                "$dot ${it.agent}"
            }
            agentsLine.visibility = View.VISIBLE
        } else {
            agentsLine.visibility = View.GONE
        }

        if (snap.attention.isNotEmpty()) {
            val card = Ui.card(this, R.color.app_amber).apply {
                add(Ui.text(context, "Needs attention (${snap.attention.size})", 13f, R.color.app_amber, bold = true))
                for (a in snap.attention.take(3)) {
                    add(Ui.text(context, "${a.project} · ${a.agent}: ${a.title}", 12.5f, maxLines = 1), top = 5)
                }
            }
            attentionBox.add(card)
            attentionBox.visibility = View.VISIBLE
        } else {
            attentionBox.visibility = View.GONE
        }

        tabSessions.text = "Sessions (${snap.sessions.size})"
        tabProjects.text = "Projects (${snap.projects.size})"
        renderCurrentTab()
    }

    private fun renderCurrentTab() {
        val snap = lastSnapshot ?: return
        styleTab(tabSessions, activeTab == "sessions")
        styleTab(tabProjects, activeTab == "projects")
        listBox.removeAllViews()
        if (activeTab == "sessions") renderSessions(snap) else renderProjects(snap)
    }

    private fun renderSessions(snap: OverviewSnapshot) {
        if (snap.sessions.isEmpty()) {
            listBox.add(Ui.card(this).apply {
                add(Ui.text(context, "No ongoing sessions reported yet.", 13f, R.color.app_dim))
            })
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
            val meta = listOfNotNull(
                s.agent,
                s.project,
                if (s.ageSec > 0) Ui.ago((s.ageSec * 1000).toLong()) else null,
            ).joinToString(" · ")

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
                if (s.summary.isNotBlank()) {
                    add(Ui.text(context, s.summary, 13f, R.color.app_text, maxLines = 2), top = 8)
                }
                val links = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    addView(Ui.link(context, "Control") { showControlDialog(s) })
                    addView(Ui.link(context, "Open project ›", R.color.app_dim) {
                        startActivity(Intent(this@MainActivity, ProjectActivity::class.java).putExtra("project", s.project))
                    })
                }
                add(links, top = 10)
                setOnClickListener { showControlDialog(s) }
            }
            listBox.add(card, top = if (listBox.childCount == 0) 0 else 10)
        }
    }

    private fun renderProjects(snap: OverviewSnapshot) {
        if (snap.projects.isEmpty()) {
            listBox.add(Ui.card(this).apply {
                add(Ui.text(context, "No projects yet.", 13f, R.color.app_dim))
            })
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
                val sub = if (p.latestSubject.isNotBlank()) {
                    "${p.latestFrom}: ${p.latestSubject}"
                } else {
                    "${p.activeSessions} sessions · ${p.activeLocks} locks"
                }
                add(Ui.text(context, sub, 12.5f, R.color.app_dim, maxLines = 1), top = 6)
                setOnClickListener {
                    startActivity(Intent(this@MainActivity, ProjectActivity::class.java).putExtra("project", p.slug))
                }
            }
            listBox.add(card, top = if (listBox.childCount == 0) 0 else 10)
        }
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
