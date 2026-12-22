package com.autostore.sms

import android.content.Context
import android.provider.Settings
import java.io.IOException
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

/**
 * Google Sheets License Validation
 *
 * Sheet columns (NO header row required):
 *   A: License Key   e.g.  ACP-WRC8-P8NZ-VP12
 *   B: Device ID     (auto-filled on first activation)
 *   C: Status        "Active" | "active" | "approve" | "Approved" | "Banned" | "Pending" | empty
 */
object LicenseManager {

    private const val SHEET_URL =
        "https://docs.google.com/spreadsheets/d/15ffKEWqOylf5u6sfvbxhLIXLmWUptNRV_ozz0tpNMUM/export?format=csv"

    // Google Apps Script Web App URL for writing Device ID to Column B.
    // Leave blank to skip auto-fill (validation still works fully).
    private const val APPS_SCRIPT_URL = ""

    const val DEVELOPER_TELEGRAM = "https://t.me/OnlineIncomeAdmins"

    // ── Status words that mean "active/approved" ──────────────────────────
    private val ACTIVE_WORDS = setOf("active", "approve", "approved", "yes", "on", "1", "enable", "enabled")
    private val BANNED_WORDS = setOf("banned", "ban", "blocked", "block", "rejected", "reject", "no", "off", "0", "disable", "disabled")

    // ─────────────────────────────────────────────────────────────────────
    sealed class LicenseResult {
        object Active                                                : LicenseResult()
        object Pending                                               : LicenseResult()
        object Banned                                                : LicenseResult()
        object InvalidKey                                            : LicenseResult()
        data class DeviceMismatch(val registeredDevice: String)      : LicenseResult()
        data class NetworkError(val message: String)                 : LicenseResult()
    }

    // ─────────────────────────────────────────────────────────────────────

    fun getDeviceId(context: Context): String =
        Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID)
            ?.takeIf { it.isNotBlank() } ?: "unknown"

    /**
     * Validate license key against every row in the Sheet.
     * Does NOT skip any row — sheet may or may not have a header.
     */
    fun validateLicense(licenseKey: String, deviceId: String): LicenseResult {
        // Normalise input: strip dashes/spaces, uppercase
        val normalKey = normalise(licenseKey)
        if (normalKey.length < 8) return LicenseResult.InvalidKey   // too short to be valid

        return try {
            val csv  = downloadSheet()
            val rows = csv.split("\n")

            for (raw in rows) {
                if (raw.isBlank()) continue
                val cols = parseCsvLine(raw)
                if (cols.isEmpty()) continue

                val sheetRaw    = cols.getOrElse(0) { "" }
                val sheetDevice = cols.getOrElse(1) { "" }.trim()
                val sheetStatus = cols.getOrElse(2) { "" }.trim().lowercase()
                val sheetNorm   = normalise(sheetRaw)

                if (sheetNorm != normalKey) continue

                // ── Matched ──────────────────────────────────────────
                return when {
                    sheetStatus in BANNED_WORDS ->
                        LicenseResult.Banned

                    sheetStatus in ACTIVE_WORDS -> {
                        when {
                            sheetDevice.isEmpty() -> {
                                // First activation — register device asynchronously
                                writeDeviceId(sheetRaw, deviceId)
                                LicenseResult.Active
                            }
                            sheetDevice.equals(deviceId, ignoreCase = true) ->
                                LicenseResult.Active
                            else ->
                                LicenseResult.DeviceMismatch(sheetDevice)
                        }
                    }

                    // Empty or "pending" → waiting for admin
                    else -> LicenseResult.Pending
                }
            }

            LicenseResult.InvalidKey

        } catch (e: IOException) {
            LicenseResult.NetworkError("Network error: ${e.message}")
        } catch (e: Exception) {
            LicenseResult.NetworkError("Validation error: ${e.message}")
        }
    }

    // ─────────────────────────────────────────────────────────────────────
    private fun normalise(s: String) =
        s.replace("-", "").replace(" ", "").uppercase().trim()

    private fun downloadSheet(): String {
        val conn = URL(SHEET_URL).openConnection() as HttpURLConnection
        conn.requestMethod  = "GET"
        conn.connectTimeout = 12000
        conn.readTimeout    = 12000
        conn.setRequestProperty("User-Agent", "AutoPayment/1.2")
        return try {
            if (conn.responseCode != 200) throw IOException("HTTP ${conn.responseCode}")
            conn.inputStream.bufferedReader().use { it.readText() }
        } finally {
            conn.disconnect()
        }
    }

    private fun writeDeviceId(rawKey: String, deviceId: String) {
        if (APPS_SCRIPT_URL.isBlank()) return
        Thread {
            try {
                val conn = URL(APPS_SCRIPT_URL).openConnection() as HttpURLConnection
                conn.requestMethod  = "POST"
                conn.doOutput       = true
                conn.connectTimeout = 10000
                conn.readTimeout    = 10000
                conn.setRequestProperty("Content-Type", "application/json")
                val body = org.json.JSONObject()
                    .put("key", rawKey)
                    .put("deviceId", deviceId)
                    .toString()
                OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use {
                    it.write(body)
                }
                conn.responseCode
                conn.disconnect()
            } catch (_: Exception) { }
        }.start()
    }

    private fun parseCsvLine(line: String): List<String> {
        val result  = mutableListOf<String>()
        val current = StringBuilder()
        var inQ     = false
        for (ch in line) {
            when {
                ch == '"'        -> inQ = !inQ
                ch == ',' && !inQ -> { result += current.toString(); current.clear() }
                else              -> current.append(ch)
            }
        }
        result += current.toString()
        return result
    }
}
