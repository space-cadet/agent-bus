package dev.agenthub.hub

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.text.InputType
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.net.URL

object Pairing {
    fun host(server: String?) = server?.let { try { URL(it).host } catch (_: Exception) { it } }

    fun handleLink(a: Activity, intent: Intent?, done: () -> Unit): Boolean {
        val uri = intent?.data ?: return false
        if (uri.scheme != "agenthub" || uri.host != "pair") return false
        val rawUrl = uri.getQueryParameter("url") ?: uri.getQueryParameter("server")
        val server = rawUrl?.let { AgentHubClient.normalizeServer(it) }
        val code = uri.getQueryParameter("code").orEmpty()
        if (server == null || code.isBlank()) {
            Toast.makeText(a, "Incomplete pairing link", Toast.LENGTH_LONG).show()
            return true
        }
        AlertDialog.Builder(a)
            .setTitle("Pair with Agent Hub?")
            .setMessage("Connect this phone to:\n\n$server\n\nYou'll be able to view chats, monitor workers, manage jobs, and control workspaces.")
            .setPositiveButton("Connect") { _, _ -> runPair(a, server, code, done) }
            .setNegativeButton("Cancel", null)
            .show()
        return true
    }

    fun ask(a: Activity, done: () -> Unit) {
        val pad = Ui.dp(a, 18)
        val box = LinearLayout(a).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad / 2, pad, 0) }
        val defaultUrl = AgentHubClient.state(a).serverUrl ?: AgentHubClient.DEFAULT_SERVER_URL

        val code = EditText(a).apply {
            hint = "Pairing code, e.g. ABCD-2345"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS
        }
        val server = EditText(a).apply {
            hint = AgentHubClient.DEFAULT_SERVER_URL
            setText(defaultUrl)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            visibility = View.GONE
        }
        val toggleUrl = TextView(a).apply {
            text = "Hub: ${host(defaultUrl)} · Change URL"
            textSize = 12f
            setTextColor(a.getColor(R.color.app_accent))
            setPadding(0, Ui.dp(a, 10), 0, Ui.dp(a, 4))
            setOnClickListener {
                val show = server.visibility != View.VISIBLE
                server.visibility = if (show) View.VISIBLE else View.GONE
                text = if (show) "Hide hub URL" else "Hub: ${host(server.text.toString().ifBlank { defaultUrl })} · Change URL"
            }
        }
        box.addView(code)
        box.addView(toggleUrl)
        box.addView(server)
        AlertDialog.Builder(a)
            .setTitle("Pair with Agent Hub")
            .setMessage("In the web hub, click Pair phone and enter the 8-character code.")
            .setView(box)
            .setPositiveButton("Connect") { _, _ ->
                val s = server.text.toString().trim().ifBlank { AgentHubClient.DEFAULT_SERVER_URL }
                val c = code.text.toString().trim()
                if (c.isEmpty()) Toast.makeText(a, "Enter the pairing code", Toast.LENGTH_LONG).show()
                else runPair(a, s, c, done)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    fun confirmDisconnect(a: Activity, done: () -> Unit) {
        AlertDialog.Builder(a)
            .setTitle("Disconnect from Agent Hub?")
            .setMessage("This phone will forget its device key and stop syncing.")
            .setPositiveButton("Disconnect") { _, _ ->
                AgentHubClient.unpair(a)
                AgentHubWidgetProvider.requestRefresh(a)
                done()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun runPair(a: Activity, server: String, code: String, done: () -> Unit) {
        Toast.makeText(a, "Connecting…", Toast.LENGTH_SHORT).show()
        Thread {
            val res = AgentHubClient.pair(a.applicationContext, server, code)
            a.runOnUiThread {
                res.onSuccess { url ->
                    Toast.makeText(a, "Connected to ${host(url)}", Toast.LENGTH_LONG).show()
                    AgentHubWidgetProvider.requestRefresh(a)
                }.onFailure { err ->
                    Toast.makeText(a, "Pairing failed: ${err.message}", Toast.LENGTH_LONG).show()
                }
                if (!a.isDestroyed) done()
            }
        }.start()
    }
}
