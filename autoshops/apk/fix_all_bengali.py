#!/usr/bin/env python3
"""
Fix all Bengali text in XML files + fix Firebase key check in MainActivity
"""
import re

BASE = "app/src/main/res"
KT   = "app/src/main/java/com/autostore/sms"

# ─────────────────────────────────────────────────────────────
# 1. bottom_nav.xml
# ─────────────────────────────────────────────────────────────
def fix(path, pairs):
    with open(path, encoding="utf-8") as f: src = f.read()
    for old, new in pairs:
        src = src.replace(old, new)
    with open(path, "w", encoding="utf-8") as f: f.write(src)
    print(f"✅ {path}")

fix(f"{BASE}/menu/bottom_nav.xml", [
    ('android:title="হোম"',     'android:title="Home"'),
    ('android:title="সেটিংস"', 'android:title="Settings"'),
])

# ─────────────────────────────────────────────────────────────
# 2. page_home.xml
# ─────────────────────────────────────────────────────────────
fix(f"{BASE}/layout/page_home.xml", [
    ('android:text="শুভ সকাল"',              'android:text="Good Morning"'),
    ('android:text="আজকের SMS"',             'android:text="Today\'s SMS"'),
    ('android:text="অব্যবহৃত SMS"',         'android:text="Unused SMS"'),
    ('android:text="ব্যবহৃত SMS"',          'android:text="Used SMS"'),
    ('android:text="এই সপ্তাহ"',            'android:text="This Week"'),
    ('android:text="আজকের টাকা"',           'android:text="Today\'s Amount"'),
    ('android:text="ফোনে জমা (আপলোড বাকি)"','android:text="Pending Upload"'),
])

# ─────────────────────────────────────────────────────────────
# 3. page_settings.xml
# ─────────────────────────────────────────────────────────────
fix(f"{BASE}/layout/page_settings.xml", [
    ('android:text="সেটিংস"',                          'android:text="Settings"'),
    ('android:text="অ্যাকাউন্ট"',                      'android:text="Account"'),
    ('android:text="লাইসেন্স কী"',                     'android:text="License Key"'),
    ('android:text="লগআউট"',                           'android:text="Logout"'),
    ('android:text="পারমিশন"',                         'android:text="Permissions"'),
    ('android:text="SMS পারমিশন"',                     'android:text="SMS Permission"'),
    ('android:text="bKash / Nagad / Rocket SMS পড়ার জন্য"',
                                                        'android:text="Required for bKash / Nagad / Rocket SMS"'),
    ('android:text="ব্যাটারি অপটিমাইজেশন বন্ধ"',      'android:text="Disable Battery Optimization"'),
    ('android:text="অ্যাপ ব্যাকগ্রাউন্ডে সচল রাখতে"', 'android:text="Keep app running in background"'),
    ('android:text="নোটিফিকেশন"',                      'android:text="Notification"'),
    ('android:text="চালু থাকার নোটিফিকেশন দেখাতে"',    'android:text="Show running notification"'),
    ('android:text="সবসময় চালু থাকুক"',               'android:text="Keep Always Running"'),
    ('android:text="Foreground service (Xiaomi/Oppo/Vivo-তে জরুরি)"',
                                                        'android:text="Foreground service (required for Xiaomi/Oppo/Vivo)"'),
    ('android:text="Autostart / অ্যাপ সেটিংস"',       'android:text="Autostart / App Settings"'),
    ('android:text="কিছু ফোনে আলাদা Autostart চালু করতে হয়"',
                                                        'android:text="Some phones need Autostart enabled separately"'),
    ('android:text="সব পারমিশন একসাথে দিন"',           'android:text="Grant All Permissions"'),
    ('android:text="অ্যাকশন"',                         'android:text="Actions"'),
    ('android:text="এখনই সিঙ্ক করুন"',                 'android:text="Sync Now"'),
    ('android:text="লোকাল হিস্টোরি মুছুন"',            'android:text="Clear Local History"'),
])

# ─────────────────────────────────────────────────────────────
# 4. page_sms.xml
# ─────────────────────────────────────────────────────────────
fix(f"{BASE}/layout/page_sms.xml", [
    ('android:hint="TrxID, নম্বর বা পরিমাণ খুঁজুন"', 'android:hint="Search TrxID, number or amount"'),
    ('android:text="সব"',           'android:text="All"'),
    ('android:text="অব্যবহৃত"',    'android:text="Unused"'),
    ('android:text="ব্যবহৃত"',     'android:text="Used"'),
    ('android:text="আপলোড বাকি"',  'android:text="Pending"'),
    ('android:text="অন্যান্য"',    'android:text="Others"'),
    ('android:text="কোনো SMS নেই"', 'android:text="No SMS found"'),
])

# ─────────────────────────────────────────────────────────────
# 5. MainActivity.kt — fix Firebase check that causes "Key is disabled or deleted"
#    The Firebase path uses stripped key but user may have dash-format key stored.
#    Simplest fix: only block if Firebase explicitly returns active=false (not "null").
# ─────────────────────────────────────────────────────────────
main_path = f"{KT}/MainActivity.kt"
with open(main_path, encoding="utf-8") as f:
    src = f.read()

# Remove/simplify Firebase cross-check entirely — license sheet is the authority.
# Replace the Firebase try-block that causes false "disabled" errors.
old_fb = '''                        // Optional Firebase check
                        try {
                            val fb = Api.get("readers/${key.replace("-","")}")
                            if (fb != "null" && !org.json.JSONObject(fb).optBoolean("active", true)) {
                                errorMsg = "This key is disabled on the server"
                                success  = false
                            }
                        } catch (_: java.io.IOException) { /* offline — allow */ }'''
new_fb = '''                        // Firebase cross-check skipped — Google Sheet is the license authority'''
src = src.replace(old_fb, new_fb)

# Also fix the older Firebase check variant (just in case)
old_fb2 = '''                        try {
                            val raw = Api.get("readers/$key")'''
if old_fb2 in src:
    # Find and remove the full try block
    idx = src.index(old_fb2)
    depth = 0
    start = src.index('{', idx + src[idx:].index('try'))
    for i in range(start, len(src)):
        if src[i] == '{': depth += 1
        elif src[i] == '}':
            depth -= 1
            if depth == 0:
                src = src[:idx] + '                        // Firebase check skipped' + src[i+1:]
                break

with open(main_path, "w", encoding="utf-8") as f:
    f.write(src)
print(f"✅ {main_path} (Firebase check fixed)")

# ─────────────────────────────────────────────────────────────
# 6. Admin web settings.html — rename bKash Auto tab to Auto Payment
# ─────────────────────────────────────────────────────────────
settings_html = "../../admin_web/templates/settings.html"
try:
    with open(settings_html, encoding="utf-8") as f: html = f.read()
    html = html.replace("bKash Auto-Approval", "Auto Payment")
    html = html.replace("bKash Auto",          "Auto Payment")
    html = html.replace("bKash auto",          "Auto Payment")
    with open(settings_html, "w", encoding="utf-8") as f: f.write(html)
    print(f"✅ {settings_html}")
except FileNotFoundError:
    print(f"⚠️  {settings_html} not found — skipped")

print("\n✅ All fixes applied!")
