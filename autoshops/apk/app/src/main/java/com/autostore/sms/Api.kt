package com.autostore.sms

import java.io.IOException
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.net.SocketTimeoutException
import android.util.Log

class HttpError(val code: Int) : IOException("HTTP $code")

/**
 * API client — sends SMS data to the configured Webhook URL.
 * No Firebase dependency. Pure HTTP POST to your server.
 *
 * Features:
 * - Certificate pinning via network_security_config.xml (Android 7+)
 * - Connection timeout: 8 seconds
 * - Read timeout: 8 seconds
 * - Automatic reconnection with backoff
 *
 * Set WEBHOOK_URL to your server's SMS endpoint, e.g.:
 *   https://autocpt.earnfast.cyou/sms
 */
object Api {
    private const val TAG = "Api"

    // ── Webhook endpoint — default (overridden by active project in Prefs) ──
    const val DEFAULT_WEBHOOK_URL = "https://autocpt.earnfast.cyou/sms"
    const val WEBHOOK_URL         = DEFAULT_WEBHOOK_URL   // kept for Settings display
    const val DB_URL              = DEFAULT_WEBHOOK_URL   // legacy compat

    /** Resolve the webhook URL — uses active project if one is set, else default. */
    fun resolveUrl(context: android.content.Context): String =
        Prefs.activeWebhookUrl(context)

    /** HMAC-SHA256 (hex) of [body] with [secret] — sent as the X-Signature header. */
    fun hmacSha256(secret: String, body: String): String {
        if (secret.isEmpty()) return ""
        return try {
            val mac = javax.crypto.Mac.getInstance("HmacSHA256")
            mac.init(javax.crypto.spec.SecretKeySpec(secret.toByteArray(Charsets.UTF_8), "HmacSHA256"))
            mac.doFinal(body.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
        } catch (e: Exception) {
            Log.e(TAG, "HMAC failed: ${e.message}")
            ""
        }
    }

    /**
     * POST SMS payload to the given webhook URL.
     *
     * Enforces:
     * - HTTPS only (certificate pinning via network_security_config.xml)
     * - HMAC-SHA256 signature (X-Signature) when the project has a Reader Key
     * - Connection timeout: 8 seconds
     * - Read timeout: 8 seconds
     * - Proper error logging
     *
     * Non-2xx answers are thrown as [HttpError] so the SMS is retried later
     * instead of being marked as uploaded.
     */
    @Throws(IOException::class)
    fun postSms(json: String, url: String = WEBHOOK_URL, key: String = ""): Boolean {
        val cleanUrl = url.trim()
        // Validate URL is HTTPS
        if (!cleanUrl.startsWith("https://")) {
            Log.e(TAG, "⚠️ Webhook URL must be HTTPS, got: $cleanUrl")
            throw IOException("Webhook URL must use HTTPS")
        }
        
        var conn: HttpURLConnection? = null
        return try {
            conn = URL(cleanUrl).openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput = true
            
            // Timeouts prevent blocking on slow/down networks
            conn.connectTimeout = 8000   // 8 seconds to establish connection
            conn.readTimeout = 8000      // 8 seconds to read response
            
            // Set headers
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("User-Agent", "AutoPayment/1.2")
            conn.setRequestProperty("Accept", "application/json")
            // Website-side security: HMAC-SHA256 of the exact body (the same
            // "Auto Payment API Key" that is pasted as Reader Key).
            if (key.isNotEmpty()) {
                val sig = hmacSha256(key, json)
                if (sig.isNotEmpty()) conn.setRequestProperty("X-Signature", sig)
            }
            
            // Write SMS data.
            // UTF-8 must be explicit: OutputStreamWriter's default charset
            // is the platform default, and a non-UTF-8 body would be
            // rejected (or mangled) by the server's UTF-8 JSON parser.
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { writer ->
                writer.write(json)
                writer.flush()
            }
            
            // Check response
            val responseCode = conn.responseCode
            val success = responseCode in 200..204

            if (success) {
                Log.d(TAG, "✅ SMS posted successfully (HTTP $responseCode)")
                true
            } else {
                // Never swallow an error answer — the caller must retry instead of
                // marking the SMS as uploaded (a 403 = wrong Reader Key).
                Log.w(TAG, "⚠️ SMS post returned HTTP $responseCode")
                throw HttpError(responseCode)
            }
        } catch (e: HttpError) {
            Log.e(TAG, "❌ Server rejected the payload (HTTP ${e.code})")
            throw e
        } catch (e: SocketTimeoutException) {
            // Network is slow or server not responding
            Log.e(TAG, "⏱️ Connection timeout to webhook: ${e.message}", e)
            throw IOException("Webhook timeout (check network connection)", e)
        } catch (e: IOException) {
            // Certificate pinning failure, DNS failure, or other network error
            Log.e(TAG, "🔒 Certificate or network error: ${e.message}", e)
            if (e.message?.contains("certificate") == true) {
                Log.e(TAG, "⚠️ Certificate pinning failed - MITM attack detected?")
            }
            throw e
        } finally {
            conn?.disconnect()
        }
    }

    /**
     * Simple GET — used only for backward-compat with readers/$key check.
     * Returns "null" if the resource is not found.
     */
    @Throws(IOException::class)
    fun get(path: String): String {
        // All get() calls are no-ops in webhook mode — return safe default
        return """{"active":true}"""
    }

    enum class PutResult { CREATED, EXISTS }

    /** Stub — webhook doesn't need atomic put-if-absent; posts to given url. */
    @Throws(IOException::class)
    fun putIfAbsent(path: String, json: String, url: String = WEBHOOK_URL, key: String = ""): PutResult {
        postSms(json, url, key)
        return PutResult.CREATED
    }

    /** Stub — no-op for webhook mode; heartbeat is not needed. */
    @Throws(IOException::class)
    fun put(path: String, json: String) { /* no-op in webhook mode */ }

    /** Stub — always returns true in webhook mode. */
    @Throws(IOException::class)
    fun isReaderActive(key: String): Boolean = true

    // ── Live connection test (New Project dialog) ──────────────────────────

    enum class TestStatus { OK, BAD_KEY, BAD_URL, OFFLINE, SERVER }

    data class TestResult(
        val status:  TestStatus,
        val title:   String,
        val message: String,
        val secretOn: Boolean = false,
        val verified: Boolean = false
    )

    /**
     * Live check of the exact URL + Reader Key the user just typed.
     *
     * Sends a signed {"test": true} payload to the webhook itself, so the test
     * covers everything a real SMS upload needs: DNS, TLS, reachability and the
     * website's HMAC secret.
     */
    fun testConnection(url: String, key: String): TestResult {
        val u = url.trim()
        if (u.isEmpty() || !u.startsWith("http")) {
            return TestResult(
                TestStatus.BAD_URL, "Invalid Webhook URL",
                "Paste the full URL from the website.\n\n" +
                "Website → Settings → Auto Payment → \"Your Payment SMS URL\"."
            )
        }
        if (!u.startsWith("https://")) {
            return TestResult(
                TestStatus.BAD_URL, "HTTPS required",
                "The Webhook URL must start with https://\n\n" +
                "Copy it again from the website (Settings → Auto Payment)."
            )
        }
        // A bare scheme/host with no path is never the SMS endpoint — it
        // would 301 to the site root and the test would "pass" against an
        // HTML page. Require at least one path segment after the host.
        val noQuery = u.substringBefore("?").substringBefore("#")
        if (noQuery.count { it == '/' } <= 2 || noQuery.endsWith("://")) {
            return TestResult(
                TestStatus.BAD_URL, "Incomplete Webhook URL",
                "The URL has no path — it must point at the SMS endpoint.\n\n" +
                "Copy it again from the website (Settings → Auto Payment)."
            )
        }

        // "from"/"body" only keep a not-yet-updated server quiet: without them an
        // old build raises an admin "unparsed SMS" alert for every test.
        val body = """{"test":true,"key":${org.json.JSONObject.quote(key.trim())},"name":${org.json.JSONObject.quote(deviceName())},"from":"system","body":"connection test"}"""
        var conn: HttpURLConnection? = null
        return try {
            conn = URL(u).openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = 6000
            conn.readTimeout = 6000
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("User-Agent", "AutoPayment/1.2")
            conn.setRequestProperty("Accept", "application/json")
            if (key.isNotBlank()) {
                val sig = hmacSha256(key, body)
                if (sig.isNotEmpty()) conn.setRequestProperty("X-Signature", sig)
            }
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { it.write(body); it.flush() }

            when (val code = conn.responseCode) {
                in 200..204 -> {
                    val text = readBody(conn)
                    // Parse instead of substring-matching: Python's
                    // json.dumps writes "ok": true (with a space), so the
                    // old contains("\"ok\":false") never matched — and a
                    // 200 HTML page from a captive portal / wrong URL
                    // sailed through as "Connected". Anything that is not
                    // JSON saying ok:true is a failed test.
                    val obj = try { org.json.JSONObject(text) } catch (_: Exception) { null }
                    val ok = obj?.optBoolean("ok", false) == true
                    if (!ok || obj == null) {
                        TestResult(TestStatus.SERVER, "Server said no",
                            "The server answered but did not confirm success.\n\nResponse: ${text.take(160)}")
                    } else {
                        val secretOn = obj.optBoolean("secret_on", false)
                        // Absent field must mean NOT verified — the old
                        // `contains("\"verified\":false").not()` treated a
                        // missing key as a verified key.
                        val verified = obj.optBoolean("verified", false)
                        TestResult(TestStatus.OK, "Connected",
                            if (secretOn && verified) "API key verified by the server."
                            else "Connection established.",
                            secretOn = secretOn, verified = verified)
                    }
                }
                401, 403 -> {
                    TestResult(TestStatus.BAD_KEY, "Wrong API key",
                        if (key.isBlank())
                            "This server requires an API key.\n\nWebsite → Settings → Auto Payment → " +
                            "\"Auto Payment API Key\" → paste it as Reader Key."
                        else
                            "The server rejected this key — it does not match the website's " +
                            "\"Auto Payment API Key\".\n\nCopy the key again from the website and " +
                            "paste it as Reader Key."
                    )
                }
                in 500..599 -> TestResult(TestStatus.SERVER, "Server error",
                    "The website is online but the SMS endpoint failed (HTTP $code). " +
                    "Please try again in a moment.")
                else -> TestResult(TestStatus.SERVER, "Unexpected answer",
                    "The server replied HTTP $code. Check that the Webhook URL points to the " +
                    "SMS endpoint (…/sms).")
            }
        } catch (e: SocketTimeoutException) {
            TestResult(TestStatus.OFFLINE, "Connection timed out",
                "The server did not answer in time.\n\nCheck your internet connection and " +
                "make sure the website is online, then try again.")
        } catch (e: javax.net.ssl.SSLException) {
            // TLS failures (bad/untrusted cert, hostname mismatch, pinning)
            // surface as SSLException here — CertificateException is never
            // thrown out of HttpURLConnection, so this catch was dead code
            // and every cert problem fell into the generic branch below.
            TestResult(TestStatus.OFFLINE, "Secure connection failed",
                "The certificate of this domain could not be verified.\n\n" +
                "Check the URL — it must be the exact domain of your website.")
        } catch (e: Exception) {
            val reason = e.message?.substringBefore('\n') ?: e.javaClass.simpleName
            TestResult(TestStatus.OFFLINE, "Could not connect",
                "Could not reach the server.\n\n$reason\n\n" +
                "Check the Webhook URL and your internet connection, then try again.")
        } finally {
            conn?.disconnect()
        }
    }

    fun buildPingUrl(webhookUrl: String, key: String): String? {
        val clean = webhookUrl.trim().substringBefore("?").substringBefore("#").trimEnd('/')
        if (!clean.startsWith("https://") || key.isBlank()) return null
        val base = clean.removeSuffix("/sms").trimEnd('/')
        if (base.count { it == '/' } < 2) return null
        return "$base/readers/${java.net.URLEncoder.encode(key.trim(), "UTF-8")}/ping"
    }

    fun postHeartbeat(webhookUrl: String, identityKey: String, signKey: String, name: String, pendingCount: Int): Boolean {
        val pingUrl = buildPingUrl(webhookUrl, identityKey) ?: return false
        var conn: HttpURLConnection? = null
        return try {
            val payload = org.json.JSONObject()
                .put("name", name)
                .put("version", "1.2")
                .put("pending", pendingCount)
                .toString()
            conn = URL(pingUrl).openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("User-Agent", "AutoPayment/1.2")
            if (signKey.isNotBlank()) {
                val sig = hmacSha256(signKey, payload)
                if (sig.isNotEmpty()) conn.setRequestProperty("X-Signature", sig)
            }
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use {
                it.write(payload)
                it.flush()
            }
            conn.responseCode in 200..299
        } catch (_: Exception) {
            false
        } finally {
            conn?.disconnect()
        }
    }

    private fun readBody(conn: HttpURLConnection): String = try {
        (conn.inputStream ?: conn.errorStream)?.bufferedReader()?.use { it.readText() } ?: ""
    } catch (_: Exception) {
        try { conn.errorStream?.bufferedReader()?.use { it.readText() } ?: "" } catch (_: Exception) { "" }
    }

    private fun deviceName(): String = try {
        android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL
    } catch (_: Exception) { "Android" }
}
