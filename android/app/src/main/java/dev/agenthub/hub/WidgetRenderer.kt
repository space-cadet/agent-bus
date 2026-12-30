package dev.agenthub.hub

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

    private fun workerColor(w: WorkerInfo): Int = when {
        w.authRequired -> RED
        !w.online -> DIM
        w.state == "busy" -> ACCENT
        else -> GREEN
    }

    fun updateAll(ctx: Context, snap: HubSnapshot? = HubCache.load(ctx)) {
        val mgr = AppWidgetManager.getInstance(ctx)
        val ids = mgr.getAppWidgetIds(ComponentName(ctx, AgentHubWidgetProvider::class.java))
        if (ids.isEmpty()) return
        for (id in ids) mgr.updateAppWidget(id, build(ctx, snap, id, mgr))
    }

    private fun build(ctx: Context, snap: HubSnapshot?, id: Int, mgr: AppWidgetManager): RemoteViews {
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

    private fun render(ctx: Context, snap: HubSnapshot?, maxRows: Int): RemoteViews {
        val v = RemoteViews(ctx.packageName, R.layout.widget_compact)
        val paired = AgentHubClient.isPaired(ctx)
        val live = LiveHubService.running

        v.setTextViewText(R.id.btn_live, if (live) "● LIVE" else "○ LIVE")
        v.setTextColor(R.id.btn_live, if (live) GREEN else DIM)

        val openPi = PendingIntent.getActivity(
            ctx, 1, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        v.setOnClickPendingIntent(R.id.root, openPi)

        val refreshPi = PendingIntent.getBroadcast(
            ctx, 2, Intent(ctx, AgentHubWidgetProvider::class.java).setAction(AgentHubWidgetProvider.ACTION_REFRESH),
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
            v.setTextViewText(R.id.counts_line, "Tap to pair with Agent Hub")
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

        val err = AgentHubClient.state(ctx).lastError
        val stamp = DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(snap.receivedAt))
        v.setTextViewText(R.id.updated, if (err != null) "$stamp · offline" else stamp)
        v.setTextColor(R.id.updated, if (err != null) AMBER else DIM)

        val c = snap.counts
        val countText = listOfNotNull(
            if (c.onlineWorkers > 0) "${c.onlineWorkers} live" else null,
            if (c.activeJobs > 0) "${c.activeJobs} active" else null,
            if (c.attentionCount > 0) "${c.attentionCount} attn" else null,
            "${c.unread} unread",
        ).joinToString(" · ")
        v.setTextViewText(R.id.counts_line, countText)
        v.setTextColor(
            R.id.counts_line,
            when {
                c.attentionCount > 0 -> AMBER
                else -> TEXT
            }
        )

        val alert = snap.attention.firstOrNull()
        if (alert != null) {
            v.setViewVisibility(R.id.alert_line, View.VISIBLE)
            val errSuffix = if (alert.errorClass.isNotBlank()) " (${alert.errorClass})" else ""
            v.setTextViewText(R.id.alert_line, "${alert.state.uppercase()} · @${alert.agentId}$errSuffix")
            v.setTextColor(R.id.alert_line, if (alert.state == "failed" || alert.state == "timed_out") RED else AMBER)
        } else {
            v.setViewVisibility(R.id.alert_line, View.GONE)
        }

        v.removeAllViews(R.id.session_rows)
        if (maxRows > 0) {
            for (w in snap.workers.take(maxRows)) {
                val stateLabel = when {
                    w.authRequired -> "AUTH"
                    !w.online -> "OFF"
                    w.state == "busy" -> "BUSY"
                    else -> "IDLE"
                }
                val row = RemoteViews(ctx.packageName, R.layout.widget_session).apply {
                    setTextViewText(R.id.session_name, "@${w.agentId} · ${w.location}")
                    setTextColor(R.id.session_name, if (!w.online) DIM else TEXT)
                    setTextViewText(R.id.session_detail, w.workerId)
                    setTextViewText(R.id.session_state, stateLabel)
                    setTextColor(R.id.session_state, workerColor(w))
                }
                v.addView(R.id.session_rows, row)
            }
            if (snap.workers.size > maxRows) {
                v.addView(R.id.session_rows, RemoteViews(ctx.packageName, R.layout.widget_more).apply {
                    setTextViewText(R.id.more, "+${snap.workers.size - maxRows} more in app")
                })
            }
        }
        return v
    }
}
