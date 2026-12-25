package dev.agentbus.hub

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextUtils
import android.text.TextWatcher
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.webkit.ConsoleMessage
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.CheckBox
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener

class ProjectActivity : Activity() {
    private lateinit var project: String
    private var activeThread = ""
    private var board: ProjectBoard? = null
    private var pageReady = false
    private var pendingScroll = true
    private var pendingScrollAuto = false
    private var lastRenderFingerprint = ""
    @Volatile
    private var pendingPayloadJson = "[]"
    private var renderRetryScheduled = false
    private var loadInFlight = false
    private val pollHandler = Handler(Looper.getMainLooper())
    private val pollIntervalMs = 4000L
    private val pollRunnable = object : Runnable {
        override fun run() {
            loadBoard(scrollBottom = false, silent = true, autoScroll = true)
            pollHandler.postDelayed(this, pollIntervalMs)
        }
    }

    private lateinit var titleText: TextView
    private lateinit var subText: TextView
    private lateinit var wsBanner: TextView
    private lateinit var locksBtn: TextView
    private lateinit var webView: WebView
    private lateinit var replyBar: LinearLayout
    private lateinit var replyText: TextView
    private lateinit var mentionScroll: HorizontalScrollView
    private lateinit var mentionRow: LinearLayout
    private lateinit var toSpinner: Spinner
    private lateinit var kindSpinner: Spinner
    private lateinit var input: EditText
    private lateinit var sendBtn: TextView

    private var recipients: List<String> = listOf("all")
    private val messageKinds = listOf("instruction", "question", "note", "proposal", "status")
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
        val policyBtn = Ui.iconButton(this, "⚙") { showPolicyDialog() }
        val refreshBtn = Ui.iconButton(this, "⟳") { loadBoard(scrollBottom = false) }

        bar.addView(backBtn)
        bar.addView(titleCol, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        bar.addView(locksBtn, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@ProjectActivity, 6) })
        bar.addView(policyBtn)
        bar.addView(refreshBtn)
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(View(this).apply { setBackgroundColor(getColor(R.color.app_border)) }, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 1)))

        wsBanner = Ui.text(this, "", 12f, R.color.app_amber).apply {
            visibility = View.GONE
            setBackgroundColor(getColor(R.color.app_card_alt))
            setPadding(Ui.dp(context, 12), Ui.dp(context, 7), Ui.dp(context, 12), Ui.dp(context, 7))
        }
        root.addView(wsBanner, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // WebView for chronological chat + KaTeX LaTeX
        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#090f1d"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            addJavascriptInterface(Bridge(), "AndroidBridge")
            webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(cm: ConsoleMessage): Boolean {
                    val loc = "${cm.sourceId()}:${cm.lineNumber()}"
                    when (cm.messageLevel()) {
                        ConsoleMessage.MessageLevel.ERROR -> Log.e("AgentBusWebView", "[JS ERROR] ${cm.message()} ($loc)")
                        ConsoleMessage.MessageLevel.WARNING -> Log.w("AgentBusWebView", "[JS WARN] ${cm.message()} ($loc)")
                        else -> Log.d("AgentBusWebView", "[JS] ${cm.message()} ($loc)")
                    }
                    return true
                }
            }
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    pageReady = true
                    renderMessages(scrollBottom = pendingScroll, autoScroll = pendingScrollAuto)
                }

                override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
                    Log.e("AgentBusWebView", "WebView render process gone (didCrash=${detail?.didCrash()}); reloading")
                    pageReady = false
                    lastRenderFingerprint = ""
                    view?.loadDataWithBaseURL("https://quantumofgravity.com/", ChatHtml.TEMPLATE, "text/html", "UTF-8", null)
                    return true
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
        kindSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ProjectActivity, android.R.layout.simple_spinner_dropdown_item, messageKinds)
        }
        metaRow.addView(kindSpinner, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@ProjectActivity, 4) })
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

    override fun onResume() {
        super.onResume()
        pollHandler.removeCallbacks(pollRunnable)
        pollHandler.postDelayed(pollRunnable, pollIntervalMs)
        if (board != null) {
            loadBoard(scrollBottom = false, silent = true, autoScroll = true)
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

    private inner class Bridge {
        @JavascriptInterface
        fun onPageReady() {
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                pageReady = true
                lastRenderFingerprint = ""
                renderMessages(scrollBottom = pendingScroll, autoScroll = pendingScrollAuto)
            }
        }

        @JavascriptInterface
        fun getMessagesJson(): String = pendingPayloadJson

        @JavascriptInterface
        fun onJsError(message: String) {
            Log.e("AgentBusWebView", "ChatHtml JS error: $message")
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (lastRenderFingerprint.isEmpty()) {
                    Toast.makeText(this@ProjectActivity, "Chat render warning: ${message.take(120)}", Toast.LENGTH_LONG).show()
                }
            }
        }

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

        @JavascriptInterface
        fun onDeliveryTap(agent: String, state: String, error: String) {
            runOnUiThread {
                val label = if (state == "queued_offline") "queued (waiting for an idle instance)" else state.replace('_', ' ')
                if (error.isNotBlank()) {
                    AlertDialog.Builder(this@ProjectActivity)
                        .setTitle("$agent · $label")
                        .setMessage(error)
                        .setPositiveButton("OK", null)
                        .show()
                } else {
                    Toast.makeText(this@ProjectActivity, "$agent: $label", Toast.LENGTH_SHORT).show()
                }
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

    private fun loadBoard(scrollBottom: Boolean, silent: Boolean = false, autoScroll: Boolean = false) {
        if (loadInFlight && silent) return
        loadInFlight = true
        if (!silent) {
            pendingScroll = scrollBottom
            pendingScrollAuto = autoScroll
        }
        Thread {
            val res = AgentBusClient.fetchBoard(applicationContext, project)
            runOnUiThread {
                loadInFlight = false
                if (isFinishing || isDestroyed) return@runOnUiThread
                res.onSuccess { b ->
                    board = b
                    if (activeThread.isBlank()) activeThread = b.threads.firstOrNull() ?: "general"
                    locksBtn.text = if (b.locks.isEmpty()) "Locks" else "Locks (${b.locks.size})"
                    syncRecipientSpinner(toSpinner.selectedItem as? String ?: "all")
                    val useAuto = if (silent) autoScroll else pendingScrollAuto
                    val force = if (silent) scrollBottom else pendingScroll
                    renderMessages(scrollBottom = force, autoScroll = useAuto)
                }.onFailure {
                    if (!silent) {
                        Toast.makeText(this, "Load failed: ${it.message}", Toast.LENGTH_LONG).show()
                    }
                }
            }
        }.start()
    }

    private fun renderMessages(scrollBottom: Boolean, autoScroll: Boolean = false) {
        val b = board ?: return
        val meta = b.projectMeta
        val writers = if (meta != null && meta.kind == "workspace" && meta.available) {
            val eff = if (meta.effectiveWorkspaceAuth.isNotEmpty()) meta.effectiveWorkspaceAuth else meta.workspaceAuth
            eff.filterValues { it == "read_write" }.keys.sorted()
        } else emptyList()
        if (meta != null && meta.kind == "workspace" && !meta.available) {
            wsBanner.text = if (!meta.hostOnline) {
                "⚠ Host ${meta.host} is offline — workspace files unavailable"
            } else {
                "⚠ Workspace directory unavailable (unmounted drive or moved folder)"
            }
            wsBanner.visibility = View.VISIBLE
        } else if (writers.isNotEmpty()) {
            wsBanner.text = "✎ Write enabled: ${writers.joinToString(", ")}"
            wsBanner.visibility = View.VISIBLE
        } else {
            wsBanner.visibility = View.GONE
        }

        val threadMsgs = b.messages.filter { it.threadId == activeThread }.sortedBy { it.id }
        val displayTitle = b.threadTitles[activeThread]?.ifBlank { activeThread } ?: activeThread.ifBlank { project }
        val projTitle = meta?.title?.ifBlank { project } ?: project
        val effTeam = b.effectiveParticipants[activeThread].orEmpty()
        titleText.text = displayTitle
        val threadsHint = if (b.threads.size > 1) " · ▾ ${b.threads.size}" else ""
        val teamHint = if (effTeam.isNotEmpty()) " · ${effTeam.joinToString(",")}" else ""
        subText.text = "$projTitle · ${threadMsgs.size} msg${if (threadMsgs.size == 1) "" else "s"}$teamHint$threadsHint"
        if (!pageReady) return

        val fingerprint = buildString {
            append(activeThread).append('|')
            for (m in threadMsgs) {
                append(m.id).append(':')
                for (d in m.deliveries) {
                    append(d.agent).append('=').append(d.state).append(';').append(d.error).append(',')
                }
                append('|')
            }
        }
        if (fingerprint == lastRenderFingerprint && !scrollBottom) return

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
                if (m.refs.isNotEmpty()) {
                    put("refs", JSONArray(m.refs))
                }
                if (m.deliveries.isNotEmpty()) {
                    put("deliveries", JSONArray().apply {
                        for (d in m.deliveries) {
                            put(JSONObject().apply {
                                put("agent", d.agent)
                                put("instance_id", d.instanceId)
                                put("state", d.state)
                                if (d.error.isNotBlank()) put("error", d.error)
                            })
                        }
                    })
                }
            })
        }
        pendingPayloadJson = arr.toString()
        val expectedCount = threadMsgs.size
        val mode = when {
            scrollBottom -> "true"
            autoScroll -> "'auto'"
            else -> "false"
        }
        webView.evaluateJavascript("window.renderFromBridge($mode);") { rawResult ->
            if (isFinishing || isDestroyed) return@evaluateJavascript
            val ok = parseRenderSuccess(rawResult, expectedCount)
            if (ok) {
                lastRenderFingerprint = fingerprint
                renderRetryScheduled = false
                pendingScroll = false
                pendingScrollAuto = false
            } else {
                Log.w("AgentBusWebView", "renderFromBridge did not succeed (raw=$rawResult); will retry")
                lastRenderFingerprint = ""
                if (!renderRetryScheduled) {
                    renderRetryScheduled = true
                    pollHandler.postDelayed({
                        renderRetryScheduled = false
                        if (!isFinishing && !isDestroyed && pageReady && lastRenderFingerprint.isEmpty()) {
                            renderMessages(scrollBottom = scrollBottom, autoScroll = autoScroll)
                        }
                    }, 600L)
                }
            }
        }
    }

    private fun parseRenderSuccess(rawResult: String?, expectedCount: Int): Boolean {
        if (rawResult.isNullOrBlank() || rawResult == "null") return false
        return try {
            val decoded = JSONTokener(rawResult).nextValue()
            val obj = when (decoded) {
                is String -> JSONObject(decoded)
                is JSONObject -> decoded
                else -> return false
            }
            obj.optBoolean("ok", false) && obj.optInt("count", -1) == expectedCount
        } catch (t: Throwable) {
            Log.w("AgentBusWebView", "Failed to parse render result: $rawResult", t)
            false
        }
    }

    private fun sendMessage() {
        val body = input.text.toString().trim()
        if (body.isEmpty()) return
        val autoSubj = body.lineSequence().firstOrNull()?.replace(Regex("[$\\\\`]"), "")?.take(72).orEmpty().ifBlank { "Message" }
        val subj = replySubject.ifBlank { autoSubj }
        val to = (toSpinner.selectedItem as? String)?.ifBlank { "all" } ?: "all"
        val kind = (kindSpinner.selectedItem as? String)?.ifBlank { "instruction" } ?: "instruction"
        val tid = activeThread.ifBlank { "general" }
        sendBtn.isEnabled = false
        Thread {
            val res = AgentBusClient.postMessage(applicationContext, project, to, tid, kind, subj, body)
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
        val b = board ?: return
        val list = b.threads
        if (list.isEmpty()) return
        val labels = list.map { tid ->
            val t = b.threadTitles[tid]
            if (!t.isNullOrBlank() && t != tid) "$t ($tid)" else tid
        }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Switch chat (${b.projectMeta?.title?.ifBlank { project } ?: project})")
            .setItems(labels) { _, which ->
                activeThread = list[which]
                clearReply()
                renderMessages(scrollBottom = true)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showPolicyDialog() {
        val b = board
        val tid = activeThread.ifBlank { "general" }
        val existing = b?.threadPolicies?.get(tid) ?: b?.defaultPolicy ?: ThreadPolicy()
        val agents = linkedSetOf<String>().apply {
            BusCache.load(this@ProjectActivity)?.instances?.forEach { if (it.agent.isNotBlank()) add(it.agent.lowercase()) }
            BusCache.load(this@ProjectActivity)?.connectedAgents?.forEach { if (it.agent.isNotBlank()) add(it.agent.lowercase()) }
            b?.projectMeta?.defaultTeam?.forEach { add(it.lowercase()) }
            existing.participants.forEach { add(it.lowercase()) }
            remove("deepak")
            remove("all")
            if (isEmpty()) addAll(listOf("claude", "codex", "neon"))
        }.sorted()

        val titleInput = EditText(this).apply {
            hint = tid
            setText(existing.title)
        }
        val memModes = listOf("inherit", "custom", "all")
        val memLabels = listOf("Use project team (inherit)", "Customize participants", "All eligible agents")
        val initialMem = existing.membership.ifBlank {
            if (existing.participants.isNotEmpty()) "custom"
            else if (b?.projectMeta?.registered == true) "inherit" else "all"
        }
        val memSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ProjectActivity, android.R.layout.simple_spinner_dropdown_item, memLabels)
            setSelection(memModes.indexOf(initialMem).coerceAtLeast(0))
        }
        val customBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = if (initialMem == "custom") View.VISIBLE else View.GONE
        }
        val partChecks = agents.associateWith { a ->
            CheckBox(this).apply { text = a; isChecked = a in existing.participants }.also { customBox.addView(it) }
        }
        memSpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) {
                customBox.visibility = if (memModes.getOrNull(pos) == "custom") View.VISIBLE else View.GONE
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }

        val modes = listOf("auto", "ask", "manual")
        val modeLabels = listOf("auto (reply freely)", "ask (confirm first)", "manual (human only)")
        val modeSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ProjectActivity, android.R.layout.simple_spinner_dropdown_item, modeLabels)
            setSelection(modes.indexOf(existing.autonomy).coerceAtLeast(0))
        }
        val hopsInput = EditText(this).apply {
            inputType = android.text.InputType.TYPE_CLASS_NUMBER
            setText(existing.maxA2aHops.toString())
        }
        val bcastCheck = CheckBox(this).apply {
            text = "Enable human broadcasts"
            isChecked = existing.humanBroadcast
        }
        val meta = b?.projectMeta
        val hasMacWorkspace = meta != null && meta.kind == "workspace" && meta.host.isNotBlank()
        val cachedHostMax = BusCache.load(this)?.hosts?.firstOrNull { it.hostId == meta?.host }?.maxMode
        val allowWrite = hasMacWorkspace && (meta?.maxMode == "read_write" || cachedHostMax == "read_write")
        val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
        var accessTouched = false

        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad / 2, pad, 0)
            if (hasMacWorkspace && meta != null) {
                addView(Ui.text(context, "Folder access (${meta.host})", 13f, R.color.app_text, bold = true))
                addView(
                    Ui.text(
                        context,
                        if (meta.registered) "Check Read or ✎ Write per agent. Changing access does not modify the project's default team."
                        else "Matched Mac folder. Check Read or ✎ Write to enable remote permission control (manage project team in Projects).",
                        11.5f,
                        R.color.app_dim,
                    ).apply { setPadding(0, 2, 0, 6) }
                )
                for (a in agents) {
                    val initMode = if (meta.registered) meta.effectiveAuthFor(a) else "chat_only"
                    val row = LinearLayout(context).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = Gravity.CENTER_VERTICAL
                    }
                    val picker = Ui.accessPicker(context, initMode, allowWrite) {
                        accessTouched = true
                    }
                    accessPickers[a] = picker
                    row.addView(Ui.text(context, a, 13.5f, bold = true), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
                    row.addView(picker.view)
                    addView(row, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = Ui.dp(context, 4) })
                }
                addView(
                    View(context).apply { setBackgroundColor(context.getColor(R.color.app_border)) },
                    LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(context, 1)).apply { topMargin = pad; bottomMargin = pad / 2 },
                )
            }
            addView(Ui.text(context, "Display title", 12f, R.color.app_dim))
            addView(titleInput)
            addView(Ui.text(context, "Participants", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(memSpinner)
            addView(customBox)
            addView(Ui.text(context, "Autonomy mode", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(modeSpinner)
            addView(Ui.text(context, "Max consecutive A2A hops", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(hopsInput)
            addView(bcastCheck)
        }
        AlertDialog.Builder(this)
            .setTitle(if (hasMacWorkspace) "Chat & folder access" else "Chat settings")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Save") { _, _ ->
                val title = titleInput.text.toString().trim()
                val membership = memModes.getOrElse(memSpinner.selectedItemPosition) { "inherit" }
                val participants = if (membership == "custom") agents.filter { partChecks[it]?.isChecked == true } else emptyList()
                val autonomy = modes.getOrElse(modeSpinner.selectedItemPosition) { "auto" }
                val hops = hopsInput.text.toString().trim().toIntOrNull()?.coerceIn(1, 50) ?: 6
                val bcast = bcastCheck.isChecked
                val newAuth = if (hasMacWorkspace && accessTouched) {
                    agents.associateWith { a -> accessPickers[a]?.mode ?: "chat_only" }
                } else null
                Thread {
                    var wsErr: String? = null
                    if (newAuth != null && meta != null) {
                        val wsRes = if (meta.registered) {
                            // Update ONLY workspace_auth so default_team (including intentionally empty teams) is preserved.
                            AgentBusClient.updateProjectWorkspaceAuth(
                                applicationContext,
                                project,
                                newAuth,
                            )
                        } else {
                            AgentBusClient.registerProject(
                                applicationContext,
                                "workspace",
                                project,
                                meta.host,
                                meta.title.ifBlank { project },
                                emptyList(),
                                newAuth,
                            )
                        }
                        wsRes.onFailure { wsErr = it.message }
                    }
                    val res = AgentBusClient.updateThreadPolicy(
                        applicationContext, project, tid, autonomy, hops, bcast, title, membership, participants
                    )
                    runOnUiThread {
                        if (wsErr != null) {
                            Toast.makeText(this, "Folder access failed: $wsErr", Toast.LENGTH_LONG).show()
                        }
                        res.onSuccess {
                            Toast.makeText(
                                this,
                                if (newAuth != null && wsErr == null) "Chat & folder access saved" else "Settings saved",
                                Toast.LENGTH_SHORT,
                            ).show()
                            loadBoard(scrollBottom = false, silent = true)
                        }.onFailure {
                            Toast.makeText(this, "Save failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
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
