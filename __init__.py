"""Safe Billet : billetterie de concerts avec billets à code QR."""

from __future__ import annotations

import os
from pathlib import Path

from flask import Flask, g, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db as database
from .config import env_int, load_config
from .security import add_security_headers, csrf_token, verify_csrf
from .util import (CURRENCIES, day_and_month, format_datetime, format_money,
                   format_utc, price_to_input)

SUPPORTED_LOCALES = ("fr", "en")


def create_app(test_config: dict | None = None) -> Flask:
    root = Path(__file__).resolve().parent.parent
    instance_path = Path(os.environ.get("INSTANCE_PATH", root / "instance"))
    app = Flask(__name__, instance_path=str(instance_path), static_folder="static", template_folder="templates")
    app.config.update(load_config(instance_path))
    if test_config:
        app.config.update(test_config)
        Path(app.config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)

    proxies = env_int("TRUSTED_PROXIES", 0)
    if proxies > 0:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies, x_host=proxies)

    database.init_db(app.config["DATABASE"])
    app.teardown_appcontext(database.close_db)

    # --- langue ---------------------------------------------------------
    @app.before_request
    def pick_locale():
        chosen = request.args.get("lang")
        if chosen in SUPPORTED_LOCALES:
            g.locale = chosen
            g.set_lang_cookie = True
            return
        cookie = request.cookies.get("lang")
        if cookie in SUPPORTED_LOCALES:
            g.locale = cookie
        else:
            g.locale = request.accept_languages.best_match(SUPPORTED_LOCALES) or "fr"

    app.before_request(verify_csrf)

    @app.after_request
    def finish(response):
        if getattr(g, "set_lang_cookie", False):
            response.set_cookie("lang", g.locale, max_age=60 * 60 * 24 * 365, samesite="Lax",
                                secure=app.config["SESSION_COOKIE_SECURE"])
        return add_security_headers(response)

    # --- modèles --------------------------------------------------------
    @app.context_processor
    def inject():
        locale = getattr(g, "locale", "fr")

        def tr(fr: str, en: str) -> str:
            return en if locale == "en" else fr

        return {
            "_": tr,
            "locale": locale,
            "csrf_token": csrf_token,
            "site_name": app.config["SITE_NAME"],
            "currencies": CURRENCIES,
        }

    @app.template_filter("money")
    def money_filter(amount, currency):
        return format_money(int(amount), currency, getattr(g, "locale", "fr"))

    @app.template_filter("when")
    def when_filter(starts_at):
        return format_datetime(starts_at, getattr(g, "locale", "fr"))

    @app.template_filter("daymonth")
    def daymonth_filter(starts_at):
        return day_and_month(starts_at, getattr(g, "locale", "fr"))

    @app.template_filter("utc")
    def utc_filter(value):
        return format_utc(value)

    @app.template_filter("priceinput")
    def priceinput_filter(amount, currency):
        return price_to_input(int(amount), currency)

    # --- pages ----------------------------------------------------------
    from .routes_admin import bp as admin_bp
    from .routes_public import bp as public_bp

    app.register_blueprint(public_bp)
    app.register_blueprint(admin_bp)

    def error_page(status: int, fr: str, en: str):
        return render_template("error.html", status=status, message_fr=fr, message_en=en), status

    @app.errorhandler(404)
    def not_found(_e):
        return error_page(404, "Cette page n'existe pas.", "This page does not exist.")

    @app.errorhandler(400)
    def bad_request(_e):
        return error_page(400, "La demande n'est pas valide. Recharge la page et réessaie.",
                          "The request is not valid. Reload the page and try again.")

    @app.errorhandler(413)
    def too_large(_e):
        return error_page(413, "Le fichier est trop volumineux (6 Mo maximum).",
                          "The file is too large (6 MB maximum).")

    @app.errorhandler(429)
    def too_many(_e):
        return error_page(429, "Trop d'essais. Attends un peu avant de réessayer.",
                          "Too many attempts. Please wait a moment and try again.")

    @app.errorhandler(500)
    def server_error(_e):
        return error_page(500, "Une erreur est survenue de notre côté. Réessaie dans un instant.",
                          "Something went wrong on our side. Please try again shortly.")

    return app
