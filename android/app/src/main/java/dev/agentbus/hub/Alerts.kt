package dev.agentbus.hub

import android.Manifest
import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build

object Alerts {
    private const val CHANNEL = "agent_bus_alerts"
    const val REQ_POST_NOTIFICATIONS = 901

    private data class AlertEntry(
        val key: String,
        val project: String,
        val title: String,
        val text: String,
    )

    fun hasPermission(ctx: Context): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    fun requestPermission(a: Activity) {
        if (Build.VERSION.SDK_INT >= 33 && !hasPermission(a)) {
            a.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_POST_NOTIFICATIONS)
        }
    }

    fun checkAndNotify(ctx: Context, snap: OverviewSnapshot) {
        val prefs = AgentBusClient.notifyPrefs(ctx)
        val entries = mutableListOf<AlertEntry>()

        for (s in snap.sessions) {
            if (prefs.blocked && s.state == "blocked") {
                entries += AlertEntry(
                    key = "sess:blocked:${s.project}:${s.sessionId}:${s.updatedAt}",
                    project = s.project,
                    title = "BLOCKED · ${s.project}",
                    text = "${s.agent}: ${s.label.ifBlank { s.sessionId }}" + (if (s.summary.isNotBlank()) " — ${s.summary}" else ""),
                )
            } else if (prefs.needsInput && s.needsInput) {
                entries += AlertEntry(
                    key = "sess:input:${s.project}:${s.sessionId}:${s.updatedAt}",
                    project = s.project,
                    title = "NEEDS INPUT · ${s.project}",
                    text = "${s.agent}: ${s.label.ifBlank { s.sessionId }}" + (if (s.summary.isNotBlank()) " — ${s.summary}" else ""),
                )
            }
            if (prefs.stale && s.stale) {
                entries += AlertEntry(
                    key = "sess:stale:${s.project}:${s.sessionId}",
                    project = s.project,
                    title = "STALE · ${s.project}",
                    text = "${s.agent}: ${s.label.ifBlank { s.sessionId }} stopped sending heartbeats",
                )
            }
        }

        val attentionKinds = setOf("question", "handoff", "critique")
        if (snap.unreadMessages.isNotEmpty()) {
            for (m in snap.unreadMessages) {
                val isAtt = m.kind in attentionKinds
                if ((isAtt && prefs.questions) || (!isAtt && prefs.allUnread)) {
                    entries += AlertEntry(
                        key = "msg:${m.project}:${m.id}",
                        project = m.project,
                        title = "${m.kind.uppercase()} · ${m.project}",
                        text = "${m.from}: ${m.subject}",
                    )
                }
            }
        } else {
            // Backwards compatibility with older servers that omit unread_messages.
            for (a in snap.attention) {
                if (a.type == "message" && prefs.questions) {
                    entries += AlertEntry(
                        key = "att:${a.project}:${a.threadId}:${a.severity}:${a.title}",
                        project = a.project,
                        title = "${a.severity.uppercase()} · ${a.project}",
                        text = "${a.agent}: ${a.title}",
                    )
                }
            }
        }

        val currentKeys = entries.map { it.key }.toSet()
        val seen = BusCache.seenAlertKeys(ctx)
        val fresh = entries.filter { it.key !in seen }
        BusCache.setSeenAlertKeys(ctx, currentKeys)

        if (!prefs.enabled || fresh.isEmpty() || !hasPermission(ctx)) return

        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Agent alerts", NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = "Blocked sessions, needs-input requests, stale sessions, and unread messages"
            }
        )
        val first = fresh.first()
        val distinctProjects = fresh.map { it.project }.distinct()
        val openIntent = if (distinctProjects.size == 1 && first.project.isNotBlank()) {
            Intent(ctx, ProjectActivity::class.java).putExtra("project", first.project)
        } else {
            Intent(ctx, MainActivity::class.java)
        }
        val openPi = PendingIntent.getActivity(
            ctx,
            100,
            openIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val title = if (fresh.size == 1) first.title else "${fresh.size} new Agent Bus updates"
        val text = if (fresh.size == 1) first.text else "${first.text} (+${fresh.size - 1} more)"
        val n = Notification.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(openPi)
            .build()
        try {
            nm.notify(1001, n)
        } catch (_: SecurityException) {
            // Permission revoked between check and notify.
        }
    }
}
