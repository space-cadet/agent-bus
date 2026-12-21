package dev.agentbus.hub

import android.app.AlertDialog
import android.os.Bundle
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import dev.agentbus.hub.Ui.add

class ProjectActivity : android.app.Activity() {
    private lateinit var project: String
    private lateinit var col: LinearLayout
    private lateinit var locksBox: LinearLayout
    private lateinit var msgsBox: LinearLayout
    private var defaultThread = "general"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        project = intent.getStringExtra("project") ?: "default"
        val (container, bar) = Ui.screen(this, project, back = true)
        col = container
        bar.addView(Ui.button(this, "Reply", primary = true) { openComposer() })

        col.add(Ui.text(this, "Active Locks", 13f, R.color.app_dim, bold = true))
        locksBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        col.add(locksBox, top = 8)

        col.add(Ui.text(this, "Recent Messages", 13f, R.color.app_dim, bold = true), top = 18)
        msgsBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        col.add(msgsBox, top = 8)

        loadBoard()
    }

    private fun loadBoard() {
        Thread {
            val res = AgentBusClient.fetchBoard(applicationContext, project)
            runOnUiThread {
                res.onSuccess { render(it) }
                    .onFailure { Toast.makeText(this, "Load failed: ${it.message}", Toast.LENGTH_LONG).show() }
            }
        }.start()
    }

    private fun render(b: ProjectBoard) {
        locksBox.removeAllViews()
        msgsBox.removeAllViews()
        if (b.threads.isNotEmpty()) defaultThread = b.threads.first()

        if (b.locks.isEmpty()) {
            locksBox.add(Ui.text(this, "No active locks.", 13f, R.color.app_dim))
        } else {
            for (lk in b.locks) {
                val card = Ui.card(this).apply {
                    add(Ui.text(context, lk.resource, 13f, bold = true))
                    add(Ui.text(context, "Owner: ${lk.owner} · ${lk.reason} · ${lk.expiresInMin}m left", 12f, R.color.app_dim), top = 2)
                    add(Ui.button(context, "Force unlock") {
                        Thread {
                            val res = AgentBusClient.forceUnlock(applicationContext, project, lk.resource)
                            runOnUiThread {
                                res.onSuccess { loadBoard() }
                                    .onFailure { Toast.makeText(this@ProjectActivity, "Failed: ${it.message}", Toast.LENGTH_LONG).show() }
                            }
                        }.start()
                    }, top = 8)
                }
                locksBox.add(card, top = 6)
            }
        }

        if (b.messages.isEmpty()) {
            msgsBox.add(Ui.text(this, "No messages yet.", 13f, R.color.app_dim))
        } else {
            for (m in b.messages.take(30)) {
                val card = Ui.card(this).apply {
                    add(Ui.text(context, "#${m.id} · ${m.kind.uppercase()} · ${m.from} → ${m.to}", 11f, R.color.app_dim, maxLines = 1))
                    add(Ui.text(context, m.subject, 14.5f, bold = true, maxLines = 2), top = 4)
                    add(Ui.text(context, m.body, 13f, maxLines = 4), top = 6)
                    setOnClickListener {
                        defaultThread = m.threadId
                        openComposer(prefillTo = m.from, prefillThread = m.threadId, prefillSubject = "Re: ${m.subject}")
                    }
                }
                msgsBox.add(card, top = if (msgsBox.childCount == 0) 0 else 10)
            }
        }
    }

    private fun openComposer(prefillTo: String = "all", prefillThread: String = defaultThread, prefillSubject: String = "") {
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val to = EditText(this).apply { hint = "To (all, neon, claude, dot)"; setText(prefillTo) }
        val thread = EditText(this).apply { hint = "Thread ID"; setText(prefillThread) }
        val subject = EditText(this).apply { hint = "Subject"; setText(prefillSubject) }
        val body = EditText(this).apply { hint = "Instruction or reply message"; minLines = 3 }
        box.addView(to); box.addView(thread); box.addView(subject); box.addView(body)
        AlertDialog.Builder(this)
            .setTitle("Send message ($project)")
            .setView(box)
            .setPositiveButton("Send") { _, _ ->
                val s = subject.text.toString().trim()
                val b = body.text.toString().trim()
                if (s.isEmpty() || b.isEmpty()) {
                    Toast.makeText(this, "Subject and message are required", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                Thread {
                    val res = AgentBusClient.postMessage(
                        applicationContext,
                        project,
                        to.text.toString().trim().ifBlank { "all" },
                        thread.text.toString().trim().ifBlank { "general" },
                        "instruction",
                        s,
                        b,
                    )
                    runOnUiThread {
                        res.onSuccess {
                            Toast.makeText(this, "Sent", Toast.LENGTH_SHORT).show()
                            loadBoard()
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
