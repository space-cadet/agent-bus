package dev.agentbus.hub

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Bundle

class AgentBusWidgetProvider : AppWidgetProvider() {

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == ACTION_REFRESH) {
            refreshAsync(context)
            return
        }
        super.onReceive(context, intent)
    }

    override fun onUpdate(context: Context, mgr: AppWidgetManager, ids: IntArray) {
        refreshAsync(context)
    }

    override fun onAppWidgetOptionsChanged(context: Context, mgr: AppWidgetManager, id: Int, options: Bundle) {
        WidgetRenderer.updateAll(context.applicationContext)
    }

    private fun refreshAsync(context: Context) {
        refreshInBackground(context.applicationContext, goAsync())
    }

    companion object {
        const val ACTION_REFRESH = "dev.agentbus.hub.REFRESH"

        fun refreshInBackground(app: Context, pending: BroadcastReceiver.PendingResult?) {
            Thread {
                try {
                    if (AgentBusClient.isPaired(app)) {
                        AgentBusClient.fetchOverview(app).onSuccess { snap ->
                            Alerts.checkAndNotify(app, snap)
                            WidgetRenderer.updateAll(app, snap)
                        }.onFailure {
                            WidgetRenderer.updateAll(app, BusCache.load(app))
                        }
                    } else {
                        WidgetRenderer.updateAll(app, null)
                    }
                } finally {
                    pending?.finish()
                }
            }.start()
        }

        fun requestRefresh(ctx: Context) {
            ctx.sendBroadcast(Intent(ctx, AgentBusWidgetProvider::class.java).setAction(ACTION_REFRESH))
        }
    }
}
