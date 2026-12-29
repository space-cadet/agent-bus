package dev.agentbus.hub

import android.annotation.SuppressLint
import android.app.Activity
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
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
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject

class AppChatActivity : Activity() {
    private lateinit var hostId: String
    private lateinit var appKey: String
    private lateinit var chatId: String
    private lateinit var chatTitle: String
    private lateinit var chatProject: String
    private lateinit var chatModel: String
    private lateinit var chatCwd: String
    private var chatUpdatedAt: Double = 0.0

    private lateinit var titleText: TextView
    private lateinit var subText: TextView
    private lateinit var webView: WebView
    private lateinit var input: EditText
    private lateinit var sendBtn: TextView
    private lateinit var writeBox: CheckBox
    private lateinit var noteBanner: TextView

    private var messages: List<AppChatMessage> = emptyList()
    private var statusNote: String = ""
    private var pageReady = false
    private var messagesJsonCache = "[]"

    private inner class Bridge {
        @JavascriptInterface
        fun onPageReady() {
            runOnUiThread {
                pageReady = true
                pushMessagesToWebView(scrollBottom = true)
            }
        }

        @JavascriptInterface
        fun getMessagesJson(): String = messagesJsonCache

        @JavascriptInterface
        fun onReply(id: Int, from: String, subject: String) {
            // Native app chats are linear follow-ups; focus composer cleanly.
            runOnUiThread { input.requestFocus() }
        }

        @JavascriptInterface
        fun onDeliveryTap(target: String, state: String, error: String) {}

        @JavascriptInterface
        fun onJsError(err: String) {
            Log.e("AgentBusAppChat", err)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        hostId = intent.getStringExtra("host_id") ?: "deepak-mac"
        appKey = intent.getStringExtra("app") ?: "codex"
        chatId = intent.getStringExtra("id") ?: ""
        chatTitle = intent.getStringExtra("title") ?: chatId
        chatProject = intent.getStringExtra("project") ?: ""
        chatModel = intent.getStringExtra("model") ?: ""
        chatCwd = intent.getStringExtra("cwd") ?: ""
        chatUpdatedAt = intent.getDoubleExtra("updated_at", 0.0)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(getColor(R.color.app_bg))
        }

        // Top header bar (matches ProjectActivity)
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
        }
        titleText = Ui.text(this, chatTitle, 15.5f, bold = true, maxLines = 1)
        val sub = listOfNotNull(
            prettyApp(appKey),
            chatProject.ifBlank { chatCwd.ifBlank { hostId } },
            chatModel.ifBlank { null },
        ).joinToString(" · ")
        subText = Ui.text(this, sub, 11.5f, R.color.app_dim, maxLines = 1)
        titleCol.addView(titleText)
        titleCol.addView(subText)

        val stopBtn = Ui.button(this, "Stop") { sendStop() }
        val refreshBtn = Ui.iconButton(this, "⟳") { loadTranscript(scrollBottom = false, force = true) }

        bar.addView(backBtn)
        bar.addView(titleCol, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        bar.addView(stopBtn, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = Ui.dp(this@AppChatActivity, 6) })
        bar.addView(refreshBtn)
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(View(this).apply { setBackgroundColor(getColor(R.color.app_border)) }, LinearLayout.LayoutParams(MATCH_PARENT, Ui.dp(this, 1)))

        noteBanner = Ui.text(this, "Loading transcript from Mac host…", 11.5f, R.color.app_dim).apply {
            setBackgroundColor(getColor(R.color.app_card_alt))
            setPadding(Ui.dp(context, 12), Ui.dp(context, 6), Ui.dp(context, 12), Ui.dp(context, 6))
        }
        root.addView(noteBanner, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // Full-screen WebView reusing ChatHtml (Markdown + KaTeX math + bubbles)
        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#090f1d"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            addJavascriptInterface(Bridge(), "AndroidBridge")
            webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(cm: ConsoleMessage): Boolean {
                    if (cm.messageLevel() == ConsoleMessage.MessageLevel.ERROR) {
                        Log.e("AgentBusAppChat", "[JS ERROR] ${cm.message()}")
                    }
                    return true
                }
            }
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    pageReady = true
                    pushMessagesToWebView(scrollBottom = true)
                }

                override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
                    pageReady = false
                    view?.loadDataWithBaseURL("https://quantumofgravity.com/", ChatHtml.TEMPLATE, "text/html", "UTF-8", null)
                    return true
                }
            }
        }
        webView.loadDataWithBaseURL("https://quantumofgravity.com/", ChatHtml.TEMPLATE, "text/html", "UTF-8", null)
        root.addView(webView, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))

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
            hint = "Send follow-up message…"
            setHintTextColor(context.getColor(R.color.app_dim))
            setTextColor(context.getColor(R.color.app_text))
            textSize = 14.5f
            background = null
            maxLines = 5
            setPadding(0, Ui.dp(context, 4), Ui.dp(context, 6), Ui.dp(context, 4))
        }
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
            setOnClickListener { sendFollowUp() }
        }
        inputRow.addView(input, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        inputRow.addView(sendBtn, LinearLayout.LayoutParams(Ui.dp(this, 36), Ui.dp(this, 36)).apply { leftMargin = Ui.dp(this@AppChatActivity, 6) })
        composer.addView(inputRow, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        writeBox = CheckBox(this).apply {
            text = "Allow write / edits (default: read-only)"
            textSize = 12f
            setTextColor(getColor(R.color.app_text))
        }
        composer.addView(writeBox, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = Ui.dp(this@AppChatActivity, 4) })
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

        loadTranscript(scrollBottom = true, force = false)
    }

    private fun prettyApp(key: String): String = when (key) {
        "codex" -> "Codex"
        "agy-desktop" -> "AGY Desktop"
        "agy-cli" -> "AGY CLI"
        "claude" -> "Claude"
        else -> key
    }

    private fun buildMessagesJson(list: List<AppChatMessage>): String {
        val arr = JSONArray()
        val assistantName = prettyApp(appKey)
        for ((idx, m) in list.withIndex()) {
            val isUser = m.role == "user"
            val isTool = m.role == "tool"
            val o = JSONObject()
                .put("id", idx + 1)
                .put("from", if (isUser) "deepak" else if (isTool) "tool" else assistantName)
                .put("to", if (isUser) assistantName else "deepak")
                .put("kind", if (isTool) "status" else if (isUser) "note" else "result")
                .put("subject", "")
                .put("body", if (isTool) "```sh\n${m.text}\n```" else m.text)
                .put("refs", JSONArray())
                .put("deliveries", JSONArray())
                .put("createdAt", "")
            arr.put(o)
        }
        return arr.toString()
    }

    private fun pushMessagesToWebView(scrollBottom: Boolean) {
        messagesJsonCache = buildMessagesJson(messages)
        if (!pageReady) return
        val mode = if (scrollBottom) "true" else "false"
        webView.evaluateJavascript("window.renderFromBridge($mode)", null)
    }

    private fun loadTranscript(scrollBottom: Boolean, force: Boolean) {
        val cached = BusCache.loadCachedAppChat(applicationContext, hostId, appKey, chatId)
        if (cached != null) {
            messages = cached.messages
            statusNote = cached.note
            pushMessagesToWebView(scrollBottom = scrollBottom)
            val cacheFresh = !force && cached.messages.isNotEmpty() && chatUpdatedAt > 0.0 && cached.updatedAt >= chatUpdatedAt
            if (cacheFresh) {
                val age = Ui.ago((System.currentTimeMillis() - cached.savedAtMs).coerceAtLeast(0L))
                noteBanner.text = cached.note.ifBlank { "Cached $age · tap ⟳ to reload" }
                noteBanner.setTextColor(getColor(R.color.app_dim))
                noteBanner.visibility = View.VISIBLE
                return
            }
            noteBanner.text = "Showing cached copy · checking Mac host…"
            noteBanner.setTextColor(getColor(R.color.app_dim))
            noteBanner.visibility = View.VISIBLE
        } else {
            noteBanner.text = "Loading transcript from Mac host…"
            noteBanner.setTextColor(getColor(R.color.app_dim))
            noteBanner.visibility = View.VISIBLE
        }
        Thread {
            val res = AgentBusClient.appChatAction(
                applicationContext,
                hostId,
                JSONObject().put("app", appKey).put("action", "read").put("id", chatId),
            )
            runOnUiThread {
                res.onSuccess { r ->
                    messages = r.messages
                    statusNote = r.note
                    BusCache.saveCachedAppChat(
                        applicationContext,
                        hostId,
                        appKey,
                        chatId,
                        messages,
                        statusNote,
                        chatUpdatedAt,
                    )
                    if (statusNote.isNotBlank()) {
                        noteBanner.text = statusNote
                        noteBanner.setTextColor(getColor(R.color.app_dim))
                        noteBanner.visibility = View.VISIBLE
                    } else {
                        noteBanner.visibility = View.GONE
                    }
                    pushMessagesToWebView(scrollBottom = scrollBottom)
                }.onFailure { err ->
                    if (cached != null) {
                        noteBanner.text = "Offline / cached copy (${err.message})"
                    } else {
                        noteBanner.text = "Error: ${err.message}"
                    }
                    noteBanner.setTextColor(getColor(R.color.app_amber))
                    noteBanner.visibility = View.VISIBLE
                }
            }
        }.start()
    }

    private fun sendFollowUp() {
        val text = input.text.toString().trim()
        if (text.isEmpty()) return
        sendBtn.isEnabled = false
        sendBtn.alpha = 0.5f
        noteBanner.text = "Sending to ${prettyApp(appKey)}…"
        noteBanner.setTextColor(getColor(R.color.app_dim))
        noteBanner.visibility = View.VISIBLE
        val body = JSONObject()
            .put("app", appKey)
            .put("action", "send")
            .put("id", chatId)
            .put("prompt", text)
            .put("mode", if (writeBox.isChecked) "read_write" else "read_only")
        if (chatProject.isNotBlank()) body.put("project", chatProject)
        Thread {
            val res = AgentBusClient.appChatAction(applicationContext, hostId, body)
            runOnUiThread {
                sendBtn.isEnabled = true
                sendBtn.alpha = 1f
                res.onSuccess { r ->
                    input.setText("")
                    val updated = messages.toMutableList()
                    updated.add(AppChatMessage("user", text))
                    if (r.reply.isNotBlank()) updated.add(AppChatMessage("assistant", r.reply))
                    messages = updated
                    chatUpdatedAt = System.currentTimeMillis() / 1000.0
                    BusCache.saveCachedAppChat(
                        applicationContext,
                        hostId,
                        appKey,
                        chatId,
                        messages,
                        "",
                        chatUpdatedAt,
                    )
                    noteBanner.visibility = View.GONE
                    pushMessagesToWebView(scrollBottom = true)
                }.onFailure { err ->
                    noteBanner.text = "Send failed: ${err.message}"
                    noteBanner.setTextColor(getColor(R.color.app_amber))
                    noteBanner.visibility = View.VISIBLE
                    Toast.makeText(this, err.message ?: "Send failed", Toast.LENGTH_LONG).show()
                }
            }
        }.start()
    }

    private fun sendStop() {
        Thread {
            val res = AgentBusClient.appChatAction(
                applicationContext,
                hostId,
                JSONObject().put("app", appKey).put("action", "stop").put("id", chatId),
            )
            runOnUiThread {
                Toast.makeText(
                    this,
                    if (res.isSuccess) "Stop sent" else (res.exceptionOrNull()?.message ?: "Stop failed"),
                    Toast.LENGTH_SHORT,
                ).show()
            }
        }.start()
    }
}
