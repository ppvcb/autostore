package com.autostore.sms

import android.content.Context
import org.json.JSONObject
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class SyncResult(val ok: Boolean, val message: String)

object Sync {

    /** Called for every incoming SMS (background thread). */
    fun handle(ctx: Context, key: String, address: String, body: String) {
        val provider = SmsParser.provider(address) ?: return
        val pay = SmsParser.parse(body)
        val sms = Sms(
            id        = "${System.currentTimeMillis()}_${(Math.random() * 100000).toInt()}",
            address   = address,
            body      = body,
            time      = System.currentTimeMillis(),
            method    = provider,
            trx       = pay?.trx   ?: "",
            amount    = pay?.amount ?: 0.0,
            from      = pay?.from   ?: "",
            uploaded  = pay == null,
            used      = false
        )
        Store.add(ctx, sms)
        flush(ctx, key)
    }

    /**
     * Upload pending payments to the webhook and mark them uploaded.
     * No Firebase — pure POST to WEBHOOK_URL.
     */
    @Synchronized
    fun flush(ctx: Context, key: String): SyncResult {
        if (!Brand.valid(ctx)) return SyncResult(false, "App is invalid — reinstall the official version")
        val webhookUrl = Prefs.activeWebhookUrl(ctx)
        // The HMAC must be keyed with the WEBSITE's Reader Key (the
        // "Auto Payment API Key"). Falling back to the license key here
        // signed every upload with a secret the server could never
        // match, so whenever the site had a secret configured the whole
        // app got a permanent 403 and no SMS was ever delivered.
        // No Reader Key → send no X-Signature at all: with a secret set
        // the server then answers 403 "check Reader Key" (an honest,
        // actionable error) instead of silently comparing the wrong key.
        val signKey   = Prefs.activeReaderKey(ctx)
        val readerKey = signKey.ifBlank { key }   // device identity only
        try {
            var sent  = 0
            var failed = 0
            var lastErr: IOException? = null
            for (s in Store.all(ctx)) {
                if (!s.isPayment || s.uploaded) continue
                val json = JSONObject()
                    .put("method",     s.method)
                    .put("amount",     s.amount)
                    .put("sender",     s.from)
                    .put("time",       fmt(s.time))
                    .put("receivedAt", s.time)
                    .put("used",       false)
                    .put("trx",         s.trx)
                    .put("key",         readerKey)
                    .put("app_version", "1.2")
                try {
                    Api.putIfAbsent("sms_inbox/${s.trx}", json.toString(), webhookUrl, signKey)
                    Store.update(ctx, s.id) { it.uploaded = true }
                    sent++
                } catch (e: IOException) {
                    // Keep it pending so the next flush retries — a 403 here would
                    // otherwise be swallowed and the SMS silently "lost".
                    failed++; lastErr = e
                }
            }
            if (failed > 0) {
                val m = "${errorText(lastErr ?: IOException())} • $failed upload(s) kept pending"
                Prefs.setError(ctx, m)
                return SyncResult(false, m)
            }
            Prefs.setOk(ctx)
            return SyncResult(true, "Sync OK • Uploaded $sent")
        } catch (e: IOException) {
            val m = errorText(e)
            Prefs.setError(ctx, m)
            return SyncResult(false, m)
        }
    }

    fun errorText(e: Exception): String = when {
        e is HttpError && (e.code == 401 || e.code == 403) ->
            "Server rejected the API key (HTTP ${e.code}) — check Reader Key"
        e is HttpError -> "Server error (${e.code})"
        else -> "No internet connection"
    }

    private fun fmt(ms: Long) =
        SimpleDateFormat("dd/MM/yyyy HH:mm:ss", Locale.US).format(Date(ms))
}
