package com.autostore.sms

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.Editable
import android.text.TextWatcher
import android.view.View
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.SwitchCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import com.google.android.material.bottomnavigation.BottomNavigationView
import com.google.android.material.button.MaterialButton
import com.google.android.material.chip.ChipGroup
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import org.json.JSONObject
import java.io.IOException
import java.util.Calendar
import java.util.concurrent.atomic.AtomicBoolean

class MainActivity : AppCompatActivity() {

    private val handler = Handler(Looper.getMainLooper())
    private val syncing = AtomicBoolean(false)
    private var tick = 0
    private var chainBattery = false
    private var lastListSig = ""
    private var strikes = 0
    private var tampered = false
    private var loginAttempts = 0
    private val MAX_ATTEMPTS = 3
    private lateinit var adapter: SmsAdapter

    // ---- views ----
    private val root by lazy { findViewById<View>(R.id.root) }
    private val brandLogin by lazy { findViewById<BrandFooterView>(R.id.brandLogin) }
    private val brandMain by lazy { findViewById<BrandFooterView>(R.id.brandMain) }
    private val loginRoot by lazy { findViewById<View>(R.id.loginRoot) }
    private val mainRoot by lazy { findViewById<View>(R.id.mainRoot) }
    private val pageHome by lazy { findViewById<View>(R.id.pageHome) }
    private val pageSms by lazy { findViewById<View>(R.id.pageSms) }
    private val pageSettings by lazy { findViewById<View>(R.id.pageSettings) }
    private val bottomNav by lazy { findViewById<BottomNavigationView>(R.id.bottomNav) }

    private val etKey by lazy { findViewById<EditText>(R.id.etKey) }
    private val btnLogin by lazy { findViewById<MaterialButton>(R.id.btnLogin) }
    private val tvLoginMsg by lazy { findViewById<TextView>(R.id.tvLoginMsg) }

    private val tvGreeting by lazy { findViewById<TextView>(R.id.tvGreeting) }
    private val dotStatus by lazy { findViewById<View>(R.id.dotStatus) }
    private val tvStatus by lazy { findViewById<TextView>(R.id.tvStatus) }
    private val btnSync by lazy { findViewById<View>(R.id.btnSync) }
    private val tvError by lazy { findViewById<TextView>(R.id.tvError) }
    private val tvToday by lazy { findViewById<TextView>(R.id.tvToday) }
    private val ring by lazy { findViewById<RingView>(R.id.ring) }
    private val tvUnused by lazy { findViewById<TextView>(R.id.tvUnused) }
    private val tvUsed by lazy { findViewById<TextView>(R.id.tvUsed) }
    private val chart by lazy { findViewById<BarChartView>(R.id.chart) }
    private val tvTaka by lazy { findViewById<TextView>(R.id.tvTaka) }
    private val tvPending by lazy { findViewById<TextView>(R.id.tvPending) }
    private val tvLastSync by lazy { findViewById<TextView>(R.id.tvLastSync) }

    private val etSearch by lazy { findViewById<EditText>(R.id.etSearch) }
    private val chipGroup by lazy { findViewById<ChipGroup>(R.id.chipGroup) }
    private val tvCount by lazy { findViewById<TextView>(R.id.tvCount) }
    private val rvSms by lazy { findViewById<RecyclerView>(R.id.rvSms) }
    private val tvEmpty by lazy { findViewById<TextView>(R.id.tvEmpty) }

    private val tvKeyMasked by lazy { findViewById<TextView>(R.id.tvKeyMasked) }
    private val tvKeyStatus by lazy { findViewById<TextView>(R.id.tvKeyStatus) }
    private val stSms by lazy { findViewById<TextView>(R.id.stSms) }
    private val stBattery by lazy { findViewById<TextView>(R.id.stBattery) }
    private val stNotif by lazy { findViewById<TextView>(R.id.stNotif) }
    private val swKeepAlive by lazy { findViewById<SwitchCompat>(R.id.swKeepAlive) }
    private val tvAbout by lazy { findViewById<TextView>(R.id.tvAbout) }
    private val llProjects by lazy { findViewById<android.widget.LinearLayout>(R.id.llProjects) }
    private val tvNoProjects by lazy { findViewById<TextView>(R.id.tvNoProjects) }
    private val btnAddProject by lazy { findViewById<MaterialButton>(R.id.btnAddProject) }

    private val permLauncher = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        if (!hasSms() && !shouldShowRequestPermissionRationale(Manifest.permission.RECEIVE_SMS)) {
            Toast.makeText(this, "Please grant SMS permission from Settings", Toast.LENGTH_LONG).show()
            openAppSettings()
        } else if (chainBattery && !batteryOk()) {
            requestBattery()
        }
        chainBattery = false
        renderAll()
    }

    private val loop = object : Runnable {
        override fun run() {
            guard()
            if (tampered) return
            if (Prefs.key(this@MainActivity) != null) {
                renderAll()
                tick++
                if (tick % 10 == 0) syncAsync(false)
                
                // Check license every 5 minutes (100 ticks = 5 min at 3s interval)
                if (tick % 100 == 0) checkLicenseAsync()
            }
            handler.postDelayed(this, 3000)
        }
    }

    // =====================================================================
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        if (!Brand.valid(this)) { tamper(); return }

        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val b = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            v.setPadding(b.left, b.top, b.right, b.bottom)
            insets
        }

        adapter = SmsAdapter { showDetails(it) }
        rvSms.layoutManager = LinearLayoutManager(this)
        rvSms.adapter = adapter

        bottomNav.setOnItemSelectedListener {
            when (it.itemId) {
                R.id.nav_home -> showPage(0)
                R.id.nav_sms -> showPage(1)
                R.id.nav_settings -> showPage(2)
            }
            true
        }

        btnLogin.setOnClickListener { doLogin() }
        btnSync.setOnClickListener { syncAsync(true) }
        findViewById<View>(R.id.btnLogout).setOnClickListener { confirmLogout() }
        findViewById<View>(R.id.btnSyncNow).setOnClickListener { syncAsync(true) }
        findViewById<View>(R.id.btnClear).setOnClickListener { confirmClear() }
        findViewById<View>(R.id.btnAllPerm).setOnClickListener { requestAllPermissions() }
        findViewById<View>(R.id.rowSms).setOnClickListener { requestSms() }
        findViewById<View>(R.id.rowBattery).setOnClickListener { requestBattery() }
        findViewById<View>(R.id.rowNotif).setOnClickListener { requestNotif() }
        findViewById<View>(R.id.rowAuto).setOnClickListener { showAutostartHelp() }
        findViewById<View>(R.id.rowKeep).setOnClickListener { swKeepAlive.toggle() }

        swKeepAlive.setOnCheckedChangeListener { _, on ->
            Prefs.setKeepAlive(this, on)
            if (on && Prefs.key(this) != null) KeepAliveService.start(this) else KeepAliveService.stop(this)
        }

        btnAddProject.setOnClickListener { showProjectDialog() }

        etSearch.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun afterTextChanged(s: Editable?) { lastListSig = ""; renderList() }
        })
        chipGroup.setOnCheckedStateChangeListener { _, _ -> lastListSig = ""; renderList() }

        refreshScreen()
    }

    override fun onResume() {
        super.onResume()
        if (tampered || !Brand.valid(this)) { tamper(); return }
        refreshScreen()
        handler.removeCallbacks(loop)
        handler.post(loop)
        if (Prefs.key(this) != null) {
            syncAsync(false)
            if (Prefs.keepAlive(this)) KeepAliveService.start(this)
        }
    }

    override fun onPause() {
        handler.removeCallbacks(loop)
        super.onPause()
    }

    // =====================================================================
    // Integrity
    private fun guard() {
        if (tampered) return
        val footer = if (Prefs.key(this) == null) brandLogin else brandMain
        val ok = Brand.valid(this) && footer.isIntact()
        strikes = if (ok) 0 else strikes + 1
        if (strikes >= 2) tamper()
    }

    private fun tamper() {
        if (tampered) return
        tampered = true
        KeepAliveService.stop(this)
        MaterialAlertDialogBuilder(this)
            .setTitle("App Tampered")
            .setMessage("This app has been modified. Please install the official Auto Payment version.")
            .setCancelable(false)
            .setPositiveButton("OK") { _, _ -> finishAffinity() }
            .show()
    }

    // =====================================================================
    // Screens
    private fun refreshScreen() {
        val loggedIn = Prefs.key(this) != null
        loginRoot.visibility = if (loggedIn) View.GONE else View.VISIBLE
        mainRoot.visibility = if (loggedIn) View.VISIBLE else View.GONE
        if (loggedIn) renderAll()
    }

    private fun showPage(i: Int) {
        pageHome.visibility = if (i == 0) View.VISIBLE else View.GONE
        pageSms.visibility = if (i == 1) View.VISIBLE else View.GONE
        pageSettings.visibility = if (i == 2) View.VISIBLE else View.GONE
        renderAll()
    }

    // =====================================================================
    // Login / logout
    private fun doLogin() {
        // Block after 3 failed attempts
        if (loginAttempts >= MAX_ATTEMPTS) {
            showContactAdminDialog("Too many failed attempts.\nPlease contact the admin.")
            return
        }

        val raw = etKey.text.toString().trim().uppercase()
        if (raw.isEmpty()) { tvLoginMsg.text = "Enter your license key"; return }

        // Use the raw key as-is for Sheet matching (LicenseManager normalises internally)
        val key = raw

        if (key.replace("-","").replace(" ","").length < 8) {
            tvLoginMsg.setTextColor(android.graphics.Color.parseColor("#C2255C"))
            tvLoginMsg.text = "Invalid license key format"
            return
        }
        btnLogin.isEnabled = false
        tvLoginMsg.setTextColor(android.graphics.Color.parseColor("#6B6785"))
        tvLoginMsg.text = "Verifying license..."

        Thread {
            var success = false
            var errorMsg = ""

            try {
                val deviceId = LicenseManager.getDeviceId(this)
                val result   = LicenseManager.validateLicense(key, deviceId)

                when (result) {
                    is LicenseManager.LicenseResult.Active -> {
                        success = true
                        // Firebase cross-check skipped — Google Sheet is the license authority
                    }
                    is LicenseManager.LicenseResult.Pending ->
                        errorMsg = "⏳ License pending approval.\nYour license has not been activated yet."
                    is LicenseManager.LicenseResult.Banned -> {
                        runOnUiThread { btnLogin.isEnabled = true }
                        showBannedDialog()
                        return@Thread
                    }
                    is LicenseManager.LicenseResult.InvalidKey ->
                        errorMsg = "❌ Invalid license key.\nThis key was not found in the system."
                    is LicenseManager.LicenseResult.DeviceMismatch ->
                        errorMsg = "❌ Device mismatch.\nThis license is already used on another device."
                    is LicenseManager.LicenseResult.NetworkError ->
                        errorMsg = result.message
                }

            } catch (e: Exception) {
                errorMsg = "Error: ${e.message}"
            }

            runOnUiThread {
                btnLogin.isEnabled = true
                if (success) {
                    loginAttempts = 0
                    Prefs.setKey(this, key)
                    Prefs.setDeviceId(this, LicenseManager.getDeviceId(this))
                    Prefs.setLastLicenseCheck(this)
                    etKey.setText("")
                    tvLoginMsg.text = ""
                    bottomNav.selectedItemId = R.id.nav_home
                    showPage(0)
                    refreshScreen()
                    if (Prefs.keepAlive(this)) KeepAliveService.start(this)
                    requestAllPermissions()
                    syncAsync(false)
                } else {
                    loginAttempts++
                    tvLoginMsg.setTextColor(android.graphics.Color.parseColor("#C2255C"))
                    val remaining = MAX_ATTEMPTS - loginAttempts
                    tvLoginMsg.text = if (remaining > 0)
                        "$errorMsg\n($remaining attempt${if(remaining==1)"" else "s"} left)"
                    else
                        errorMsg
                    if (loginAttempts >= MAX_ATTEMPTS) {
                        // Show contact admin immediately
                        handler.postDelayed({
                            showContactAdminDialog("Too many failed attempts.\nPlease contact the admin.")
                        }, 800)
                    }
                }
            }
        }.start()
    }

    private fun confirmLogout() {
        MaterialAlertDialogBuilder(this)
            .setTitle("Logout?")
            .setMessage("If you logout, new SMS will not be uploaded.")
            .setPositiveButton("Logout") { _, _ ->
                Prefs.setKey(this, null)
                KeepAliveService.stop(this)
                refreshScreen()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }
    
    private fun showBannedDialog() {
        runOnUiThread {
            if (isFinishing || isDestroyed) return@runOnUiThread
            MaterialAlertDialogBuilder(this)
                .setTitle("⚠️ License Blocked")
                .setMessage("Your license has been blocked or cancelled by the admin.\nPlease contact the developer for assistance.")
                .setCancelable(false)
                .setPositiveButton("Contact Admin") { _, _ ->
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(LicenseManager.DEVELOPER_TELEGRAM)))
                    } catch (e: Exception) {
                        Toast.makeText(this, "Failed to open Telegram", Toast.LENGTH_SHORT).show()
                    }
                    // Force logout after showing support link
                    Prefs.setKey(this, null)
                    KeepAliveService.stop(this)
                    refreshScreen()
                }
                .setNegativeButton("Close") { _, _ ->
                    Prefs.setKey(this, null)
                    KeepAliveService.stop(this)
                    refreshScreen()
                }
                .show()
        }
    }
    
    private fun showContactAdminDialog(message: String) {
        runOnUiThread {
            if (isFinishing || isDestroyed) return@runOnUiThread
            MaterialAlertDialogBuilder(this)
                .setTitle("Contact Admin")
                .setMessage(message)
                .setCancelable(false)
                .setPositiveButton("Contact Admin") { _, _ ->
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW,
                            Uri.parse(LicenseManager.DEVELOPER_TELEGRAM)))
                    } catch (_: Exception) {
                        Toast.makeText(this, "Failed to open Telegram", Toast.LENGTH_SHORT).show()
                    }
                }
                .setNegativeButton("Cancel", null)
                .show()
        }
    }

    private fun checkLicenseAsync() {
        val key = Prefs.key(this) ?: return
        val deviceId = Prefs.deviceId(this) ?: LicenseManager.getDeviceId(this)
        
        Thread {
            try {
                val result = LicenseManager.validateLicense(key, deviceId)
                
                when (result) {
                    is LicenseManager.LicenseResult.Banned -> {
                        // License was banned - force logout
                        showBannedDialog()
                    }
                    is LicenseManager.LicenseResult.InvalidKey -> {
                        // License was removed from sheet - force logout
                        runOnUiThread {
                            if (isFinishing || isDestroyed) return@runOnUiThread
                            MaterialAlertDialogBuilder(this)
                                .setTitle("License Revoked")
                                .setMessage("Your license has been removed from the system.")
                                .setCancelable(false)
                                .setPositiveButton("OK") { _, _ ->
                                    Prefs.setKey(this, null)
                                    KeepAliveService.stop(this)
                                    refreshScreen()
                                }
                                .show()
                        }
                    }
                    is LicenseManager.LicenseResult.DeviceMismatch -> {
                        // Device changed - force logout
                        runOnUiThread {
                            if (isFinishing || isDestroyed) return@runOnUiThread
                            MaterialAlertDialogBuilder(this)
                                .setTitle("Device Mismatch")
                                .setMessage("This license is being used on another device.")
                                .setCancelable(false)
                                .setPositiveButton("OK") { _, _ ->
                                    Prefs.setKey(this, null)
                                    KeepAliveService.stop(this)
                                    refreshScreen()
                                }
                                .show()
                        }
                    }
                    is LicenseManager.LicenseResult.Active -> {
                        // Still active - update check time
                        Prefs.setLastLicenseCheck(this)
                    }
                    else -> {
                        // Pending or network error - don't force logout yet
                    }
                }
            } catch (e: Exception) {
                // Network error - don't force logout
            }
        }.start()
    }

    private fun confirmClear() {
        MaterialAlertDialogBuilder(this)
            .setTitle("Clear Local History?")
            .setMessage("This will only clear the local list on this phone. Server data and balances are unaffected.\n\nPending uploads will also be lost.")
            .setPositiveButton("Clear") { _, _ -> Store.clear(this); lastListSig = ""; renderAll() }
            .setNegativeButton("Cancel", null)
            .show()
    }

    // =====================================================================
    // Sync
    private fun syncAsync(toast: Boolean) {
        val key = Prefs.key(this) ?: return
        if (!syncing.compareAndSet(false, true)) return
        Thread {
            val r = try { Sync.flush(applicationContext, key) }
                    catch (e: Exception) { SyncResult(false, "Error: ${e.message}") }
            syncing.set(false)
            runOnUiThread {
                renderAll()
                if (toast) Toast.makeText(this, r.message, Toast.LENGTH_SHORT).show()
            }
        }.start()
    }

    // =====================================================================
    // Rendering
    private fun renderAll() {
        if (Prefs.key(this) == null) return
        renderHome()
        renderList()
        renderSettings()
    }

    private fun greeting(): String = when (Calendar.getInstance().get(Calendar.HOUR_OF_DAY)) {
        in 5..11 -> "Good Morning"
        in 12..14 -> "Good Afternoon"
        in 15..17 -> "Good Evening"
        in 18..19 -> "Good Evening"
        else -> "Good Night"
    }

    private fun startOfToday(): Long {
        val c = Calendar.getInstance()
        c.set(Calendar.HOUR_OF_DAY, 0); c.set(Calendar.MINUTE, 0)
        c.set(Calendar.SECOND, 0); c.set(Calendar.MILLISECOND, 0)
        return c.timeInMillis
    }

    private fun renderHome() {
        val all = Store.all(this)
        val pays = all.filter { it.isPayment }
        val day = 86_400_000L
        val t0 = startOfToday()
        val today = pays.filter { it.time >= t0 }

        tvGreeting.text = greeting()
        tvToday.text = today.size.toString()
        ring.percent = if (today.isEmpty()) 0 else today.count { it.used } * 100 / today.size
        tvUnused.text = pays.count { !it.used }.toString()
        tvUsed.text = pays.count { it.used }.toString()
        tvTaka.text = "৳ ${Ui.money(today.sumOf { it.amount })}"
        tvPending.text = pays.count { !it.uploaded }.toString()

        // weekly chart (last 7 days, today on the right)
        val names = arrayOf("Su", "Mo", "Tu", "We", "Th", "Fr", "Sa")
        val vals = IntArray(7)
        val labs = Array(7) { "" }
        for (i in 0 until 7) {
            val start = t0 - (6 - i) * day
            vals[i] = pays.count { it.time >= start && it.time < start + day }
            val c = Calendar.getInstance().apply { timeInMillis = start + day / 2 }
            labs[i] = names[c.get(Calendar.DAY_OF_WEEK) - 1]
        }
        chart.labels = labs
        chart.values = vals

        // status
        val err = Prefs.lastError(this)
        val online = err.isEmpty() && System.currentTimeMillis() - Prefs.lastOk(this) < 180_000
        dotStatus.backgroundTintList =
            android.content.res.ColorStateList.valueOf(Color.parseColor(if (online) "#22A55B" else "#E53E3E"))
        tvStatus.text = "Auto Payment • " + if (online) "Online" else "Offline"

        val banner = when {
            !hasSms() -> "SMS permission not granted. Please go to Settings and allow it."
            err.isNotEmpty() -> err
            else -> ""
        }
        tvError.visibility = if (banner.isEmpty()) View.GONE else View.VISIBLE
        tvError.text = banner

        val ok = Prefs.lastOk(this)
        tvLastSync.text = if (ok == 0L) "Not synced yet" else "Last sync: ${Ui.time(ok)}"
    }

    private fun filteredList(): List<Sms> {
        val q = etSearch.text.toString().trim().lowercase()
        val all = Store.all(this)
        val byChip = when (chipGroup.checkedChipId) {
            R.id.chipUnused -> all.filter { it.isPayment && !it.used }
            R.id.chipUsed -> all.filter { it.used }
            R.id.chipPending -> all.filter { it.isPayment && !it.uploaded }
            R.id.chipIgnored -> all.filter { !it.isPayment }
            else -> all
        }
        if (q.isEmpty()) return byChip
        return byChip.filter {
            it.trx.lowercase().contains(q) || it.from.contains(q) ||
                it.address.lowercase().contains(q) || Ui.money(it.amount).contains(q)
        }
    }

    private fun renderList() {
        val list = filteredList()
        val sig = list.joinToString("|") { it.id + it.used + it.uploaded }
        if (sig == lastListSig) return
        lastListSig = sig
        adapter.submit(list)
        tvCount.text = "Total: ${list.size}"
        tvEmpty.visibility = if (list.isEmpty()) View.VISIBLE else View.GONE
    }

    private fun renderSettings() {
        val key = Prefs.key(this) ?: return
        tvKeyMasked.text = if (key.length > 10) key.take(8) + "••••••" + key.takeLast(4) else key
        val err = Prefs.lastError(this)
        if (err.isEmpty() && Prefs.lastOk(this) > 0) {
            tvKeyStatus.text = "Active • Connected"; Ui.pill(tvKeyStatus, "#1B7F55", "#CDF0E1")
        } else {
            tvKeyStatus.text = if (err.isEmpty()) "Verifying..." else err
            Ui.pill(tvKeyStatus, "#C2255C", "#FFD9E3")
        }

        setPerm(stSms, hasSms(), "Active", "Grant")
        setPerm(stBattery, batteryOk(), "Unrestricted", "Restricted")
        setPerm(stNotif, notifOk(), "Active", "Grant")

        if (swKeepAlive.isChecked != Prefs.keepAlive(this)) {
            swKeepAlive.setOnCheckedChangeListener(null)
            swKeepAlive.isChecked = Prefs.keepAlive(this)
            swKeepAlive.setOnCheckedChangeListener { _, on ->
                Prefs.setKeepAlive(this, on)
                if (on && Prefs.key(this) != null) KeepAliveService.start(this) else KeepAliveService.stop(this)
            }
        }
        val activeUrl = Prefs.activeWebhookUrl(this)
        tvAbout.text = "Auto Payment v1.2\nWebhook: $activeUrl\nbKash / Nagad / Rocket SMS only. No other SMS is read or stored."
        renderProjects()
    }

    // ── Projects ──────────────────────────────────────────────────────────

    private fun renderProjects() {
        val projects = Prefs.projects(this)
        llProjects.removeAllViews()
        tvNoProjects.visibility = if (projects.isEmpty()) View.VISIBLE else View.GONE
        val d = resources.displayMetrics.density

        projects.forEach { proj ->
            // ── Project card row ────────────────────────────────────────
            val row = android.widget.LinearLayout(this).apply {
                orientation = android.widget.LinearLayout.VERTICAL
                setPadding((16*d).toInt(), (12*d).toInt(), (16*d).toInt(), (10*d).toInt())
            }

            // Top row: dot + name + action buttons
            val topRow = android.widget.LinearLayout(this).apply {
                orientation = android.widget.LinearLayout.HORIZONTAL
                gravity = android.view.Gravity.CENTER_VERTICAL
            }

            // Active indicator dot
            val dot = View(this).apply {
                layoutParams = android.widget.LinearLayout.LayoutParams((10*d).toInt(), (10*d).toInt()).also {
                    it.marginEnd = (10*d).toInt()
                    it.topMargin = (2*d).toInt()
                }
                background = android.graphics.drawable.GradientDrawable().apply {
                    shape = android.graphics.drawable.GradientDrawable.OVAL
                    setColor(android.graphics.Color.parseColor(if (proj.active) "#22A55B" else "#CCCCCC"))
                }
            }
            topRow.addView(dot)

            // Name
            val tvName = TextView(this).apply {
                text = proj.name
                textSize = 15f
                setTextColor(android.graphics.Color.parseColor("#1A1A2E"))
                setTypeface(null, android.graphics.Typeface.BOLD)
                layoutParams = android.widget.LinearLayout.LayoutParams(0, android.widget.LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
            topRow.addView(tvName)

            // Active badge
            if (proj.active) {
                val badge = TextView(this).apply {
                    text = "Active"
                    textSize = 11f
                }
                Ui.pill(badge, "#1B7F55", "#CDF0E1")
                topRow.addView(badge)
            } else {
                val btnUse = android.widget.Button(this).apply {
                    text = "Use"
                    textSize = 12f
                    setTextColor(android.graphics.Color.parseColor("#7C4DDB"))
                    background = null
                    setOnClickListener {
                        Prefs.activateProject(this@MainActivity, proj.id)
                        renderProjects()
                        Toast.makeText(this@MainActivity, "Switched to: ${proj.name}", Toast.LENGTH_SHORT).show()
                        syncAsync(false)
                    }
                }
                topRow.addView(btnUse)
            }

            // Live test button — re-check the URL + Reader Key any time
            val btnTest = android.widget.Button(this).apply {
                text = "Test"
                textSize = 12f
                setTextColor(android.graphics.Color.parseColor("#7C4DDB"))
                background = null
                setOnClickListener {
                    testProject(proj, fromDialog = false, isEdit = true) { showProjectDialog(proj) }
                }
            }
            topRow.addView(btnTest)

            // Edit button
            val btnEdit = android.widget.ImageButton(this).apply {
                setImageResource(android.R.drawable.ic_menu_edit)
                background = null
                setColorFilter(android.graphics.Color.parseColor("#6B6785"))
                setOnClickListener { showProjectDialog(proj) }
            }
            topRow.addView(btnEdit)

            // Delete button
            val btnDel = android.widget.ImageButton(this).apply {
                setImageResource(android.R.drawable.ic_delete)
                background = null
                setColorFilter(android.graphics.Color.parseColor("#C2255C"))
                setOnClickListener {
                    MaterialAlertDialogBuilder(this@MainActivity)
                        .setTitle("Remove Project")
                        .setMessage("Remove \"${proj.name}\"?")
                        .setPositiveButton("Remove") { _, _ ->
                            Prefs.removeProject(this@MainActivity, proj.id)
                            renderProjects()
                        }
                        .setNegativeButton("Cancel", null)
                        .show()
                }
            }
            topRow.addView(btnDel)
            row.addView(topRow)

            // Info line: URL + SIM + types
            val simLabel = when (proj.sim) { "sim1" -> "SIM 1"; "sim2" -> "SIM 2"; else -> "SIM 1+2" }
            val tvInfo = TextView(this).apply {
                val url = proj.url.let { if (it.length > 38) it.take(35) + "…" else it }
                text = "$url\n$simLabel  •  ${proj.smsTypes.replace(",", " / ")}"
                textSize = 12f
                setTextColor(android.graphics.Color.parseColor("#9E9CB8"))
                setPadding((20*d).toInt(), (4*d).toInt(), 0, 0)
            }
            row.addView(tvInfo)
            llProjects.addView(row)

            // Divider
            val divider = View(this).apply {
                layoutParams = android.widget.LinearLayout.LayoutParams(
                    android.widget.LinearLayout.LayoutParams.MATCH_PARENT, 1
                ).also { it.setMargins((16*d).toInt(), 0, (16*d).toInt(), 0) }
                setBackgroundColor(android.graphics.Color.parseColor("#F0F0F5"))
            }
            llProjects.addView(divider)
        }
    }

    /**
     * Show Add/Edit project dialog with all fields:
     * - Project name
     * - Webhook URL
     * - Reader Key (website key)
     * - SIM selection (Both / SIM 1 / SIM 2)
     * - SMS types (bKash / Nagad / Rocket checkboxes)
     *
     * @param existing project being edited (null = new project)
     * @param prefill  values to pre-fill the form with — used when a failed
     *                 live test re-opens the dialog so nothing typed is lost
     */
    private fun showProjectDialog(existing: Project? = null, prefill: Project? = null) {
        val d = resources.displayMetrics.density
        val isEdit = existing != null
        val seed   = prefill ?: existing

        val scroll = android.widget.ScrollView(this)
        val layout = android.widget.LinearLayout(this).apply {
            orientation = android.widget.LinearLayout.VERTICAL
            val pad = (20*d).toInt()
            setPadding(pad, (12*d).toInt(), pad, pad)
        }
        scroll.addView(layout)

        fun label(text: String) = TextView(this).apply {
            this.text = text
            textSize = 13f
            setTypeface(null, android.graphics.Typeface.BOLD)
            setTextColor(android.graphics.Color.parseColor("#6B6785"))
            setPadding(0, (12*d).toInt(), 0, (4*d).toInt())
        }

        /** Small grey helper line under an input. */
        fun hintText(density: Float, text: String, color: String) = TextView(this).apply {
            this.text = text
            textSize = 11f
            setTextColor(android.graphics.Color.parseColor(color))
            setPadding(0, (4*density).toInt(), 0, (2*density).toInt())
        }

        // Project name
        layout.addView(label("Project Name"))
        val etName = android.widget.EditText(this).apply {
            hint = "e.g. My Shop"
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_CAP_WORDS
            setSingleLine(true)
            setText(seed?.name ?: "")
        }
        layout.addView(etName)

        // Webhook URL
        layout.addView(label("Webhook URL"))
        val etUrl = android.widget.EditText(this).apply {
            hint = "https://autocpt.earnfast.cyou/sms"
            inputType = android.text.InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine(true)
            setText(seed?.url ?: "")
        }
        layout.addView(etUrl)
        layout.addView(hintText(d, "Website → Settings → Auto Payment → \"Your Payment SMS URL\"", "#9E9CB8"))

        // Reader Key
        layout.addView(label("Reader Key (from website)"))
        val etKey = android.widget.EditText(this).apply {
            hint = "Auto Payment API Key"
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            setSingleLine(true)
            setText(seed?.readerKey ?: "")
        }
        layout.addView(etKey)
        layout.addView(hintText(d, "Website → Settings → Auto Payment → \"Auto Payment API Key\". Press Add — the URL and this key are tested live before saving.", "#9E9CB8"))

        // SIM selection
        layout.addView(label("Listen on SIM"))
        val simGroup = android.widget.RadioGroup(this).apply {
            orientation = android.widget.RadioGroup.HORIZONTAL
        }
        val simOptions = listOf("both" to "SIM 1 + SIM 2", "sim1" to "SIM 1", "sim2" to "SIM 2")
        simOptions.forEach { (value, label) ->
            val rb = android.widget.RadioButton(this).apply {
                text = label
                id = android.view.View.generateViewId()
                tag = value
                isChecked = (seed?.sim ?: "both") == value
            }
            simGroup.addView(rb)
        }
        layout.addView(simGroup)

        // SMS Types (checkboxes)
        layout.addView(label("Listen for SMS types"))
        val typeRow = android.widget.LinearLayout(this).apply {
            orientation = android.widget.LinearLayout.HORIZONTAL
        }
        val currentTypes = (seed?.smsTypes ?: "bkash,nagad,rocket")
            .split(",").map { it.trim().lowercase() }.toMutableSet()
        val cbBkash  = android.widget.CheckBox(this).apply { text = "bKash";  isChecked = "bkash"  in currentTypes; layoutParams = android.widget.LinearLayout.LayoutParams(0, android.widget.LinearLayout.LayoutParams.WRAP_CONTENT, 1f) }
        val cbNagad  = android.widget.CheckBox(this).apply { text = "Nagad";  isChecked = "nagad"  in currentTypes; layoutParams = android.widget.LinearLayout.LayoutParams(0, android.widget.LinearLayout.LayoutParams.WRAP_CONTENT, 1f) }
        val cbRocket = android.widget.CheckBox(this).apply { text = "Rocket"; isChecked = "rocket" in currentTypes; layoutParams = android.widget.LinearLayout.LayoutParams(0, android.widget.LinearLayout.LayoutParams.WRAP_CONTENT, 1f) }
        typeRow.addView(cbBkash)
        typeRow.addView(cbNagad)
        typeRow.addView(cbRocket)
        layout.addView(typeRow)

        MaterialAlertDialogBuilder(this)
            .setTitle(if (isEdit) "Edit Project" else "New Project")
            .setView(scroll)
            .setPositiveButton(if (isEdit) "Save" else "Add") { _, _ ->
                val name = etName.text.toString().trim()
                val url  = etUrl.text.toString().trim()
                val rKey = etKey.text.toString().trim()

                if (name.isEmpty()) { Toast.makeText(this, "Enter a project name", Toast.LENGTH_SHORT).show(); return@setPositiveButton }
                if (url.isEmpty() || !url.startsWith("http")) { Toast.makeText(this, "Enter a valid webhook URL", Toast.LENGTH_SHORT).show(); return@setPositiveButton }

                // SIM
                val selectedSim = simGroup.checkedRadioButtonId
                    .let { id -> simGroup.findViewById<android.widget.RadioButton>(id)?.tag as? String ?: "both" }

                // SMS types
                val types = mutableListOf<String>().also { t ->
                    if (cbBkash.isChecked)  t.add("bkash")
                    if (cbNagad.isChecked)  t.add("nagad")
                    if (cbRocket.isChecked) t.add("rocket")
                }
                if (types.isEmpty()) { Toast.makeText(this, "Select at least one SMS type", Toast.LENGTH_SHORT).show(); return@setPositiveButton }

                val proj = Project(
                    id        = existing?.id ?: System.currentTimeMillis().toString(),
                    name      = name,
                    url       = url,
                    readerKey = rKey,
                    sim       = selectedSim,
                    smsTypes  = types.joinToString(","),
                    active    = existing?.active ?: false
                )

                // Live test first: the exact URL + the exact Reader Key are used
                // exactly like a real upload (HMAC-SHA256 signature included), so
                // a ✅ here really means "SMS will be delivered".
                testProject(proj, fromDialog = true, isEdit = isEdit) {
                    showProjectDialog(if (isEdit) proj else null, proj)
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /**
     * Live connection test for [proj] — runs off the UI thread.
     *
     *  ✅ success → when launched from the Add/Edit dialog the project is saved
     *               automatically and a confirmation dialog is shown
     *  ⚠️ failure → a friendly dialog explains exactly what is wrong, with an
     *               "Edit" button that re-opens the form with everything typed
     *               (and "Save Anyway" when the URL itself is fine)
     */
    private fun testProject(proj: Project, fromDialog: Boolean, isEdit: Boolean, onEdit: () -> Unit) {
        val d = resources.displayMetrics.density

        val box = android.widget.LinearLayout(this).apply {
            orientation = android.widget.LinearLayout.VERTICAL
            gravity = android.view.Gravity.CENTER_HORIZONTAL
            val pad = (26 * d).toInt()
            setPadding(pad, pad * 2, pad, pad)
        }
        box.addView(android.widget.ProgressBar(this))
        box.addView(TextView(this).apply {
            text = "Checking server connection…\n\n${proj.url}"
            gravity = android.view.Gravity.CENTER
            setPadding(0, (16 * d).toInt(), 0, 0)
            setTextColor(android.graphics.Color.parseColor("#6B6785"))
            textSize = 14f
        })
        // The test runs on a background thread: by the time the answer
        // comes back the activity may already be gone. Showing a dialog
        // on a finishing activity throws WindowManager$BadTokenException
        // and crashes the app.
        if (isFinishing || isDestroyed) return
        val busy = MaterialAlertDialogBuilder(this)
            .setView(box)
            .setCancelable(false)
            .show()

        Thread {
            val res = Api.testConnection(proj.url, proj.readerKey)
            runOnUiThread {
                try { busy.dismiss() } catch (_: Exception) {}
                if (isFinishing || isDestroyed) return@runOnUiThread

                if (res.status == Api.TestStatus.OK) {
                    if (fromDialog) {
                        if (isEdit) Prefs.updateProject(this, proj)
                        else        Prefs.addProject(this, proj)
                        renderSettings()   // projects list + About line
                    }
                    val keyLine = when {
                        res.secretOn && res.verified -> "API key verified by the server ✅"
                        res.secretOn                 -> "API key accepted ✅"
                        else                         -> "Server security is OFF (no key required)"
                    }
                    val saveLine = if (!fromDialog) "" else
                        if (Prefs.activeProject(this)?.id == proj.id)
                            "\n\nProject \"${proj.name}\" saved and set as active."
                        else "\n\nProject \"${proj.name}\" saved."

                    MaterialAlertDialogBuilder(this)
                        .setTitle("✅ Connection successful")
                        .setMessage("Server reached:\n${proj.url}\n\n$keyLine$saveLine")
                        .setPositiveButton("Done", null)
                        .show()
                } else {
                    val b = MaterialAlertDialogBuilder(this)
                        .setTitle("⚠️ ${res.title}")
                        .setMessage("${res.message}\n\nWebhook URL:\n${proj.url}")
                        .setPositiveButton("Edit") { _, _ -> onEdit() }

                    if (fromDialog && res.status != Api.TestStatus.BAD_URL) {
                        b.setNegativeButton("Save Anyway") { _, _ ->
                            if (isEdit) Prefs.updateProject(this, proj)
                            else        Prefs.addProject(this, proj)
                            renderSettings()
                            Toast.makeText(this, "Saved without verification — the connection test failed", Toast.LENGTH_LONG).show()
                        }
                    } else {
                        b.setNegativeButton(if (fromDialog) "Cancel" else "Close", null)
                    }
                    b.setCancelable(false).show()
                }
            }
        }.start()
    }

    private fun setPerm(tv: TextView, ok: Boolean, yes: String, no: String) {
        tv.text = if (ok) yes else no
        if (ok) Ui.pill(tv, "#1B7F55", "#CDF0E1") else Ui.pill(tv, "#C2255C", "#FFD9E3")
    }

    private fun showDetails(s: Sms) {
        val status = when {
            !s.isPayment -> "Non-payment SMS"
            s.used -> "Used"
            !s.uploaded -> "Upload pending"
            else -> "Unused"
        }
        val sb = StringBuilder()
        if (s.isPayment) {
            sb.append("TrxID: ${s.trx}\n")
            sb.append("Amount: ৳ ${Ui.money(s.amount)}\n")
            sb.append("Sender: ${if (s.from.isEmpty()) "Unknown" else s.from}\n")
        }
        sb.append("Time: ${Ui.time(s.time)}\n")
        sb.append("Status: $status\n\n")
        sb.append("SMS:\n${s.body}")
        val b = MaterialAlertDialogBuilder(this)
            .setTitle(Ui.methodName(s.method))
            .setMessage(sb.toString())
            .setNegativeButton("Close", null)
        if (s.isPayment) {
            b.setPositiveButton("Copy TrxID") { _, _ ->
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("trx", s.trx))
                Toast.makeText(this, "Copied", Toast.LENGTH_SHORT).show()
            }
        }
        b.show()
    }

    // =====================================================================
    // Permissions
    private fun hasSms() =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECEIVE_SMS) == PackageManager.PERMISSION_GRANTED

    private fun batteryOk(): Boolean =
        (getSystemService(Context.POWER_SERVICE) as PowerManager).isIgnoringBatteryOptimizations(packageName)

    private fun notifOk(): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun requestSms() {
        if (hasSms()) toast("SMS permission already granted")
        else permLauncher.launch(arrayOf(Manifest.permission.RECEIVE_SMS))
    }

    private fun requestNotif() {
        if (notifOk()) toast("Notification permission already granted")
        else permLauncher.launch(arrayOf(Manifest.permission.POST_NOTIFICATIONS))
    }

    private fun requestBattery() {
        if (batteryOk()) { toast("Battery optimization already unrestricted"); return }
        try {
            startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
        } catch (e: Exception) {
            try { startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
            catch (_: Exception) { openAppSettings() }
        }
    }

    private fun requestAllPermissions() {
        val need = mutableListOf<String>()
        if (!hasSms()) need.add(Manifest.permission.RECEIVE_SMS)
        if (!notifOk()) need.add(Manifest.permission.POST_NOTIFICATIONS)
        if (need.isNotEmpty()) {
            chainBattery = true
            permLauncher.launch(need.toTypedArray())
        } else if (!batteryOk()) {
            requestBattery()
        } else {
            toast("All permissions granted")
        }
    }

    private fun showAutostartHelp() {
        MaterialAlertDialogBuilder(this)
            .setTitle("Enable Autostart")
            .setMessage(
                "Xiaomi / Redmi / Poco: Security → Permissions → Autostart → Enable Auto Payment\n\n" +
                "Oppo / Realme / Vivo: Settings → Battery → App battery management → Auto Payment → Allow background / Autostart\n\n" +
                "Samsung: Settings → Battery → Background usage limits → Add Auto Payment to \"Never sleeping apps\"\n\n" +
                "Also lock the app (🔒) in Recent Apps."
            )
            .setPositiveButton("Open App Settings") { _, _ -> openAppSettings() }
            .setNegativeButton("Close", null)
            .show()
    }

    private fun openAppSettings() {
        startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
    }

    private fun toast(m: String) = Toast.makeText(this, m, Toast.LENGTH_SHORT).show()
}
