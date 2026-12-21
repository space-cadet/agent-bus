package dev.agentbus.hub

import android.app.job.JobParameters
import android.app.job.JobService

class SyncJobService : JobService() {
    @Volatile private var worker: Thread? = null

    override fun onStartJob(params: JobParameters): Boolean {
        if (!AgentBusClient.isPaired(applicationContext)) return false
        worker = Thread {
            try {
                AgentBusClient.fetchOverview(applicationContext).onSuccess { snap ->
                    Alerts.checkAndNotify(applicationContext, snap)
                    WidgetRenderer.updateAll(applicationContext, snap)
                }
            } finally {
                jobFinished(params, false)
            }
        }.also { it.start() }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        worker?.interrupt()
        return true
    }
}
