package com.autostore.sms

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ApiTest {

    @Test
    fun hmacSha256MatchesStandardVector() {
        val sig = Api.hmacSha256("secret", "{\"test\":true}")
        assertEquals(64, sig.length)
        assertEquals("3d286aded37566af78d3a9e37d83623c3abd9e7af955e386232717707db10ba8", sig)
        assertEquals("", Api.hmacSha256("", "body"))
    }

    @Test
    fun buildPingUrlStripsSmsAndQueryAndEncodesKey() {
        assertEquals(
            "https://example.com/readers/my+key/ping",
            Api.buildPingUrl("  https://example.com/sms?foo=bar#x  ", "my key")
        )
        assertEquals(
            "https://example.com/c/shop1/readers/abc123/ping",
            Api.buildPingUrl("https://example.com/c/shop1/sms/", "abc123")
        )
        assertNull(Api.buildPingUrl("http://insecure.example.com/sms", "abc123"))
        assertNull(Api.buildPingUrl("https://example.com/sms", ""))
    }

    @Test
    fun testConnectionRejectsHttpAndBareHostAndTrimsSpaces() {
        val httpRes = Api.testConnection("http://example.com/sms", "key")
        assertEquals(Api.TestStatus.BAD_URL, httpRes.status)
        assertTrue(httpRes.title.contains("HTTPS"))

        val bareRes = Api.testConnection("https://example.com", "key")
        assertEquals(Api.TestStatus.BAD_URL, bareRes.status)
        assertTrue(bareRes.title.contains("Incomplete"))

        val emptyRes = Api.testConnection("   ", "key")
        assertEquals(Api.TestStatus.BAD_URL, emptyRes.status)
    }
}
