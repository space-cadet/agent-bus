package dev.agentbus.hub

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.text.Editable
import android.text.TextUtils
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.webkit.JavascriptInterface
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject

class ProjectActivity : Activity() {
    private lateinit var project: String
    private var activeThread = ""
    private var board: ProjectBoard? = null
    private var pageReady = false
    private var pendingScroll = true

    private lateinit var titleText: TextView
    private lateinit var subText: TextView
    private lateinit var locksBtn: TextView
    private lateinit var webView: WebView
    private lateinit var replyBar: LinearLayout
    private lateinit var replyText: TextView
    private lateinit var mentionScroll: HorizontalScrollView
    private lateinit var mentionRow: LinearLayout
    private lateinit var toSpinner: Spinner
    private lateinit var input: EditText
    private lateinit var sendBtn: TextView

    private var recipients: List<String> = listOf("all")
    private var replySubject = ""

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        project = intent.getStringExtra("project") ?: "default"
        activeThread = intent.getStringExtra("thread") ?: ""

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(getColor(R.color.app_bg))
        }

        // Top header bar
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(getColor(R.color.app_card))
            setPadding(Ui.dp(context, 10), Ui.dp(context, 10), Ui.dp(context, 10), Ui.dp(context, 10))
        }
        val backBtn = Ui.text(this, "‹", 26f, R.color.app_accent, bold = true).apply {
            setPadding(Ui.dp(context, 6), 0, Ui.dp(context, 12), 0)
            setOnClickListener { finish() }
        }
        val titleCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setOnClickListener { pickThreadDialog() }
        }
        titleText = Ui.text(this, activeThread.ifBlank { project }, 16f, bold = true, maxLines = 1)
        subText = Ui.text(this, project, 11.5f, R.color.app_dim, maxLines = 1)
        titleCol.addView(titleText)
        titleCol.addView(subText)

        locksBtn = Ui.button(this, "Locks") { showLocksDialog() }
        val refreshBtn = Ui.iconButton(this, "⟳") { loadBoard(scrollBottom = false) }

        bar.addView(backBtn)
        bar.addView(titleCol, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        bar.addView(locksBtn, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@ProjectActivity, 6) })
        bar.addView(refreshBtn)
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(View(this).apply { setBackgroundColor(getColor(R.color.app_border)) }, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 1)))

        // WebView for chronological chat + KaTeX LaTeX
        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#090f1d"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            addJavascriptInterface(Bridge(), "AndroidBridge")
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    pageReady = true
                    renderMessages(scrollBottom = true)
                }
            }
        }
        webView.loadDataWithBaseURL("https://quantumofgravity.com/", ChatHtml.TEMPLATE, "text/html", "UTF-8", null)
        root.addView(webView, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))

        // Reply quote bar
        replyBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            visibility = View.GONE
            setBackgroundColor(getColor(R.color.app_card_alt))
            setPadding(Ui.dp(context, 12), Ui.dp(context, 6), Ui.dp(context, 8), Ui.dp(context, 6))
        }
        replyText = Ui.text(this, "", 12f, R.color.app_text, maxLines = 1)
        val clearReply = Ui.text(this, "×", 18f, R.color.app_dim, bold = true).apply {
            setPadding(Ui.dp(context, 10), 0, Ui.dp(context, 4), 0)
            setOnClickListener { clearReply() }
        }
        replyBar.addView(replyText, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        replyBar.addView(clearReply)
        root.addView(replyBar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // @mention horizontal suggestion bar
        mentionScroll = HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            visibility = View.GONE
            setBackgroundColor(getColor(R.color.app_card))
        }
        mentionRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(Ui.dp(context, 10), Ui.dp(context, 6), Ui.dp(context, 10), Ui.dp(context, 2))
        }
        mentionScroll.addView(mentionRow)
        root.addView(mentionScroll, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // Sticky bottom composer
        root.addView(View(this).apply { setBackgroundColor(getColor(R.color.app_border)) }, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 1)))
        val composer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(getColor(R.color.app_card))
            setPadding(Ui.dp(context, 10), Ui.dp(context, 8), Ui.dp(context, 10), Ui.dp(context, 10))
        }

        val inputRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.BOTTOM
            val p = Ui.dp(context, 6)
            setPadding(Ui.dp(context, 10), p, p, p)
            background = GradientDrawable().apply {
                setColor(context.getColor(R.color.app_bg))
                cornerRadius = Ui.dp(context, 12).toFloat()
                setStroke(Ui.dp(context, 1), context.getColor(R.color.app_border))
            }
        }
        input = EditText(this).apply {
            hint = "Message… (@mention, \$...\$ LaTeX)"
            setHintTextColor(context.getColor(R.color.app_dim))
            setTextColor(context.getColor(R.color.app_text))
            textSize = 14.5f
            background = null
            maxLines = 5
            setPadding(0, Ui.dp(context, 4), Ui.dp(context, 6), Ui.dp(context, 4))
        }
        input.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(s: Editable?) { updateMentionSuggestions() }
        })
        sendBtn = TextView(this).apply {
            text = "↑"
            textSize = 18f
            setTypeface(typeface, Typeface.BOLD)
            gravity = Gravity.CENTER
            setTextColor(Color.WHITE)
            background = GradientDrawable().apply {
                setColor(context.getColor(R.color.app_accent))
                cornerRadius = Ui.dp(context, 9).toFloat()
            }
            setOnClickListener { sendMessage() }
        }
        inputRow.addView(input, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        inputRow.addView(sendBtn, LinearLayout.LayoutParams(Ui.dp(this, 36), Ui.dp(this, 36)).apply { leftMargin = Ui.dp(this@ProjectActivity, 6) })
        composer.addView(inputRow, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // Compact bottom row: To selector + quick @ button
        val metaRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(Ui.dp(context, 2), Ui.dp(context, 6), 0, 0)
        }
        metaRow.addView(Ui.text(this, "To:", 12f, R.color.app_dim, bold = true))
        toSpinner = Spinner(this)
        syncRecipientSpinner("all")
        metaRow.addView(toSpinner, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { leftMargin = Ui.dp(this@ProjectActivity, 6) })
        val atBtn = Ui.button(this, "@") {
            val pos = input.selectionStart.coerceAtLeast(0)
            input.text.insert(pos, "@")
            input.requestFocus()
        }
        metaRow.addView(atBtn)
        composer.addView(metaRow, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        root.addView(composer, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        root.setOnApplyWindowInsetsListener { v, insets ->
            val top: Int; val bottom: Int; val left: Int; val right: Int
            if (Build.VERSION.SDK_INT >= 30) {
                val b = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.ime() or WindowInsets.Type.displayCutout())
                top = b.top; bottom = b.bottom; left = b.left; right = b.right
            } else {
                @Suppress("DEPRECATION")
                top = insets.systemWindowInsetTop
                @Suppress("DEPRECATION")
                bottom = insets.systemWindowInsetBottom
                @Suppress("DEPRECATION")
                left = insets.systemWindowInsetLeft
                @Suppress("DEPRECATION")
                right = insets.systemWindowInsetRight
            }
            v.setPadding(left, top, right, bottom)
            insets
        }
        setContentView(root)
        root.requestApplyInsets()

        loadBoard(scrollBottom = true)
    }

    private inner class Bridge {
        @JavascriptInterface
        fun onReply(id: Int, from: String, subject: String) {
            runOnUiThread {
                replySubject = if (subject.isBlank()) "" else if (subject.startsWith("Re:")) subject else "Re: $subject"
                replyText.text = "Replying to #$id ($from)"
                replyBar.visibility = View.VISIBLE
                val idx = recipients.indexOf(from.lowercase())
                if (idx >= 0) toSpinner.setSelection(idx)
                input.requestFocus()
            }
        }
    }

    private fun clearReply() {
        replySubject = ""
        replyBar.visibility = View.GONE
    }

    private fun syncRecipientSpinner(prefer: String) {
        val prev = toSpinner.selectedItem as? String ?: prefer
        val set = linkedSetOf("all", "neon", "codex", "claude", "dot", "deepak")
        BusCache.load(this)?.connectedAgents?.forEach { if (it.agent.isNotBlank()) set.add(it.agent.lowercase()) }
        board?.messages?.forEach {
            if (it.from.isNotBlank()) set.add(it.from.lowercase())
            it.to.split(',').map { t -> t.trim().lowercase() }.filter { t -> t.isNotBlank() }.forEach { t -> set.add(t) }
        }
        recipients = set.toList()
        val adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, recipients)
        toSpinner.adapter = adapter
        val idx = recipients.indexOf(prev.lowercase()).takeIf { it >= 0 } ?: 0
        toSpinner.setSelection(idx)
    }

    private fun updateMentionSuggestions() {
        val pos = input.selectionStart.coerceAtLeast(0)
        val before = input.text.toString().substring(0, pos.coerceAtMost(input.text.length))
        val match = Regex("(?:^|\\s)@([a-z0-9_-]*)$", RegexOption.IGNORE_CASE).find(before)
        if (match == null) {
            mentionScroll.visibility = View.GONE
            return
        }
        val query = match.groupValues[1].lowercase()
        val hits = recipients.filter { it.startsWith(query) }.take(8)
        if (hits.isEmpty()) {
            mentionScroll.visibility = View.GONE
            return
        }
        mentionRow.removeAllViews()
        for (name in hits) {
            val chip = Ui.pill(this, "@$name", R.color.app_accent).apply {
                setOnClickListener {
                    val start = pos - query.length - 1
                    input.text.replace(start.coerceAtLeast(0), pos, "@$name ")
                }
            }
            mentionRow.addView(chip, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { rightMargin = Ui.dp(this@ProjectActivity, 6) })
        }
        mentionScroll.visibility = View.VISIBLE
    }

    private fun loadBoard(scrollBottom: Boolean) {
        pendingScroll = scrollBottom
        Thread {
            val res = AgentBusClient.fetchBoard(applicationContext, project)
            runOnUiThread {
                res.onSuccess { b ->
                    board = b
                    if (activeThread.isBlank()) activeThread = b.threads.firstOrNull() ?: "general"
                    locksBtn.text = if (b.locks.isEmpty()) "Locks" else "Locks (${b.locks.size})"
                    syncRecipientSpinner(toSpinner.selectedItem as? String ?: "all")
                    renderMessages(pendingScroll)
                }.onFailure {
                    Toast.makeText(this, "Load failed: ${it.message}", Toast.LENGTH_LONG).show()
                }
            }
        }.start()
    }

    private fun renderMessages(scrollBottom: Boolean) {
        val b = board ?: return
        val threadMsgs = b.messages.filter { it.threadId == activeThread }.sortedBy { it.id }
        titleText.text = activeThread.ifBlank { project }
        val threadsHint = if (b.threads.size > 1) " · ▾ ${b.threads.size} chats" else ""
        subText.text = "$project · ${threadMsgs.size} msg${if (threadMsgs.size == 1) "" else "s"}$threadsHint"
        if (!pageReady) return

        val arr = JSONArray()
        for (m in threadMsgs) {
            arr.put(JSONObject().apply {
                put("id", m.id)
                put("from", m.from)
                put("to", m.to)
                put("kind", m.kind)
                put("subject", m.subject)
                put("body", m.body)
                put("createdAt", m.createdAt)
                if (m.deliveries.isNotEmpty()) {
                    put("deliveries", JSONArray().apply {
                        for (d in m.deliveries) {
                            put(JSONObject().apply {
                                put("agent", d.agent)
                                put("instance_id", d.instanceId)
                                put("state", d.state)
                            })
                        }
                    })
                }
            })
        }
        val js = "window.renderMessages(${arr}, $scrollBottom);"
        webView.evaluateJavascript(js, null)
    }

    private fun sendMessage() {
        val body = input.text.toString().trim()
        if (body.isEmpty()) return
        val autoSubj = body.lineSequence().firstOrNull()?.replace(Regex("[$\\\\`]"), "")?.take(72).orEmpty().ifBlank { "Message" }
        val subj = replySubject.ifBlank { autoSubj }
        val to = (toSpinner.selectedItem as? String)?.ifBlank { "all" } ?: "all"
        val tid = activeThread.ifBlank { "general" }
        sendBtn.isEnabled = false
        Thread {
            val res = AgentBusClient.postMessage(applicationContext, project, to, tid, "instruction", subj, body)
            runOnUiThread {
                sendBtn.isEnabled = true
                res.onSuccess {
                    input.setText("")
                    clearReply()
                    loadBoard(scrollBottom = true)
                }.onFailure {
                    Toast.makeText(this, "Send failed: ${it.message}", Toast.LENGTH_LONG).show()
                }
            }
        }.start()
    }

    private fun pickThreadDialog() {
        val list = board?.threads ?: return
        if (list.isEmpty()) return
        val items = list.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Switch chat ($project)")
            .setItems(items) { _, which ->
                activeThread = items[which]
                clearReply()
                renderMessages(scrollBottom = true)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showLocksDialog() {
        val locks = board?.locks.orEmpty()
        if (locks.isEmpty()) {
            Toast.makeText(this, "No active locks in $project", Toast.LENGTH_SHORT).show()
            return
        }
        val labels = locks.map { "${it.resource} (${it.owner}, ${it.expiresInMin}m)" }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Active Locks ($project)")
            .setItems(labels) { _, which ->
                val lk = locks[which]
                AlertDialog.Builder(this)
                    .setTitle("Force unlock?")
                    .setMessage("${lk.resource}\nHeld by ${lk.owner}")
                    .setPositiveButton("Unlock") { _, _ ->
                        Thread {
                            val res = AgentBusClient.forceUnlock(applicationContext, project, lk.resource)
                            runOnUiThread {
                                res.onSuccess { loadBoard(scrollBottom = false) }
                                    .onFailure { Toast.makeText(this, "Failed: ${it.message}", Toast.LENGTH_LONG).show() }
                            }
                        }.start()
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
            .setNegativeButton("Close", null)
            .show()
    }
}
