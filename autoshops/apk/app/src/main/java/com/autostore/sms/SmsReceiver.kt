package com.autostore.sms

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Telephony

class SmsReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Telephony.Sms.Intents.SMS_RECEIVED_ACTION) return
        if (!Brand.valid(context)) return
        val key = Prefs.key(context) ?: return

        val msgs = Telephony.Sms.Intents.getMessagesFromIntent(intent)
        if (msgs.isNullOrEmpty()) return
        val address = msgs[0].originatingAddress ?: return
        val body    = msgs.joinToString("") { it.messageBody ?: "" }

        // Detect which SIM slot this SMS arrived on (0 = SIM1, 1 = SIM2, -1 = unknown)
        val simSlot = getSimSlot(context, intent)

        // Get active project and apply SIM + provider filters
        val proj = Prefs.activeProject(context)
        val provider = SmsParser.provider(address) ?: return   // not bKash/Nagad/Rocket

        if (proj != null) {
            // SIM filter
            if (!proj.allowsSim(simSlot) && simSlot != -1) return
            // Provider filter
            if (!proj.allowsProvider(provider)) return
        }

        val pending = goAsync()
        Thread {
            try { Sync.handle(context.applicationContext, key, address, body) }
            catch (_: Exception) { }
            finally { pending.finish() }
        }.start()
    }

    /** Returns the 0-based SIM slot index (0=SIM1, 1=SIM2, -1=unknown). */
    private fun getSimSlot(context: Context, intent: Intent): Int {
        return try {
            // Try subscription_id extra first
            val subId = when {
                intent.hasExtra("android.telephony.extra.SUBSCRIPTION_INDEX") ->
                    intent.getIntExtra("android.telephony.extra.SUBSCRIPTION_INDEX", -1)
                intent.hasExtra("subscription") ->
                    intent.getIntExtra("subscription", -1)
                else -> -1
            }
            if (subId < 0) return -1

            if (Build.VERSION.SDK_INT >= 24) {
                // SubscriptionManager.getSlotIndex(subId) requires API 29
                // Use reflection for older APIs
                val sm = context.getSystemService(Context.TELEPHONY_SUBSCRIPTION_SERVICE)
                    as? android.telephony.SubscriptionManager ?: return -1
                if (Build.VERSION.SDK_INT >= 29) {
                    sm.getActiveSubscriptionInfo(subId)?.simSlotIndex ?: -1
                } else {
                    // Fallback — use subscription index directly as slot approximation
                    if (subId == 0) 0 else if (subId == 1) 1 else -1
                }
            } else -1
        } catch (_: Exception) { -1 }
    }
}
