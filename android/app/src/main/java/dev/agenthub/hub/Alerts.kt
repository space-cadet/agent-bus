package dev.agenthub.hub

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
    private const val CHANNEL = "agent_hub_alerts"
    const val REQ_POST_NOTIFICATIONS = 901

    private data class AlertEntry(
        val key: String,
        val chatId: String?,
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

    fun checkAndNotify(ctx: Context, snap: HubSnapshot) {
        val prefs = AgentHubClient.notifyPrefs(ctx)
        val entries = mutableListOf<AlertEntry>()

        for (w in snap.workers) {
            if (prefs.jobFailures && w.authRequired) {
                entries += AlertEntry(
                    key = "worker:auth:${w.workerId}:${w.authError}",
                    chatId = null,
                    title = "AUTH REQUIRED · @${w.agentId}",
                    text = w.authError.ifBlank { "Worker ${w.workerId} requires re-authentication" },
                )
            }
        }

        for (a in snap.attention) {
            if (a.state in setOf("failed", "timed_out") && prefs.jobFailures) {
                entries += AlertEntry(
                    key = "job:${a.jobId}:${a.state}",
                    chatId = a.chatId,
                    title = "${a.state.uppercase()} · @${a.agentId}",
                    text = if (a.errorClass.isNotBlank()) "Error class: ${a.errorClass}" else "Job needs attention",
                )
            } else if (a.state == "deferred" && prefs.jobDeferred) {
                entries += AlertEntry(
                    key = "job:${a.jobId}:deferred",
                    chatId = a.chatId,
                    title = "DEFERRED · @${a.agentId}",
                    text = if (a.errorClass.isNotBlank()) "Reason: ${a.errorClass}" else "Job deferred",
                )
            }
        }

        if (prefs.unreadChats) {
            for (c in snap.chats) {
                if (c.unreadCount > 0 && !c.archived) {
                    entries += AlertEntry(
                        key = "chat:${c.chatId}:${c.lastSeq}",
                        chatId = c.chatId,
                        title = "${c.unreadCount} unread · ${c.title}",
                        text = c.projectId?.let { "Project: $it" } ?: "Standalone chat",
                    )
                }
            }
        }

        val currentKeys = entries.map { it.key }.toSet()
        val seen = HubCache.seenAlertKeys(ctx)
        val fresh = entries.filter { it.key !in seen }
        HubCache.setSeenAlertKeys(ctx, currentKeys)

        if (!prefs.enabled || fresh.isEmpty() || !hasPermission(ctx)) return

        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Agent Hub alerts", NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = "Job failures, deferred tasks, auth issues, and unread chats"
            }
        )
        val first = fresh.first()
        val distinctChats = fresh.mapNotNull { it.chatId }.distinct()
        val openIntent = if (distinctChats.size == 1 && !first.chatId.isNullOrBlank()) {
            Intent(ctx, ChatActivity::class.java).putExtra("chat_id", first.chatId)
        } else {
            Intent(ctx, MainActivity::class.java)
        }
        val openPi = PendingIntent.getActivity(
            ctx,
            100,
            openIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val title = if (fresh.size == 1) first.title else "${fresh.size} new Agent Hub updates"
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
            nm.notify(1002, n)
        } catch (_: SecurityException) {
            // Permission revoked between check and notify.
        }
    }
}
