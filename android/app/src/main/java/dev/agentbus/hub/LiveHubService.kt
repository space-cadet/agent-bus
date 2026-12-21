package dev.agentbus.hub

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.PowerManager

/** Optional live mode: refreshes the widget every 15s while the screen is on. */
class LiveHubService : Service() {
    private lateinit var thread: HandlerThread
    private lateinit var handler: Handler
    private var paused = false

    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            when (i.action) {
                Intent.ACTION_SCREEN_OFF -> { paused = true; handler.removeCallbacks(tick) }
                Intent.ACTION_SCREEN_ON -> { paused = false; handler.removeCallbacks(tick); handler.post(tick) }
            }
        }
    }

    private val tick = object : Runnable {
        override fun run() {
            if (paused) return
            if (AgentBusClient.isPaired(this@LiveHubService)) {
                AgentBusClient.fetchOverview(this@LiveHubService).onSuccess { snap ->
                    Alerts.checkAndNotify(this@LiveHubService, snap)
                    WidgetRenderer.updateAll(this@LiveHubService, snap)
                    getSystemService(NotificationManager::class.java)?.notify(NOTIF_ID, notification(snap))
                }
            }
            handler.postDelayed(this, INTERVAL_MS)
        }
    }

    override fun onCreate() {
        super.onCreate()
        thread = HandlerThread("agentbus-live").also { it.start() }
        handler = Handler(thread.looper)
        getSystemService(NotificationManager::class.java)?.createNotificationChannel(
            NotificationChannel(CHANNEL, "Live Agent Bus", NotificationManager.IMPORTANCE_LOW).apply { setShowBadge(false) }
        )
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val n = notification(BusCache.load(this))
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        else startForeground(NOTIF_ID, n)

        val stop = intent?.action == ACTION_STOP || (intent?.action == ACTION_TOGGLE && running)
        if (stop) {
            stopEverything()
            return START_NOT_STICKY
        }
        if (!running) {
            running = true
            registerReceiver(screenReceiver, IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_ON); addAction(Intent.ACTION_SCREEN_OFF)
            })
            paused = !(getSystemService(Context.POWER_SERVICE) as PowerManager).isInteractive
            handler.post(tick)
        }
        return START_STICKY
    }

    private fun stopEverything() {
        if (running) {
            running = false
            try { unregisterReceiver(screenReceiver) } catch (_: Throwable) {}
        }
        handler.removeCallbacks(tick)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        WidgetRenderer.updateAll(this)
    }

    override fun onDestroy() {
        if (running) {
            running = false
            try { unregisterReceiver(screenReceiver) } catch (_: Throwable) {}
        }
        handler.removeCallbacks(tick)
        thread.quitSafely()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun notification(snap: OverviewSnapshot?): Notification {
        val stopPi = PendingIntent.getService(
            this, 10, Intent(this, LiveHubService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE
        )
        val openPi = PendingIntent.getActivity(
            this, 11, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        val text = snap?.counts?.let {
            "${it.activeSessions} active · ${it.blockedSessions} blocked · ${it.needsInput} input · ${it.unread} unread"
        } ?: "Connected"
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("Agent Bus Live")
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(openPi)
            .addAction(Notification.Action.Builder(null, "Stop", stopPi).build())
            .build()
    }

    companion object {
        const val ACTION_TOGGLE = "dev.agentbus.hub.TOGGLE_LIVE"
        const val ACTION_STOP = "dev.agentbus.hub.STOP_LIVE"
        private const val CHANNEL = "live"
        private const val NOTIF_ID = 52
        private const val INTERVAL_MS = 15_000L
        @Volatile var running = false
    }
}
