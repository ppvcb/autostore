package com.autostore.sms

data class Payment(val trx: String, val amount: Double, val from: String)

object SmsParser {

    private val incomingHints = listOf(
        "received", "cash in", "credited", "add money", "money received",
        "পেয়েছেন", "পেয়েছেন", "জমা হয়েছে", "জমা হয়েছে", "ক্যাশ ইন"
    )
    private val outgoingHints = listOf(
        "you have sent", "sent to", "cash out", "you have paid", "payment to",
        "send money to", "paid to", "transferred to", "পাঠিয়েছেন", "পাঠিয়েছেন", "ক্যাশ আউট"
    )

    private val trxRegex = Regex(
        "(?:Trx\\s*ID|Txn\\s*ID|Transaction\\s*ID|Trans\\s*ID|TrxID|TxnID)\\s*[:#\\-]?\\s*([A-Za-z0-9]{6,24})",
        RegexOption.IGNORE_CASE
    )
    private val amountRegex = Regex(
        "(?:Tk\\.?|BDT|৳)\\s*:?\\s*([0-9][0-9,]*(?:\\.[0-9]{1,2})?)",
        RegexOption.IGNORE_CASE
    )
    private val fromRegex = Regex(
        "(?:from|sender)\\s*[:#]?\\s*(?:\\+?88)?(01[0-9]{3}[- ]?[0-9]{6})",
        RegexOption.IGNORE_CASE
    )
    private val fallbackPhoneRegex = Regex("(?:\\+?88)?(01[3-9][0-9]{8})")

    private const val BN_DIGITS = "০১২৩৪৫৬৭৮৯"

    fun normalizeDigits(input: String): String {
        val sb = StringBuilder(input.length)
        for (ch in input) {
            val idx = BN_DIGITS.indexOf(ch)
            sb.append(if (idx >= 0) ('0' + idx) else ch)
        }
        return sb.toString()
    }

    fun provider(address: String): String? {
        val a = address.trim().lowercase()
        return when {
            a.contains("bkash") || a == "16247" || a.endsWith("16247") -> "bkash"
            a.contains("nagad") || a == "16167" || a.endsWith("16167") -> "nagad"
            a.contains("rocket") || a.contains("dbbl") || a == "16216" || a.endsWith("16216") -> "rocket"
            else -> null
        }
    }

    fun parse(body: String): Payment? {
        if (body.isBlank()) return null
        val norm = normalizeDigits(body)
        val low = norm.lowercase()

        val looksIncoming = incomingHints.any { low.contains(it) }
        if (!looksIncoming) return null
        if (outgoingHints.any { low.contains(it) } && !low.contains("received")) return null

        val trx = trxRegex.find(norm)?.groupValues?.get(1)?.uppercase() ?: return null
        val amount = amountRegex.find(norm)?.groupValues?.get(1)
            ?.replace(",", "")?.toDoubleOrNull() ?: return null
        if (amount <= 0.0) return null

        val rawFrom = fromRegex.find(norm)?.groupValues?.get(1)
            ?: fallbackPhoneRegex.find(norm)?.groupValues?.get(1)
            ?: ""
        val from = rawFrom.replace("-", "").replace(" ", "")
        return Payment(trx, amount, from)
    }
}
