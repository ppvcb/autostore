package com.autostore.sms

import android.content.Context
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.os.Build
import android.util.Base64
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

object Brand {
    private const val SALT = "ISHAN::SMS::READER::v1"
    private const val IV   = "iEGq++xfy05TlgrdTS9rLw=="
    private const val CT   = "oqJYZ0IaqiuZsFBqgv+bGg=="
    private const val H1   = "536bab09fb2b2323"
    private const val H2   = "be02c104548a98d2"
    private const val H3   = "66c9eb2363f5d023"
    private const val H4   = "27f01495f40e5a1f"

    private const val CERT = ""

    fun text(ctx: Context): String? {
        return try {
            val key = MessageDigest.getInstance("SHA-256").digest((ctx.packageName + SALT).toByteArray())
            val c = Cipher.getInstance("AES/CBC/PKCS5Padding")
            c.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"),
                IvParameterSpec(Base64.decode(IV, Base64.NO_WRAP)))
            val s = String(c.doFinal(Base64.decode(CT, Base64.NO_WRAP)), Charsets.UTF_8)
            if (hex(MessageDigest.getInstance("SHA-256").digest(s.toByteArray())) == H1 + H2 + H3 + H4) s else null
        } catch (e: Exception) { null }
    }

    fun valid(ctx: Context): Boolean = text(ctx) != null && certOk(ctx)

    private fun certOk(ctx: Context): Boolean {
        if (CERT.isEmpty()) return true
        if (ctx.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) return true
        return try {
            val pm = ctx.packageManager
            @Suppress("DEPRECATION")
            val sig = if (Build.VERSION.SDK_INT >= 28) {
                pm.getPackageInfo(ctx.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
                    .signingInfo?.apkContentsSigners?.firstOrNull()
            } else {
                pm.getPackageInfo(ctx.packageName, PackageManager.GET_SIGNATURES).signatures?.firstOrNull()
            }
            sig != null && hex(MessageDigest.getInstance("SHA-256").digest(sig.toByteArray())) == CERT
        } catch (e: Exception) { false }
    }

    private fun hex(b: ByteArray): String = b.joinToString("") { "%02x".format(it) }
}
