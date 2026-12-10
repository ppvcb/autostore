package com.autostore.sms

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

/**
 * A saved project — one webhook endpoint with its own config.
 *
 * @param id        Unique ID (timestamp string)
 * @param name      Display name, e.g. "My Shop"
 * @param url       Webhook URL, e.g. "https://autocpt.earnfast.cyou/sms"
 * @param readerKey The website's reader/API key (sent in every payload)
 * @param sim       Which SIM to listen on: "both" | "sim1" | "sim2"
 * @param smsTypes  Comma-separated list of providers: "bkash,nagad,rocket"
 * @param active    Whether this is the currently selected project
 */
data class Project(
    val id:         String,
    val name:       String,
    val url:        String,
    val readerKey:  String  = "",
    val sim:        String  = "both",      // "both" | "sim1" | "sim2"
    val smsTypes:   String  = "bkash,nagad,rocket",
    val active:     Boolean = false
) {
    fun allowsSim(slot: Int): Boolean = when (sim) {
        "sim1" -> slot == 0
        "sim2" -> slot == 1
        else   -> true   // "both"
    }
    fun allowsProvider(provider: String): Boolean =
        smsTypes.split(",").map { it.trim().lowercase() }.contains(provider.lowercase())
}

object Prefs {
    private fun p(c: Context) = c.getSharedPreferences("autopayment", Context.MODE_PRIVATE)

    // ── Auth ──────────────────────────────────────────────────────────────
    fun key(c: Context): String? = p(c).getString("key", null)
    fun setKey(c: Context, k: String?) { p(c).edit().putString("key", k).apply() }

    // ── Service ───────────────────────────────────────────────────────────
    fun keepAlive(c: Context): Boolean = p(c).getBoolean("keepAlive", true)
    fun setKeepAlive(c: Context, v: Boolean) { p(c).edit().putBoolean("keepAlive", v).apply() }

    // ── Sync status ───────────────────────────────────────────────────────
    fun lastOk(c: Context): Long = p(c).getLong("lastOk", 0L)
    fun lastError(c: Context): String = p(c).getString("lastError", "") ?: ""
    fun setOk(c: Context) {
        p(c).edit().putLong("lastOk", System.currentTimeMillis()).putString("lastError", "").apply()
    }
    fun setError(c: Context, msg: String) { p(c).edit().putString("lastError", msg).apply() }

    // ── License ───────────────────────────────────────────────────────────
    fun lastLicenseCheck(c: Context): Long = p(c).getLong("lastLicenseCheck", 0L)
    fun setLastLicenseCheck(c: Context) {
        p(c).edit().putLong("lastLicenseCheck", System.currentTimeMillis()).apply()
    }
    fun deviceId(c: Context): String? = p(c).getString("deviceId", null)
    fun setDeviceId(c: Context, id: String) { p(c).edit().putString("deviceId", id).apply() }

    // ── Projects ──────────────────────────────────────────────────────────

    fun projects(c: Context): List<Project> {
        val raw = p(c).getString("projects", "[]") ?: "[]"
        return try {
            val arr = JSONArray(raw)
            (0 until arr.length()).map { i ->
                val o = arr.getJSONObject(i)
                Project(
                    id        = o.optString("id",        ""),
                    name      = o.optString("name",      ""),
                    url       = o.optString("url",       ""),
                    readerKey = o.optString("readerKey", ""),
                    sim       = o.optString("sim",       "both"),
                    smsTypes  = o.optString("smsTypes",  "bkash,nagad,rocket"),
                    active    = o.optBoolean("active",   false)
                )
            }
        } catch (_: Exception) { emptyList() }
    }

    fun setProjects(c: Context, list: List<Project>) {
        val arr = JSONArray()
        list.forEach { proj ->
            arr.put(JSONObject()
                .put("id",        proj.id)
                .put("name",      proj.name)
                .put("url",       proj.url)
                .put("readerKey", proj.readerKey)
                .put("sim",       proj.sim)
                .put("smsTypes",  proj.smsTypes)
                .put("active",    proj.active))
        }
        p(c).edit().putString("projects", arr.toString()).apply()
    }

    /** Active project's webhook URL, or the built-in default. */
    fun activeWebhookUrl(c: Context): String =
        projects(c).firstOrNull { it.active }?.url?.takeIf { it.isNotBlank() }
            ?: Api.DEFAULT_WEBHOOK_URL

    /** Active project's reader key, or empty string. */
    fun activeReaderKey(c: Context): String =
        projects(c).firstOrNull { it.active }?.readerKey ?: ""

    /** Active project's display name, or empty string. */
    fun activeProjectName(c: Context): String =
        projects(c).firstOrNull { it.active }?.name ?: ""

    /** Active project (or null). */
    fun activeProject(c: Context): Project? = projects(c).firstOrNull { it.active }

    fun addProject(c: Context, proj: Project): List<Project> {
        val existing = projects(c).toMutableList()
        val isFirst  = existing.isEmpty()
        // If first project, mark active; otherwise keep whatever was set
        existing.add(if (isFirst) proj.copy(active = true) else proj)
        setProjects(c, existing)
        return existing
    }

    fun removeProject(c: Context, id: String): List<Project> {
        val list = projects(c).filter { it.id != id }.toMutableList()
        if (list.isNotEmpty() && list.none { it.active }) list[0] = list[0].copy(active = true)
        setProjects(c, list)
        return list
    }

    fun activateProject(c: Context, id: String): List<Project> {
        val list = projects(c).map { it.copy(active = it.id == id) }
        setProjects(c, list)
        return list
    }

    fun updateProject(c: Context, updated: Project): List<Project> {
        val list = projects(c).map { if (it.id == updated.id) updated else it }
        setProjects(c, list)
        return list
    }
}
