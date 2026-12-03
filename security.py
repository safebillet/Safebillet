"""Sécurité : protection CSRF, connexion admin, en-têtes HTTP."""

from __future__ import annotations

import hmac
import secrets
import time
from functools import wraps

from flask import abort, current_app, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_setting, rate_limited, rate_peek, rate_reset, set_setting

LOGIN_LIMIT = 5            # essais autorisés
LOGIN_WINDOW = 15 * 60     # par tranche de 15 minutes et par adresse IP


# --- CSRF -----------------------------------------------------------------

def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def verify_csrf() -> None:
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("csrf", "")
        if not sent or not expected or not hmac.compare_digest(sent, expected):
            abort(400, description="csrf")


# --- connexion administrateur --------------------------------------------

def set_admin_password(db, password: str) -> None:
    set_setting(db, "admin_password_hash", generate_password_hash(password))


def admin_password_configured(db) -> bool:
    return bool(get_setting(db, "admin_password_hash") or current_app.config["ADMIN_PASSWORD"])


def check_admin_password(db, password: str) -> bool:
    stored = get_setting(db, "admin_password_hash")
    if stored:
        return check_password_hash(stored, password)
    env_password = current_app.config["ADMIN_PASSWORD"]
    if env_password:
        return hmac.compare_digest(env_password.encode(), password.encode())
    return False


def login_blocked(db) -> bool:
    return rate_peek(db, f"login:{request.remote_addr}", LOGIN_LIMIT, LOGIN_WINDOW, int(time.time()))


def login_failed(db) -> None:
    rate_limited(db, f"login:{request.remote_addr}", LOGIN_LIMIT, LOGIN_WINDOW, int(time.time()))


def login_succeeded(db) -> None:
    rate_reset(db, f"login:{request.remote_addr}")
    session.clear()
    session["admin_at"] = int(time.time())
    session.permanent = True
    csrf_token()


def is_admin() -> bool:
    at = session.get("admin_at")
    if not at:
        return False
    return time.time() - at < current_app.config["PERMANENT_SESSION_LIFETIME"]


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not is_admin():
            if request.path.startswith("/admin/api/"):
                return jsonify({"status": "unauthorized"}), 401
            return redirect(url_for("admin.login", next=request.path))
        return view(*args, **kwargs)
    return wrapper


def safe_next(target: str | None) -> str:
    """N'accepte qu'un chemin interne de l'admin pour la redirection après connexion."""
    if target and target.startswith("/admin") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("admin.dashboard")


# --- en-têtes HTTP --------------------------------------------------------

def add_security_headers(response):
    scan_page = request.endpoint == "admin.scan"
    script_src = "'self' https://cdnjs.cloudflare.com" if scan_page else "'self'"
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        f"script-src {script_src}; "
        "style-src 'self' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "
        "connect-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
    )
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    if current_app.config["SESSION_COOKIE_SECURE"]:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.path.startswith(("/admin", "/commande/", "/billet/")):
        response.headers["Cache-Control"] = "no-store"
    return response
