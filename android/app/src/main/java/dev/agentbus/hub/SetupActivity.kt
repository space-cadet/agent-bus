package dev.agentbus.hub

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.View
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import dev.agentbus.hub.Ui.add

class SetupActivity : android.app.Activity() {
    private lateinit var info: TextView
    private lateinit var permStatus: TextView
    private lateinit var grantBtn: TextView
    private val categorySwitches = mutableListOf<Switch>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (col, _) = Ui.screen(this, "Setup", back = true)

        info = Ui.text(this, size = 13f, color = R.color.app_dim)
        col.add(Ui.card(this).apply {
            add(Ui.text(context, "Hub Connection", 15f, bold = true))
            add(info, top = 6)
            add(Ui.button(context, "Pair / Re-pair", primary = true) { Pairing.ask(this@SetupActivity) { refresh() } }, top = 12)
            add(Ui.button(context, "Disconnect") { Pairing.confirmDisconnect(this@SetupActivity) { refresh() } }, top = 8)
        })

        permStatus = Ui.text(this, size = 12f, color = R.color.app_dim)
        grantBtn = Ui.button(this, "Allow notifications", primary = true) {
            Alerts.requestPermission(this)
        }

        val np = AgentBusClient.notifyPrefs(this)
        val masterSwitch = Switch(this).apply {
            text = "Enable notifications"
            isChecked = np.enabled
            setOnCheckedChangeListener { _, checked ->
                AgentBusClient.setNotifyEnabled(this@SetupActivity, checked)
                categorySwitches.forEach { it.isEnabled = checked }
                if (checked && !Alerts.hasPermission(this@SetupActivity)) {
                    Alerts.requestPermission(this@SetupActivity)
                }
            }
        }

        fun categorySwitch(label: String, prefKey: String, initial: Boolean): Switch = Switch(this).apply {
            text = label
            isChecked = initial
            isEnabled = np.enabled
            setOnCheckedChangeListener { _, checked -> AgentBusClient.setNotifyPref(this@SetupActivity, prefKey, checked) }
            categorySwitches += this
        }

        val liveSwitch = Switch(this).apply {
            text = "Live mode (15s refresh while screen is on)"
            isChecked = LiveHubService.running
            setOnCheckedChangeListener { _, checked ->
                val action = if (checked) LiveHubService.ACTION_TOGGLE else LiveHubService.ACTION_STOP
                startForegroundService(Intent(this@SetupActivity, LiveHubService::class.java).setAction(action))
            }
        }

        col.add(Ui.card(this).apply {
            add(Ui.text(context, "Notifications", 15f, bold = true))
            add(permStatus, top = 4)
            add(grantBtn, top = 8)
            add(masterSwitch, top = 10)
            add(categorySwitch("Blocked sessions", "notify_blocked", np.blocked), top = 6)
            add(categorySwitch("Needs-input sessions", "notify_needs_input", np.needsInput), top = 4)
            add(categorySwitch("Questions, handoffs & critiques", "notify_questions", np.questions), top = 4)
            add(categorySwitch("All other unread messages", "notify_all_unread", np.allUnread), top = 4)
            add(categorySwitch("Stale / unresponsive sessions", "notify_stale", np.stale), top = 4)
        }, top = 12)

        col.add(Ui.card(this).apply {
            add(Ui.text(context, "Background Sync & Widget", 15f, bold = true))
            add(Ui.text(context, "Periodic sync runs every 15 minutes in the background. Enable Live mode for faster 15s updates.", 12f, R.color.app_dim), top = 4)
            add(liveSwitch, top = 10)
            add(Ui.button(context, "Refresh widget now") {
                AgentBusWidgetProvider.requestRefresh(this@SetupActivity)
                Toast.makeText(this@SetupActivity, "Refreshing…", Toast.LENGTH_SHORT).show()
            }, top = 12)
        }, top = 12)

        refresh()
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == Alerts.REQ_POST_NOTIFICATIONS) {
            val granted = grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED
            Toast.makeText(this, if (granted) "Notifications enabled" else "Notifications permission denied", Toast.LENGTH_SHORT).show()
            refresh()
        }
    }

    private fun refresh() {
        val st = AgentBusClient.state(this)
        info.text = if (AgentBusClient.isPaired(this)) {
            "Server: ${st.serverUrl}\nDevice ID: ${st.deviceId}\nLast sync: ${if (st.lastSyncAt > 0) Ui.ago(System.currentTimeMillis() - st.lastSyncAt) else "never"}" +
                (st.lastError?.let { "\nLast error: $it" } ?: "")
        } else {
            "Not paired (default hub: ${AgentBusClient.DEFAULT_SERVER_URL}).\nOpen the web hub and click Pair device to get a single-use code."
        }
        val granted = Alerts.hasPermission(this)
        permStatus.text = when {
            Build.VERSION.SDK_INT < 33 -> "Permission: granted (Android 12 or lower)"
            granted -> "Permission: allowed"
            else -> "Permission: not granted — tap below to allow background alerts"
        }
        permStatus.setTextColor(getColor(if (granted) R.color.app_green else R.color.app_amber))
        grantBtn.visibility = if (granted) View.GONE else View.VISIBLE
    }
}
