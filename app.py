import calendar
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlsplit

from werkzeug.middleware.proxy_fix import ProxyFix
from flask import (
    Flask,
    Response,
    abort,
    flash,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

import categories as C
import plaid_client as P
import security
from parser import detect_provider, extract_info, iso_date, parse, to_amount

app = Flask(__name__)
if os.environ.get("K_SERVICE") or os.environ.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes"):
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = security.get_flask_secret()
_env_secure = os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower()
if _env_secure:
    _secure_cookie = _env_secure in ("1", "true", "yes")
else:
    _secure_cookie = bool(
        os.environ.get("K_SERVICE")
        or os.environ.get("PUBLIC_SITE_MODE", "").strip().lower() in ("1", "true", "yes")
    )
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_secure_cookie,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

class _ScopedSessions:
    """In-memory session cache isolated per active _data_dir()."""

    def __init__(self):
        self._buckets: dict[str, dict] = {}

    def _cur(self) -> dict:
        return self._buckets.setdefault(_data_dir(), {})

    def __contains__(self, key):
        return key in self._cur()

    def __getitem__(self, key):
        return self._cur()[key]

    def __setitem__(self, key, val):
        self._cur()[key] = val

    def get(self, key, default=None):
        return self._cur().get(key, default)

    def clear(self):
        self._cur().clear()


SESSIONS = _ScopedSessions()
NEUTRAL = set()

# period -> (label, days in window, budget multiplier relative to a monthly budget)
PERIODS = {
    "week": ("Week", 7, 12 / 52),
    "month": ("Month", 30, 1),
    "6months": ("6 Months", 182, 6),
    "year": ("Year", 365, 12),
    "all": ("All", None, None),
}


def _user_data_dir(username: str) -> str:
    uid = hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()[:16]
    return os.path.join(C.DATA, "users", uid)


def _data_dir() -> str:
    if has_request_context() and not _demo_mode():
        user = session.get("user")
        if user:
            udir = _user_data_dir(user)
            if os.path.isdir(udir):
                return udir
    return C.DATA


def _sess_dir() -> str:
    return os.path.join(_data_dir(), "sessions")


def _budget_file() -> str:
    return os.path.join(_data_dir(), "budgets.json")


def _rule503020_file() -> str:
    return os.path.join(_data_dir(), "rule_503020.json")


def _accounts_file() -> str:
    return os.path.join(_data_dir(), "accounts.json")


def _neutral_file() -> str:
    return os.path.join(_data_dir(), "neutral.json")


def _paymap_file() -> str:
    return os.path.join(_data_dir(), "payment_map.json")


def _metrics_file() -> str:
    return os.path.join(_data_dir(), "metrics.json")


_ALLOWED_EVENTS = {
    "landing_view", "calculator_view", "pricing_view", "signup_view",
    "signup_complete", "google_login", "statement_upload", "demo_click", "cta_signup_click",
}


def _track(event: str):
    if event not in _ALLOWED_EVENTS:
        return
    try:
        m = _read(_metrics_file(), {"total": {}, "daily": {}}) or {"total": {}, "daily": {}}
        m.setdefault("total", {})[event] = int(m.get("total", {}).get(event, 0)) + 1
        day = date.today().isoformat()
        d = m.setdefault("daily", {}).setdefault(day, {})
        d[event] = int(d.get(event, 0)) + 1
        _write(_metrics_file(), m)
    except Exception:
        pass


def _plaid_items_file() -> str:
    return os.path.join(_data_dir(), "plaid_items.json")


def _plaid_overview_file() -> str:
    return os.path.join(_data_dir(), "plaid_overview.json")


def _read(path, default):
    return security.read_json(path, default)


def _write(path, obj, restrict: bool = False):
    security.write_json(path, obj)


security.migrate_all_data()


def _get_csrf() -> str:
    tok = session.get("_csrf")
    if not tok:
        tok = secrets.token_hex(16)
        session["_csrf"] = tok
    return tok


def _wants_json() -> bool:
    return (
        request.headers.get("X-Requested-With") == "fetch"
        or request.is_json
        or "application/json" in (request.headers.get("Accept") or "")
    )


def _demo_mode() -> bool:
    return bool(app.config.get("DEMO_MODE") or os.environ.get("DEMO_MODE") == "1")


def _session_files() -> list[str]:
    sdir = _sess_dir()
    if not os.path.isdir(sdir):
        return []
    return [fn for fn in os.listdir(sdir) if fn.endswith(".json")]


def _has_any_txs() -> bool:
    return bool(_session_files())


def _home_target() -> str:
    if _plaid_enabled() and os.path.exists(os.path.join(_sess_dir(), "plaid.json")):
        return url_for("report", sid="plaid")
    if _has_any_txs():
        return url_for("report", sid="all")
    return url_for("index")


def _app_version() -> str:
    vf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
    try:
        with open(vf, encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except OSError:
        return "dev"


def _survey_url() -> str:
    if not _demo_mode():
        return ""
    u = os.environ.get("SURVEY_URL", "").strip()
    if u.startswith(("https://", "http://")):
        return u.replace("VERSION_HERE", quote(_app_version(), safe=""))
    return ""


def _public_site_mode() -> bool:
    return os.environ.get("PUBLIC_SITE_MODE", "").strip().lower() in ("1", "true", "yes")


def _plaid_enabled() -> bool:
    if _demo_mode() or _public_site_mode():
        return False
    if os.environ.get("K_SERVICE"):
        return False
    return True


def _site_url() -> str:
    u = os.environ.get("SITE_URL", "").strip().rstrip("/")
    if u.startswith(("https://", "http://")):
        return u
    return request.url_root.rstrip("/")


PUBLIC_ENDPOINTS = frozenset({
    "demo_redirect",
    "track_event",
    "static",
    "landing",
    "calculator_50_30_20",
    "pricing",
    "robots_txt",
    "sitemap_xml",
})


@app.context_processor
def inject_globals():
    sdir = _sess_dir()
    fns = _session_files()
    plaid_on = _plaid_enabled()
    return {
        "csrf_token": _get_csrf,
        "has_plaid_txs": plaid_on and os.path.exists(os.path.join(sdir, "plaid.json")),
        "has_any_txs": bool(fns),
        "statement_count": sum(1 for fn in fns if fn != "plaid.json"),
        "demo_mode": _demo_mode(),
        "plaid_enabled": plaid_on,
        "google_oauth_enabled": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET")),
        "support_url": os.environ.get("SUPPORT_URL", "").strip(),
        "pro_checkout_url": os.environ.get("STRIPE_CHECKOUT_URL", "").strip(),
        "is_admin": not _demo_mode() and (session.get("user") or "").strip().lower() == (os.environ.get("ADMIN_USER") or "ethankeith02@gmail.com").strip().lower(),
        "survey_url": _survey_url(),
        "app_version": _app_version(),
        "site_url": _site_url(),
        "public_site_mode": _public_site_mode(),
        "has_2fa": bool(session.get("user") and not _demo_mode() and security.has_2fa(session["user"])),
    }


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if _plaid_enabled():
        script_src = "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdn.plaid.com; "
        connect_src = "connect-src 'self' https://*.plaid.com; "
        frame_src = "frame-src https://cdn.plaid.com https://*.plaid.com; "
    else:
        script_src = "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        connect_src = "connect-src 'self'; "
        frame_src = "frame-src 'none'; "
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        + script_src
        + "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        + "font-src 'self' https://fonts.gstatic.com data:; "
        + "img-src 'self' data: https:; "
        + connect_src
        + frame_src
        + "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    )
    if request.is_secure or os.environ.get("K_SERVICE"):
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return resp


@app.before_request
def guard():
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if _public_site_mode() and request.endpoint == "index" and request.method == "GET" and not session.get("user"):
        return None
    if not security.has_users():
        if request.endpoint not in {"setup", "signup", "auth_google", "auth_google_callback"}:
            if request.path.startswith("/plaid/") or request.is_json:
                return jsonify({"error": "Account setup required"}), 401
            return redirect(url_for("setup"))
    elif not session.get("user"):
        allowed = {"login", "auth_google", "auth_google_callback"}
        if not _demo_mode():
            allowed.add("signup")
        if session.get("pending_2fa_user") and not _demo_mode():
            allowed.add("login_2fa")
        if request.endpoint not in allowed:
            if request.path.startswith("/plaid/") or request.is_json:
                return jsonify({"error": "Login required"}), 401
            nxt = request.full_path.rstrip("?")
            return redirect(url_for("login", next=nxt))
    if request.method == "POST":
        expected = session.get("_csrf", "")
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        if not expected or not sent or not hmac.compare_digest(expected, sent):
            abort(400, "Invalid CSRF token")
    if not _plaid_enabled() and request.path.startswith("/plaid/"):
        abort(404)
    return None


# ---------- Auth & Account routes ----------

@app.route("/setup", methods=["GET", "POST"])
def setup():
    if security.has_users():
        return redirect(url_for("login"))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        pw = request.form.get("password") or ""
        confirm = request.form.get("confirm") or ""
        if pw != confirm:
            flash("Passwords do not match.")
            return render_template("setup.html", username=username)
        ok, err = security.create_user(username, pw)
        if not ok:
            flash(err)
            return render_template("setup.html", username=username)
        csrf = session.get("_csrf")
        session.clear()
        if csrf:
            session["_csrf"] = csrf
        session["user"] = username
        session.permanent = True
        flash("Account created. Welcome!")
        return redirect(url_for("index"))
    return render_template("setup.html", username="")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if _demo_mode():
        flash("Sign-up is disabled in the public demo.")
        return redirect(url_for("login"))
    if session.get("user"):
        return redirect(url_for("index"))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        pw = request.form.get("password") or ""
        confirm = request.form.get("confirm") or ""
        if pw != confirm:
            flash("Passwords do not match.")
            return render_template("signup.html", username=username)
        ok, err = security.create_user(username, pw)
        if not ok:
            flash(err)
            return render_template("signup.html", username=username)
        os.makedirs(os.path.join(_user_data_dir(username), "sessions"), exist_ok=True)
        csrf = session.get("_csrf")
        session.clear()
        if csrf:
            session["_csrf"] = csrf
        session["user"] = username
        session.permanent = True
        flash("Account created! We strongly recommend enabling 2FA in Account Settings before uploading statements.")
        return redirect(url_for("index"))
    _track("signup_view")
    return render_template("signup.html", username="")


def _safe_next(raw: str) -> str:
    nxt = (raw or "").strip()
    if not nxt or "\\" in nxt or any(ord(ch) < 32 or ord(ch) == 127 for ch in nxt):
        return _home_target()
    if not nxt.startswith("/") or nxt.startswith("//"):
        return _home_target()
    parts = urlsplit(nxt)
    if parts.scheme or parts.netloc:
        return _home_target()
    return nxt




@app.get("/auth/google")
def auth_google():
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if not cid or not csec:
        flash("Google Sign-In is not configured yet.")
        return redirect(url_for("login"))
    import urllib.parse
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    redirect_uri = url_for("auth_google_callback", _external=True)
    if not request.host.startswith(("localhost", "127.0.0.1")) and redirect_uri.startswith("http://"):
        redirect_uri = "https://" + redirect_uri[7:]
    if not request.host.startswith(("localhost", "127.0.0.1")) and redirect_uri.startswith("http://"):
        redirect_uri = "https://" + redirect_uri[7:]
    params = urllib.parse.urlencode({
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    })
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + params)


@app.get("/auth/google/callback")
def auth_google_callback():
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if not cid or not csec:
        return redirect(url_for("login"))
    if request.args.get("state") != session.pop("oauth_state", None):
        flash("Invalid Google Sign-In state. Please try again.")
        return redirect(url_for("login"))
    code = request.args.get("code", "")
    if not code:
        flash("Google Sign-In was cancelled.")
        return redirect(url_for("login"))
    import urllib.parse, urllib.request
    redirect_uri = url_for("auth_google_callback", _external=True)
    if not request.host.startswith(("localhost", "127.0.0.1")) and redirect_uri.startswith("http://"):
        redirect_uri = "https://" + redirect_uri[7:]
    if not request.host.startswith(("localhost", "127.0.0.1")) and redirect_uri.startswith("http://"):
        redirect_uri = "https://" + redirect_uri[7:]
    data = urllib.parse.urlencode({
        "code": code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    try:
        req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            tok = json.loads(resp.read().decode("utf-8")).get("access_token")
        ureq = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {tok}"},
        )
        with urllib.request.urlopen(ureq, timeout=10) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        email = (info.get("email") or "").strip().lower()
        if not email:
            raise ValueError("No email returned")
    except Exception:
        flash("Could not complete Google Sign-In. Please try again.")
        return redirect(url_for("login"))

    security.create_user(email, secrets.token_urlsafe(32))
    session.clear()
    session["user"] = email
    session["_csrf"] = secrets.token_hex(16)
    return redirect(url_for("index"))






@app.get("/demo")
def demo_redirect():
    """Clean /demo URL that forwards to the live demo service (or enters directly in demo mode)."""
    if _demo_mode():
        return redirect(url_for("demo_enter"))
    demo_url = os.environ.get("DEMO_URL", "https://financial-tracker-demo-147316063643.us-west1.run.app/demo-enter").strip()
    return redirect(demo_url)


@app.get("/demo-enter")
def demo_enter():
    """One-click entry into the public demo without a confusing login/signup wall."""
    if not _demo_mode():
        return redirect(url_for("login"))
    session.clear()
    session["user"] = "demo"
    session["_csrf"] = secrets.token_hex(16)
    return redirect(url_for("index"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user"):
        return redirect(_home_target())
    nxt = _safe_next(request.values.get("next") or "")
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        limited, wait = security.is_rate_limited(ip)
        if limited:
            flash(f"Too many failed attempts. Try again in {wait}s.")
            return render_template("login.html", next=nxt), 429
        username = (request.form.get("username") or "").strip()
        pw = request.form.get("password") or ""
        if security.verify_user(username, pw):
            security.clear_failures(ip)
            session.clear()
            if security.has_2fa(username) and not _demo_mode():
                session["pending_2fa_user"] = username
                session["pending_2fa_next"] = nxt
                return redirect(url_for("login_2fa"))
            session["user"] = username
            session.permanent = True
            return redirect(nxt)
        security.record_failure(ip)
        flash("Invalid username or password.")
        return render_template("login.html", next=nxt), 401
    return render_template("login.html", next=nxt)


@app.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    if session.get("user"):
        return redirect(_home_target())
    pending_user = session.get("pending_2fa_user")
    if not pending_user or _demo_mode():
        return redirect(url_for("login"))
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        limited, wait = security.is_rate_limited(ip)
        if limited:
            flash(f"Too many failed attempts. Try again in {wait}s.")
            return render_template("login_2fa.html"), 429
        code = (request.form.get("code") or "").strip()
        ok, method = security.verify_2fa(pending_user, code)
        if ok:
            security.clear_failures(ip)
            nxt = _safe_next(session.get("pending_2fa_next") or "")
            session.clear()
            session["user"] = pending_user
            session.permanent = True
            if method == "recovery":
                left = security.recovery_codes_left(pending_user)
                flash(f"Signed in with a recovery code. You have {left} left.")
            return redirect(nxt)
        security.record_failure(ip)
        flash("Invalid 6-digit code or recovery code.")
        return render_template("login_2fa.html"), 401
    return render_template("login_2fa.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


_AVATAR_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_AVATAR_MAX_BYTES = 2 * 1024 * 1024


def _avatar_file() -> str:
    return os.path.join(_data_dir(), "avatar.json")


def _detect_image_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


@app.get("/avatar")
def avatar():
    rec = _read(_avatar_file(), None)
    if rec and rec.get("b64") and rec.get("mime") in _AVATAR_MIMES.values():
        try:
            raw = base64.b64decode(rec["b64"])
            detected = _detect_image_mime(raw)
            if detected:
                return app.response_class(
                    raw,
                    mimetype=detected,
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Content-Type-Options": "nosniff",
                        "Content-Disposition": "inline",
                    },
                )
        except Exception:
            pass
    return send_from_directory(app.static_folder, "default_pfp.png")


@app.route("/account", methods=["GET", "POST"])
def account():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "password":
            if _demo_mode():
                flash("Password changes are disabled in demo mode.")
            else:
                cur = request.form.get("current_password") or ""
                new = request.form.get("new_password") or ""
                confirm = request.form.get("confirm_password") or ""
                if new != confirm:
                    flash("New passwords do not match.")
                else:
                    ok, err = security.change_password(session["user"], cur, new)
                    if ok:
                        flash("Password updated.")
                    else:
                        flash(err)
        elif action == "plaid":
            if not _plaid_enabled():
                abort(404)
            security.save_plaid_creds(
                request.form.get("client_id", ""),
                request.form.get("secret", ""),
                request.form.get("env", "sandbox"),
                request.form.get("redirect_uri", ""),
            )
            flash("Plaid settings saved (secret encrypted on disk).")
        elif action == "2fa_start":
            if _demo_mode():
                flash("Two-factor authentication is disabled in demo mode.")
            else:
                session["pending_2fa_secret"] = security.generate_totp_secret()
        elif action == "2fa_cancel":
            session.pop("pending_2fa_secret", None)
        elif action == "2fa_confirm":
            if _demo_mode():
                flash("Two-factor authentication is disabled in demo mode.")
            else:
                secret = session.get("pending_2fa_secret") or ""
                code = (request.form.get("code") or "").strip()
                if not secret:
                    flash("Start 2FA setup first.")
                elif not security.verify_totp(secret, code):
                    flash("That 6-digit code did not match. Check your phone clock and try again.")
                else:
                    codes = security.generate_recovery_codes(8)
                    security.enable_2fa(session["user"], secret, codes)
                    session.pop("pending_2fa_secret", None)
                    session["twofa_new_codes"] = codes
                    flash("Two-factor authentication is now enabled. Save your recovery codes below!")
        elif action == "2fa_disable":
            if _demo_mode():
                flash("Two-factor authentication is disabled in demo mode.")
            else:
                ok, err = security.disable_2fa(session["user"], request.form.get("current_password") or "")
                if ok:
                    session.pop("pending_2fa_secret", None)
                    session.pop("twofa_new_codes", None)
                    flash("Two-factor authentication turned off.")
                else:
                    flash(err)
        elif action == "avatar":
            if request.form.get("reset"):
                af = _avatar_file()
                if os.path.exists(af):
                    os.remove(af)
                flash("Profile picture reset to default.")
            else:
                f = request.files.get("avatar")
                if not f or not f.filename:
                    flash("Choose an image file first.")
                else:
                    ext = os.path.splitext(f.filename.lower())[1]
                    if ext not in _AVATAR_MIMES:
                        flash("Unsupported image type. Use PNG, JPG, WEBP, or GIF.")
                    else:
                        raw = f.read(_AVATAR_MAX_BYTES + 1)
                        if len(raw) > _AVATAR_MAX_BYTES:
                            flash("Image is too large (max 2 MB).")
                        elif not raw:
                            flash("Uploaded image file was empty.")
                        else:
                            detected = _detect_image_mime(raw)
                            if not detected:
                                flash("Invalid image content. Upload a real PNG, JPG, WEBP, or GIF.")
                            else:
                                _write(
                                    _avatar_file(),
                                    {
                                        "mime": detected,
                                        "b64": base64.b64encode(raw).decode("ascii"),
                                    },
                                )
                                flash("Profile picture updated.")
        return redirect(url_for("account"))
    if _demo_mode():
        return render_template(
            "account.html",
            creds={},
            lan_url="",
            key_location="",
            has_custom_avatar=os.path.exists(_avatar_file()),
        )
    safe_creds = {k: v for k, v in security.get_plaid_creds().items() if k != "secret"} if _plaid_enabled() else {}
    local_host_info = not _public_site_mode() and not os.environ.get("K_SERVICE")
    twofa_enabled = security.has_2fa(session["user"])
    pending_secret = "" if twofa_enabled else (session.get("pending_2fa_secret") or "")
    qr_uri = ""
    if pending_secret:
        import segno
        qr = segno.make(security.totp_uri(session["user"], pending_secret))
        qr_uri = qr.svg_data_uri(scale=5, dark="#1d222b", light="#eaedf3", border=2)
    new_codes = session.pop("twofa_new_codes", None)
    return render_template(
        "account.html",
        creds=safe_creds,
        lan_url=f"http://{security.get_lan_ip()}:5000" if local_host_info else "",
        key_location=security.key_storage_label() if local_host_info else "",
        has_custom_avatar=os.path.exists(_avatar_file()),
        twofa_enabled=twofa_enabled,
        twofa_recovery_left=security.recovery_codes_left(session["user"]) if twofa_enabled else 0,
        twofa_pending_secret=pending_secret,
        twofa_qr_uri=qr_uri,
        twofa_new_codes=new_codes,
    )


# ---------- Sessions & uploads ----------

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _sess_path(sid: str):
    if not sid or not _SID_RE.match(sid):
        return None
    return os.path.join(_sess_dir(), sid + ".json")


def get_txs(sid):
    p = _sess_path(sid)
    if not p:
        return None
    if sid not in SESSIONS:
        if not os.path.exists(p):
            return None
        SESSIONS[sid] = _read(p, None)
    return SESSIONS[sid]["txs"]


def save(sid):
    p = _sess_path(sid)
    if not p:
        raise ValueError("Invalid session ID")
    _write(p, SESSIONS[sid])


def apply_rules(txs):
    for t in txs:
        t["category"] = C.categorize(t["description"])


def _num(v):
    x = to_amount(v) if v not in (None, "") else None
    return abs(x) if x is not None else None


def sync_cards(cards):
    """Create/update credit card accounts from scanned statements (latest statement wins)."""
    accts = _read(_accounts_file(), [])
    n = 0
    for c in cards:
        i = c["info"]
        asof = (
            iso_date(i.get("Statement date", ""))
            or iso_date(i.get("As of", ""))
            or date.today().isoformat()
        )
        match = next(
            (a for a in accts if a["provider"] == c["provider"] and a.get("last4", "") == c["last4"]),
            None,
        )
        if match is None and not c["last4"]:
            match = next(
                (a for a in accts if a["provider"] == c["provider"] and not a.get("manual")),
                None,
            )
        rec = {
            "provider": c["provider"],
            "last4": c["last4"],
            "balance": _num(i.get("Current balance")) or 0,
            "limit": _num(i.get("Credit limit")),
            "min_payment": _num(i.get("Minimum payment due")),
            "due": i.get("Payment due date", ""),
            "apr": i.get("APR", ""),
            "as_of": asof,
            "source": c["file"],
        }
        if match:
            if match.get("source") == "plaid":
                # Keep live Plaid balance; only fill missing statement metadata
                for k in ("limit", "min_payment", "due", "apr"):
                    if not match.get(k) and rec.get(k):
                        match[k] = rec[k]
            elif asof >= match.get("as_of", ""):
                match.update({k: v for k, v in rec.items() if v not in (None, "")})
        else:
            rec["id"] = uuid.uuid4().hex[:8]
            accts.append(rec)
        n += 1
    if n:
        _write(_accounts_file(), accts)
        flash(f"Updated {n} credit card account(s) from statements - see Debts.")


def ingest(files):
    """Parse several uploaded files -> (txs, info, names, errors)."""
    txs, info, names, errors = [], {}, [], []
    cards = []
    for f in files:
        if not f or not f.filename:
            continue
        raw = f.read()
        i = extract_info(f.filename, raw)
        try:
            t = parse(f.filename, raw)
        except Exception as e:
            t = []
            if not i:
                errors.append(f"{f.filename}: {e}")
                continue
        card = i.pop("_card", False)
        prov = i.pop("_provider", "")
        l4 = i.pop("_last4", "")
        if card and prov and "Current balance" in i:
            cards.append({"provider": prov, "last4": l4, "info": dict(i), "file": f.filename})
        info.update(i)
        names.append(f.filename)
        txs += merge_new([], t, txs)
    ingest.cards = cards
    return txs, info, names, errors


def merge_new(_unused, new, existing):
    """Return the new transactions not already present (overlapping statements)."""
    key = lambda t: (t["date"], t["description"], round(t["amount"], 2))
    have = Counter(key(t) for t in existing)
    out = []
    for t in new:
        k = key(t)
        if have[k] > 0:
            have[k] -= 1
        else:
            out.append(t)
    return out


# ---------- Public SEO & Marketing routes ----------

@app.route("/welcome")
def landing():
    _track("landing_view")
    return render_template("landing.html")


@app.route("/tools/50-30-20-calculator")
def calculator_50_30_20():
    _track("calculator_view")
    return render_template("calculator_50_30_20.html")


@app.route("/pricing")
def pricing():
    _track("pricing_view")
    return render_template("pricing.html")


@app.route("/robots.txt")
def robots_txt():
    base = _site_url()
    lines = [
        "User-agent: *",
        "Allow: /",
        "Allow: /welcome",
        "Allow: /tools/50-30-20-calculator",
        "Allow: /pricing",
        "Disallow: /r/",
        "Disallow: /budget",
        "Disallow: /debt",
        "Disallow: /accounts",
        "Disallow: /account",
        "Disallow: /categories",
        "Disallow: /recurring",
        "Disallow: /plaid/",
        "Disallow: /login",
        "Disallow: /setup",
        "Disallow: /logout",
        "",
        f"Sitemap: {base}/sitemap.xml",
        "",
    ]
    return Response("\n".join(lines), mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    base = _site_url()
    today = date.today().isoformat()
    urls = [
        (f"{base}/", "weekly", "1.0"),
        (f"{base}/tools/50-30-20-calculator", "monthly", "0.9"),
        (f"{base}/pricing", "monthly", "0.8"),
    ]
    items = "\n".join(
        f"  <url>\n"
        f"    <loc>{loc}</loc>\n"
        f"    <lastmod>{today}</lastmod>\n"
        f"    <changefreq>{freq}</changefreq>\n"
        f"    <priority>{prio}</priority>\n"
        f"  </url>"
        for loc, freq, prio in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{items}\n"
        "</urlset>\n"
    )
    return Response(xml, mimetype="application/xml")


@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "GET" and _public_site_mode() and not session.get("user"):
        return render_template("landing.html")
    if request.method == "POST":
        if _demo_mode():
            flash("Statement uploads are disabled in the public demo. Sign up for a private account to upload your own statements.")
            return redirect(url_for("index"))
        txs, info, names, errors = ingest(request.files.getlist("file"))
        for e in errors:
            flash(e)
        if not names:
            if not errors:
                flash("Choose a file first.")
            return redirect(url_for("index"))
        _track("statement_upload")
        sync_cards(ingest.cards)
        apply_rules(txs)
        sid = uuid.uuid4().hex
        SESSIONS[sid] = {"name": ", ".join(names), "txs": txs, "info": info}
        save(sid)
        return redirect(url_for("report", sid=sid))
    recent = []
    plaid_count = None
    sdir = _sess_dir()
    if os.path.isdir(sdir):
        for fn in sorted(
            os.listdir(sdir), key=lambda x: -os.path.getmtime(os.path.join(sdir, x))
        )[:10]:
            if not fn.endswith(".json"):
                continue
            d = _read(os.path.join(sdir, fn), {})
            if fn == "plaid.json":
                if _plaid_enabled():
                    plaid_count = len(d.get("txs", []))
            else:
                recent.append((fn[:-5], d.get("name", "?"), len(d.get("txs", []))))
    overview_rows = []
    overview_total = 0.0
    uncategorized_count = 0
    all_txs, _, _ = _collect_budget_txs("all")
    if all_txs:
        global NEUTRAL
        NEUTRAL = neutral_set()
        uncategorized_count = sum(1 for t in all_txs if not t.get("category"))
        categorized = [t for t in all_txs if t.get("category")]
        if categorized:
            end = max(date.fromisoformat(t["date"]) for t in categorized)
            cur, _ = window(categorized, "month", end)
            spent_by = by_cat(cur)
            overview_rows = [
                {"cat": c, "spent": round(v, 2)}
                for c, v in sorted(spent_by.items(), key=lambda x: -x[1])
                if v > 0
            ]
            overview_total = round(sum(r["spent"] for r in overview_rows), 2)
    return render_template(
        "index.html",
        recent=recent,
        plaid_count=plaid_count,
        overview_rows=overview_rows,
        overview_total=overview_total,
        overview_period="Month",
        uncategorized_count=uncategorized_count,
    )


def neutral_set(allcats=None):
    """Categories that are money just moving around: not spending, not income."""
    saved = _read(_neutral_file(), None)
    if saved is not None:
        return set(saved)
    return {c for c in (allcats or C.load_rules()) if "transfer" in c.lower()}


P2P_CATEGORY = "Zelle & Cash App"


def is_income(t):
    """Money in: paychecks/direct deposits plus incoming P2P (Zelle, Cash App, Venmo)."""
    return t["amount"] > 0 and t.get("category") in ("Income", P2P_CATEGORY)


def is_spend(t):
    return (
        t["amount"] < 0
        and not t.get("transfer_pair")
        and t["category"] != "Income"
        and t["category"] not in NEUTRAL
    )


def is_moved(t):
    return bool(t.get("transfer_pair")) or t.get("category") in NEUTRAL


def mark_transfer_pairs():
    """Auto-detect internal transfers so totals stay right even if the categorizer missed them.

    1. Opposite amounts (same cents) within 3 days in *different* sessions/accounts where
       neither side is a real merchant purchase (each is neutral-category or uncategorized).
    2. Bank debits that /debt recognises as a credit-card payment (not already categorized
       as something else).
    Flags tx["transfer_pair"] (excluded from totals) and records tx["auto_transfer"]=reason.
    Anything the user undid (tx["pair_ignored"]) is never re-flagged.
    """
    global NEUTRAL
    NEUTRAL = neutral_set()
    paths = _all_session_files()
    data = {p: (_read(p, {}) or {}) for p in paths}
    cands = []
    for p, d in data.items():
        for t in d.get("txs") or []:
            t.setdefault("category", None)
            if t.get("pair_ignored"):
                continue
            if t.get("category") in NEUTRAL or not t.get("category"):
                cands.append((p, t))
    changed = set()
    used = set()
    outs = [(p, t) for p, t in cands if t["amount"] < 0]
    ins = [(p, t) for p, t in cands if t["amount"] > 0]
    for po, to in outs:
        if id(to) in used:
            continue
        for pi, ti in ins:
            if id(ti) in used or pi == po:
                continue
            if round(to["amount"] + ti["amount"], 2) != 0:
                continue
            gap = abs((date.fromisoformat(to["date"]) - date.fromisoformat(ti["date"])).days)
            if gap > 3:
                continue
            if not (to.get("category") in NEUTRAL or ti.get("category") in NEUTRAL):
                continue  # need at least one side already known to be a transfer
            for p, t, other in ((po, to, ti), (pi, ti, to)):
                if not t.get("transfer_pair"):
                    t["transfer_pair"] = True
                    t["auto_transfer"] = "matching transfer in another account"
                    if not t.get("category"):
                        t["category"] = other.get("category")
                        t["auto_cat"] = True
                    changed.add(p)
            used.update((id(to), id(ti)))
            break
    for p, d in data.items():
        for t in d.get("txs") or []:
            if t["amount"] >= 0 or t.get("transfer_pair") or t.get("pair_ignored"):
                continue
            if t.get("category") not in NEUTRAL and t.get("category"):
                continue
            if payment_hit(t["description"]):
                t["transfer_pair"] = True
                t["auto_transfer"] = "credit-card payment"
                if not t.get("category"):
                    t["category"] = next(iter(sorted(NEUTRAL)), "Transfers")
                    t["auto_cat"] = True
                changed.add(p)
    for p in changed:
        _write(p, data[p])
    if changed:
        SESSIONS.clear()
    return len(changed)


def auto_transfers():
    out = []
    for p in _all_session_files():
        sid = os.path.basename(p)[:-5]
        for i, t in enumerate((_read(p, {}) or {}).get("txs") or []):
            if t.get("transfer_pair") and t.get("auto_transfer"):
                out.append({"sid": sid, "i": i, **{k: t[k] for k in ("date", "description", "amount", "auto_transfer")}})
    return sorted(out, key=lambda r: r["date"], reverse=True)


def window(txs, period, end):
    if PERIODS[period][1] is None:
        return txs, []
    n = PERIODS[period][1]
    s = end - timedelta(days=n - 1)
    ps = s - timedelta(days=n)
    cur = [t for t in txs if s.isoformat() <= t["date"] <= end.isoformat()]
    prev = [t for t in txs if ps.isoformat() <= t["date"] < s.isoformat()]
    return cur, prev


def _tx_parts(t):
    """Return (category, amount) pairs for a transaction, honoring splits if present."""
    splits = t.get("splits")
    if splits:
        return [(s.get("category") or "Uncategorized", float(s.get("amount") or 0)) for s in splits]
    return [(t.get("category"), float(t.get("amount") or 0))]


def _is_spend_part(cat, amt, t):
    return amt < 0 and not t.get("transfer_pair") and cat != "Income" and cat not in NEUTRAL


def by_cat(txs):
    d = {}
    for t in txs:
        for cat, amt in _tx_parts(t):
            if _is_spend_part(cat, amt, t):
                d[cat] = d.get(cat, 0) + -amt
    return d


def trend(cur, period, span_days=None):
    d = {}
    for t in cur:
        spend_amt = sum(-amt for cat, amt in _tx_parts(t) if _is_spend_part(cat, amt, t))
        if spend_amt <= 0:
            continue
        y, m, dd = map(int, t["date"].split("-"))
        dt = date(y, m, dd)
        if period == "week" or (period == "custom" and span_days is not None and span_days <= 14):
            k = t["date"]
        elif period == "month" or (period == "custom" and span_days is not None and span_days <= 62):
            k = (dt - timedelta(days=dt.weekday())).isoformat()
        else:
            k = t["date"][:7]
        d[k] = d.get(k, 0) + spend_amt
    ks = sorted(d)
    return ks, [round(d[k], 2) for k in ks]


def budget_pace(txs, budgets, end):
    """Month-to-date pace per budgeted category, using the calendar month of `end`.

    status: over (already past budget), warn (spending faster than the month is passing),
    ok (on track). projected = month-to-date / fraction of month elapsed.
    """
    dim = calendar.monthrange(end.year, end.month)[1]
    frac = end.day / dim
    prefix = end.strftime("%Y-%m")
    spent = {}
    for t in txs:
        if t["date"].startswith(prefix):
            for cat, amt in _tx_parts(t):
                if _is_spend_part(cat, amt, t):
                    spent[cat] = spent.get(cat, 0) + -amt
    rows = []
    for c, b in budgets.items():
        b = float(b or 0)
        if b <= 0:
            continue
        s = round(spent.get(c, 0), 2)
        proj = round(s / frac, 2) if frac > 0 else s
        if s > b:
            status = "over"
        elif proj > b * 1.05 and s / b > frac + 0.05:
            status = "warn"
        else:
            status = "ok"
        rows.append({"cat": c, "budget": b, "spent": s, "pct": round(s / b * 100), "projected": proj, "status": status})
    order = {"over": 0, "warn": 1, "ok": 2}
    rows.sort(key=lambda r: (order[r["status"]], -r["pct"]))
    return {"rows": rows, "pct_month": round(frac * 100), "day": end.day, "days": dim, "month": end.strftime("%B %Y")}


def _compute_report_context(sid: str, raw_period: str = "month", start_str: str = "", end_str: str = ""):
    mark_transfer_pairs()
    if sid == "all":
        txs, _, _ = _collect_budget_txs("all")
        if not txs:
            return None, {"redirect": url_for("index")}
        info = {}
    else:
        txs = get_txs(sid)
        if txs is None:
            return None, {"redirect": url_for("index")}
        info = SESSIONS[sid].get("info", {})
    if not txs:
        return {"sid": sid, "info": info, "empty": True}, None
    unknown = [t for t in txs if not t["category"]]
    if unknown and sid != "all":
        t = unknown[0]
        key = C.normalize(t["description"])
        same = sum(1 for u in unknown if C.normalize(u["description"]) == key)
        return None, {
            "ask": {
                "sid": sid,
                "t": t,
                "same": same,
                "left": len(unknown),
                "cats": list(C.load_rules()),
            }
        }
    global NEUTRAL
    NEUTRAL = neutral_set()
    latest = max(date.fromisoformat(t["date"]) for t in txs)
    earliest = min(date.fromisoformat(t["date"]) for t in txs)
    span_days = None
    period_label = ""
    if raw_period == "custom":
        try:
            cs = date.fromisoformat((start_str or "").strip())
            ce = date.fromisoformat((end_str or "").strip())
            if cs > ce:
                cs, ce = ce, cs
            period = "custom"
            start_dt, end = cs, ce
            span_days = (end - start_dt).days + 1
            prev_end = start_dt - timedelta(days=1)
            prev_start = prev_end - timedelta(days=span_days - 1)
            cur = [t for t in txs if start_dt.isoformat() <= t["date"] <= end.isoformat()]
            prev = [t for t in txs if prev_start.isoformat() <= t["date"] <= prev_end.isoformat()]
            start = start_dt.isoformat()
            mult = span_days / 30.0
            period_label = f"{span_days} days"
        except ValueError:
            raw_period = "month"
    if raw_period != "custom":
        period = raw_period if raw_period in PERIODS else "month"
        end = latest
        cur, prev = window(txs, period, end)
        mult = PERIODS[period][2]
        span_days = PERIODS[period][1]
        start = (
            (end - timedelta(days=span_days - 1)).isoformat()
            if span_days
            else earliest.isoformat()
        )
        period_label = PERIODS[period][0]
    spent_by = by_cat(cur)
    prev_by = by_cat(prev)
    budgets_cfg = _read(_budget_file(), {})  # monthly amounts
    cats = sorted(set(spent_by) | set(budgets_cfg), key=lambda c: -spent_by.get(c, 0))
    rows = []
    for c in cats:
        b = budgets_cfg.get(c, 0) * mult if mult else None
        s = spent_by.get(c, 0)
        rows.append(
            {
                "cat": c,
                "spent": round(s, 2),
                "budget": round(b, 2) if b else 0,
                "prev": round(prev_by.get(c, 0), 2),
                "monthly": budgets_cfg.get(c, 0),
            }
        )
    total_spent = round(sum(spent_by.values()), 2)
    total_budget = round(sum(r["budget"] for r in rows), 2)
    income = round(sum(t["amount"] for t in cur if is_income(t)), 2)
    moved = round(sum(abs(t["amount"]) for t in cur if is_moved(t)), 2)
    moved_n = sum(1 for t in cur if is_moved(t))
    tk, tv = trend(cur, period, span_days=span_days)
    tagged_txs = []
    for i, t in enumerate(txs):
        if t not in cur:
            continue
        if is_moved(t):
            kind = "transfer"
        elif is_income(t):
            kind = "income"
        elif is_spend(t):
            kind = "spend"
        else:
            kind = "other"
        tagged_txs.append((i, t, kind))
    tagged_txs.sort(key=lambda item: item[1]["date"], reverse=True)
    return {
        "sid": sid,
        "info": info,
        "empty": False,
        "period": period,
        "periods": PERIODS,
        "period_label": period_label,
        "rows": rows,
        "total_spent": total_spent,
        "moved": moved,
        "neutral": NEUTRAL,
        "total_budget": total_budget,
        "income": income,
        "prev_total": round(sum(prev_by.values()), 2),
        "start": start,
        "end": end.isoformat(),
        "min_date": earliest.isoformat(),
        "max_date": latest.isoformat(),
        "trend_labels": tk,
        "trend_vals": tv,
        "allcats": list(C.load_rules()),
        "txs": tagged_txs,
        "moved_n": moved_n,
        "pace": budget_pace(txs, budgets_cfg, end),
    }, None


def _report_snapshot_from_request(fallback_sid: str) -> dict | None:
    data = request.get_json(silent=True) if request.is_json else {}
    view_sid = (
        (data or {}).get("view_sid")
        or request.form.get("view_sid")
        or request.args.get("view_sid")
        or fallback_sid
    )
    raw_period = (
        (data or {}).get("period")
        or request.form.get("period")
        or request.args.get("period")
        or "month"
    )
    start_str = (data or {}).get("start") or request.form.get("start") or request.args.get("start") or ""
    end_str = (data or {}).get("end") or request.form.get("end") or request.args.get("end") or ""
    ctx, _ = _compute_report_context(view_sid, raw_period, start_str, end_str)
    if not ctx or ctx.get("empty"):
        return None
    return {
        "rows": ctx["rows"],
        "total_spent": ctx["total_spent"],
        "total_budget": ctx["total_budget"],
        "income": ctx["income"],
        "moved": ctx["moved"],
        "moved_n": ctx["moved_n"],
        "prev_total": ctx["prev_total"],
        "period_label": ctx["period_label"],
        "trend_labels": ctx["trend_labels"],
        "trend_vals": ctx["trend_vals"],
        "pace": ctx["pace"],
        "neutral": sorted(ctx["neutral"]),
        "allcats": ctx["allcats"],
    }


@app.route("/r/<sid>")
def report(sid):
    ctx, alt = _compute_report_context(
        sid,
        request.args.get("period", "month"),
        request.args.get("start", ""),
        request.args.get("end", ""),
    )
    if alt:
        if "redirect" in alt:
            return redirect(alt["redirect"])
        if "ask" in alt:
            return render_template("ask.html", **alt["ask"])
    if ctx.get("empty"):
        return render_template("report.html", sid=ctx["sid"], info=ctx["info"], empty=True)
    ctx["show_transfers"] = request.args.get("transfers") == "1"
    return render_template("report.html", **ctx)


@app.post("/r/<sid>/categorize")
def categorize(sid):
    txs = get_txs(sid) or []
    cat = (request.form.get("new") or request.form.get("category") or "").strip()
    desc = request.form["description"]
    if cat:
        C.learn(desc, cat)
        key = C.normalize(desc)
        for t in txs:
            if not t["category"] and (C.normalize(t["description"]) == key or t["description"] == desc):
                t["category"] = cat
                if t.get("plaid_tx_id"):
                    t["user_cat"] = True
        save(sid)
    return redirect(url_for("report", sid=sid))


@app.post("/r/<sid>/recategorize")
def recategorize(sid):
    txs = get_txs(sid) or []
    payload = request.get_json(silent=True) if request.is_json else {}
    raw_i = (payload or {}).get("i", request.form.get("i"))
    try:
        i = int(raw_i)
    except (TypeError, ValueError):
        if _wants_json():
            return jsonify(ok=False, error="Invalid transaction index"), 400
        return redirect(request.referrer or url_for("report", sid=sid))
    cat = ((payload or {}).get("new") or (payload or {}).get("category") or request.form.get("new") or request.form.get("category") or "").strip()
    learn_raw = (payload or {}).get("learn", request.form.get("learn"))
    learn_rule = learn_raw in (True, "1", "true", "on")
    if cat and 0 <= i < len(txs):
        txs[i].pop("splits", None)
        txs[i]["category"] = cat
        if txs[i].get("plaid_tx_id"):
            txs[i]["user_cat"] = True
        if learn_rule:
            C.learn(txs[i]["description"], cat)
        save(sid)
        if _wants_json():
            global NEUTRAL
            NEUTRAL = neutral_set()
            t = txs[i]
            kind = "transfer" if is_moved(t) else ("income" if is_income(t) else ("spend" if is_spend(t) else "other"))
            msg = f"Updated to {cat}" + (" (rule saved)" if learn_rule else "")
            return jsonify(
                ok=True,
                sid=sid,
                i=i,
                category=cat,
                kind=kind,
                learned=learn_rule,
                message=msg,
                snapshot=_report_snapshot_from_request(sid),
            )
    if _wants_json():
        return jsonify(ok=False, error="Transaction or category not found"), 400
    return redirect(request.referrer or url_for("report", sid=sid))


@app.post("/r/<sid>/bulk-recategorize")
def bulk_recategorize(sid):
    payload = request.get_json(silent=True) if request.is_json else {}
    items = (payload or {}).get("items") or []
    cat = ((payload or {}).get("category") or request.form.get("category") or "").strip()
    learn_rule = bool((payload or {}).get("learn"))
    if not cat or not items:
        return jsonify(ok=False, error="Select transactions and a category"), 400

    by_sid = {}
    for it in items:
        tsid = (it.get("sid") or sid) if isinstance(it, dict) else sid
        try:
            idx = int(it.get("i") if isinstance(it, dict) else it)
        except (TypeError, ValueError):
            continue
        by_sid.setdefault(tsid, []).append(idx)

    updated = 0
    for tsid, idxs in by_sid.items():
        if tsid == "all":
            continue
        txs = get_txs(tsid) or []
        changed = False
        for idx in idxs:
            if 0 <= idx < len(txs):
                txs[idx].pop("splits", None)
                txs[idx]["category"] = cat
                if txs[idx].get("plaid_tx_id"):
                    txs[idx]["user_cat"] = True
                if learn_rule:
                    C.learn(txs[idx]["description"], cat)
                updated += 1
                changed = True
        if changed:
            save(tsid)

    global NEUTRAL
    NEUTRAL = neutral_set()
    return jsonify(
        ok=True,
        updated=updated,
        category=cat,
        message=f"Updated {updated} transaction(s) to {cat}.",
        snapshot=_report_snapshot_from_request(sid),
    )


@app.post("/r/<sid>/split")
def split_tx(sid):
    """Split a single transaction into 2+ category/amount allocations."""
    txs = get_txs(sid) or []
    payload = request.get_json(silent=True) if request.is_json else {}
    try:
        i = int((payload or {}).get("i", request.form.get("i")))
    except (KeyError, TypeError, ValueError):
        if _wants_json():
            return jsonify(ok=False, error="Invalid transaction index."), 400
        return redirect(request.referrer or url_for("report", sid=sid))
    if not (0 <= i < len(txs)):
        if _wants_json():
            return jsonify(ok=False, error="Transaction not found."), 404
        return redirect(request.referrer or url_for("report", sid=sid))
    t = txs[i]
    cats = (payload or {}).get("categories") or request.form.getlist("categories")
    amts_raw = (payload or {}).get("amounts") or request.form.getlist("amounts")
    if len(cats) < 2 or len(cats) != len(amts_raw):
        msg = "Provide at least two split lines."
        if _wants_json():
            return jsonify(ok=False, error=msg), 400
        flash(msg)
        return redirect(request.referrer or url_for("report", sid=sid))
    parsed = []
    for c, raw in zip(cats, amts_raw):
        try:
            val = round(float(raw or 0), 2)
        except ValueError:
            msg = "Invalid split amount."
            if _wants_json():
                return jsonify(ok=False, error=msg), 400
            flash(msg)
            return redirect(request.referrer or url_for("report", sid=sid))
        if val <= 0:
            msg = "Each split amount must be greater than $0.00."
            if _wants_json():
                return jsonify(ok=False, error=msg), 400
            flash(msg)
            return redirect(request.referrer or url_for("report", sid=sid))
        parsed.append((str(c).strip() or "Uncategorized", val))
    target_abs = round(abs(float(t["amount"])), 2)
    total_abs = round(sum(v for _, v in parsed), 2)
    if abs(total_abs - target_abs) > 0.02:
        msg = f"Split amounts (${total_abs:.2f}) must equal the transaction total (${target_abs:.2f})."
        if _wants_json():
            return jsonify(ok=False, error=msg), 400
        flash(msg)
        return redirect(request.referrer or url_for("report", sid=sid))
    last_cat, _ = parsed[-1]
    rem = round(target_abs - sum(v for _, v in parsed[:-1]), 2)
    parsed[-1] = (last_cat, rem)
    sign = -1.0 if float(t["amount"]) < 0 else 1.0
    t["splits"] = [{"category": c, "amount": round(sign * v, 2)} for c, v in parsed]
    if t.get("plaid_tx_id"):
        t["user_cat"] = True
    save(sid)
    msg = f"Split transaction into {len(parsed)} categories."
    if _wants_json():
        return jsonify(
            ok=True,
            sid=sid,
            i=i,
            splits=t["splits"],
            message=msg,
            snapshot=_report_snapshot_from_request(sid),
        )
    flash(msg)
    return redirect(request.referrer or url_for("report", sid=sid))


@app.post("/r/<sid>/unsplit")
def unsplit_tx(sid):
    """Remove split allocations from a transaction."""
    txs = get_txs(sid) or []
    payload = request.get_json(silent=True) if request.is_json else {}
    try:
        i = int((payload or {}).get("i", request.form.get("i")))
    except (KeyError, TypeError, ValueError):
        if _wants_json():
            return jsonify(ok=False, error="Invalid transaction index."), 400
        return redirect(request.referrer or url_for("report", sid=sid))
    if 0 <= i < len(txs):
        txs[i].pop("splits", None)
        save(sid)
        if _wants_json():
            return jsonify(
                ok=True,
                sid=sid,
                i=i,
                category=txs[i].get("category") or "Uncategorized",
                message="Transaction unsplit.",
                snapshot=_report_snapshot_from_request(sid),
            )
        flash("Transaction unsplit.")
    return redirect(request.referrer or url_for("report", sid=sid))


# ---------- Category manager (merge / add / remove without touching transactions) ----------

# Fine-grained slices people commonly want folded into broader groups.
BROAD_SUGGESTIONS = [
    ("Zelle", "Zelle & Cash App"), ("Cash App", "Zelle & Cash App"), ("Venmo", "Zelle & Cash App"),
    ("Google AI Pro", "Subscriptions"), ("Sofi Plus", "Subscriptions"), ("SoFi Plus", "Subscriptions"),
    ("Smart Card", "Transfers"), ("SoFi Credit Card", "Transfers"),
    ("Gas & Auto", "Transport"), ("Fees & ATM", "Utilities & Bills"),
    ("Subscriptions", "Utilities & Bills"),
]


def _all_session_files():
    sdir = _sess_dir()
    if not os.path.isdir(sdir):
        return []
    return [os.path.join(sdir, f) for f in os.listdir(sdir) if f.endswith(".json")]


def category_stats():
    counts, spend = Counter(), Counter()
    for p in _all_session_files():
        for t in (_read(p, {}) or {}).get("txs") or []:
            for c, amt in _tx_parts(t):
                if c:
                    counts[c] += 1
                    if amt < 0:
                        spend[c] += -amt
    return counts, spend


def merge_category(src, dst):
    """Fold `src` into `dst` everywhere: transactions, budgets, rules, future uploads."""
    src, dst = (src or "").strip(), (dst or "").strip()
    if not src or not dst or src == dst:
        return 0
    cfg = C.load_cfg()
    cfg["aliases"] = {k: (dst if v == src else v) for k, v in cfg["aliases"].items()}
    cfg["aliases"][src] = dst
    cfg["extra"] = [c for c in cfg["extra"] if c != src]
    if dst not in cfg["extra"] and dst not in C.DEFAULT_RULES:
        cfg["extra"].append(dst)
    C.save_cfg(cfg)
    C.merge_learned(src, dst)
    moved = 0
    for p in _all_session_files():
        d = _read(p, {}) or {}
        ch = False
        for t in d.get("txs") or []:
            if t.get("category") == src:
                t["category"] = dst
                moved += 1
                ch = True
        if ch:
            _write(p, d)
    SESSIONS.clear()
    b = _read(_budget_file(), {})
    if src in b:
        b[dst] = round(float(b.get(dst, 0)) + float(b.pop(src)), 2)
        _write(_budget_file(), b)
    nsaved = _read(_neutral_file(), None)
    if nsaved is not None and src in nsaved:
        _write(_neutral_file(), [c for c in nsaved if c != src])
    r = _read(_rule503020_file(), {})
    if src in (r.get("buckets") or {}):
        r["buckets"].pop(src)
        _write(_rule503020_file(), r)
    return moved


def _categories_context():
    mark_transfer_pairs()
    counts, spend = category_stats()
    rules = C.load_rules()
    names = sorted(set(rules) | set(counts), key=lambda c: (-spend.get(c, 0), c))
    rows = [{"name": c, "count": counts.get(c, 0), "spend": round(spend.get(c, 0), 2)} for c in names]
    present = set(names)
    suggestions = [(s, d) for s, d in BROAD_SUGGESTIONS if s in present and s != d and counts.get(s)]
    return {"rows": rows, "names": names, "suggestions": suggestions, "auto_tx": auto_transfers()}


@app.route("/categories")
def categories_page():
    return render_template("categories.html", **_categories_context())


@app.post("/categories/merge")
def categories_merge():
    dst = (request.form.get("new") or request.form.get("dst") or "").strip()
    srcs = request.form.getlist("src")
    n = sum(merge_category(s, dst) for s in srcs if dst)
    msg = f"Merged {len(srcs)} categor{'y' if len(srcs) == 1 else 'ies'} into {dst} ({n} transactions updated)."
    if _wants_json():
        if not dst or not srcs:
            return jsonify(ok=False, error="Select categories and a destination name."), 400
        return jsonify(ok=True, message=msg, **_categories_context())
    if dst and srcs:
        flash(msg)
    return redirect(url_for("categories_page"))


@app.post("/categories/add")
def categories_add():
    name = request.form.get("name", "").strip()
    if name:
        cfg = C.load_cfg()
        cfg["aliases"].pop(name, None)
        if name not in cfg["extra"]:
            cfg["extra"].append(name)
        C.save_cfg(cfg)
    if _wants_json():
        if not name:
            return jsonify(ok=False, error="Enter a category name."), 400
        return jsonify(ok=True, message=f"Added category {name}.", **_categories_context())
    return redirect(url_for("categories_page"))


@app.post("/categories/unpair")
def categories_unpair():
    sid = os.path.basename(request.form.get("sid", ""))
    p = os.path.join(_sess_dir(), sid + ".json")
    if os.path.exists(p):
        d = _read(p, {}) or {}
        txs = d.get("txs") or []
        try:
            t = txs[int(request.form.get("i", -1))]
        except (ValueError, IndexError):
            t = None
        if t:
            t.pop("transfer_pair", None)
            t.pop("auto_transfer", None)
            t["pair_ignored"] = True
            if t.pop("auto_cat", None):
                t["category"] = None
            _write(p, d)
            SESSIONS.clear()
    if _wants_json():
        return jsonify(ok=True, message="Transfer pairing undone.", **_categories_context())
    return redirect(url_for("categories_page"))


@app.post("/categories/suggest")
def categories_suggest():
    pairs = request.form.getlist("pair")
    for pair in pairs:
        s, _, d = pair.partition("|")
        merge_category(s, d)
    if _wants_json():
        return jsonify(ok=True, message=f"Applied {len(pairs)} simplification(s).", **_categories_context())
    return redirect(url_for("categories_page"))


@app.post("/r/<sid>/budgets")
def budgets(sid):
    b = _read(_budget_file(), {})
    for k, v in request.form.items():
        if k.startswith("b_"):
            try:
                amt = float(v or 0)
            except ValueError:
                continue
            if amt > 0:
                b[k[2:]] = amt
            else:
                b.pop(k[2:], None)
    new, amt = request.form.get("newcat", "").strip(), request.form.get("newamt", "")
    if new and amt:
        try:
            b[new] = float(amt)
        except ValueError:
            pass
    _write(_budget_file(), b)
    if _wants_json():
        return jsonify(ok=True, message="Budgets saved.", snapshot=_report_snapshot_from_request(sid))
    return redirect(request.referrer or url_for("report", sid=sid))


@app.post("/r/<sid>/neutral")
def neutral(sid):
    _write(_neutral_file(), request.form.getlist("neutral"))
    if _wants_json():
        return jsonify(ok=True, message="Excluded categories updated.", snapshot=_report_snapshot_from_request(sid))
    return redirect(request.referrer or url_for("report", sid=sid))


# ---------- Dedicated 50/30/20 Budget Planner & Analyzer ----------

_BUCKET_ORDER = {"needs": 0, "wants": 1, "savings": 2, "ignore": 3}
_VALID_BUCKETS = tuple(_BUCKET_ORDER.keys())
_SAVINGS_KW = (
    "saving", "emergency", "invest", "roundup", "retirement",
    "401k", "ira", "roth", "wealth", "vault",
)
_IGNORE_KW = ("credit card", "smart card", "autopay", "card payment")
_NEEDS_EXACT = {"Groceries", "Utilities & Bills", "Gas & Auto", "Transport", "Health", "Fees & ATM"}
_NEEDS_KW = (
    "rent", "mortgage", "bill", "utilit", "insur", "medical", "doctor",
    "dental", "pharm", "tuition", "loan", "child", "daycare", "gas",
    "grocer", "transit",
)


def default_bucket(cat: str) -> str:
    """Smart default 50/30/20 bucket assignment for a category name."""
    c = (cat or "").strip()
    cl = c.lower()
    if c in ("Income", "Transfers") or cl == "interest" or any(k in cl for k in _IGNORE_KW):
        return "ignore"
    if any(k in cl for k in _SAVINGS_KW):
        return "savings"
    if c in _NEEDS_EXACT or any(k in cl for k in _NEEDS_KW):
        return "needs"
    return "wants"


def _collect_budget_txs(source: str):
    """Load transactions from a chosen session or deduplicated across all sessions."""
    sdir = _sess_dir()
    sources = [("all", "All transactions (combined)")]
    entries = []
    if os.path.isdir(sdir):
        fns = [fn for fn in os.listdir(sdir) if fn.endswith(".json")]
        fns.sort(key=lambda x: -os.path.getmtime(os.path.join(sdir, x)))
        if "plaid.json" in fns:
            fns.remove("plaid.json")
            fns.insert(0, "plaid.json")
        for fn in fns:
            sid = fn[:-5]
            d = _read(os.path.join(sdir, fn), {}) or {}
            label = "Live Plaid Transactions" if sid == "plaid" else (d.get("name") or sid)
            sources.append((sid, label))
            entries.append((sid, d.get("txs") or []))

    if source and source != "all":
        for sid, txs in entries:
            if sid == source:
                return list(txs), sources, source

    # Combined mode: max per-session multiplicity avoids overlapping-statement duplicates
    # while preserving same-day duplicate purchases within one statement; freshest session wins category.
    mx = Counter()
    buckets_by_key = {}
    for _sid, txs in entries:
        c = Counter((t["date"], t["description"], round(t["amount"], 2)) for t in txs)
        per_key = {}
        for idx, t in enumerate(txs):
            k = (t["date"], t["description"], round(t["amount"], 2))
            per_key.setdefault(k, []).append({**t, "_sid": _sid, "_idx": idx})
        for k, n in c.items():
            if n > mx[k]:
                existing = buckets_by_key.get(k, [])
                new_items = per_key[k]
                if not existing:
                    buckets_by_key[k] = list(new_items)
                else:
                    # Keep freshest items first, append extras to match max multiplicity
                    buckets_by_key[k] = existing + new_items[len(existing):n]
                mx[k] = n
    combined = []
    for k, items in buckets_by_key.items():
        combined.extend(items[: mx[k]])
    combined.sort(key=lambda t: t["date"])
    return combined, sources, "all"



_DD_KEYWORDS = (
    "direct dep", "dir dep", "payroll", "quickbooks", "qbooks", "intuit",
    "gusto", "paychex", "adp ", "paylocity", "rippling", "salary", "paycheck", "ach credit",
)


def detect_direct_deposits(txs, cfg, cat_rows, bucket_map):
    """Detect direct deposits / paychecks and build a 50/30/20 allocation guide."""
    deposits = []
    for t in txs:
        amt = float(t.get("amount") or 0)
        if amt <= 0 or t.get("transfer_pair"):
            continue
        desc_l = (t.get("description") or "").lower()
        if t.get("category") == "Income" or any(k in desc_l for k in _DD_KEYWORDS):
            deposits.append(t)
    if not deposits:
        return None

    deposits.sort(key=lambda t: t["date"], reverse=True)
    latest = deposits[0]
    amt = round(float(latest["amount"]), 2)

    cadence = "Paycheck"
    paychecks_per_month = 1.0
    if len(deposits) >= 2:
        ds = sorted(date.fromisoformat(t["date"]) for t in deposits[:6])
        gaps = [(b - a).days for a, b in zip(ds, ds[1:]) if (b - a).days > 0]
        if gaps:
            gaps.sort()
            med = gaps[len(gaps) // 2]
            if 5 <= med <= 9:
                cadence, paychecks_per_month = "Weekly", 4.33
            elif 12 <= med <= 17:
                cadence, paychecks_per_month = "Biweekly", 2.0
            elif 26 <= med <= 35:
                cadence, paychecks_per_month = "Monthly", 1.0

    needs_amt = round(amt * 0.50, 2)
    wants_amt = round(amt * 0.30, 2)
    savings_amt = round(amt - needs_amt - wants_amt, 2)

    needs_cats = [r["cat"] for r in cat_rows if r["bucket"] == "needs" and r["amount"] > 0][:3]
    wants_cats = [r["cat"] for r in cat_rows if r["bucket"] == "wants" and r["amount"] > 0][:3]

    # Allocate savings slice across active goals first, remainder to HYSA / Investments
    goal_steps = []
    rem_sav = savings_amt
    for g in (cfg.get("goals") or []):
        target = float(g.get("target") or 0)
        saved = float(g.get("saved") or 0)
        if target > 0 and saved >= target:
            continue
        m_contrib = float(g.get("monthly") or 0)
        per_check = round(m_contrib / paychecks_per_month, 2) if m_contrib > 0 else 0.0
        if per_check > 0 and rem_sav > 0:
            alloc = round(min(per_check, rem_sav), 2)
            goal_steps.append(f"${alloc:.2f} → {g['name']}")
            rem_sav = round(rem_sav - alloc, 2)
    if rem_sav > 0:
        goal_steps.append(f"${rem_sav:.2f} → High-Yield Savings / Investments (Roth IRA, index funds)")

    total_debt = sum(float(ac.get("balance") or 0) for ac in (_read(_accounts_file(), []) or []))

    return {
        "date": latest["date"],
        "description": latest["description"],
        "amount": amt,
        "cadence": cadence,
        "count": len(deposits),
        "needs_amt": needs_amt,
        "wants_amt": wants_amt,
        "savings_amt": savings_amt,
        "needs_cats": needs_cats,
        "wants_cats": wants_cats,
        "savings_steps": goal_steps,
        "total_debt": round(total_debt, 2),
    }


def _compute_budget_rule_context(period: str = "month", req_source: str | None = None) -> dict:
    mark_transfer_pairs()
    cfg = _read(_rule503020_file(), {})
    source = req_source if req_source else (cfg.get("source") or "all")
    if period not in PERIODS:
        period = "month"

    all_txs, sources, active_source = _collect_budget_txs(source)
    uncat_count = sum(1 for t in all_txs if not t.get("category"))
    txs = [t for t in all_txs if t.get("category") and not t.get("transfer_pair")]

    if txs:
        end_dt = max(date.fromisoformat(t["date"]) for t in txs)
        cur, _ = window(txs, period, end_dt)
        start_iso = (
            (end_dt - timedelta(days=PERIODS[period][1] - 1)).isoformat()
            if PERIODS[period][1]
            else min(t["date"] for t in txs)
        )
        end_iso = end_dt.isoformat()
    else:
        cur = []
        end_dt = date.today()
        span = PERIODS[period][1] or 30
        start_iso = (end_dt - timedelta(days=span - 1)).isoformat()
        end_iso = end_dt.isoformat()

    if PERIODS[period][2] is not None:
        mult = PERIODS[period][2]
    elif txs:
        span_days = max(30, (date.fromisoformat(end_iso) - date.fromisoformat(start_iso)).days + 1)
        mult = span_days / 30.4375
    else:
        mult = 1.0

    cat_budgets = _read(_budget_file(), {})
    all_cats = list(C.load_rules().keys())
    tx_cat_names = {c for t in txs for c, _ in _tx_parts(t) if c}
    extras = sorted((set(cat_budgets.keys()) | tx_cat_names) - set(all_cats))
    all_cats.extend(extras)

    saved_buckets = cfg.get("buckets") or {}
    bucket_map = {
        c: (saved_buckets[c] if saved_buckets.get(c) in _VALID_BUCKETS else default_bucket(c))
        for c in all_cats
    }

    detected_income = round(sum(t["amount"] for t in cur if is_income(t)), 2)
    manual_monthly = float(cfg.get("monthly_income") or 0)
    effective_income = round(manual_monthly * mult, 2) if manual_monthly > 0 else detected_income

    cat_amt = {}
    for c in all_cats:
        b = bucket_map[c]
        parts_c = [amt for t in cur for pc, amt in _tx_parts(t) if pc == c]
        if b in ("needs", "wants"):
            cat_amt[c] = round(sum(-amt for amt in parts_c if amt < 0), 2)
        elif b == "savings":
            out_s = sum(-amt for amt in parts_c if amt < 0)
            in_s = sum(amt for amt in parts_c if amt > 0)
            cat_amt[c] = round(max(0.0, out_s - in_s), 2)
        else:
            cat_amt[c] = round(sum(abs(amt) for amt in parts_c), 2)

    extra_monthly_sav = float(cfg.get("extra_monthly_savings") or 0)
    extra_sav_scaled = round(extra_monthly_sav * mult, 2) if extra_monthly_sav > 0 else 0.0

    needs_actual = round(sum(cat_amt[c] for c in all_cats if bucket_map[c] == "needs"), 2)
    wants_actual = round(sum(cat_amt[c] for c in all_cats if bucket_map[c] == "wants"), 2)
    savings_actual = round(
        sum(cat_amt[c] for c in all_cats if bucket_map[c] == "savings") + extra_sav_scaled, 2
    )

    needs_target = round(effective_income * 0.50, 2)
    wants_target = round(effective_income * 0.30, 2)
    savings_target = round(effective_income * 0.20, 2)
    unallocated = (
        round(max(0.0, effective_income - needs_actual - wants_actual - savings_actual), 2)
        if effective_income > 0
        else 0.0
    )

    planned_needs = round(
        sum(float(cat_budgets.get(c) or 0) for c in all_cats if bucket_map[c] == "needs") * mult, 2
    )
    planned_wants = round(
        sum(float(cat_budgets.get(c) or 0) for c in all_cats if bucket_map[c] == "wants") * mult, 2
    )
    planned_savings = round(
        sum(float(cat_budgets.get(c) or 0) for c in all_cats if bucket_map[c] == "savings") * mult
        + extra_sav_scaled,
        2,
    )

    needs_pct = round((needs_actual / effective_income) * 100, 1) if effective_income > 0 else 0.0
    wants_pct = round((wants_actual / effective_income) * 100, 1) if effective_income > 0 else 0.0
    savings_pct = round((savings_actual / effective_income) * 100, 1) if effective_income > 0 else 0.0
    unalloc_pct = round((unallocated / effective_income) * 100, 1) if effective_income > 0 else 0.0

    total_outflow = needs_actual + wants_actual + savings_actual
    if effective_income > 0:
        denom = max(effective_income, total_outflow)
        bar_needs = round((needs_actual / denom) * 100, 2)
        bar_wants = round((wants_actual / denom) * 100, 2)
        bar_savings = round((savings_actual / denom) * 100, 2)
        bar_unalloc = round(max(0.0, 100.0 - bar_needs - bar_wants - bar_savings), 2)
    elif total_outflow > 0:
        bar_needs = round((needs_actual / total_outflow) * 100, 2)
        bar_wants = round((wants_actual / total_outflow) * 100, 2)
        bar_savings = round((savings_actual / total_outflow) * 100, 2)
        bar_unalloc = 0.0
    else:
        bar_needs = bar_wants = bar_savings = bar_unalloc = 0.0

    cat_rows = sorted(
        [
            {
                "cat": c,
                "bucket": bucket_map[c],
                "amount": cat_amt[c],
                "pct_income": round((cat_amt[c] / effective_income) * 100, 1)
                if effective_income > 0
                else 0.0,
                "monthly_budget": float(cat_budgets.get(c) or 0),
            }
            for c in all_cats
        ],
        key=lambda r: (_BUCKET_ORDER[r["bucket"]], -r["amount"]),
    )

    inflow_cats = {}
    for t in cur:
        if t["amount"] > 0 and t.get("category") not in ("Income", "Transfers", P2P_CATEGORY):
            inflow_cats[t["category"]] = inflow_cats.get(t["category"], 0) + t["amount"]
    inflow_hint = sorted(
        ((k, round(v, 2)) for k, v in inflow_cats.items() if v >= 50), key=lambda x: -x[1]
    )[:4]
    overspent = effective_income > 0 and (needs_actual + wants_actual + savings_actual) > effective_income

    hidden = [c for c in (cfg.get("hidden") or [])]
    cat_rows = [r for r in cat_rows if not (r["cat"] in hidden and r["amount"] == 0 and r["monthly_budget"] == 0)]
    month_mult = mult or 1.0
    plan = {}
    for key in ("needs", "wants", "savings"):
        share = {"needs": 0.5, "wants": 0.3, "savings": 0.2}[key]
        rows_b = [r for r in cat_rows if r["bucket"] == key and r["monthly_budget"] > 0]
        goals_m = sum(float(g.get("monthly") or 0) for g in (cfg.get("goals") or [])) if key == "savings" else 0.0
        planned = round(sum(r["monthly_budget"] for r in rows_b) + goals_m, 2)
        target = round(effective_income / month_mult * share, 2) if effective_income > 0 else 0.0
        plan[key] = {
            "rows": rows_b,
            "planned": planned,
            "target": target,
            "goals_monthly": round(goals_m, 2),
            "free": [r["cat"] for r in cat_rows if r["bucket"] == key and r["monthly_budget"] <= 0],
        }
    goals = []
    today_ = date.today()
    for g in cfg.get("goals") or []:
        target_ = float(g.get("target") or 0)
        saved_ = float(g.get("saved") or 0)
        left = max(0.0, target_ - saved_)
        need = None
        if g.get("deadline"):
            try:
                dl = date.fromisoformat(g["deadline"])
                months = max(1, (dl.year - today_.year) * 12 + dl.month - today_.month)
                need = round(left / months, 2)
            except ValueError:
                pass
        monthly = float(g.get("monthly") or 0)
        eta = None
        if left > 0 and monthly > 0:
            n = int(-(-left // monthly))
            y, m = divmod(today_.month - 1 + n, 12)
            eta = date(today_.year + y, m + 1, 1).strftime("%b %Y")
        goals.append({
            **g,
            "target": target_,
            "saved": saved_,
            "pct": round(min(100, saved_ / target_ * 100)) if target_ else 0,
            "need": need,
            "monthly": monthly,
            "eta": eta,
            "done": left == 0 and target_ > 0,
        })

    paycheck_plan = detect_direct_deposits(txs, cfg, cat_rows, bucket_map)

    return {
        "paycheck_plan": paycheck_plan,
        "plan": plan,
        "goals": goals,
        "hidden": hidden,
        "inflow_hint": inflow_hint,
        "overspent": overspent,
        "period": period,
        "periods": PERIODS,
        "mult": mult,
        "sources": sources,
        "active_source": active_source,
        "start": start_iso,
        "end": end_iso,
        "uncat_count": uncat_count,
        "has_txs": bool(txs),
        "detected_income": detected_income,
        "manual_monthly": manual_monthly,
        "extra_monthly_sav": extra_monthly_sav,
        "extra_sav_scaled": extra_sav_scaled,
        "effective_income": effective_income,
        "needs_actual": needs_actual,
        "wants_actual": wants_actual,
        "savings_actual": savings_actual,
        "needs_target": needs_target,
        "wants_target": wants_target,
        "savings_target": savings_target,
        "unallocated": unallocated,
        "planned_needs": planned_needs,
        "planned_wants": planned_wants,
        "planned_savings": planned_savings,
        "needs_pct": needs_pct,
        "wants_pct": wants_pct,
        "savings_pct": savings_pct,
        "unalloc_pct": unalloc_pct,
        "bar_needs": bar_needs,
        "bar_wants": bar_wants,
        "bar_savings": bar_savings,
        "bar_unalloc": bar_unalloc,
        "cat_rows": cat_rows,
    }


def _budget_json_snapshot(period: str = "month", req_source: str | None = None) -> dict:
    ctx = _compute_budget_rule_context(period, req_source)
    return {
        "period": ctx["period"],
        "active_source": ctx["active_source"],
        "effective_income": ctx["effective_income"],
        "detected_income": ctx["detected_income"],
        "manual_monthly": ctx["manual_monthly"],
        "extra_monthly_sav": ctx["extra_monthly_sav"],
        "extra_sav_scaled": ctx["extra_sav_scaled"],
        "needs_actual": ctx["needs_actual"],
        "wants_actual": ctx["wants_actual"],
        "savings_actual": ctx["savings_actual"],
        "needs_target": ctx["needs_target"],
        "wants_target": ctx["wants_target"],
        "savings_target": ctx["savings_target"],
        "unallocated": ctx["unallocated"],
        "planned_needs": ctx["planned_needs"],
        "planned_wants": ctx["planned_wants"],
        "planned_savings": ctx["planned_savings"],
        "needs_pct": ctx["needs_pct"],
        "wants_pct": ctx["wants_pct"],
        "savings_pct": ctx["savings_pct"],
        "unalloc_pct": ctx["unalloc_pct"],
        "bar_needs": ctx["bar_needs"],
        "bar_wants": ctx["bar_wants"],
        "bar_savings": ctx["bar_savings"],
        "bar_unalloc": ctx["bar_unalloc"],
        "cat_rows": ctx["cat_rows"],
        "plan": ctx["plan"],
        "goals": ctx["goals"],
        "hidden": ctx["hidden"],
        "overspent": ctx["overspent"],
    }


@app.route("/budget")
def budget_rule():
    ctx = _compute_budget_rule_context(
        request.args.get("period", "month"),
        request.args.get("source"),
    )
    return render_template("budget_rule.html", **ctx)


@app.post("/budget/save")
def budget_rule_save():
    cfg = _read(_rule503020_file(), {})
    action = request.form.get("action") or "all"
    period = request.form.get("period") or "month"
    source = request.form.get("source") or cfg.get("source") or "all"

    if action in ("income", "all"):
        if request.form.get("use_detected"):
            cfg["monthly_income"] = None
        else:
            raw_inc = (request.form.get("monthly_income") or "").strip().replace(",", "").replace("$", "")
            if raw_inc:
                try:
                    val = float(raw_inc)
                    cfg["monthly_income"] = val if val > 0 else None
                except ValueError:
                    pass
            else:
                cfg["monthly_income"] = None

            raw_sav = (request.form.get("extra_monthly_savings") or "").strip().replace(",", "").replace("$", "")
            if raw_sav:
                try:
                    val = float(raw_sav)
                    cfg["extra_monthly_savings"] = val if val > 0 else 0.0
                except ValueError:
                    pass
            else:
                cfg["extra_monthly_savings"] = 0.0

        if request.form.get("source"):
            cfg["source"] = request.form.get("source")

    if action in ("buckets", "all"):
        if request.form.get("reset_buckets"):
            cfg["buckets"] = {}
        else:
            buckets = dict(cfg.get("buckets") or {})
            for k, v in request.form.items():
                if k.startswith("bucket_") and v in _VALID_BUCKETS:
                    buckets[k[7:]] = v
            cfg["buckets"] = buckets

    _write(_rule503020_file(), cfg)
    if _wants_json():
        return jsonify(ok=True, message="50/30/20 budget settings saved.", snapshot=_budget_json_snapshot(period, source))
    flash("50/30/20 budget settings saved.")
    return redirect(url_for("budget_rule", period=period, source=source))


def _rule_cfg():
    return _read(_rule503020_file(), {})


@app.post("/budget/plan/save")
def budget_plan_save():
    """Save monthly budget amounts per category (grouped by Needs/Wants/Savings)."""
    b = _read(_budget_file(), {})
    cats = request.form.getlist("cat")
    amts = request.form.getlist("amt")
    for c, v in zip(cats, amts):
        try:
            amt = float(v or 0)
        except ValueError:
            continue
        if amt > 0:
            b[c] = round(amt, 2)
        else:
            b.pop(c, None)
    new, namt = request.form.get("add_cat", "").strip(), request.form.get("add_amt", "")
    if new and namt:
        try:
            if float(namt) > 0:
                b[new] = round(float(namt), 2)
                cfg = _rule_cfg()
                cfg["hidden"] = [c for c in (cfg.get("hidden") or []) if c != new]
                _write(_rule503020_file(), cfg)
        except ValueError:
            pass
    _write(_budget_file(), b)
    if _wants_json():
        period = request.form.get("period") or request.args.get("period") or "month"
        source = request.form.get("source") or request.args.get("source")
        return jsonify(ok=True, message="Budget plan saved.", snapshot=_budget_json_snapshot(period, source))
    return redirect(request.referrer or url_for("budget_rule"))


@app.post("/budget/plan/remove")
def budget_plan_remove():
    """Remove a category from the budget plan: clears its budget; hides it if it has no spending."""
    cat = (request.form.get("remove") or request.form.get("cat") or "").strip()
    if cat:
        b = _read(_budget_file(), {})
        b.pop(cat, None)
        _write(_budget_file(), b)
        cfg = _rule_cfg()
        hidden = list(cfg.get("hidden") or [])
        if cat not in hidden:
            hidden.append(cat)
        cfg["hidden"] = hidden
        _write(_rule503020_file(), cfg)
        msg = f"Removed {cat} from the budget plan. Categories that still have spending in the period stay visible so totals remain accurate."
        if _wants_json():
            period = request.form.get("period") or request.args.get("period") or "month"
            source = request.form.get("source") or request.args.get("source")
            return jsonify(ok=True, message=msg, snapshot=_budget_json_snapshot(period, source))
        flash(msg)
    if _wants_json():
        return jsonify(ok=False, error="Missing category"), 400
    return redirect(request.referrer or url_for("budget_rule"))


@app.post("/budget/plan/restore")
def budget_plan_restore():
    cat = request.form.get("cat", "")
    cfg = _rule_cfg()
    cfg["hidden"] = [c for c in (cfg.get("hidden") or []) if c != cat]
    _write(_rule503020_file(), cfg)
    if _wants_json():
        period = request.form.get("period") or request.args.get("period") or "month"
        source = request.form.get("source") or request.args.get("source")
        return jsonify(ok=True, message=f"Restored {cat}.", snapshot=_budget_json_snapshot(period, source))
    return redirect(request.referrer or url_for("budget_rule"))


@app.post("/budget/goal")
def budget_goal():
    """Savings goals live inside the Savings bucket: add / contribute / delete."""
    cfg = _rule_cfg()
    goals = list(cfg.get("goals") or [])
    act = request.form.get("action")

    def num(k):
        try:
            return max(0.0, float(request.form.get(k) or 0))
        except ValueError:
            return 0.0

    msg = "Savings goal updated."
    if act == "add" and request.form.get("name", "").strip():
        gname = request.form["name"].strip()[:60]
        goals.append({"id": uuid.uuid4().hex[:8], "name": gname,
                      "target": num("target"), "saved": num("saved"), "monthly": num("monthly"),
                      "deadline": request.form.get("deadline", "")})
        msg = f"Added goal '{gname}'."
    else:
        for g in goals:
            if g["id"] == request.form.get("id"):
                if act == "contribute":
                    add_amt = num("amount")
                    g["saved"] = round(float(g.get("saved") or 0) + add_amt, 2)
                    msg = f"Added ${add_amt:.0f} toward {g['name']}."
                elif act == "update":
                    g["monthly"] = num("monthly")
                    msg = f"Updated monthly target for {g['name']}."
        if act == "delete":
            goals = [g for g in goals if g["id"] != request.form.get("id")]
            msg = "Savings goal deleted."
    cfg["goals"] = goals
    _write(_rule503020_file(), cfg)
    if _wants_json():
        period = request.form.get("period") or request.args.get("period") or "month"
        source = request.form.get("source") or request.args.get("source")
        return jsonify(ok=True, message=msg, snapshot=_budget_json_snapshot(period, source))
    return redirect(request.referrer or url_for("budget_rule"))


# ---------- Recurring bills & subscriptions ----------

def _recurring_ignore_file():
    return os.path.join(_data_dir(), "recurring_ignore.json")


def _recurring_custom_file():
    return os.path.join(_data_dir(), "recurring_custom.json")


_FREQS = [("Weekly", 7, 5, 9, 52 / 12), ("Every 2 weeks", 14, 12, 16, 26 / 12),
          ("Monthly", 30, 26, 35, 1.0), ("Quarterly", 91, 85, 97, 1 / 3), ("Yearly", 365, 350, 380, 1 / 12)]
_FREQ_MAP = {f[0]: f for f in _FREQS}


def _advance_recurring(d, freq_name, med_days=30):
    step_m = {"Monthly": 1, "Quarterly": 3, "Yearly": 12}.get(freq_name)
    if not step_m:
        return d + timedelta(days=round(med_days))
    y, m = divmod(d.month - 1 + step_m, 12)
    y += d.year
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def detect_recurring(txs, ignore=(), today=None):
    """Group spending by merchant and find ones that repeat on a steady schedule (including variable utilities)."""
    import statistics

    today = today or date.today()
    groups = {}
    for t in txs:
        if t["amount"] >= 0 or t.get("transfer_pair") or t.get("category") in NEUTRAL:
            continue
        key = C.normalize(t["description"])
        if key and key not in ignore:
            groups.setdefault(key, []).append(t)
    out = []
    for key, items in groups.items():
        if len(items) < 3:
            continue
        items.sort(key=lambda t: t["date"])
        ds = [date.fromisoformat(t["date"]) for t in items]
        gaps = [(b - a).days for a, b in zip(ds, ds[1:]) if (b - a).days > 0]
        if len(gaps) < 2:
            continue
        med = statistics.median(gaps)
        freq = next((f for f in _FREQS if f[2] <= med <= f[3]), None)
        if not freq:
            continue
        if sum(1 for g in gaps if freq[2] - 3 <= g <= freq[3] + 3) < 0.7 * len(gaps):
            continue
        amts = [-t["amount"] for t in items]
        mid = statistics.median(amts)
        steady_amt = sum(1 for x in amts if abs(x - mid) <= max(2.0, mid * 0.2)) >= 0.7 * len(amts)
        last = ds[-1]
        nxt = _advance_recurring(last, freq[0], med)
        while nxt < today - timedelta(days=3) and (today - last).days < med * 3:
            nxt = _advance_recurring(nxt, freq[0], med)
        stale = (today - last).days > med * 2.5
        recent = -items[-1]["amount"]
        out.append({
            "id": "", "key": key, "name": items[-1]["description"][:40],
            "category": items[-1].get("category") or "—",
            "freq": freq[0], "amount": round(recent, 2), "monthly": round(recent * freq[4], 2),
            "yearly": round(recent * freq[4] * 12, 2), "last": last.isoformat(), "next": nxt.isoformat(),
            "count": len(items), "stale": stale, "due_soon": 0 <= (nxt - today).days <= 14 and not stale,
            "variable": not steady_amt, "custom": False,
        })
    out.sort(key=lambda r: (r["stale"], -r["monthly"]))
    return out


def _match_custom_txs(item, txs):
    """Match transactions by company name, exact price (if fixed), and/or expected date."""
    kw = (item.get("match_name") or item.get("name") or "").strip().lower()
    exact_amt = float(item.get("amount") or 0) if not item.get("variable") else 0.0
    anchor = None
    if item.get("next_date"):
        try:
            anchor = date.fromisoformat(item["next_date"])
        except ValueError:
            pass
    hits = []
    for t in txs:
        if t["amount"] >= 0 or t.get("transfer_pair") or t.get("category") in NEUTRAL:
            continue
        desc = (t.get("description") or "").lower()
        amt = round(-t["amount"], 2)
        name_ok = bool(kw and kw in desc)
        amt_ok = bool(exact_amt > 0 and abs(amt - exact_amt) <= 0.01)
        if not name_ok and not amt_ok:
            continue
        if not name_ok and amt_ok and anchor:
            try:
                td = date.fromisoformat(t["date"])
                if abs(td.day - anchor.day) > 4 and abs((td - anchor).days) > 4:
                    continue
            except ValueError:
                continue
        hits.append(t)
    hits.sort(key=lambda t: t["date"])
    return hits


def _build_recurring_rows(txs, ignore, custom_cfg, today=None):
    today = today or date.today()
    overrides = custom_cfg.get("overrides") or {}
    rows = []
    for r in detect_recurring(txs, ignore, today=today):
        ov = overrides.get(r["key"])
        if ov:
            if ov.get("name"):
                r["name"] = ov["name"]
            if ov.get("category"):
                r["category"] = ov["category"]
            if ov.get("freq") in _FREQ_MAP:
                r["freq"] = ov["freq"]
            if ov.get("amount") is not None and float(ov["amount"]) > 0:
                r["amount"] = round(float(ov["amount"]), 2)
            if "variable" in ov:
                r["variable"] = bool(ov["variable"])
            if ov.get("next_date"):
                r["next"] = ov["next_date"]
                try:
                    nd = date.fromisoformat(r["next"])
                    r["due_soon"] = 0 <= (nd - today).days <= 14 and not r["stale"]
                except ValueError:
                    pass
            mult = _FREQ_MAP[r["freq"]][4]
            r["monthly"] = round(r["amount"] * mult, 2)
            r["yearly"] = round(r["monthly"] * 12, 2)
        rows.append(r)

    for item in custom_cfg.get("items") or []:
        freq_name = item.get("freq") if item.get("freq") in _FREQ_MAP else "Monthly"
        f_info = _FREQ_MAP[freq_name]
        hits = _match_custom_txs(item, txs)
        amt = float(item.get("amount") or 0)
        last_str = "—"
        nxt_str = item.get("next_date") or today.isoformat()
        if hits:
            last_dt = date.fromisoformat(hits[-1]["date"])
            last_str = last_dt.isoformat()
            if item.get("variable") or amt <= 0:
                amt = round(-hits[-1]["amount"], 2)
            nxt_dt = _advance_recurring(last_dt, freq_name, f_info[1])
            while nxt_dt < today - timedelta(days=3) and (today - last_dt).days < f_info[1] * 3:
                nxt_dt = _advance_recurring(nxt_dt, freq_name, f_info[1])
            if not item.get("next_date") or nxt_dt.isoformat() > item["next_date"]:
                nxt_str = nxt_dt.isoformat()
        try:
            nd = date.fromisoformat(nxt_str)
            due_soon = 0 <= (nd - today).days <= 14
        except ValueError:
            due_soon = False
        monthly = round(amt * f_info[4], 2)
        rows.append({
            "id": item["id"], "key": "", "name": item.get("name") or "Bill",
            "match_name": item.get("match_name") or item.get("name") or "",
            "category": item.get("category") or "Utilities & Bills",
            "freq": freq_name, "amount": round(amt, 2), "monthly": monthly,
            "yearly": round(monthly * 12, 2), "last": last_str, "next": nxt_str,
            "count": len(hits), "stale": False, "due_soon": due_soon,
            "variable": bool(item.get("variable")), "custom": True,
        })
    rows.sort(key=lambda r: (r["stale"], -r["monthly"]))
    return rows




@app.post("/t")
def track_event():
    ev = (request.get_json(silent=True) or {}).get("event") or request.form.get("event") or ""
    _track(ev)
    return ("", 204)


@app.route("/metrics")
def metrics_page():
    m = _read(_metrics_file(), {"total": {}, "daily": {}}) or {"total": {}, "daily": {}}
    today_iso = date.today().isoformat()
    today_counts = m.get("daily", {}).get(today_iso, {})
    totals = m.get("total", {})
    rows = [
        {"event": ev, "today": int(today_counts.get(ev, 0)), "total": int(totals.get(ev, 0))}
        for ev in sorted(_ALLOWED_EVENTS)
    ]
    return render_template("metrics.html", rows=rows, today=today_iso)


def _recurring_context():
    mark_transfer_pairs()
    global NEUTRAL
    NEUTRAL = neutral_set()
    txs, _src, _a = _collect_budget_txs("all")
    ign = set(_read(_recurring_ignore_file(), []))
    custom_cfg = _read(_recurring_custom_file(), {"items": [], "overrides": {}})
    rows = _build_recurring_rows(txs, ign, custom_cfg)
    active = [r for r in rows if not r["stale"]]
    return {
        "active": active,
        "stale": [r for r in rows if r["stale"]],
        "due": sorted([r for r in active if r["due_soon"]], key=lambda r: r["next"]),
        "monthly": round(sum(r["monthly"] for r in active), 2),
        "yearly": round(sum(r["yearly"] for r in active), 2),
        "freqs": [f[0] for f in _FREQS],
        "cats": list(C.load_rules().keys()),
        "hidden_keys": sorted(ign),
    }


@app.route("/recurring")
def recurring():
    return render_template("recurring.html", **_recurring_context())


@app.post("/recurring/save")
def recurring_save():
    cfg = _read(_recurring_custom_file(), {"items": [], "overrides": {}})
    cfg.setdefault("items", [])
    cfg.setdefault("overrides", {})
    payload = request.get_json(silent=True) if request.is_json else {}
    name = ((payload or {}).get("name") or request.form.get("name") or "").strip()[:60]
    match_name = ((payload or {}).get("match_name") or request.form.get("match_name") or name).strip()[:60]
    freq = (payload or {}).get("freq") or request.form.get("freq") or "Monthly"
    if freq not in _FREQ_MAP:
        freq = "Monthly"
    cat = ((payload or {}).get("category") or request.form.get("category") or "Utilities & Bills").strip()
    try:
        amt = max(0.0, float((payload or {}).get("amount") if (payload or {}).get("amount") is not None else (request.form.get("amount") or 0)))
    except ValueError:
        amt = 0.0
    var_raw = (payload or {}).get("variable") if "variable" in (payload or {}) else request.form.get("variable")
    variable = bool(var_raw) and str(var_raw).lower() not in ("0", "false", "")
    next_date = ((payload or {}).get("next_date") or request.form.get("next_date") or "").strip()
    item_id = ((payload or {}).get("id") or request.form.get("id") or "").strip()
    auto_key = ((payload or {}).get("key") or request.form.get("key") or "").strip()

    if auto_key:
        cfg["overrides"][auto_key] = {
            "name": name, "freq": freq, "category": cat,
            "amount": amt, "variable": variable, "next_date": next_date,
        }
    elif item_id:
        for it in cfg["items"]:
            if it["id"] == item_id:
                it.update({"name": name or it["name"], "match_name": match_name, "freq": freq,
                           "category": cat, "amount": amt, "variable": variable, "next_date": next_date})
                break
    elif name:
        cfg["items"].append({
            "id": uuid.uuid4().hex[:8], "name": name, "match_name": match_name,
            "freq": freq, "category": cat, "amount": amt, "variable": variable, "next_date": next_date,
        })
    _write(_recurring_custom_file(), cfg)
    if _wants_json():
        ctx = _recurring_context()
        return jsonify(ok=True, message=f"Saved {name or 'recurring bill'}.", **{k: ctx[k] for k in ("active", "stale", "due", "monthly", "yearly", "hidden_keys")})
    return redirect(url_for("recurring"))


@app.post("/recurring/delete")
def recurring_delete():
    cfg = _read(_recurring_custom_file(), {"items": [], "overrides": {}})
    payload = request.get_json(silent=True) if request.is_json else {}
    item_id = ((payload or {}).get("id") or request.form.get("id") or "").strip()
    if item_id:
        cfg["items"] = [it for it in (cfg.get("items") or []) if it["id"] != item_id]
        _write(_recurring_custom_file(), cfg)
    if _wants_json():
        ctx = _recurring_context()
        return jsonify(ok=True, message="Recurring bill deleted.", **{k: ctx[k] for k in ("active", "stale", "due", "monthly", "yearly", "hidden_keys")})
    return redirect(url_for("recurring"))


@app.post("/recurring/ignore")
def recurring_ignore():
    payload = request.get_json(silent=True) if request.is_json else {}
    key = (payload or {}).get("key") if (payload or {}).get("key") is not None else request.form.get("key", "")
    if key:
        ign = _read(_recurring_ignore_file(), [])
        if key not in ign:
            ign.append(key)
            _write(_recurring_ignore_file(), ign)
    if _wants_json():
        ctx = _recurring_context()
        return jsonify(ok=True, message="Item hidden.", key=key, **{k: ctx[k] for k in ("active", "stale", "due", "monthly", "yearly", "hidden_keys")})
    return redirect(url_for("recurring"))


@app.post("/recurring/unhide")
def recurring_unhide():
    payload = request.get_json(silent=True) if request.is_json else {}
    key = (payload or {}).get("key") if (payload or {}).get("key") is not None else request.form.get("key", "")
    if key:
        ign = [k for k in _read(_recurring_ignore_file(), []) if k != key]
        _write(_recurring_ignore_file(), ign)
    if _wants_json():
        ctx = _recurring_context()
        return jsonify(ok=True, message="Item restored.", **{k: ctx[k] for k in ("active", "stale", "due", "monthly", "yearly", "hidden_keys")})
    return redirect(url_for("recurring"))


@app.post("/budget/bucket")
def budget_bucket():
    """Instant-save a single category -> bucket move from the drag/click board."""
    payload = request.get_json(silent=True) if request.is_json else {}
    cat = ((payload or {}).get("cat") or request.form.get("cat") or "").strip()
    bucket = (payload or {}).get("bucket") or request.form.get("bucket")
    if not cat or bucket not in _VALID_BUCKETS:
        return jsonify(ok=False, error="Invalid category or bucket"), 400
    cfg = _read(_rule503020_file(), {})
    b = dict(cfg.get("buckets") or {})
    b[cat] = bucket
    cfg["buckets"] = b
    _write(_rule503020_file(), cfg)
    period = (payload or {}).get("period") or request.form.get("period") or "month"
    source = (payload or {}).get("source") or request.form.get("source")
    return jsonify(ok=True, cat=cat, bucket=bucket, message=f"Moved {cat} to {bucket}.", snapshot=_budget_json_snapshot(period, source))


@app.post("/r/<sid>/add")
def add_files(sid):
    if get_txs(sid) is None:
        return redirect(url_for("index"))
    s = SESSIONS[sid]
    new, info, names, errors = ingest(request.files.getlist("file"))
    for e in errors:
        flash(e)
    sync_cards(ingest.cards)
    fresh = merge_new([], new, s["txs"])
    skipped = len(new) - len(fresh)
    apply_rules(fresh)
    s["txs"] += fresh
    s["txs"].sort(key=lambda t: t["date"])
    s.setdefault("info", {}).update(info)
    if names:
        s["name"] += ", " + ", ".join(names)
    save(sid)
    if names:
        flash(
            f"Added {len(fresh)} transactions"
            + (f" ({skipped} duplicates skipped)" if skipped else "")
        )
    return redirect(url_for("report", sid=sid))


@app.post("/r/<sid>/flip")
def flip(sid):
    for t in get_txs(sid) or []:
        t["amount"] = -t["amount"]
    save(sid)
    return redirect(url_for("report", sid=sid))


# ---------- Plaid integration ----------

def map_plaid_pfc(pfc: dict):
    """Fallback categorization using Plaid's personal_finance_category when rules don't match."""
    primary = (pfc or {}).get("primary") or ""
    detailed = (pfc or {}).get("detailed") or ""
    if primary == "INCOME":
        return "Income"
    if primary in ("TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS"):
        return "Transfers"
    if primary == "FOOD_AND_DRINK":
        return "Dining"
    if primary == "TRANSPORTATION":
        if any(w in detailed for w in ("GAS", "PARKING", "TOLLS", "AUTOMOTIVE")):
            return "Gas & Auto"
        return "Transport"
    if primary == "RENT_AND_UTILITIES":
        return "Utilities & Bills"
    if primary == "MEDICAL":
        return "Health"
    if primary == "TRAVEL":
        return "Travel"
    if primary == "ENTERTAINMENT":
        return "Entertainment"
    if primary == "BANK_FEES":
        return "Fees & ATM"
    # Leave GENERAL_MERCHANDISE, GENERAL_SERVICES, HOME_IMPROVEMENT, PERSONAL_CARE, etc.
    # as None so unfamiliar merchants are asked about interactively.
    return None


def _extract_liab_map(liab_resp: dict | None) -> dict:
    out = {}
    liab = (liab_resp or {}).get("liabilities") or {}
    for c in liab.get("credit") or []:
        aid = c.get("account_id")
        if not aid:
            continue
        aprs = c.get("aprs") or []
        chosen = next((x for x in aprs if x.get("apr_type") == "purchase_apr"), None)
        if chosen is None and aprs:
            chosen = aprs[0]
        apr_pct = chosen.get("apr_percentage") if chosen else None
        out[aid] = {
            "min_payment": c.get("minimum_payment_amount"),
            "due": c.get("next_payment_due_date") or "",
            "apr": f"{apr_pct:.2f}%" if apr_pct is not None else "",
        }
    for s in liab.get("student") or []:
        aid = s.get("account_id")
        if not aid:
            continue
        rate = s.get("interest_rate_percentage")
        out[aid] = {
            "min_payment": s.get("minimum_payment_amount"),
            "due": s.get("next_payment_due_date") or "",
            "apr": f"{rate:.2f}%" if rate is not None else "",
        }
    for m in liab.get("mortgage") or []:
        aid = m.get("account_id")
        if not aid:
            continue
        rate = (m.get("interest_rate") or {}).get("percentage")
        out[aid] = {
            "min_payment": m.get("next_monthly_payment"),
            "due": m.get("next_payment_due_date") or "",
            "apr": f"{rate:.2f}%" if rate is not None else "",
        }
    return out


def sync_plaid_items(only_item_id: str | None = None) -> dict:
    """Pull live balances, liabilities, investments, and transactions from Plaid."""
    items = _read(_plaid_items_file(), [])
    accts = _read(_accounts_file(), [])
    overview = _read(_plaid_overview_file(), {"depository": [], "investments": [], "overrides": {}, "hidden": [], "hidden_snaps": {}})
    depository_all = list(overview.get("depository") or [])
    investments_all = list(overview.get("investments") or [])
    acct_overrides = dict(overview.get("overrides") or {})
    acct_hidden = list(overview.get("hidden") or [])
    acct_hidden_snaps = dict(overview.get("hidden_snaps") or {})

    plaid_path = os.path.join(_sess_dir(), "plaid.json")
    plaid_sess = _read(plaid_path, {"name": "Live Plaid Transactions", "txs": [], "info": {}})
    by_tid = {}
    legacy_txs = []
    for t in plaid_sess.get("txs") or []:
        tid = t.get("plaid_tx_id")
        if tid:
            by_tid[tid] = t
        else:
            legacy_txs.append(t)

    synced = 0
    errors = []
    tx_added_count = 0
    today_iso = date.today().isoformat()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    for item in items:
        item_id = item["item_id"]
        if only_item_id and item_id != only_item_id:
            continue
        inst_name = item.get("institution") or "Connected Bank"
        token = security.decrypt_str(item.get("access_token_enc", ""))
        if not token:
            item["error"] = "Saved access token could not be decrypted."
            errors.append(f"{inst_name}: could not decrypt access token.")
            continue

        try:
            accts_resp = P.get_accounts(token)
        except P.PlaidError as e:
            if e.code == "ITEM_LOGIN_REQUIRED":
                item["needs_reauth"] = True
                item["error"] = e.message
                errors.append(f"{inst_name}: login expired — click Reconnect.")
            else:
                item["error"] = str(e)
                errors.append(f"{inst_name}: {e}")
            continue

        liab_resp = None
        try:
            liab_resp = P.get_liabilities(token)
        except P.PlaidError:
            liab_resp = None
        liab_map = _extract_liab_map(liab_resp)

        inv_resp = None
        try:
            inv_resp = P.get_investments(token)
        except P.PlaidError:
            inv_resp = None
        sec_map = {s["security_id"]: s for s in (inv_resp or {}).get("securities") or [] if s.get("security_id")}
        holdings_list = (inv_resp or {}).get("holdings") or []

        # Replace this item's previous depository & investment snapshots (keep manual accounts)
        depository_all = [d for d in depository_all if d.get("item_id") != item_id or d.get("manual")]
        investments_all = [v for v in investments_all if v.get("item_id") != item_id]
        acct_labels = {}

        for acct in accts_resp.get("accounts") or []:
            aid = acct["account_id"]
            atype = acct.get("type") or ""
            mask = acct.get("mask") or ""
            name = acct.get("name") or "Account"
            official = acct.get("official_name") or ""
            bals = acct.get("balances") or {}
            bal = bals.get("current")
            avail = bals.get("available")
            lim = bals.get("limit")
            acct_labels[aid] = f"{inst_name} · {name}" + (f" ••{mask}" if mask else "")

            if atype in ("credit", "loan"):
                prov = detect_provider(f"{official} {name} {inst_name}") or inst_name
                match = next((a for a in accts if a.get("plaid_account_id") == aid), None)
                if match is None:
                    match = next(
                        (
                            a
                            for a in accts
                            if not a.get("plaid_account_id")
                            and a.get("provider") == prov
                            and a.get("last4", "") == mask
                        ),
                        None,
                    )
                if match is None and atype == "credit":
                    match = next(
                        (
                            a
                            for a in accts
                            if not a.get("plaid_account_id")
                            and a.get("provider") == prov
                            and not a.get("last4")
                        ),
                        None,
                    )
                ld = liab_map.get(aid) or {}
                existing = match or {}
                liab_min = ld.get("min_payment")
                rec = {
                    "provider": existing["provider"] if existing.get("plaid_account_id") else prov,
                    "account_name": name,
                    "acct_type": atype,
                    "last4": mask,
                    "balance": round(abs(bal or 0), 2),
                    "limit": round(abs(lim), 2) if (atype == "credit" and lim) else None,
                    "min_payment": (
                        round(abs(liab_min), 2)
                        if liab_min is not None
                        else existing.get("min_payment")
                    ),
                    "due": ld.get("due") or existing.get("due", ""),
                    "apr": ld.get("apr") or existing.get("apr", ""),
                    "as_of": today_iso,
                    "source": "plaid",
                    "plaid_item_id": item_id,
                    "plaid_account_id": aid,
                }
                if match is not None:
                    match.update(rec)
                else:
                    rec["id"] = uuid.uuid4().hex[:8]
                    accts.append(rec)

            elif atype == "depository":
                if aid in acct_hidden:
                    continue
                raw_sub = (acct.get("subtype") or "depository").strip()
                sub = "savings" if raw_sub.lower() == "cash management" else raw_sub
                ov = acct_overrides.get(aid) or {}
                depository_all.append(
                    {
                        "account_id": aid,
                        "item_id": item_id,
                        "institution": ov.get("institution") or inst_name,
                        "name": ov.get("name") or name,
                        "subtype": ov.get("subtype") or sub,
                        "last4": ov["last4"] if "last4" in ov else mask,
                        "current": round(bal or 0, 2),
                        "available": round(avail, 2) if avail is not None else None,
                    }
                )

            elif atype == "investment":
                acct_holdings = []
                for h in holdings_list:
                    if h.get("account_id") != aid:
                        continue
                    sec = sec_map.get(h.get("security_id")) or {}
                    val = round(h.get("institution_value") or 0, 2)
                    cost = round(h["cost_basis"], 2) if h.get("cost_basis") is not None else None
                    acct_holdings.append(
                        {
                            "ticker": sec.get("ticker_symbol") or "—",
                            "name": sec.get("name") or "Holding",
                            "qty": h.get("quantity") or 0,
                            "price": h.get("institution_price") or 0,
                            "value": val,
                            "cost": cost,
                        }
                    )
                investments_all.append(
                    {
                        "account_id": aid,
                        "item_id": item_id,
                        "institution": inst_name,
                        "name": name,
                        "subtype": acct.get("subtype") or "investment",
                        "last4": mask,
                        "balance": round(bal or 0, 2),
                        "holdings": acct_holdings,
                    }
                )

        # Sync transactions (Plaid reports outflows positive, inflows negative -> negate)
        try:
            tx_res = P.sync_transactions(token, item.get("cursor", ""))
            for pt in (tx_res.get("added") or []) + (tx_res.get("modified") or []):
                tid = pt["transaction_id"]
                amt = round(-float(pt["amount"]), 2)
                desc = (pt.get("name") or pt.get("merchant_name") or "Transaction").strip()
                prev = by_tid.get(tid)
                if prev and prev.get("user_cat"):
                    cat = prev["category"]
                    ucat = True
                else:
                    cat = (
                        C.categorize(desc)
                        or C.categorize(pt.get("merchant_name") or "")
                        or map_plaid_pfc(pt.get("personal_finance_category") or {})
                    )
                    ucat = False
                if tid not in by_tid:
                    tx_added_count += 1
                by_tid[tid] = {
                    "date": pt["date"],
                    "description": desc,
                    "amount": amt,
                    "category": cat,
                    "plaid_tx_id": tid,
                    "plaid_item_id": item_id,
                    "account": acct_labels.get(pt.get("account_id"), inst_name),
                    "pending": bool(pt.get("pending")),
                    "user_cat": ucat,
                }
            for rem in tx_res.get("removed") or []:
                by_tid.pop(rem.get("transaction_id"), None)
            if tx_res.get("next_cursor"):
                item["cursor"] = tx_res["next_cursor"]
        except P.PlaidError as e:
            errors.append(f"{inst_name} transactions: {e}")

        item["needs_reauth"] = False
        item["error"] = ""
        item["last_synced"] = now_str
        synced += 1

    _write(_plaid_items_file(), items, restrict=True)
    _write(_accounts_file(), accts)
    _write(_plaid_overview_file(), {
        "depository": depository_all,
        "investments": investments_all,
        "overrides": acct_overrides,
        "hidden": acct_hidden,
        "hidden_snaps": acct_hidden_snaps,
    })

    all_plaid_txs = sorted(legacy_txs + list(by_tid.values()), key=lambda t: t["date"])
    if all_plaid_txs or os.path.exists(plaid_path):
        plaid_sess["txs"] = all_plaid_txs
        SESSIONS["plaid"] = plaid_sess
        save("plaid")

    return {"synced": synced, "errors": errors, "tx_added": tx_added_count}


@app.post("/plaid/link-token")
def plaid_link_token():
    data = request.get_json(silent=True) or {}
    mode = data.get("mode") or "all"
    item_id = data.get("item_id") or ""
    access_token = None
    if item_id:
        items = _read(_plaid_items_file(), [])
        item = next((x for x in items if x["item_id"] == item_id), None)
        if not item:
            return jsonify({"error": "Connected institution not found."}), 404
        access_token = security.decrypt_str(item.get("access_token_enc", ""))
        if not access_token:
            return jsonify({"error": "Could not decrypt saved token for this bank."}), 400
    try:
        tok = P.create_link_token(session["user"], mode=mode, access_token=access_token)
        return jsonify({"link_token": tok})
    except P.PlaidError as e:
        return jsonify({"error": str(e)}), 400


@app.post("/plaid/exchange")
def plaid_exchange():
    data = request.get_json(silent=True) or {}
    item_id = data.get("item_id") or ""
    if item_id:
        # Update Mode completed: clear reauth flag and re-sync in place
        items = _read(_plaid_items_file(), [])
        item = next((x for x in items if x["item_id"] == item_id), None)
        if not item:
            return jsonify({"error": "Connected institution not found."}), 404
        item["needs_reauth"] = False
        item["error"] = ""
        _write(_plaid_items_file(), items, restrict=True)
        res = sync_plaid_items(only_item_id=item_id)
        flash(f"Reconnected {item.get('institution', 'bank')} and refreshed data.")
        for e in res["errors"]:
            flash(e)
        return jsonify({"ok": True, "item_id": item_id})

    public_token = data.get("public_token") or ""
    if not public_token:
        return jsonify({"error": "Missing public_token"}), 400
    try:
        exch = P.exchange_public_token(public_token)
    except P.PlaidError as e:
        return jsonify({"error": str(e)}), 400

    inst = data.get("institution") or {}
    inst_name = inst.get("name") or P.get_institution_name(inst.get("institution_id") or "")
    new_item_id = exch["item_id"]
    items = _read(_plaid_items_file(), [])
    items = [x for x in items if x["item_id"] != new_item_id]
    items.append(
        {
            "item_id": new_item_id,
            "institution": inst_name,
            "institution_id": inst.get("institution_id") or "",
            "access_token_enc": security.encrypt_str(exch["access_token"]),
            "cursor": "",
            "last_synced": "",
            "needs_reauth": False,
            "error": "",
        }
    )
    _write(_plaid_items_file(), items, restrict=True)
    res = sync_plaid_items(only_item_id=new_item_id)
    flash(f"Connected {inst_name} ({res['tx_added']} transactions synced).")
    for e in res["errors"]:
        flash(e)
    return jsonify({"ok": True, "item_id": new_item_id})


@app.post("/plaid/refresh")
def plaid_refresh():
    data = request.get_json(silent=True) or {}
    item_id = request.form.get("item_id") or data.get("item_id") or None
    res = sync_plaid_items(only_item_id=item_id)
    flash(f"Refreshed {res['synced']} connected bank(s) ({res['tx_added']} new transactions).")
    for e in res["errors"]:
        flash(e)
    return redirect(request.referrer or url_for("debt"))


@app.post("/plaid/disconnect/<item_id>")
def plaid_disconnect(item_id):
    items = _read(_plaid_items_file(), [])
    target = next((x for x in items if x["item_id"] == item_id), None)
    if target:
        tok = security.decrypt_str(target.get("access_token_enc", ""))
        if tok:
            try:
                P.remove_item(tok)
            except P.PlaidError:
                pass
        items = [x for x in items if x["item_id"] != item_id]
        _write(_plaid_items_file(), items, restrict=True)

        accts = [a for a in _read(_accounts_file(), []) if a.get("plaid_item_id") != item_id]
        _write(_accounts_file(), accts)

        overview = _read(_plaid_overview_file(), {"depository": [], "investments": []})
        overview["depository"] = [
            d for d in (overview.get("depository") or []) if d.get("item_id") != item_id
        ]
        overview["investments"] = [
            v for v in (overview.get("investments") or []) if v.get("item_id") != item_id
        ]
        _write(_plaid_overview_file(), overview)

        plaid_path = os.path.join(_sess_dir(), "plaid.json")
        if os.path.exists(plaid_path):
            plaid_sess = _read(plaid_path, {"name": "Live Plaid Transactions", "txs": [], "info": {}})
            plaid_sess["txs"] = [
                t for t in (plaid_sess.get("txs") or []) if t.get("plaid_item_id") != item_id
            ]
            SESSIONS["plaid"] = plaid_sess
            save("plaid")

        flash(f"Disconnected {target.get('institution', 'bank')} and removed its synced data.")
    return redirect(request.referrer or url_for("debt"))


@app.get("/plaid/oauth")
def plaid_oauth():
    return render_template("plaid_oauth.html")


_DEPOSITORY_TYPES = ["checking", "savings", "money market", "cd", "hsa", "other"]


def _norm_depository(depository, overrides, hidden):
    out = []
    for d in depository:
        aid = d.get("account_id") or ""
        if aid and aid in hidden:
            continue
        item = dict(d)
        ov = overrides.get(aid) or {}
        if ov.get("institution"):
            item["institution"] = ov["institution"]
        if ov.get("name"):
            item["name"] = ov["name"]
        if ov.get("subtype"):
            item["subtype"] = ov["subtype"]
        elif (item.get("subtype") or "").strip().lower() == "cash management":
            item["subtype"] = "savings"
        if "last4" in ov:
            item["last4"] = ov["last4"]
        out.append(item)
    return out


@app.route("/accounts")
def accounts():
    overview = _read(_plaid_overview_file(), {"depository": [], "investments": [], "overrides": {}, "hidden": [], "hidden_snaps": {}})
    overrides = overview.get("overrides") or {}
    hidden = set(overview.get("hidden") or [])
    hidden_snaps = overview.get("hidden_snaps") or {}
    depository = _norm_depository(overview.get("depository") or [], overrides, hidden)
    investments = overview.get("investments") or []
    accts = _read(_accounts_file(), [])
    paid, _ = match_payments(accts)
    debt_total = 0.0
    for a in accts:
        if a.get("source") == "plaid":
            debt_total += float(a.get("balance") or 0)
        else:
            ps = [t for t in paid[a["id"]] if t["date"] > (a.get("as_of") or "")]
            debt_total += float(a.get("balance") or 0) - sum(-t["amount"] for t in ps)
    cash_total = sum(float(d.get("current") or 0) for d in depository)
    inv_total = sum(float(v.get("balance") or 0) for v in investments)
    net_worth = cash_total + inv_total - debt_total
    hidden_list = [{"account_id": aid, "label": (hidden_snaps.get(aid) or {}).get("name") or aid} for aid in sorted(hidden)]
    return render_template(
        "accounts.html",
        depository=depository,
        investments=investments,
        cash_total=round(cash_total, 2),
        inv_total=round(inv_total, 2),
        debt_total=round(debt_total, 2),
        net_worth=round(net_worth, 2),
        plaid_creds=security.get_plaid_creds() if _plaid_enabled() else {},
        plaid_items=_read(_plaid_items_file(), []) if _plaid_enabled() else [],
        dep_types=_DEPOSITORY_TYPES,
        hidden_accounts=hidden_list,
    )


@app.post("/accounts/add")
def accounts_add():
    overview = _read(_plaid_overview_file(), {"depository": [], "investments": [], "overrides": {}, "hidden": [], "hidden_snaps": {}})
    depository = list(overview.get("depository") or [])
    inst = (request.form.get("institution") or "").strip()[:60] or "Bank"
    name = (request.form.get("name") or "").strip()[:60]
    if not name:
        flash("Account name is required.")
        return redirect(url_for("accounts"))
    sub = (request.form.get("subtype") or "savings").strip().lower()
    if sub == "cash management":
        sub = "savings"
    last4 = (request.form.get("last4") or "").strip()[:4]
    try:
        cur = round(float(request.form.get("current") or 0), 2)
    except ValueError:
        cur = 0.0
    raw_avail = (request.form.get("available") or "").strip()
    try:
        avail = round(float(raw_avail), 2) if raw_avail != "" else cur
    except ValueError:
        avail = cur
    depository.append({
        "account_id": "manual_" + uuid.uuid4().hex[:8],
        "item_id": "manual",
        "institution": inst,
        "name": name,
        "subtype": sub,
        "last4": last4,
        "current": cur,
        "available": avail,
        "manual": True,
    })
    overview["depository"] = depository
    _write(_plaid_overview_file(), overview)
    flash(f"Added account {name}.")
    return redirect(url_for("accounts"))


@app.post("/accounts/edit")
def accounts_edit():
    overview = _read(_plaid_overview_file(), {"depository": [], "investments": [], "overrides": {}, "hidden": [], "hidden_snaps": {}})
    aid = (request.form.get("account_id") or "").strip()
    depository = list(overview.get("depository") or [])
    overrides = dict(overview.get("overrides") or {})
    for d in depository:
        if d.get("account_id") == aid:
            inst = (request.form.get("institution") or d.get("institution") or "").strip()[:60]
            name = (request.form.get("name") or d.get("name") or "").strip()[:60]
            sub = (request.form.get("subtype") or d.get("subtype") or "savings").strip().lower()
            if sub == "cash management":
                sub = "savings"
            last4 = (request.form.get("last4") or "").strip()[:4]
            try:
                cur = round(float(request.form.get("current") or d.get("current") or 0), 2)
            except ValueError:
                cur = float(d.get("current") or 0)
            raw_avail = (request.form.get("available") or "").strip()
            try:
                avail = round(float(raw_avail), 2) if raw_avail != "" else None
            except ValueError:
                avail = d.get("available")
            d.update({"institution": inst, "name": name, "subtype": sub, "last4": last4, "current": cur, "available": avail})
            if not d.get("manual"):
                overrides[aid] = {"institution": inst, "name": name, "subtype": sub, "last4": last4}
            break
    overview["depository"] = depository
    overview["overrides"] = overrides
    _write(_plaid_overview_file(), overview)
    flash("Account updated.")
    return redirect(url_for("accounts"))


@app.post("/accounts/delete")
def accounts_delete():
    overview = _read(_plaid_overview_file(), {"depository": [], "investments": [], "overrides": {}, "hidden": [], "hidden_snaps": {}})
    aid = (request.form.get("account_id") or "").strip()
    depository = list(overview.get("depository") or [])
    hidden = list(overview.get("hidden") or [])
    hidden_snaps = dict(overview.get("hidden_snaps") or {})
    kept = []
    for d in depository:
        if d.get("account_id") == aid:
            if not d.get("manual") and aid and aid not in hidden:
                hidden.append(aid)
                hidden_snaps[aid] = d
            continue
        kept.append(d)
    overview["depository"] = kept
    overview["hidden"] = hidden
    overview["hidden_snaps"] = hidden_snaps
    _write(_plaid_overview_file(), overview)
    flash("Account removed.")
    return redirect(url_for("accounts"))


@app.post("/accounts/restore")
def accounts_restore():
    overview = _read(_plaid_overview_file(), {"depository": [], "investments": [], "overrides": {}, "hidden": [], "hidden_snaps": {}})
    aid = (request.form.get("account_id") or "").strip()
    hidden = [x for x in (overview.get("hidden") or []) if x != aid]
    hidden_snaps = dict(overview.get("hidden_snaps") or {})
    depository = list(overview.get("depository") or [])
    snap = hidden_snaps.pop(aid, None)
    if snap and not any(d.get("account_id") == aid for d in depository):
        depository.append(snap)
    overview["depository"] = depository
    overview["hidden"] = hidden
    overview["hidden_snaps"] = hidden_snaps
    _write(_plaid_overview_file(), overview)
    return redirect(url_for("accounts"))


# ---------- Debt & payment matching ----------

ISSUER = {"Southwest": "Chase", "Amazon Prime Visa": "Chase"}  # co-branded cards -> issuing bank
DIRECT = {
    "Southwest": ["southwest"],
    "Amazon Prime Visa": ["prime visa", "amazon prime", "amzn prime"],
}
ISSUER_KW = {
    "Chase": ["chase"],
    "Bank of America": ["bank of america", "bk of amer", "bofa", "bankamerica"],
    "SoFi": ["sofi credit", "sofi card", "sofi cc"],
    "Citi": ["citi card", "citibank", "citi autopay", " citi "],
    "Capital One": ["capital one", "capitalone"],
    "Discover": ["discover"],
    "American Express": ["american express", "amex"],
    "Wells Fargo": ["wells fargo"],
    "Barclays": ["barclay"],
    "Apple Card": ["apple card"],
    "Synchrony": ["synchrony"],
}
PAYWORDS = ("payment", "pmt", "autopay", "epay", "crd", "credit", "card", "online", "ach")


def all_debits():
    """Every outgoing transaction across saved uploads, de-duplicated."""
    out = []
    per = []
    sdir = _sess_dir()
    if os.path.isdir(sdir):
        for fn in os.listdir(sdir):
            if fn.endswith(".json"):
                per.append(_read(os.path.join(sdir, fn), {}).get("txs", []))
    mx = Counter()
    for txs in per:  # same transaction in overlapping uploads counts once
        c = Counter((t["date"], t["description"], round(t["amount"], 2)) for t in txs)
        for k, n in c.items():
            mx[k] = max(mx[k], n)
    for k, n in mx.items():
        if k[2] < 0:
            out += [{"date": k[0], "description": k[1], "amount": k[2]}] * n
    return out


def payment_hit(desc):
    text = " " + C.clean(desc) + " "
    if not any(w in text for w in PAYWORDS):
        return None
    for prov, kws in DIRECT.items():
        if any(k in text for k in kws):
            return ("direct", prov)
    for iss, kws in ISSUER_KW.items():
        if any(k in text for k in kws):
            return ("issuer", iss)
    return None


def match_payments(accts):
    pmap = _read(_paymap_file(), {})
    ids = {a["id"]: a for a in accts}
    paid = {a["id"]: [] for a in accts}
    pending = {}
    for t in all_debits():
        hit = payment_hit(t["description"])
        if not hit:
            continue
        key = C.clean(t["description"])
        m = pmap.get(key)
        if m == "none":
            continue
        if m in ids:
            acct = m
        else:
            kind, name = hit
            cands = [
                a["id"]
                for a in accts
                if (
                    a["provider"] == name
                    if kind == "direct"
                    else ISSUER.get(a["provider"], a["provider"]) == name
                )
            ]
            if len(cands) == 1:
                acct = cands[0]
            else:
                if cands and all(ids[cid].get("source") == "plaid" for cid in cands):
                    continue
                e = pending.setdefault(
                    key,
                    {
                        "key": key,
                        "desc": t["description"],
                        "n": 0,
                        "total": 0,
                        "cands": cands,
                        "hint": name,
                    },
                )
                e["n"] += 1
                e["total"] += -t["amount"]
                continue
        paid[acct].append(t)
    return paid, list(pending.values())


def _debt_context() -> dict:
    accts = sorted(_read(_accounts_file(), []), key=lambda x: -(x.get("balance") or 0))
    paid, pending = match_payments(accts)
    for a in accts:
        if a.get("source") == "plaid":
            a["paid"] = 0
            a["npaid"] = 0
            a["est"] = round(a.get("balance") or 0, 2)
        else:
            ps = [t for t in paid[a["id"]] if t["date"] > (a.get("as_of") or "")]
            a["paid"] = round(sum(-t["amount"] for t in ps), 2)
            a["npaid"] = len(ps)
            a["est"] = round((a.get("balance") or 0) - a["paid"], 2)
    total = round(sum(x["est"] for x in accts), 2)
    lim = round(sum(x["limit"] for x in accts if x.get("limit") and x.get("acct_type", "credit") == "credit"), 2)
    lim_bal = sum(x["est"] for x in accts if x.get("limit") and x.get("acct_type", "credit") == "credit")
    return {
        "accts": accts,
        "total": total,
        "limit": lim,
        "pending": pending,
        "util": round(lim_bal / lim * 100, 1) if lim else None,
        "min_total": round(sum(x.get("min_payment") or 0 for x in accts), 2),
    }


@app.route("/debt")
def debt():
    ctx = _debt_context()
    return render_template(
        "debt.html",
        **ctx,
        plaid_creds=security.get_plaid_creds() if _plaid_enabled() else {},
        plaid_items=_read(_plaid_items_file(), []) if _plaid_enabled() else [],
    )


@app.post("/debt/upload")
def debt_upload():
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not files:
        flash("Choose a statement PDF first.")
        return redirect(url_for("debt"))
    _, _, names, errors = ingest(files)
    cards = ingest.cards
    sync_cards(cards)
    got = {c["file"] for c in cards}
    for e in errors:
        flash(e)
    for n in names:
        if n not in got:
            flash(
                f"{n}: couldn't tell which card company this is (or find a balance). Add it by hand below."
            )
    return redirect(url_for("debt"))


@app.post("/debt/assign")
def debt_assign():
    pmap = _read(_paymap_file(), {})
    for k, v in request.form.items():
        if k.startswith("assign_") and v:
            pmap[k[7:]] = v
    _write(_paymap_file(), pmap)
    if _wants_json():
        return jsonify(ok=True, message="Payment matches saved.", **_debt_context())
    return redirect(url_for("debt"))


@app.post("/debt/save")
def debt_save():
    accts = _read(_accounts_file(), [])
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        act = payload.get("action") or "upsert"
        cid = (payload.get("id") or "").strip()
        msg = "Debt account saved."
        if act == "delete" and cid:
            accts = [a for a in accts if a["id"] != cid]
            msg = "Debt account deleted."
        else:
            card = payload.get("card") or payload
            prov = (card.get("provider") or "").strip()
            if cid:
                for a in accts:
                    if a["id"] == cid:
                        a["provider"] = prov or a["provider"]
                        a["last4"] = (card.get("last4") or "").strip()
                        for f in ("balance", "limit", "min_payment"):
                            v = str(card.get(f) if card.get(f) is not None else "").strip()
                            a[f] = _num(v) if v else None
                        a["due"] = (card.get("due") or "").strip()
                        a["apr"] = (card.get("apr") or "").strip()
                        a["as_of"] = (card.get("as_of") or a.get("as_of") or "").strip()
                        msg = f"Updated {a['provider']}."
                        break
            elif prov:
                accts.append(
                    {
                        "id": uuid.uuid4().hex[:8],
                        "provider": prov,
                        "last4": (card.get("last4") or "").strip(),
                        "balance": _num(str(card.get("balance") or "0")) or 0,
                        "limit": _num(str(card.get("limit") or "")),
                        "min_payment": _num(str(card.get("min_payment") or "")),
                        "due": (card.get("due") or "").strip(),
                        "apr": (card.get("apr") or "").strip(),
                        "as_of": (card.get("as_of") or "").strip() or date.today().isoformat(),
                        "source": "manual",
                        "manual": True,
                    }
                )
                msg = f"Added {prov}."
            else:
                return jsonify(ok=False, error="Provider name is required."), 400
        _write(_accounts_file(), accts)
        return jsonify(ok=True, message=msg, **_debt_context())

    keep = []
    for a in accts:
        k = a["id"]
        if request.form.get(f"del_{k}"):
            continue
        a["provider"] = request.form.get(f"provider_{k}", a["provider"]).strip() or a["provider"]
        a["last4"] = request.form.get(f"last4_{k}", "").strip()
        for f in ("balance", "limit", "min_payment"):
            v = request.form.get(f"{f}_{k}", "").strip()
            a[f] = _num(v) if v else None
        a["as_of"] = request.form.get(f"asof_{k}", a.get("as_of", "")).strip()
        a["due"] = request.form.get(f"due_{k}", "").strip()
        a["apr"] = request.form.get(f"apr_{k}", "").strip()
        keep.append(a)
    p = request.form.get("new_provider", "").strip()
    if p:
        keep.append(
            {
                "id": uuid.uuid4().hex[:8],
                "provider": p,
                "last4": request.form.get("new_last4", "").strip(),
                "balance": _num(request.form.get("new_balance")) or 0,
                "limit": _num(request.form.get("new_limit")),
                "min_payment": _num(request.form.get("new_min")),
                "due": "",
                "apr": "",
                "as_of": date.today().isoformat(),
                "source": "manual",
                "manual": True,
            }
        )
    _write(_accounts_file(), keep)
    if _wants_json():
        return jsonify(ok=True, message="Debt accounts saved.", **_debt_context())
    return redirect(url_for("debt"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
