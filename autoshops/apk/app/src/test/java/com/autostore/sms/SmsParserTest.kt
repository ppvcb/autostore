package com.autostore.sms

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class SmsParserTest {

    @Test
    fun providerDetectionSupportsNamesAndShortcodes() {
        assertEquals("bkash", SmsParser.provider("bKash"))
        assertEquals("bkash", SmsParser.provider("16247"))
        assertEquals("nagad", SmsParser.provider("NAGAD"))
        assertEquals("nagad", SmsParser.provider("16167"))
        assertEquals("rocket", SmsParser.provider("Rocket"))
        assertEquals("rocket", SmsParser.provider("16216"))
        assertEquals("rocket", SmsParser.provider("DBBL"))
        assertNull(SmsParser.provider("GP-INFO"))
        assertNull(SmsParser.provider("01711111111"))
    }

    @Test
    fun parsesStandardBkashReceivedSms() {
        val sms = "You have received Tk 1,250.50 from 01712345678. Fee Tk 0.00. Balance Tk 5,400.00. TrxID 9AB12CD34E at 21/12/2026 10:30."
        val pay = SmsParser.parse(sms)
        assertNotNull(pay)
        assertEquals("9AB12CD34E", pay!!.trx)
        assertEquals(1250.50, pay.amount, 0.001)
        assertEquals("01712345678", pay.from)
    }

    @Test
    fun parsesNagadMoneyReceivedAndNormalizedPhone() {
        val sms = "Money Received. Amount: Tk. 500.00 Sender: +8801812-345678 TxnID: 71FGH9012K Balance: Tk 900.00"
        val pay = SmsParser.parse(sms)
        assertNotNull(pay)
        assertEquals("71FGH9012K", pay!!.trx)
        assertEquals(500.0, pay.amount, 0.001)
        assertEquals("01812345678", pay.from)
    }

    @Test
    fun parsesRocketCashInSms() {
        val sms = "Cash In BDT 2,000 from 01911223344. Transaction ID: RKT889900112. Balance BDT 3,500."
        val pay = SmsParser.parse(sms)
        assertNotNull(pay)
        assertEquals("RKT889900112", pay!!.trx)
        assertEquals(2000.0, pay.amount, 0.001)
        assertEquals("01911223344", pay.from)
    }

    @Test
    fun parsesBengaliDigitsAndIncomingText() {
        val sms = "আপনি টাকা পেয়েছেন ৳ ১,৫০০.০০ প্রেরক ০১৭১২৩৪৫৬৭৮। TrxID: BN12345678।"
        val pay = SmsParser.parse(sms)
        assertNotNull(pay)
        assertEquals("BN12345678", pay!!.trx)
        assertEquals(1500.0, pay.amount, 0.001)
        assertEquals("01712345678", pay.from)
    }

    @Test
    fun ignoresOutgoingAndCashOutSms() {
        val sent = "You have sent Tk 500.00 to 01712345678. TrxID OUT1234567."
        val cashOut = "Cash Out Tk 1,000.00 to 01811111111. Fee Tk 18.50. TrxID CSHOUT9988."
        val paid = "You have paid Tk 250.00 to Shop. TrxID PAID998877."
        assertNull(SmsParser.parse(sent))
        assertNull(SmsParser.parse(cashOut))
        assertNull(SmsParser.parse(paid))
    }

    @Test
    fun ignoresZeroAmountOrMissingTrxId() {
        assertNull(SmsParser.parse("You have received Tk 0.00 from 01712345678. TrxID ZERO123456."))
        assertNull(SmsParser.parse("You have received Tk 500.00 from 01712345678. Balance Tk 900.00."))
        assertNull(SmsParser.parse(""))
    }
}
