# -*- coding: utf-8 -*-
"""
web/server.py — Flask application factory for the web admin panel.
Port 8091.
"""
import gzip
import hmac
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import re
import secrets as _secrets
from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for

from web.api import api_bp
# The repo root holds super_admin/ and shared/ — put it on the path
# so those packages import by their plain name.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from super_admin.api import super_bp
from super_admin.portal import saas_portal_bp
from web.auth import (
    SESSION_ROLE,
    clear_session,
    current_role,
    is_authenticated,
    is_super,
    login_required,
    login_role,
    panel_prefix,
    superadmin_required,
    super_admin_token,
    verify_tenant_login,
)
from web.public_api import public_api


def _secret_key() -> str:
    """A STABLE Flask session key.

    Using BOT_TOKEN here looked convenient but quietly broke every login
    the moment the token was empty or rotated — and the bot token is not
    a session secret anyway. This keeps a dedicated key on disk so
    sessions survive restarts and token changes.
    """
    env = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if env:
        return env
    path = os.path.join(config.DATA_DIR, ".web_secret")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            existing = fh.read().strip()
        if existing:
            return existing
    except OSError:
        pass
    import secrets
    value = secrets.token_hex(32)
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(value)
    except OSError:
        pass  # read-only FS: a per-process key still works for this run
    return value


app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates"),
    static_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), "static"),
)
app.json.ensure_ascii = False
app.secret_key = _secret_key()
app.register_blueprint(api_bp)
app.register_blueprint(super_bp)
app.register_blueprint(saas_portal_bp)
app.register_blueprint(public_api)

# Session cookies configuration
app.config["SESSION_COOKIE_NAME"] = "admin_session"
app.config["SESSION_COOKIE_PATH"] = "/"

# Installer wizard (TempEmail-style). Mounted before auth so the owner can
# configure the bot + connect the MySQL database on first deploy.
from web.installer import install_bp, is_installed as _installer_done  # noqa: E402
app.register_blueprint(install_bp)

# ── Telegram Mini App Web Store (/store/) ──────────────────────────────────
# REGISTERED and live: /store/ serves the Mini App, the API blueprint
# hangs off /store/api, and the site root "/" 301-redirects visitors
# straight to it. (An older note here claimed the store was disabled —
# it is not; disabling it would also kill the /store button in the bot.)
try:
    from user.miniapp.server import store_bp
    from user.miniapp.api import store_api
    app.register_blueprint(store_bp)
    app.register_blueprint(store_api)
    print("[server] ✅ store (mini app) registered at /store/")
except Exception as _store_exc:
    import traceback as _tb
    print("[server] ⚠️  store import failed:", _store_exc)
    print(_tb.format_exc())

# The session cookie is the admin's only browser credential, so it is
# locked down:
#   HttpOnly  — JavaScript cannot read it (an XSS cannot steal it);
#   SameSite  — the browser does not send it on a cross-site POST, so
#               another site cannot drive the admin panel (CSRF).
# "Secure" (HTTPS only) is NOT on by default: a plain-HTTP cPanel host
# would then refuse the cookie and nobody could log in. Turn it on with
# ADMIN_COOKIE_SECURE=1 once the site runs on HTTPS.
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get(
    "ADMIN_COOKIE_SECURE", "0").strip() not in ("0", "false", "no", "")
# Increase max cookie size to prevent "Bad Request" when session carries
# the installer CSRF token + login flag together.
app.config["MAX_COOKIE_SIZE"] = 8192

from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402
from flask.sessions import SecureCookieSessionInterface  # noqa: E402

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

_TENANT_PATH_RE = re.compile(r"^/t/([A-Za-z0-9_-]{3,48})(/.*)?$")
_SHORT_CLIENT_RE = re.compile(r"^/c/([A-Za-z0-9_-]{2,48})(/.*)?$")
_SHORT_STORE_RE = re.compile(r"^/s/([A-Za-z0-9_-]{2,48})(/.*)?$")


class _TenantPrefixMiddleware:
    """Resolve /t/<tid>, /c/<code>, /s/<code>, or client custom domain into autostore.tenant_id."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or "/"
        m = _TENANT_PATH_RE.match(path)
        if m:
            tid = m.group(1)
            rest = m.group(2) or "/"
            environ["autostore.tenant_id"] = tid
            environ["autostore.panel_prefix"] = f"/t/{tid}"
            if rest in ("", "/"):
                environ["PATH_INFO"] = "/store/"
            elif rest == "/store":
                environ["PATH_INFO"] = "/store/"
            else:
                environ["PATH_INFO"] = rest
            return self.wsgi_app(environ, start_response)

        mc = _SHORT_CLIENT_RE.match(path)
        if mc:
            code = mc.group(1)
            rest = mc.group(2) or "/"
            try:
                from super_admin import tenants as _tn
                t = _tn.tenant_by_short_code(code)
            except Exception:
                t = None
            if t and t.get("id"):
                tid = str(t["id"])
                environ["autostore.tenant_id"] = tid
                environ["autostore.panel_prefix"] = f"/c/{code}"
                if rest in ("", "/"):
                    environ["PATH_INFO"] = "/admin"
                elif rest == "/store":
                    environ["PATH_INFO"] = "/store/"
                else:
                    environ["PATH_INFO"] = rest
            return self.wsgi_app(environ, start_response)

        ms = _SHORT_STORE_RE.match(path)
        if ms:
            code = ms.group(1)
            rest = ms.group(2) or "/"
            try:
                from super_admin import tenants as _tn
                t = _tn.tenant_by_short_code(code)
            except Exception:
                t = None
            if t and t.get("id"):
                tid = str(t["id"])
                environ["autostore.tenant_id"] = tid
                environ["autostore.panel_prefix"] = f"/s/{code}"
                if rest in ("", "/", "/store"):
                    environ["PATH_INFO"] = "/store/"
                else:
                    environ["PATH_INFO"] = rest
            return self.wsgi_app(environ, start_response)

        if not (
            path in ("/health", "/healthz", "/ping", "/hosting", "/cloud", "/plans-store")
            or path.startswith("/hosting/")
            or path.startswith("/static/")
            or path.startswith("/store/static/")
            or path.startswith("/super/")
        ):
            raw_host = (
                (environ.get("HTTP_X_FORWARDED_HOST") or environ.get("HTTP_HOST") or "")
                .split(",")[0].strip().split(":")[0].lower()
            )
            if raw_host and raw_host not in ("localhost", "127.0.0.1", "::1"):
                try:
                    from super_admin import store as sstore, tenants as _tn
                    pub = _tn.normalize_custom_domain((sstore.settings() or {}).get("public_base_url") or "")
                    if not pub or (raw_host != pub and raw_host != ("www." + pub)):
                        t = _tn.tenant_by_domain(raw_host)
                        if t and t.get("id"):
                            environ["autostore.tenant_id"] = str(t["id"])
                            environ["autostore.panel_prefix"] = ""
                            environ["autostore.custom_domain"] = "1"
                except Exception:
                    pass
        return self.wsgi_app(environ, start_response)


class _PaymentsBridgeMiddleware:
    """Dispatch /sms, /bkash/*, /readers/* to payments.passthrough_app in single-process hosts (Railway/Render)."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app
        self._payments_app = None
        self._tried = False

    def _get_payments(self):
        if not self._tried:
            self._tried = True
            try:
                from payments.passthrough_app import app as p_app
                self._payments_app = p_app
            except Exception as exc:
                print(f"[warn] payments passthrough mount skipped: {exc}")
        return self._payments_app

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or "/"
        if (
            path == "/sms"
            or path.startswith("/sms/")
            or path.startswith("/bkash/")
            or path.startswith("/nagad/")
            or path.startswith("/rocket/")
            or path.startswith("/binance/")
            or path.startswith("/readers/")
        ):
            p_app = self._get_payments()
            if p_app is not None:
                import tenant_ctx
                tid = environ.get("autostore.tenant_id")
                tok = tenant_ctx.set_tenant_id(tid)
                try:
                    return p_app(environ, start_response)
                finally:
                    tenant_ctx.reset_tenant_id(tok)
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _TenantPrefixMiddleware(_PaymentsBridgeMiddleware(app.wsgi_app))


def _is_https_request() -> bool:
    try:
        if request.is_secure:
            return True
        proto = (request.headers.get("X-Forwarded-Proto") or "").lower()
        if "https" in proto:
            return True
        host = (request.host or "").split(":")[0].lower()
        if host in ("127.0.0.1", "localhost", "::1"):
            return False
    except RuntimeError:
        pass
    return (os.environ.get("APP_URL") or "").lower().startswith("https://")


class _ProxyAwareSessionInterface(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        if _is_https_request():
            return True
        return super().get_cookie_secure(app)

    def get_cookie_samesite(self, app):
        if _is_https_request():
            return "None"
        return super().get_cookie_samesite(app)

    def get_cookie_partitioned(self, app):
        if _is_https_request():
            return True
        return super().get_cookie_partitioned(app)


app.session_interface = _ProxyAwareSessionInterface()

# Templates are re-read on every request. Without this, Jinja keeps the
# compiled template in memory and an updated page keeps showing the OLD
# markup until the whole app restarts — which is exactly the confusing
# "I changed the file but nothing changed" feeling. The files are tiny,
# so the cost is negligible.
# The Super Admin pages live in super_admin/templates/, the ordinary
# admin pages in web/templates/. Both are searched, so a template
# is found wherever it lives.
from jinja2 import ChoiceLoader, FileSystemLoader  # noqa: E402

_SUPER_TPL = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))), "super_admin", "templates")
if os.path.isdir(_SUPER_TPL):
    app.jinja_loader = ChoiceLoader([
        FileSystemLoader(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "templates")),
        FileSystemLoader(_SUPER_TPL),
    ])

app.config["TEMPLATES_AUTO_RELOAD"] = True


# The package-quota watcher. Started once per panel process so an
# over-quota client is reported (and, only with the owner's explicit
# opt-in, stopped) even when nobody has the Bot Server page open.
try:
    from super_admin import quota_guard
    quota_guard.start()
except Exception as _qerr:   # pragma: no cover - never block the panel
    print(f"[warn] quota guard not started: {_qerr}")


def _resume_live_bots_on_boot():
    """24/7 watchdog: resume bots marked live on boot and keep crashed live bots restarted."""
    import threading

    def _tick_once():
        import config as _cfg
        mode = _cfg.get_deploy_mode() if hasattr(_cfg, "get_deploy_mode") else "saas_hosting"
        if mode == "saas_hosting":
            try:
                from super_admin import store as sstore, tenants as _tn
                sstore.invalidate()
                for t in list(sstore.tenants()):
                    if not isinstance(t, dict):
                        continue
                    if str(t.get("status") or "").lower() != "live":
                        continue
                    tid = str(t.get("id") or "")
                    tok = str(t.get("telegram_token") or "").strip()
                    if not tid or ":" not in tok:
                        continue
                    if _tn._read_pid(tid):
                        continue
                    ok, *_ = _tn.check_access(tid, require_web=False)
                    if ok:
                        _tn.start(tid)
            except Exception:
                pass
            try:
                from super_admin import hosting_bot_srv as _hbsrv
                if _hbsrv.is_wanted() and not _hbsrv.current_pid():
                    htok = str(_cfg.get_saas_bot_token() or "").strip()
                    if htok and ":" in htok:
                        _hbsrv.start()
            except Exception:
                pass
        else:
            try:
                from web import botsrv as _botsrv
                if _botsrv.is_wanted() and not _botsrv.current_pid():
                    tok = str(_cfg.get_active_bot_token() or "").strip()
                    if tok and ":" in tok and "PUT_YOUR" not in tok.upper():
                        _botsrv.start()
            except Exception:
                pass

    def _worker():
        time.sleep(0.8)
        while True:
            _tick_once()
            time.sleep(20.0)

    threading.Thread(target=_worker, name="autostore-247-watchdog", daemon=True).start()


_resume_live_bots_on_boot()


@app.before_request
def _anti_clone_shield():
    """Enforce IP blocklist, cloner UA rejection, source-probe trap, and domain lock."""
    path = request.path or "/"
    if path in ("/health", "/healthz", "/ping") or path.startswith("/static/vendor/") or path.startswith("/store/static/"):
        return
    try:
        from super_admin import shield
        pol = shield.get_policy()
        ip = shield.client_ip(request)
        ua = request.headers.get("User-Agent") or ""

        if shield.is_ip_blocked(ip, pol):
            if path.startswith("/admin/api/") or path.startswith("/store/api/"):
                return jsonify({"ok": False, "error": "Access denied by Security Shield"}), 403
            return "Access denied by Security Shield", 403

        if not shield.is_host_allowed(request.host, pol):
            shield.record_strike(ip, "domain_mismatch", path, ua, pol)
            return "Domain integrity verification failed", 403

        if pol.get("block_source_probes") and shield.match_sensitive_path(path):
            shield.record_strike(ip, "source_probe", path, ua, pol)
            if path.startswith("/admin/api/") or path.startswith("/store/api/"):
                return jsonify({"ok": False, "error": "Forbidden"}), 403
            return "Access Denied", 403

        if pol.get("block_scrapers"):
            sig = shield.match_cloner_ua(ua)
            if sig:
                shield.record_strike(ip, "cloner_blocked", path, ua, pol)
                return "Automated site cloning is prohibited.", 403

        if (path == "/admin/login" or path.startswith("/store/")) and not is_authenticated():
            if shield.check_rate_limit(ip, pol):
                shield.record_strike(ip, "rate_limit", path, ua, pol)
                return jsonify({"ok": False, "error": "Rate limit exceeded"}), 429
    except Exception:
        pass


@app.before_request
def _bind_tenant_context():
    """Bind request-scoped tenant context and enforce package/subscription access."""
    import tenant_ctx
    tid = request.environ.get("autostore.tenant_id")
    g._tenant_ctx_token = tenant_ctx.set_tenant_id(tid)
    if not tid:
        return
    path = request.path or "/"
    if path.startswith("/static/") or path.startswith("/store/static/"):
        return
    from super_admin import tenants as _tn
    ok, reason, title, detail, code = _tn.check_access(tid, require_web=True)
    if not ok:
        if path.startswith("/admin/api/") or path.startswith("/store/api/"):
            return jsonify({"ok": False, "error": detail, "reason": reason}), code
        return render_template(
            "tenant_blocked.html",
            title=title,
            detail=detail,
            reason=reason,
            tid=tid,
        ), code
    if request.method in ("POST", "PUT", "PATCH") and (
        path.startswith("/admin/api/") or path.startswith("/store/api/")
    ):
        if not path.endswith("/logout") and not path.endswith("/delete") and not path.endswith("/botsrv/stop") and not path.endswith("/client-terminal"):
            q_ok, q_detail = _tn.check_write_quota(tid, max(0, int(request.content_length or 0)))
            if not q_ok:
                return jsonify({"ok": False, "error": q_detail, "reason": "storage_quota_exceeded", "quota_exceeded": True}), 403


@app.teardown_request
def _unbind_tenant_context(exc=None):
    tok = getattr(g, "_tenant_ctx_token", None)
    if tok is not None:
        import tenant_ctx
        tenant_ctx.reset_tenant_id(tok)
        g._tenant_ctx_token = None


@app.before_request
def _inject_csrf_token():
    """Inject CSRF token into session whenever root or tenant admin is logged in."""
    if session.get("admin_logged_in") or session.get("tenant_auth"):
        if "_csrf_token" not in session:
            session["_csrf_token"] = _secrets.token_hex(16)
            session.modified = True


@app.before_request
def _csrf_protection():
    """Validate CSRF token and Origin on state-changing /admin/api/* requests."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    if not request.path.startswith("/admin/api/"):
        return

    from web.auth import agent_key_ok
    if not config.get_active_tenant_id() and agent_key_ok():
        return

    origin = request.headers.get("Origin")
    if origin:
        try:
            from urllib.parse import urlparse
            o_host = urlparse(origin).netloc.split(":")[0].lower()
            req_host = (request.headers.get("X-Forwarded-Host") or request.host or "").split(":")[0].lower()
            if o_host and req_host and o_host != req_host:
                return jsonify({"ok": False, "error": "Cross-origin request forbidden"}), 403
        except Exception:
            pass

    expected = session.get("_csrf_token")
    if not expected:
        return

    data = request.get_json(force=True, silent=True)
    body_csrf = data.get("_csrf") if isinstance(data, dict) else ""
    form_csrf = request.form.get("_csrf") if request.form else ""
    token = (body_csrf or form_csrf or request.headers.get("X-CSRF-Token", "")).strip()

    if not token or not hmac.compare_digest(str(token), str(expected)):
        return jsonify({"ok": False, "error": "CSRF token missing or invalid"}), 403


@app.template_global()
def csrf_token():
    """Make CSRF token available in templates."""
    tok = session.get("_csrf_token", "")
    if not tok and (session.get("admin_logged_in") or session.get("tenant_auth")):
        tok = _secrets.token_hex(16)
        session["_csrf_token"] = tok
        session.modified = True
    return tok


@app.template_global()
def admin_role():
    """Current signed-in role ('super' / 'admin' / '') for templates."""
    return current_role()


@app.template_global()
def is_super_admin():
    """True when the signed-in session is a Super Admin."""
    return is_super()


@app.template_global("panel_prefix")
def _tpl_panel_prefix():
    """URL prefix for the current scope ('/t/<tid>' or '')."""
    return panel_prefix()


@app.template_global("deploy_mode")
def _tpl_deploy_mode():
    """Active platform deployment mode ('saas_hosting' or 'single_shop')."""
    if config.get_active_tenant_id():
        return "single_shop"
    return config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting"


@app.template_global("active_tenant")
def _tpl_active_tenant():
    """Active tenant metadata dict when inside /t/<tid>/..., else None."""
    tid = config.get_active_tenant_id()
    if not tid:
        return None
    try:
        from super_admin import store as sstore
        return sstore.tenant(tid)
    except Exception:
        return None


@app.template_global("shop_brand_name")
def _tpl_shop_brand_name():
    tid = config.get_active_tenant_id()
    if tid:
        t = _tpl_active_tenant()
        if t and t.get("name"):
            return str(t["name"])
    try:
        from storage import db
        name = db.setting("shop_name")
        if name:
            return str(name)
    except Exception:
        pass
    return config.get_active_bot_name() or "AutoStore"


@app.after_request
def _cache_control(response):
    """Smart caching & high-speed GZIP compression."""
    path = request.path or "/"
    if path.startswith("/static/vendor/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path.startswith("/static/"):
        response.headers["Cache-Control"] = "public, max-age=604800, stale-while-revalidate=86400"
    elif path.startswith("/admin/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    elif path.startswith("/store/api/deposit/emoji-picture"):
        response.headers["Cache-Control"] = "public, max-age=86400"
    else:
        response.headers["Cache-Control"] = "no-store"

    ctype = (response.content_type or "").lower()
    if response.status_code == 200 and "text/html" in ctype and not response.direct_passthrough:
        try:
            from super_admin import shield
            pol = shield.get_policy()
            html_txt = response.get_data(as_text=True)
            if pol.get("strip_html_comments"):
                html_txt = shield.scrub_html_comments(html_txt)
            is_super_view = (not config.get_active_tenant_id()) and (current_role() == "super")
            guard_html = shield.build_client_guard_html(pol, is_super_session=is_super_view)
            if guard_html and "</body>" in html_txt.lower():
                idx = html_txt.lower().rfind("</body>")
                html_txt = html_txt[:idx] + guard_html + html_txt[idx:]
            response.set_data(html_txt.encode("utf-8"))
        except Exception:
            pass

    accept = request.headers.get("Accept-Encoding", "")
    if "gzip" in accept.lower() and response.status_code < 300 and not response.direct_passthrough:
        if any(t in ctype for t in ("text/", "application/json", "application/javascript")):
            data = response.get_data()
            if len(data) > 400:
                compressed = gzip.compress(data, compresslevel=5)
                if len(compressed) < len(data):
                    response.set_data(compressed)
                    response.headers["Content-Encoding"] = "gzip"
                    response.headers["Content-Length"] = str(len(compressed))

    response.headers.pop("Server", None)
    response.headers.pop("X-Powered-By", None)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-DNS-Prefetch-Control", "off")
    response.headers.setdefault("X-Download-Options", "noopen")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=*")
    proto = str(request.headers.get("X-Forwarded-Proto") or request.scheme or "http").lower()
    if proto == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault("Content-Security-Policy", "default-src 'self' 'unsafe-inline' 'unsafe-eval' https: data: blob:; object-src 'none'; base-uri 'self';")
    return response


# ---------------------------------------------------------------
# Index redirect & Gates
# ---------------------------------------------------------------

@app.before_request
def _install_gate():
    """Lock all non-setup panels, storefront, and hosting pages until installer finishes."""
    if config.get_active_tenant_id():
        return
    from web.installer import is_installed as _done
    path = request.path or "/"
    if (
        path in ("/health", "/healthz", "/ping")
        or path.startswith("/static/")
        or path.startswith("/store/static/")
        or path.startswith("/admin/api/install/")
    ):
        return
    if path.startswith("/install"):
        if _done():
            return redirect(url_for("login"))
        return
    if not _done():
        if path.startswith("/store/api/") or path.startswith("/hosting/api/") or path.startswith("/admin/api/"):
            return jsonify({"ok": False, "error": "Platform setup is not complete yet. Please finish /install first."}), 503
        if (
            path in ("/", "/hub", "/hosting", "/cloud", "/plans-store", "/store")
            or path.startswith("/admin")
            or path.startswith("/super")
            or path.startswith("/store/")
            or path.startswith("/hosting/")
        ):
            return redirect(url_for("install.welcome"))


@app.before_request
def _enforce_deploy_mode():
    """Strictly separate Business Hosting (saas_hosting) and Single Store (single_shop) modes."""
    if config.get_active_tenant_id():
        return
    path = request.path or "/"
    if (
        path in ("/health", "/healthz", "/ping")
        or path.startswith("/static/")
        or path.startswith("/store/static/")
        or path.startswith("/install")
        or path.startswith("/admin/api/owner/settings")
        or path.startswith("/admin/api/install/")
    ):
        return
    mode = config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting"
    if mode == "saas_hosting":
        # In Business Hosting mode, root /store/ demo storefront is disabled;
        # every shop lives at its isolated client Mini App URL (/s/<code> or /t/<tid>/store).
        if path == "/store" or path.startswith("/store/"):
            if path.startswith("/store/api/"):
                return jsonify({
                    "ok": False,
                    "error": "Root storefront is disabled in Bot Hosting mode. Open a client Mini App (/s/<code>).",
                }), 404
            return redirect("/hosting")
    elif mode == "single_shop":
        # In Single Store mode, Super Admin & Bot Hosting portal are completely disabled.
        if (
            path in ("/hosting", "/cloud", "/plans-store")
            or path.startswith("/hosting/")
            or path.startswith("/super/")
            or path == "/super"
            or path.startswith("/admin/api/super")
        ):
            if path.startswith("/hosting/api/") or path.startswith("/admin/api/"):
                return jsonify({
                    "ok": False,
                    "error": "Bot Hosting & Super Admin are disabled in Single Store mode.",
                }), 404
            if is_authenticated():
                return redirect(url_for("dashboard"))
            return redirect(url_for("login"))


@app.route("/health", methods=["GET", "POST"])
@app.route("/healthz", methods=["GET", "POST"])
@app.route("/ping", methods=["GET"])
def platform_health():
    """Platform health endpoint for Railway, Render, Fly.io, and Docker healthchecks."""
    return jsonify({"ok": True, "service": "autostore-web", "time": round(time.time(), 2)}), 200


@app.before_request
def _super_shop_gate():
    """Keep /super/* for super admins and allow root /admin/login switching."""
    if config.get_active_tenant_id():
        return
    mode = config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting"
    if mode == "single_shop":
        return
    if not session.get("admin_logged_in"):
        return
    if current_role() != "super":
        return
    path = request.path or "/"
    if (path.startswith("/admin/api/")
            or path in ("/admin/login", "/admin/logout", "/hosting", "/cloud", "/plans-store")
            or path.startswith("/hosting/")
            or path.startswith("/super/")
            or path.startswith("/install")
            or path.startswith("/store/")
            or path.startswith("/static/")):
        return
    if path.startswith("/admin"):
        return redirect(url_for("super_dashboard"))


@app.route("/")
@app.route("/hub")
def index():
    if not _installer_done():
        return redirect(url_for("install.welcome"))
    if request.environ.get("autostore.custom_domain") == "1" and config.get_active_tenant_id():
        return redirect("/store/")
    if is_authenticated():
        mode = config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting"
        if not config.get_active_tenant_id() and current_role() == "super" and mode == "saas_hosting":
            return redirect(url_for("super_dashboard"))
        return redirect(panel_prefix() + "/admin/dashboard")
    if config.get_active_tenant_id():
        return redirect(panel_prefix() + "/admin/login")
    return redirect("/admin/login")


@app.route("/preview")
@app.route("/preview-hub")
def preview_hub_view():
    admin_tok = (config.ADMIN_WEB_TOKEN or "").strip()
    super_tok = super_admin_token()
    return render_template(
        "preview_hub.html",
        admin_token_hint=admin_tok,
        super_token_hint=super_tok,
    )


@app.route("/hub/status")
def hub_status():
    from super_admin import store as sstore
    from super_admin import tenants as _tn
    role = current_role()
    client_rows = []
    if session.get("admin_logged_in") and role == "super":
        for t in sstore.tenants():
            if not isinstance(t, dict):
                continue
            tid = str(t.get("id") or "")
            _tn.ensure_credentials(tid)
            sc = str(t.get("short_code") or tid).strip()
            cd = _tn.normalize_custom_domain(t.get("custom_domain") or "")
            kind = _tn.effective_kind(t)
            st = _tn.status(tid)
            exp = float(t.get("expires_at") or 0)
            client_rows.append({
                "id": tid,
                "name": str(t.get("name") or tid),
                "short_code": sc,
                "custom_domain": cd,
                "kind": kind,
                "running": bool(st.get("running")),
                "admin_url": f"/c/{sc}",
                "short_admin_url": f"/c/{sc}",
                "admin_sso_url": f"/c/{sc}/admin/dashboard?sso=1",
                "store_url": f"/s/{sc}",
                "short_store_url": f"/s/{sc}",
                "admin_token": str(t.get("admin_token") or ""),
                "sub_status": str(t.get("sub_status") or "active"),
                "expired": bool(exp > 0 and time.time() > exp) if "time" in globals() else False,
            })
    return jsonify({
        "ok": True,
        "logged_in": bool(session.get("admin_logged_in")),
        "role": role,
        "tenants": client_rows,
    })


@app.route("/admin")
def admin_entry():
    """Redirect bare /admin, /c/<code>, or /t/<tid>/admin to the appropriate landing page."""
    if is_authenticated():
        if not config.get_active_tenant_id() and current_role() == "super":
            return redirect(url_for("super_dashboard"))
        return redirect(panel_prefix() + "/admin/dashboard")
    sso_q = "?sso=1" if request.args.get("sso") == "1" else ""
    return redirect(panel_prefix() + "/admin/login" + sso_q)


# ---------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------

_LOGIN_FAILS: dict[str, list[float]] = {}
_LOGIN_WINDOW_SEC = 300
_LOGIN_MAX_ATTEMPTS = 5


def _login_throttle_key(scope: str) -> str:
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "local").split(",")[0].strip()
    return f"{scope}:{ip}"


def _client_ip_short() -> str:
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "local").split(",")[0].strip()[:64]


def _is_login_throttled(key: str) -> int:
    now = time.time()
    recent = [ts for ts in _LOGIN_FAILS.get(key, []) if now - ts < _LOGIN_WINDOW_SEC]
    if recent:
        _LOGIN_FAILS[key] = recent
    else:
        _LOGIN_FAILS.pop(key, None)
    if len(recent) >= _LOGIN_MAX_ATTEMPTS:
        return max(1, int(_LOGIN_WINDOW_SEC - (now - recent[0])))
    return 0


def _record_login_fail(key: str) -> None:
    now = time.time()
    recent = [ts for ts in _LOGIN_FAILS.get(key, []) if now - ts < _LOGIN_WINDOW_SEC]
    recent.append(now)
    _LOGIN_FAILS[key] = recent[-20:]


def _load_2fa_cfg():
    try:
        from storage import db
        db.reload()
        cfg = db.settings.get("admin_2fa")
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _verify_2fa_submission(code: str) -> bool:
    from web import security_kit as sk
    from storage import db
    cfg = _load_2fa_cfg()
    if not cfg.get("enabled"):
        return True
    secret = str(cfg.get("secret") or "")
    if sk.verify_totp(secret, code):
        return True
    # Allow one-time backup code
    sub_h = sk.hash_backup_code(code)
    hashes = list(cfg.get("backup_hashes") or [])
    if sub_h in hashes:
        hashes.remove(sub_h)
        cfg["backup_hashes"] = hashes
        db.settings["admin_2fa"] = cfg
        try:
            db._sync_save()
        except Exception:
            pass
        return True
    return False


def _finalize_login(tid: str | None, role: str):
    from web import security_kit as sk
    sid = _secrets.token_hex(16)
    ip = _client_ip_short()
    ua = request.headers.get("User-Agent", "")
    epoch = sk.register_session(tid, sid, role, ip, ua)
    if tid:
        t_auth = session.get("tenant_auth")
        if not isinstance(t_auth, dict):
            t_auth = {}
        t_auth[tid] = True
        session["tenant_auth"] = t_auth
        t_ep = session.get("tenant_epochs")
        if not isinstance(t_ep, dict):
            t_ep = {}
        t_ep[tid] = epoch
        session["tenant_epochs"] = t_ep
        t_sid = session.get("tenant_sids")
        if not isinstance(t_sid, dict):
            t_sid = {}
        t_sid[tid] = sid
        session["tenant_sids"] = t_sid
    else:
        session["admin_logged_in"] = True
        session[SESSION_ROLE] = role
        session["root_epoch"] = epoch
        session["root_sid"] = sid
    if "_csrf_token" not in session:
        session["_csrf_token"] = _secrets.token_hex(16)
    session.modified = True
    sk.record_security_event("auth.login", f"Signed in as {role}", ip=ip, actor=role)


@app.route("/admin/login", methods=["GET", "POST"])
def login():
    error = None
    tid = config.get_active_tenant_id()
    pref = panel_prefix()
    tkey = _login_throttle_key(tid or "root")
    ip = _client_ip_short()

    if tid:
        # Support 1-click SSO preview when an authenticated Super Admin opens a client panel
        if (request.method == "GET"
                and request.args.get("sso") == "1"
                and session.get("admin_logged_in")
                and session.get(SESSION_ROLE) == "super"):
            _finalize_login(tid, "super-preview")
            return redirect(pref + "/admin/dashboard")

        if request.method == "GET" and is_authenticated():
            return redirect(pref + "/admin/dashboard")

        if request.method == "POST":
            wait_sec = _is_login_throttled(tkey)
            if wait_sec:
                return render_template("login.html", error=f"Too many failed attempts. Wait {wait_sec}s and try again."), 429
            if request.form.get("totp_step") == "1":
                pend = session.get("pending_2fa")
                if not isinstance(pend, dict) or pend.get("tid") != tid or (time.time() - float(pend.get("ts") or 0)) > 300:
                    session.pop("pending_2fa", None)
                    return render_template("login.html", error="2FA session expired. Please sign in again.")
                if _verify_2fa_submission(request.form.get("totp_code", "")):
                    session.pop("pending_2fa", None)
                    _LOGIN_FAILS.pop(tkey, None)
                    _finalize_login(tid, "admin")
                    return redirect(pref + "/admin/dashboard")
                _record_login_fail(tkey)
                from web import security_kit as sk
                sk.record_security_event("auth.2fa_failed", "Invalid 2FA code", ip=ip, actor="anonymous")
                return render_template("login.html", error="Invalid verification code.", require_2fa=True)

            token = request.form.get("token", "")
            if verify_tenant_login(tid, token):
                if _load_2fa_cfg().get("enabled"):
                    session["pending_2fa"] = {"tid": tid, "role": "admin", "ts": time.time()}
                    session.modified = True
                    return render_template("login.html", require_2fa=True)
                _LOGIN_FAILS.pop(tkey, None)
                _finalize_login(tid, "admin")
                return redirect(pref + "/admin/dashboard")
            _record_login_fail(tkey)
            from web import security_kit as sk
            sk.record_security_event("auth.failed", "Invalid workspace token", ip=ip, actor="anonymous")
            error = "Invalid workspace token. Please try again."
        return render_template("login.html", error=error)

    if request.method == "POST":
        wait_sec = _is_login_throttled(tkey)
        if wait_sec:
            return render_template("login.html", error=f"Too many failed attempts. Wait {wait_sec}s and try again."), 429
        if request.form.get("totp_step") == "1":
            pend = session.get("pending_2fa")
            if not isinstance(pend, dict) or pend.get("tid") is not None or (time.time() - float(pend.get("ts") or 0)) > 300:
                session.pop("pending_2fa", None)
                return render_template("login.html", error="2FA session expired. Please sign in again.")
            if _verify_2fa_submission(request.form.get("totp_code", "")):
                role = str(pend.get("role") or "admin")
                session.pop("pending_2fa", None)
                _LOGIN_FAILS.pop(tkey, None)
                _finalize_login(None, role)
                if role == "super" and (config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting") == "saas_hosting":
                    return redirect(url_for("super_dashboard"))
                return redirect(url_for("dashboard"))
            _record_login_fail(tkey)
            from web import security_kit as sk
            sk.record_security_event("auth.2fa_failed", "Invalid root 2FA code", ip=ip, actor="anonymous")
            return render_template("login.html", error="Invalid verification code.", require_2fa=True)

        token = request.form.get("token", "")
        role = login_role(token)
        if role:
            if _load_2fa_cfg().get("enabled"):
                session["pending_2fa"] = {"tid": None, "role": role, "ts": time.time()}
                session.modified = True
                return render_template("login.html", require_2fa=True)
            _LOGIN_FAILS.pop(tkey, None)
            _finalize_login(None, role)
            try:
                from super_admin import store as sstore
                if role == "super":
                    sstore.append_audit("auth.login", "Super Admin signed in", actor="super")
            except Exception:
                pass
            if role == "super" and (config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting") == "saas_hosting":
                return redirect(url_for("super_dashboard"))
            return redirect(url_for("dashboard"))
        _record_login_fail(tkey)
        try:
            from super_admin import store as sstore
            sstore.append_audit("auth.failed", "Failed panel login attempt", actor="anonymous")
        except Exception:
            pass
        from web import security_kit as sk
        sk.record_security_event("auth.failed", "Failed panel login attempt", ip=ip, actor="anonymous")
        error = "Invalid token. Please try again."
    return render_template("login.html", error=error)


@app.route("/admin/logout")
def logout():
    clear_session()
    return redirect(panel_prefix() + "/admin/login")


# ---------------------------------------------------------------
# Page routes (all require login)
# ---------------------------------------------------------------

@app.route("/admin/dashboard")
@login_required
def dashboard():
    if (not config.get_active_tenant_id()
            and current_role() == "super"
            and (config.get_deploy_mode() if hasattr(config, "get_deploy_mode") else "saas_hosting") == "saas_hosting"):
        return redirect(url_for("super_dashboard"))
    return render_template("dashboard.html")


@app.route("/admin/products")
@login_required
def products():
    return render_template("products.html")


@app.route("/admin/categories")
@login_required
def categories_page():
    # Product groups — created here, picked from a dropdown when adding
    # a product, and shown to buyers inside the bot's Buy flow.
    return render_template("categories.html")


@app.route("/admin/users")
@login_required
def users():
    return render_template("users.html")


@app.route("/admin/orders")
@login_required
def orders():
    return render_template("orders.html")


@app.route("/admin/deposits")
@login_required
def deposits():
    return render_template("deposits.html")


@app.route("/admin/broadcast")
@login_required
def broadcast():
    return render_template("broadcast.html")


@app.route("/admin/bot")
@login_required
def bot_control():
    # Bot Server page — start/stop/restart the Telegram bot and read
    # its log without ever opening a terminal.
    return render_template("bot.html")


# ---------------------------------------------------------------
# Super Admin area — resource packages, clients, support, nodes.
# Ordinary admins are redirected to the dashboard by the decorator.
# ---------------------------------------------------------------

# ---------------------------------------------------------------
# SUPER ADMIN PANEL — /super/*
#
# A panel of its own, next to the shop's admin panel (/admin/*).
# The shop panel looks after the USERS; this one looks after the
# BUSINESS: packages, clients, the bots running for them, support
# and the servers. They are never mixed into one sidebar.
# ---------------------------------------------------------------

@app.route("/super/dashboard")
@superadmin_required
def super_dashboard():
    # Business at a glance: packages, clients, live client bots, load.
    return render_template("super_dashboard.html")


@app.route("/super/plans")
@superadmin_required
def super_plans():
    # Packages the Super Admin defines: CPU / RAM / storage quota,
    # duration, price, and whether it ships the web panel or bot only.
    return render_template("plans.html")


@app.route("/super/client-bots")
@superadmin_required
def super_client_bots():
    # The customers whose own Telegram bot the Super Admin runs.
    return render_template("tenants.html")


@app.route("/super/support")
@superadmin_required
def super_support():
    # The support inbox — every conversation with the admins.
    return render_template("super_support.html")


@app.route("/super/nodes")
@app.route("/super/vps-hosting")
@superadmin_required
def super_nodes():
    # VPS Hosting — connect external Hostinger/Unbox/cloud servers via SSH Key/Pass/Agent.
    return render_template("nodes.html")


@app.route("/super/owner")
@superadmin_required
def super_owner():
    # The owner's own settings: the Super Admin token and the quota
    # enforcement switch.
    return render_template("owner.html")


# The old /admin/<super page> addresses now point at the new panel, so
# an old bookmark or a message link still lands in the right place.
@app.route("/admin/plans")
@superadmin_required
def plans_page():
    return redirect("/super/plans")


@app.route("/admin/support")
@login_required
def support_page():
    # Chat between this admin and the Super Admin: text, photos,
    # videos and documents, both directions.
    return render_template("support.html")


@app.route("/admin/nodes")
@superadmin_required
def nodes_page():
    return redirect("/super/nodes")


@app.route("/admin/clients-bots")
@superadmin_required
def client_bots_page():
    return redirect("/super/client-bots")


@app.route("/admin/settings")
@login_required
def settings():
    return render_template("settings.html")


@app.route("/admin/buttons")
@login_required
def buttons():
    """The button editor now lives INSIDE Settings (one place)."""
    return redirect(panel_prefix() + "/admin/settings#buttons")


@app.route("/super/ai")
@app.route("/super/ai-agent")
@superadmin_required
def super_ai():
    return render_template("ai_agent.html")


@app.route("/super/broadcast")
@superadmin_required
def super_broadcast():
    return render_template("super_broadcast.html")


@app.route("/super/terminal")
@superadmin_required
def super_terminal():
    return render_template("super_terminal.html")


@app.route("/super/shield")
@superadmin_required
def super_shield():
    return render_template("super_shield.html")


@app.route("/super/revenue")
@superadmin_required
def super_revenue():
    return render_template("super_revenue.html")


@app.route("/super/alerts")
@superadmin_required
def super_alerts():
    return render_template("super_alerts.html")


@app.route("/admin/terminal")
@login_required
def client_terminal_page():
    """Isolated client workspace terminal (visible ONLY when Super Admin enables allow_terminal)."""
    tid = config.get_active_tenant_id()
    if not tid:
        if current_role() == "super":
            return redirect("/super/terminal")
        return render_template(
            "tenant_blocked.html",
            title="Terminal Locked",
            detail="Terminal access is restricted to the platform Super Admin or explicitly allowed client workspaces.",
            reason="terminal_disabled",
            tid="",
        ), 403
    from super_admin import store as sstore
    t = sstore.tenant(tid) or {}
    if not t.get("allow_terminal"):
        return render_template(
            "tenant_blocked.html",
            title="Terminal Locked",
            detail="Terminal access has not been enabled for your workspace. Ask the Super Admin to enable Terminal Access.",
            reason="terminal_disabled",
            tid=tid,
        ), 403
    return render_template("tenant_terminal.html")


@app.route("/admin/api/client-terminal", methods=["POST"])
@login_required
def client_terminal_exec():
    """Execute an isolated pure-Python workspace command inside the client's own container."""
    from super_admin import store as sstore, workspace_sandbox as _ws

    tid = config.get_active_tenant_id()
    if not tid:
        return jsonify({"ok": False, "error": "Client workspace context required"}), 403
    t = sstore.tenant(tid)
    if not t or not t.get("allow_terminal"):
        return jsonify({"ok": False, "error": "Terminal access is locked by the platform owner."}), 403

    body = request.get_json(force=True, silent=True) or {}
    cmd = str(body.get("cmd") or "").strip()
    req_cwd = str(body.get("cwd") or "~").strip()
    res = _ws.exec_sandbox(tid, cmd, req_cwd)
    status_code = int(res.pop("status", 200 if res.get("ok") else 400))
    return jsonify(res), status_code


@app.route("/admin/api/terminal", methods=["POST"])
@superadmin_required
def admin_terminal():
    """Run read-only diagnostics locally, or full A-to-Z hosting commands on a connected VPS host."""
    import subprocess
    from super_admin.api import is_terminal_cmd_blocked, _is_safe_agent_url
    from super_admin import store as sstore, tenants as _tn, vps_ssh

    body = request.get_json(force=True, silent=True) or {}
    cmd = str(body.get("cmd") or "").strip()
    if not cmd:
        return jsonify({"ok": False, "error": "Empty command"}), 400

    node_id = str(body.get("node_id") or "").strip()
    tenant_id = str(body.get("tenant_id") or "").strip()
    max_len = 4000 if node_id else 400
    if len(cmd) > max_len:
        return jsonify({"ok": False, "error": f"Command too long (max {max_len} chars)"}), 400

    # Full A-to-Z remote shell execution on a connected VPS Hosting server
    if node_id:
        nd = next((x for x in sstore.nodes() if str(x.get("id")) == node_id), None)
        if not nd:
            return jsonify({"ok": False, "error": "VPS host not found"}), 404
        if vps_ssh.is_catastrophic_vps_cmd(cmd):
            return jsonify({"ok": False, "error": "Command blocked: catastrophic filesystem wipe / fork bomb."}), 403

        req_cwd = str(body.get("cwd") or "").strip()
        agent_url = str(nd.get("agent_url") or "").strip().rstrip("/")
        creds = vps_ssh.resolve_node_ssh_creds(nd)
        has_ssh = bool(creds.get("private_key") or creds.get("password"))

        if agent_url:
            ok_u, err_u = _is_safe_agent_url(agent_url)
            if not ok_u:
                return jsonify({"ok": False, "error": f"Blocked agent URL: {err_u}"}), 400
            try:
                import requests as _req
                r = _req.post(
                    agent_url + "/",
                    headers={"X-Agent-Key": str(nd.get("agent_key") or "")},
                    json={"cmd": cmd, "cwd": req_cwd or "/"},
                    timeout=245,
                )
                j = r.json()
                if not j.get("ok"):
                    return jsonify({
                        "ok": False,
                        "error": j.get("error") or f"VPS host returned HTTP {r.status_code}",
                        "cwd": str(j.get("cwd") or req_cwd or "/"),
                    }), 502
                return jsonify({
                    "ok": True,
                    "output": str(j.get("output") or ""),
                    "cwd": str(j.get("cwd") or req_cwd or "/"),
                    "target": nd.get("name") or node_id,
                    "via": "agent",
                })
            except Exception as exc:
                if not has_ssh:
                    return jsonify({"ok": False, "error": f"VPS Agent error: {exc}"}), 502

        if has_ssh:
            res = vps_ssh.run_ssh_command(nd, cmd, cwd=req_cwd, timeout=240)
            status = int(res.pop("status", 200 if res.get("ok") else 502))
            res["target"] = nd.get("name") or node_id
            res["via"] = "ssh"
            return jsonify(res), status

        return jsonify({
            "ok": False,
            "error": f"Hosting '{nd.get('name') or nd.get('host') or node_id}' needs an SSH Key / Password or 1-Click Agent configured under VPS Hosting.",
        }), 400

    root_cwd = os.path.realpath(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    )
    if tenant_id:
        t = sstore.tenant(tenant_id)
        if not t:
            return jsonify({"ok": False, "error": "Client workspace not found"}), 404
        root_cwd = os.path.realpath(_tn.tenant_dir(tenant_id))
        os.makedirs(root_cwd, exist_ok=True)

    req_cwd = str(body.get("cwd") or "").strip()
    if req_cwd:
        cand = os.path.realpath(req_cwd if os.path.isabs(req_cwd) else os.path.join(root_cwd, req_cwd))
        cwd = cand if (cand == root_cwd or cand.startswith(root_cwd + os.sep)) and os.path.isdir(cand) else root_cwd
    else:
        cwd = root_cwd

    if cmd == "cd" or cmd.startswith("cd "):
        target = cmd[2:].strip().strip('"').strip("'")
        if not target or target == "~":
            return jsonify({"ok": True, "output": "", "cwd": root_cwd})
        cand = os.path.realpath(os.path.join(cwd, target))
        if not (cand == root_cwd or cand.startswith(root_cwd + os.sep)):
            return jsonify({"ok": False, "error": "Path traversal outside workspace root is blocked."}), 403
        if not os.path.isdir(cand):
            return jsonify({"ok": False, "error": f"Directory not found: {target}"}), 404
        return jsonify({"ok": True, "output": "", "cwd": cand})

    if is_terminal_cmd_blocked(cmd):
        return jsonify({"ok": False, "error": "Command blocked. Package installs and destructive operations are not allowed."}), 403

    try:
        local_env = dict(os.environ)
        home_dir = os.path.expanduser("~")
        extra_paths = [
            os.path.dirname(sys.executable),
            "/usr/local/go/bin",
            os.path.join(home_dir, ".cargo", "bin"),
            os.path.join(home_dir, ".bun", "bin"),
            os.path.join(home_dir, ".deno", "bin"),
            os.path.join(home_dir, ".local", "bin"),
        ]
        local_env["PATH"] = os.pathsep.join([p for p in extra_paths if p] + [local_env.get("PATH", "")])
        result = subprocess.run(
            cmd, shell=True, cwd=cwd, env=local_env,
            capture_output=True, timeout=20,
            text=True, encoding="utf-8", errors="replace",
        )
        output = ((result.stdout or "") + (result.stderr or ""))[:8000]
    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "error": "Command timed out (20s)"}), 408
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, "output": output, "cwd": cwd})


# ---------------------------------------------------------------
# Super Admin → Install Wizard  (accessible after install too)
# The owner can re-run the wizard at any time to update bot token,
# DB credentials, or admin password without touching any config file.
# ---------------------------------------------------------------

@app.route("/super/install")
@superadmin_required
def super_install():
    """Installer wizard embedded inside the Super Admin panel."""
    return render_template("super_install.html")


# ---------------------------------------------------------------
# Super Admin → Settings save API
# Updates credentials live (bot token, admin web password, bot name,
# admin username, admin ID, super token) and writes to data/.secrets.
# ---------------------------------------------------------------

@app.route("/admin/api/owner/settings", methods=["GET"])
@superadmin_required
def owner_settings_get():
    """Return current (non-secret) owner settings for the UI."""
    saas_tok = config.get_saas_bot_token() if hasattr(config, "get_saas_bot_token") else ""
    return jsonify({
        "ok": True,
        "deploy_mode":    getattr(config, "DEPLOYMENT_MODE", "saas_hosting") or "saas_hosting",
        "bot_name":       getattr(config, "BOT_NAME", "") or "",
        "admin_username": getattr(config, "ADMIN_USERNAME", "") or "",
        "admin_id":       getattr(config, "ADMIN_ID", 0) or 0,
        "mysql_host":     getattr(config, "MYSQL_HOST", "localhost") or "localhost",
        "mysql_port":     getattr(config, "MYSQL_PORT", 3306) or 3306,
        "mysql_db":       getattr(config, "MYSQL_DB", "") or "",
        "mysql_user":     getattr(config, "MYSQL_USER", "") or "",
        "has_bot_token":  bool(getattr(config, "BOT_TOKEN", "")),
        "has_saas_bot_token": bool(saas_tok),
        "has_admin_pass": bool(getattr(config, "ADMIN_WEB_TOKEN", "")),
        "has_super_tok":  bool(getattr(config, "SUPER_ADMIN_TOKEN", "")),
    })


@app.route("/admin/api/owner/settings", methods=["POST"])
@superadmin_required
def owner_settings_save():
    """Save owner credentials to data/.secrets and update live config."""
    from web.installer import _set_secret, _set_config
    body = request.get_json(force=True, silent=True) or {}
    changed = []

    if "deploy_mode" in body:
        dm = str(body.get("deploy_mode") or "saas_hosting").strip().lower()
        if dm in ("saas_hosting", "single_shop"):
            _set_secret("DEPLOYMENT_MODE", dm)
            _set_config("DEPLOYMENT_MODE", dm)
            try:
                from super_admin import store as sstore
                sstore.settings()["deploy_mode"] = dm
                sstore.save()
            except Exception:
                pass
            changed.append("Deployment Mode")

    # Separate Super Admin Hosting Bot token
    if "saas_bot_token" in body:
        stok = str(body["saas_bot_token"] or "").strip()
        if stok and ":" not in stok:
            return jsonify({"ok": False, "error": "Hosting Bot token format invalid (expected 1234:AAAA...)"}), 400
        if stok:
            _set_secret("SAAS_BOT_TOKEN", stok)
            _set_config("SAAS_BOT_TOKEN", stok)
            try:
                from super_admin import store as sstore
                sstore.settings()["saas_bot_token"] = stok
                sstore.save()
            except Exception:
                pass
            changed.append("Hosting Bot Token")

    # Bot token
    if "bot_token" in body:
        tok = str(body["bot_token"] or "").strip()
        if tok and ":" not in tok:
            return jsonify({"ok": False, "error": "Bot token format invalid (expected 1234:AAAA…)"}), 400
        if tok:
            _set_secret("BOT_TOKEN", tok)
            _set_config("BOT_TOKEN", tok)
            try:
                config.invalidate_token_cache()
            except Exception:
                pass
            changed.append("Bot Token")

    # Admin web panel password
    if "admin_password" in body:
        pw = str(body["admin_password"] or "").strip()
        if pw and len(pw) < 4:
            return jsonify({"ok": False, "error": "Admin password must be at least 4 characters"}), 400
        if pw:
            _set_secret("ADMIN_WEB_TOKEN", pw)
            _set_config("ADMIN_WEB_TOKEN", pw)
            changed.append("Admin Password")

    # Super admin token (also via /admin/api/super-token, keep both working)
    if "super_token" in body:
        st = str(body["super_token"] or "").strip()
        if st and len(st) < 6:
            return jsonify({"ok": False, "error": "Super token must be at least 6 characters"}), 400
        if st:
            _set_secret("SUPER_ADMIN_TOKEN", st)
            _set_config("SUPER_ADMIN_TOKEN", st)
            try:
                from storage import db
                db.reload()
                db.data.setdefault("settings", {})["super_admin_token"] = st
                db._sync_save()
            except Exception:
                pass
            changed.append("Super Token")

    # Bot name
    if "bot_name" in body:
        bn = str(body["bot_name"] or "").strip()[:60]
        if bn:
            _set_secret("BOT_NAME", bn)
            _set_config("BOT_NAME", bn)
            try:
                from super_admin import store as sstore
                sstore.settings()["platform_name"] = bn
                sstore.save()
            except Exception:
                pass
            changed.append("Platform Name")

    # Admin username (Telegram @username)
    if "admin_username" in body:
        au = str(body["admin_username"] or "").strip().lstrip("@")[:60]
        _set_secret("ADMIN_USERNAME", au)
        _set_config("ADMIN_USERNAME", au)
        changed.append("Admin Username")

    # Admin Telegram ID
    if "admin_id" in body:
        try:
            aid = int(body["admin_id"] or 0)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Admin ID must be a number"}), 400
        _set_secret("ADMIN_ID", str(aid))
        _set_config("ADMIN_ID", aid)
        changed.append("Admin ID")

    # MySQL credentials
    mysql_changed = False
    for field, key in (("mysql_host", "MYSQL_HOST"), ("mysql_port", "MYSQL_PORT"),
                       ("mysql_db", "MYSQL_DB"), ("mysql_user", "MYSQL_USER"),
                       ("mysql_pass", "MYSQL_PASS")):
        if field in body:
            val = str(body[field] or "").strip()
            _set_secret(key, val)
            _set_config(key, int(val) if field == "mysql_port" and val.isdigit() else val)
            mysql_changed = True
    if mysql_changed:
        changed.append("Database")

    if not changed:
        return jsonify({"ok": False, "error": "Nothing to save — no fields provided"}), 400

    return jsonify({"ok": True, "changed": changed,
                    "note": "Saved: " + ", ".join(changed) + ". Restart bots if tokens changed."})


@app.route("/admin/plugins")
@superadmin_required
def plugins():
    # Plugin marketplace is an OWNER concern — it lives in the Super
    # Admin panel now.
    return redirect("/super/ai")


@app.route("/admin/promo")
@login_required
def promo_codes():
    return render_template("promo.html")


@app.route("/admin/plugins/ai-agent")
@superadmin_required
def ai_agent():
    return redirect("/super/ai")
