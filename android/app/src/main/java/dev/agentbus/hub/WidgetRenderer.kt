package dev.agentbus.hub

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.SizeF
import android.view.View
import android.widget.RemoteViews
import java.text.DateFormat
import java.util.Date

object WidgetRenderer {
    private const val GREEN = 0xFF4ADE80.toInt()
    private const val AMBER = 0xFFFBBF24.toInt()
    private const val RED = 0xFFF87171.toInt()
    private const val ACCENT = 0xFF60A5FA.toInt()
    private const val DIM = 0xFF94A3B8.toInt()
    private const val TEXT = 0xFFF8FAFC.toInt()

    private fun stateColor(state: String, stale: Boolean): Int = when {
        state == "blocked" -> RED
        state == "paused" -> AMBER
        stale -> DIM
        state == "working" -> GREEN
        else -> ACCENT
    }

    fun updateAll(ctx: Context, snap: OverviewSnapshot? = BusCache.load(ctx)) {
        val mgr = AppWidgetManager.getInstance(ctx)
        val ids = mgr.getAppWidgetIds(ComponentName(ctx, AgentBusWidgetProvider::class.java))
        if (ids.isEmpty()) return
        for (id in ids) mgr.updateAppWidget(id, build(ctx, snap, id, mgr))
    }

    private fun build(ctx: Context, snap: OverviewSnapshot?, id: Int, mgr: AppWidgetManager): RemoteViews {
        if (Build.VERSION.SDK_INT >= 31) {
            return RemoteViews(
                mapOf(
                    SizeF(140f, 90f) to render(ctx, snap, maxRows = 0),
                    SizeF(220f, 150f) to render(ctx, snap, maxRows = 2),
                    SizeF(260f, 220f) to render(ctx, snap, maxRows = 4),
                    SizeF(260f, 300f) to render(ctx, snap, maxRows = 7),
                )
            )
        }
        val opts = mgr.getAppWidgetOptions(id)
        val h = opts.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT, 120)
        val rows = when {
            h >= 280 -> 6
            h >= 200 -> 4
            h >= 140 -> 2
            else -> 0
        }
        return render(ctx, snap, rows)
    }

    private fun render(ctx: Context, snap: OverviewSnapshot?, maxRows: Int): RemoteViews {
        val v = RemoteViews(ctx.packageName, R.layout.widget_compact)
        val paired = AgentBusClient.isPaired(ctx)
        val live = LiveHubService.running

        v.setTextViewText(R.id.btn_live, if (live) "● LIVE" else "○ LIVE")
        v.setTextColor(R.id.btn_live, if (live) GREEN else DIM)

        val openPi = PendingIntent.getActivity(
            ctx, 1, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        v.setOnClickPendingIntent(R.id.root, openPi)

        val refreshPi = PendingIntent.getBroadcast(
            ctx, 2, Intent(ctx, AgentBusWidgetProvider::class.java).setAction(AgentBusWidgetProvider.ACTION_REFRESH),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        v.setOnClickPendingIntent(R.id.btn_refresh, refreshPi)

        val livePi = PendingIntent.getForegroundService(
            ctx, 3, Intent(ctx, LiveHubService::class.java).setAction(LiveHubService.ACTION_TOGGLE),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        v.setOnClickPendingIntent(R.id.btn_live, livePi)

        if (!paired) {
            v.setTextViewText(R.id.updated, "Not paired")
            v.setTextViewText(R.id.counts_line, "Tap to connect to Agent Bus Hub")
            v.setViewVisibility(R.id.alert_line, View.GONE)
            v.removeAllViews(R.id.session_rows)
            return v
        }

        if (snap == null) {
            v.setTextViewText(R.id.updated, "Waiting for sync…")
            v.setTextViewText(R.id.counts_line, "Tap ⟳ to refresh")
            v.setViewVisibility(R.id.alert_line, View.GONE)
            v.removeAllViews(R.id.session_rows)
            return v
        }

        val err = AgentBusClient.state(ctx).lastError
        val stamp = DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(snap.receivedAt))
        v.setTextViewText(R.id.updated, if (err != null) "$stamp · offline" else stamp)
        v.setTextColor(R.id.updated, if (err != null) AMBER else DIM)

        val c = snap.counts
        val onlineAgents = snap.connectedAgents.count { it.online }
        val countText = listOf(
            if (onlineAgents > 0) "$onlineAgents live" else null,
            "${c.activeSessions} active",
            if (c.blockedSessions > 0) "${c.blockedSessions} blocked" else null,
            if (c.needsInput > 0) "${c.needsInput} input" else null,
            "${c.unread} unread",
        ).filterNotNull().joinToString(" · ")
        v.setTextViewText(R.id.counts_line, countText)
        v.setTextColor(R.id.counts_line, when {
            c.blockedSessions > 0 -> RED
            c.needsInput > 0 -> AMBER
            else -> TEXT
        })

        val alert = snap.attention.firstOrNull()
        if (alert != null) {
            v.setViewVisibility(R.id.alert_line, View.VISIBLE)
            v.setTextViewText(R.id.alert_line, "${alert.severity.uppercase()} · ${alert.project} · ${alert.agent}: ${alert.title}")
            v.setTextColor(R.id.alert_line, if (alert.severity == "blocked") RED else AMBER)
        } else {
            v.setViewVisibility(R.id.alert_line, View.GONE)
        }

        v.removeAllViews(R.id.session_rows)
        if (maxRows > 0) {
            for (s in snap.sessions.take(maxRows)) {
                val row = RemoteViews(ctx.packageName, R.layout.widget_session).apply {
                    setTextViewText(R.id.session_name, s.label.ifBlank { s.sessionId })
                    setTextColor(R.id.session_name, if (s.stale) DIM else TEXT)
                    setTextViewText(R.id.session_detail, listOf(s.agent, s.project, s.task.ifBlank { s.summary }).filter { it.isNotBlank() }.joinToString(" · "))
                    setTextViewText(R.id.session_state, if (s.needsInput && s.state != "blocked") "INPUT" else s.state.uppercase())
                    setTextColor(R.id.session_state, stateColor(s.state, s.stale))
                }
                v.addView(R.id.session_rows, row)
            }
            if (snap.sessions.size > maxRows) {
                v.addView(R.id.session_rows, RemoteViews(ctx.packageName, R.layout.widget_more).apply {
                    setTextViewText(R.id.more, "+${snap.sessions.size - maxRows} more in app")
                })
            }
        }
        return v
    }
}
