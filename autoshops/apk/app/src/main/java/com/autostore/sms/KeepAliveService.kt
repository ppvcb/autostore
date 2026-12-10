package com.autostore.sms

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat

/** Keeps the app alive on aggressive phones and syncs every 30 seconds. */
class KeepAliveService : Service() {

    @Volatile private var running = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (Prefs.key(this) == null) { stopSelf(); return START_NOT_STICKY }
        createChannel()
        val n = buildNotification()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTIF_ID, n)
        }
        if (!running) {
            running = true
            Thread {
                var cycleCount = 0
                while (running) {
                    try {
                        val ctx = applicationContext
                        Prefs.key(ctx)?.let { Sync.flush(ctx, it) }

                        // Every 3rd cycle (~90s) send a heartbeat ping so the
                        // dashboard can show "Auto Payment • Online".
                        cycleCount++
                        if (cycleCount % 3 == 0) {
                            sendHeartbeat(ctx)
                        }

                        Thread.sleep(30_000)
                    } catch (_: InterruptedException) { break }
                    catch (_: Exception) { }
                }
            }.start()
        }
        return START_STICKY
    }

    override fun onDestroy() { running = false; super.onDestroy() }

    /** POST /readers/<key>/ping to the active webhook server. */
    private fun sendHeartbeat(ctx: Context) {
        try {
            val webhookUrl = Prefs.activeWebhookUrl(ctx)
            if (webhookUrl.isBlank()) return
            val key = Prefs.activeReaderKey(ctx).ifBlank {
                Prefs.key(ctx) ?: return
            }
            // Build ping URL: strip /sms suffix, append /readers/<key>/ping
            val base = webhookUrl.trimEnd('/')
                .removeSuffix("/sms").removeSuffix("/sms/").trimEnd('/')
            val pingUrl = "$base/readers/${java.net.URLEncoder.encode(key, "UTF-8")}/ping"
            val name    = Prefs.activeProjectName(ctx)
            val body    = "{\"name\":\"${name.replace("\"","\\\"")}\"}".toByteArray()
            val conn = java.net.URL(pingUrl).openConnection() as java.net.HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput       = true
            conn.connectTimeout = 5000
            conn.readTimeout    = 5000
            conn.setRequestProperty("Content-Type", "application/json")
            conn.outputStream.use { it.write(body) }
            conn.responseCode  // consume response
            conn.disconnect()
        } catch (_: Exception) { /* best-effort heartbeat — never crash the service */ }
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            val ch = NotificationChannel(CHANNEL, "Auto Payment", NotificationManager.IMPORTANCE_LOW)
            getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
        }
    }

    private fun buildNotification(): Notification {
        val pi = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_sms)
            .setContentTitle("Auto Payment is running")
            .setContentText("Monitoring bKash / Nagad / Rocket SMS")
            .setOngoing(true)
            .setContentIntent(pi)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    companion object {
        private const val CHANNEL = "autopayment_svc"
        private const val NOTIF_ID = 1001

        fun start(c: Context) {
            try { ContextCompat.startForegroundService(c, Intent(c, KeepAliveService::class.java)) }
            catch (_: Exception) { }
        }
        fun stop(c: Context) { c.stopService(Intent(c, KeepAliveService::class.java)) }
    }
}
