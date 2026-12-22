# Add project specific ProGuard rules here.
# You can control the set of applied configuration files using the
# proguardFiles setting in build.gradle.kts.
#
# For more details, see
#   http://developer.android.com/guide/developing/tools/proguard.html

# If your project uses WebView with JS, uncomment the following
# and specify the fully qualified class name to the JavaScript interface
# class:
#-keepclassmembers class fqcn.of.javascript.interface.for.webview {
#   public *;
#}

# Uncomment this to preserve the line number information for
# debugging stack traces.
#-keepattributes SourceFile,LineNumberTable

# If you keep the line number information, uncomment this to
# hide the original source file name.
#-renamesourcefileattribute SourceFile

# Keep Auto Payment classes
-keep class com.autostore.sms.** { *; }
-keepclassmembers class com.autostore.sms.** { *; }

# Keep License Manager
-keep class com.autostore.sms.LicenseManager { *; }
-keep class com.autostore.sms.LicenseManager$* { *; }

# Keep Android org.json helpers used in payloads
-keep class org.json.** { *; }
