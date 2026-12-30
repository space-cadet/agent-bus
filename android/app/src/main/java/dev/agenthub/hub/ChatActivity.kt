package dev.agenthub.hub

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

class ChatActivity : Activity() {
    private lateinit var chatId: String
    private var initialTitle = ""
    private var feed: ChatFeedData? = null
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
            loadChat(scrollBottom = false, silent = true, autoScroll = true)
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
    private val messageKinds = listOf("chat", "instruction", "question", "handoff", "proposal", "note")
    private var replyToMessageId: String? = null
    private var replySubject = ""

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        chatId = intent.getStringExtra("chat_id").orEmpty()
        initialTitle = intent.getStringExtra("title").orEmpty()
        if (chatId.isBlank()) {
            finish()
            return
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(getColor(R.color.app_bg))
        }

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
            setOnClickListener { pickChatDialog() }
        }
        titleText = Ui.text(this, initialTitle.ifBlank { "Chat" }, 16f, bold = true, maxLines = 1)
        subText = Ui.text(this, "Loading…", 11.5f, R.color.app_dim, maxLines = 1)
        titleCol.addView(titleText)
        titleCol.addView(subText)

        locksBtn = Ui.button(this, "Locks") { showLocksDialog() }.apply { visibility = View.GONE }
        val settingsBtn = Ui.iconButton(this, "⚙") { showChatSettingsDialog() }
        val refreshBtn = Ui.iconButton(this, "⟳") { loadChat(scrollBottom = false) }

        bar.addView(backBtn)
        bar.addView(titleCol, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        bar.addView(locksBtn, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@ChatActivity, 6) })
        bar.addView(settingsBtn)
        bar.addView(refreshBtn)
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(View(this).apply { setBackgroundColor(getColor(R.color.app_border)) }, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 1)))

        wsBanner = Ui.text(this, "", 12f, R.color.app_amber).apply {
            visibility = View.GONE
            setBackgroundColor(getColor(R.color.app_card_alt))
            setPadding(Ui.dp(context, 12), Ui.dp(context, 7), Ui.dp(context, 12), Ui.dp(context, 7))
        }
        root.addView(wsBanner, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#090f1d"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            addJavascriptInterface(Bridge(), "AndroidBridge")
            webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(cm: ConsoleMessage): Boolean {
                    val loc = "${cm.sourceId()}:${cm.lineNumber()}"
                    when (cm.messageLevel()) {
                        ConsoleMessage.MessageLevel.ERROR -> Log.e("AgentHubWebView", "[JS ERROR] ${cm.message()} ($loc)")
                        ConsoleMessage.MessageLevel.WARNING -> Log.w("AgentHubWebView", "[JS WARN] ${cm.message()} ($loc)")
                        else -> Log.d("AgentHubWebView", "[JS] ${cm.message()} ($loc)")
                    }
                    return true
                }
            }
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    pageReady = true
                    renderFeed(scrollBottom = pendingScroll, autoScroll = pendingScrollAuto)
                }

                override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
                    Log.e("AgentHubWebView", "WebView render process gone (didCrash=${detail?.didCrash()}); reloading")
                    pageReady = false
                    lastRenderFingerprint = ""
                    view?.loadDataWithBaseURL("https://quantumofgravity.com/", ChatHtml.TEMPLATE, "text/html", "UTF-8", null)
                    return true
                }
            }
        }
        webView.loadDataWithBaseURL("https://quantumofgravity.com/", ChatHtml.TEMPLATE, "text/html", "UTF-8", null)
        root.addView(webView, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))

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
        inputRow.addView(sendBtn, LinearLayout.LayoutParams(Ui.dp(this, 36), Ui.dp(this, 36)).apply { leftMargin = Ui.dp(this@ChatActivity, 6) })
        composer.addView(inputRow, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        val metaRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(Ui.dp(context, 2), Ui.dp(context, 6), 0, 0)
        }
        metaRow.addView(Ui.text(this, "To:", 12f, R.color.app_dim, bold = true))
        toSpinner = Spinner(this)
        syncRecipientSpinner("all")
        metaRow.addView(toSpinner, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { leftMargin = Ui.dp(this@ChatActivity, 6) })
        kindSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ChatActivity, android.R.layout.simple_spinner_dropdown_item, messageKinds)
        }
        metaRow.addView(kindSpinner, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@ChatActivity, 4) })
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

        loadChat(scrollBottom = true)
    }

    override fun onResume() {
        super.onResume()
        pollHandler.removeCallbacks(pollRunnable)
        pollHandler.postDelayed(pollRunnable, pollIntervalMs)
        if (feed != null) {
            loadChat(scrollBottom = false, silent = true, autoScroll = true)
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
                renderFeed(scrollBottom = pendingScroll, autoScroll = pendingScrollAuto)
            }
        }

        @JavascriptInterface
        fun getMessagesJson(): String = pendingPayloadJson

        @JavascriptInterface
        fun onJsError(message: String) {
            Log.e("AgentHubWebView", "ChatHtml JS error: $message")
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (lastRenderFingerprint.isEmpty()) {
                    Toast.makeText(this@ChatActivity, "Chat render warning: ${message.take(120)}", Toast.LENGTH_LONG).show()
                }
            }
        }

        @JavascriptInterface
        fun onReply(messageId: String, seq: Int, from: String, subject: String) {
            runOnUiThread {
                replyToMessageId = messageId.ifBlank { null }
                replySubject = if (subject.isBlank()) "" else if (subject.startsWith("Re:")) subject else "Re: $subject"
                replyText.text = "Replying to #$seq (@$from)"
                replyBar.visibility = View.VISIBLE
                val idx = recipients.indexOf(from.lowercase())
                if (idx >= 0) toSpinner.setSelection(idx)
                input.requestFocus()
            }
        }

        @JavascriptInterface
        fun onJobTap(jobId: String, agentId: String, state: String, detail: String) {
            runOnUiThread {
                if (jobId.isBlank()) return@runOnUiThread
                val activeStates = setOf("queued", "deferred", "claimed", "running")
                val retryStates = setOf("failed", "timed_out", "cancelled", "deferred", "skipped")
                val msg = buildString {
                    append("State: ").append(state.replace('_', ' '))
                    if (detail.isNotBlank()) append("\n\n").append(detail)
                }
                val builder = AlertDialog.Builder(this@ChatActivity)
                    .setTitle("@$agentId · job")
                    .setMessage(msg)
                    .setNegativeButton("Close", null)
                if (state in activeStates) {
                    builder.setNeutralButton("Cancel job") { _, _ ->
                        Thread {
                            val res = AgentHubClient.cancelJob(applicationContext, jobId)
                            runOnUiThread {
                                res.onSuccess {
                                    Toast.makeText(this@ChatActivity, "Job cancelled", Toast.LENGTH_SHORT).show()
                                    loadChat(scrollBottom = false, silent = true)
                                }.onFailure {
                                    Toast.makeText(this@ChatActivity, "Cancel failed: ${it.message}", Toast.LENGTH_LONG).show()
                                }
                            }
                        }.start()
                    }
                }
                if (state in retryStates) {
                    builder.setPositiveButton("Retry job") { _, _ ->
                        Thread {
                            val res = AgentHubClient.retryJob(applicationContext, jobId)
                            runOnUiThread {
                                res.onSuccess {
                                    Toast.makeText(this@ChatActivity, "Job re-queued", Toast.LENGTH_SHORT).show()
                                    loadChat(scrollBottom = false, silent = true)
                                }.onFailure {
                                    Toast.makeText(this@ChatActivity, "Retry failed: ${it.message}", Toast.LENGTH_LONG).show()
                                }
                            }
                        }.start()
                    }
                }
                builder.show()
            }
        }
    }

    private fun clearReply() {
        replyToMessageId = null
        replySubject = ""
        replyBar.visibility = View.GONE
    }

    private fun syncRecipientSpinner(prefer: String) {
        val prev = toSpinner.selectedItem as? String ?: prefer
        val set = linkedSetOf("all")
        feed?.chat?.effectiveMembers?.forEach { if (it.isNotBlank()) set.add(it.lowercase()) }
        recipients = set.toList()
        val adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, recipients)
        toSpinner.adapter = adapter
        val idx = recipients.indexOf(prev.lowercase()).takeIf { it >= 0 } ?: 0
        toSpinner.setSelection(idx)
    }

    private fun updateMentionSuggestions() {
        val pos = input.selectionStart.coerceAtLeast(0)
        val before = input.text.toString().substring(0, pos.coerceAtMost(input.text.length))
        val match = Regex("(?:^|\\s)@([a-z0-9._-]*)$", RegexOption.IGNORE_CASE).find(before)
        if (match == null) {
            mentionScroll.visibility = View.GONE
            return
        }
        val query = match.groupValues[1].lowercase()
        val memberSet = feed?.chat?.effectiveMembers?.map { it.lowercase() }?.toSet().orEmpty()
        val dirAgents = HubCache.load(this)?.agents?.filter { it.kind != "human" }.orEmpty()
        val hits = mutableListOf<Pair<String, String>>()
        for (a in dirAgents) {
            val idMatch = a.id.lowercase().contains(query)
            val nameMatch = a.displayName.lowercase().contains(query)
            val aliasHit = a.aliases.firstOrNull { it.lowercase().contains(query) }
            if (query.isEmpty() || idMatch || nameMatch || aliasHit != null) {
                val hint = if (aliasHit != null && !idMatch) " ← @$aliasHit" else ""
                hits.add(a.id to "@${a.id}$hint")
            }
        }
        val sorted = hits.sortedWith(compareByDescending<Pair<String, String>> { it.first in memberSet }.thenBy { it.first }).take(8)
        if (sorted.isEmpty()) {
            mentionScroll.visibility = View.GONE
            return
        }
        mentionRow.removeAllViews()
        for ((canonical, label) in sorted) {
            val color = if (canonical in memberSet) R.color.app_accent else R.color.app_dim
            val chip = Ui.pill(this, label, color).apply {
                setOnClickListener {
                    val start = pos - query.length - 1
                    input.text.replace(start.coerceAtLeast(0), pos, "@$canonical ")
                }
            }
            mentionRow.addView(chip, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { rightMargin = Ui.dp(this@ChatActivity, 6) })
        }
        mentionScroll.visibility = View.VISIBLE
    }

    private fun loadChat(scrollBottom: Boolean, silent: Boolean = false, autoScroll: Boolean = false) {
        if (loadInFlight && silent) return
        loadInFlight = true
        if (!silent) {
            pendingScroll = scrollBottom
            pendingScrollAuto = autoScroll
        }
        val targetChatId = chatId
        Thread {
            val res = AgentHubClient.fetchChatFeed(applicationContext, targetChatId)
            runOnUiThread {
                loadInFlight = false
                if (isFinishing || isDestroyed || chatId != targetChatId) return@runOnUiThread
                res.onSuccess { data ->
                    feed = data
                    if (data.chat.projectId != null) {
                        locksBtn.visibility = View.VISIBLE
                        locksBtn.text = if (data.locks.isEmpty()) "Locks" else "Locks (${data.locks.size})"
                    } else {
                        locksBtn.visibility = View.GONE
                    }
                    syncRecipientSpinner(toSpinner.selectedItem as? String ?: "all")
                    val useAuto = if (silent) autoScroll else pendingScrollAuto
                    val force = if (silent) scrollBottom else pendingScroll
                    renderFeed(scrollBottom = force, autoScroll = useAuto)
                    if (data.chat.lastSeq > data.chat.lastReadSeq) {
                        val seqToMark = data.chat.lastSeq
                        Thread { AgentHubClient.markRead(applicationContext, targetChatId, seqToMark) }.start()
                    }
                }.onFailure {
                    if (!silent) {
                        Toast.makeText(this, "Load failed: ${it.message}", Toast.LENGTH_LONG).show()
                    }
                }
            }
        }.start()
    }

    private fun renderFeed(scrollBottom: Boolean, autoScroll: Boolean = false) {
        val data = feed ?: return
        val chat = data.chat
        val proj = data.project
        val writers = if (proj != null && proj.kind == "workspace" && proj.available) {
            proj.effectiveWorkspaceAuth.filterValues { it == "read_write" }.keys.sorted()
        } else emptyList()
        if (proj != null && proj.kind == "workspace" && !proj.available) {
            wsBanner.text = if (!proj.hostOnline) {
                "⚠ Host ${proj.hostId} is offline — workspace files unavailable"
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

        val projLabel = proj?.title ?: chat.projectId ?: "Standalone"
        val membersHint = if (chat.effectiveMembers.isNotEmpty()) {
            " · ${chat.effectiveMembers.joinToString(",") { "@$it" }}"
        } else ""
        titleText.text = chat.title
        subText.text = "$projLabel · #${chat.lastSeq}$membersHint · ${chat.autonomy}"
        if (!pageReady) return

        val jobsByMsg = data.jobs.groupBy { it.messageId }
        val msgById = data.messages.associateBy { it.messageId }
        val fingerprint = buildString {
            append(chat.chatId).append('|')
            for (m in data.messages) {
                append(m.messageId).append(':')
                for (j in jobsByMsg[m.messageId].orEmpty()) {
                    append(j.jobId).append('=').append(j.state).append(';').append(j.progressNote).append(';').append(j.errorCode).append(',')
                }
                append('|')
            }
        }
        if (fingerprint == lastRenderFingerprint && !scrollBottom) return

        val arr = JSONArray()
        for (m in data.messages) {
            val replyTarget = m.replyToMessageId?.let { msgById[it] }
            val replySnippet = replyTarget?.let { "Replying to @${it.senderId} #${it.seq}: ${it.body.take(72)}" }
            val msgJobs = jobsByMsg[m.messageId].orEmpty()
            arr.put(JSONObject().apply {
                put("messageId", m.messageId)
                put("seq", m.seq)
                put("from", m.senderId)
                put("to", m.recipients.joinToString(", ") { if (it == "all") "all" else "@$it" })
                put("kind", m.kind)
                put("subject", m.subject)
                put("body", m.body)
                put("createdAt", m.createdAt)
                if (!replySnippet.isNullOrBlank()) put("replyToSnippet", replySnippet)
                if (m.refs.isNotEmpty()) put("refs", JSONArray(m.refs))
                if (msgJobs.isNotEmpty()) {
                    put("jobs", JSONArray().apply {
                        for (j in msgJobs) {
                            val detail = listOfNotNull(
                                "Attempt ${j.attempt}/${j.maxAttempts}",
                                j.effectiveWorkspaceAccess?.let { "mode: $it" },
                                j.progressNote.ifBlank { null },
                                j.errorMessage.ifBlank { null },
                                j.cancelReason.ifBlank { null },
                            ).joinToString(" · ")
                            put(JSONObject().apply {
                                put("job_id", j.jobId)
                                put("agent_id", j.agentId)
                                put("state", j.state)
                                put("progress_note", j.progressNote)
                                put("error_code", j.errorCode)
                                put("error_message", j.errorMessage)
                                put("cancel_reason", j.cancelReason)
                                put("detail", detail)
                            })
                        }
                    })
                }
            })
        }
        pendingPayloadJson = arr.toString()
        val expectedCount = data.messages.size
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
                Log.w("AgentHubWebView", "renderFromBridge did not succeed (raw=$rawResult); will retry")
                lastRenderFingerprint = ""
                if (!renderRetryScheduled) {
                    renderRetryScheduled = true
                    pollHandler.postDelayed({
                        renderRetryScheduled = false
                        if (!isFinishing && !isDestroyed && pageReady && lastRenderFingerprint.isEmpty()) {
                            renderFeed(scrollBottom = scrollBottom, autoScroll = autoScroll)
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
            Log.w("AgentHubWebView", "Failed to parse render result: $rawResult", t)
            false
        }
    }

    private fun sendMessage() {
        val body = input.text.toString().trim()
        if (body.isEmpty()) return
        val to = (toSpinner.selectedItem as? String)?.ifBlank { "all" } ?: "all"
        val kind = (kindSpinner.selectedItem as? String)?.ifBlank { "chat" } ?: "chat"
        val subj = replySubject
        val replyId = replyToMessageId
        val targetChatId = chatId
        sendBtn.isEnabled = false
        Thread {
            val res = AgentHubClient.postMessage(applicationContext, targetChatId, to, kind, subj, body, replyId)
            runOnUiThread {
                sendBtn.isEnabled = true
                res.onSuccess {
                    input.setText("")
                    clearReply()
                    loadChat(scrollBottom = true)
                }.onFailure {
                    AlertDialog.Builder(this)
                        .setTitle("Send failed")
                        .setMessage(it.message ?: "Unknown error")
                        .setPositiveButton("OK", null)
                        .show()
                }
            }
        }.start()
    }

    private fun pickChatDialog() {
        val snap = HubCache.load(this) ?: return
        val curProjId = feed?.chat?.projectId
        val siblings = snap.chats.filter { it.projectId == curProjId && !it.archived }
        if (siblings.size <= 1) return
        val labels = siblings.map { c -> "${if (c.pinned) "📌 " else ""}${c.title} (#${c.lastSeq})" }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle(if (curProjId != null) "Switch chat ($curProjId)" else "Standalone chats")
            .setItems(labels) { _, which ->
                chatId = siblings[which].chatId
                lastRenderFingerprint = ""
                clearReply()
                loadChat(scrollBottom = true)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showChatSettingsDialog() {
        val data = feed ?: return
        val chat = data.chat
        val proj = data.project
        val snap = HubCache.load(this)
        val dirAgents = snap?.agents?.filter { it.kind != "human" }.orEmpty()
        val agentIds = dirAgents.map { it.id }.ifEmpty { listOf("claude", "codex", "neon") }
        val cloudSet = dirAgents.filter { it.isCloud }.map { it.id }.toSet()

        val titleInput = EditText(this).apply { setText(chat.title) }
        val projectsList = snap?.projects?.filter { !it.archived }.orEmpty()
        val projOptions = listOf("" to "Standalone (no project)") + projectsList.map { it.projectId to it.title }
        val projSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ChatActivity, android.R.layout.simple_spinner_dropdown_item, projOptions.map { it.second })
            val idx = projOptions.indexOfFirst { it.first == (chat.projectId ?: "") }.coerceAtLeast(0)
            setSelection(idx)
        }

        val memModes = listOf("inherit", "custom", "all")
        val memLabels = listOf("Use project team (inherit)", "Customize participants", "All active agents")
        val memSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ChatActivity, android.R.layout.simple_spinner_dropdown_item, memLabels)
            setSelection(memModes.indexOf(chat.membershipMode).coerceAtLeast(0))
        }
        val customBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = if (chat.membershipMode == "custom") View.VISIBLE else View.GONE
        }
        val partSet = chat.participants.map { it.lowercase() }.toSet()
        val partChecks = agentIds.associateWith { a ->
            CheckBox(this).apply { text = "@$a"; isChecked = a in partSet }.also { customBox.addView(it) }
        }
        memSpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) {
                customBox.visibility = if (memModes.getOrNull(pos) == "custom") View.VISIBLE else View.GONE
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }

        val autonomyModes = listOf("auto", "ask", "manual")
        val autonomySpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ChatActivity, android.R.layout.simple_spinner_dropdown_item, autonomyModes)
            setSelection(autonomyModes.indexOf(chat.autonomy).coerceAtLeast(0))
        }
        val statuses = listOf("open", "resolved", "parked")
        val statusSpinner = Spinner(this).apply {
            adapter = ArrayAdapter(this@ChatActivity, android.R.layout.simple_spinner_dropdown_item, statuses)
            setSelection(statuses.indexOf(chat.status).coerceAtLeast(0))
        }
        val hopsInput = EditText(this).apply {
            inputType = android.text.InputType.TYPE_CLASS_NUMBER
            setText(chat.maxA2aHops.toString())
        }
        val bcastCheck = CheckBox(this).apply {
            text = "Enable human broadcast on all"
            isChecked = chat.humanBroadcast
        }
        val pinnedCheck = CheckBox(this).apply {
            text = "Pinned"
            isChecked = chat.pinned
        }
        val archivedCheck = CheckBox(this).apply {
            text = "Archived"
            isChecked = chat.archived
        }

        val isWs = proj != null && proj.kind == "workspace"
        val allowWrite = isWs && proj?.maxMode == "read_write"
        val accessPickers = mutableMapOf<String, Ui.AccessPicker>()
        var accessTouched = false

        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad / 2, pad, 0)
            if (isWs && proj != null) {
                addView(Ui.text(context, "Folder access (${proj.hostId})", 13f, R.color.app_text, bold = true))
                addView(
                    Ui.text(context, "Ceiling: ${proj.maxMode}. Updates workspace_auth only without altering default team.", 11.5f, R.color.app_dim)
                        .apply { setPadding(0, 2, 0, 6) }
                )
                for (a in agentIds) {
                    val row = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
                    row.addView(Ui.text(context, "@$a", 13.5f, bold = true), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
                    if (a in cloudSet) {
                        row.addView(Ui.text(context, "chat_only (cloud)", 11.5f, R.color.app_dim))
                    } else {
                        val picker = Ui.accessPicker(context, proj.effectiveAuthFor(a), allowWrite) { accessTouched = true }
                        accessPickers[a] = picker
                        row.addView(picker.view)
                    }
                    addView(row, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = Ui.dp(context, 4) })
                }
                addView(
                    View(context).apply { setBackgroundColor(context.getColor(R.color.app_border)) },
                    LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(context, 1)).apply { topMargin = pad; bottomMargin = pad / 2 },
                )
            }
            addView(Ui.text(context, "Title", 12f, R.color.app_dim))
            addView(titleInput)
            addView(Ui.text(context, "Project", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(projSpinner)
            addView(Ui.text(context, "Membership", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(memSpinner)
            addView(customBox)
            addView(Ui.text(context, "Autonomy", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(autonomySpinner)
            addView(Ui.text(context, "Status", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(statusSpinner)
            addView(Ui.text(context, "Max A2A hops", 12f, R.color.app_dim).apply { setPadding(0, pad / 2, 0, 0) })
            addView(hopsInput)
            addView(bcastCheck)
            addView(pinnedCheck)
            addView(archivedCheck)
            addView(
                Ui.button(context, "Reset context (all agents)") {
                    Thread {
                        val r = AgentHubClient.resetContext(applicationContext, chatId, null)
                        runOnUiThread {
                            Toast.makeText(
                                this@ChatActivity,
                                if (r.isSuccess) "Context reset" else "Reset failed: ${r.exceptionOrNull()?.message}",
                                Toast.LENGTH_SHORT,
                            ).show()
                        }
                    }.start()
                },
                LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = Ui.dp(context, 8) },
            )
        }

        AlertDialog.Builder(this)
            .setTitle("Chat settings")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("Save") { _, _ ->
                val newTitle = titleInput.text.toString().trim()
                val newProjId = projOptions.getOrNull(projSpinner.selectedItemPosition)?.first.orEmpty()
                val mode = memModes.getOrElse(memSpinner.selectedItemPosition) { "inherit" }
                val patch = JSONObject()
                    .put("title", newTitle)
                    .put("project_id", if (newProjId.isBlank()) JSONObject.NULL else newProjId)
                    .put("membership_mode", mode)
                    .put("autonomy", autonomyModes.getOrElse(autonomySpinner.selectedItemPosition) { "auto" })
                    .put("status", statuses.getOrElse(statusSpinner.selectedItemPosition) { "open" })
                    .put("max_a2a_hops", hopsInput.text.toString().trim().toIntOrNull()?.coerceIn(0, 50) ?: 6)
                    .put("human_broadcast", bcastCheck.isChecked)
                    .put("pinned", pinnedCheck.isChecked)
                    .put("archived", archivedCheck.isChecked)
                if (mode == "custom") {
                    patch.put("participants", JSONArray(agentIds.filter { partChecks[it]?.isChecked == true }))
                }
                val newAuth = if (isWs && proj != null && accessTouched) {
                    agentIds.associateWith { a -> if (a in cloudSet) "chat_only" else (accessPickers[a]?.mode ?: "chat_only") }
                } else null
                Thread {
                    var wsErr: String? = null
                    if (newAuth != null && proj != null) {
                        AgentHubClient.updateProjectWorkspaceAuth(applicationContext, proj.projectId, newAuth)
                            .onFailure { wsErr = it.message }
                    }
                    val res = AgentHubClient.updateChat(applicationContext, chatId, patch)
                    runOnUiThread {
                        if (wsErr != null) {
                            Toast.makeText(this, "Folder access failed: $wsErr", Toast.LENGTH_LONG).show()
                        }
                        res.onSuccess {
                            Toast.makeText(this, "Settings saved", Toast.LENGTH_SHORT).show()
                            loadChat(scrollBottom = false, silent = true)
                        }.onFailure {
                            Toast.makeText(this, "Save failed: ${it.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                }.start()
            }
            .setNeutralButton("Delete") { _, _ ->
                AlertDialog.Builder(this)
                    .setTitle("Delete chat?")
                    .setMessage("Delete \"${chat.title}\"? Active jobs will be cancelled.")
                    .setPositiveButton("Delete") { _, _ ->
                        Thread {
                            val r = AgentHubClient.deleteChat(applicationContext, chatId)
                            runOnUiThread {
                                r.onSuccess { finish() }
                                    .onFailure { Toast.makeText(this, "Delete failed: ${it.message}", Toast.LENGTH_LONG).show() }
                            }
                        }.start()
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showLocksDialog() {
        val pid = feed?.chat?.projectId ?: return
        val locks = feed?.locks.orEmpty()
        if (locks.isEmpty()) {
            Toast.makeText(this, "No active locks in $pid", Toast.LENGTH_SHORT).show()
            return
        }
        val labels = locks.map { lk ->
            val mins = ((lk.expiresAt - System.currentTimeMillis() / 1000.0) / 60.0).coerceAtLeast(0.0).toInt()
            "${lk.resource} (@${lk.ownerAgentId}, ${mins}m)"
        }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Active Locks ($pid)")
            .setItems(labels) { _, which ->
                val lk = locks[which]
                AlertDialog.Builder(this)
                    .setTitle("Force unlock?")
                    .setMessage("${lk.resource}\nHeld by @${lk.ownerAgentId}")
                    .setPositiveButton("Unlock") { _, _ ->
                        Thread {
                            val res = AgentHubClient.forceUnlock(applicationContext, pid, lk.resource)
                            runOnUiThread {
                                res.onSuccess { loadChat(scrollBottom = false) }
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
