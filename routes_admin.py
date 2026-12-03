"""Espace organisateur : concerts, commandes, contrôle d'entrée, réglages."""

from __future__ import annotations

import csv
import io
import secrets
import sqlite3
from pathlib import Path

from flask import (Blueprint, Response, abort, current_app, flash, get_flashed_messages, jsonify,
                   redirect, render_template, request, session, url_for)
from PIL import Image, ImageOps

from . import notify, services
from .db import get_db, get_setting, set_setting, transaction
from .payments import visa_available
from .security import (admin_password_configured, admin_required, check_admin_password,
                       login_blocked, login_failed, login_succeeded, safe_next, set_admin_password)
from .util import (CURRENCIES, format_datetime, format_money, format_utc, normalize_phone,
                   now_utc, parse_price, parse_starts_at, slugify)

bp = Blueprint("admin", __name__, url_prefix="/admin")

MIN_PASSWORD = 10


# --- connexion ------------------------------------------------------------

@bp.route("/connexion", methods=["GET", "POST"])
def login():
    db = get_db()
    configured = admin_password_configured(db)
    error = None
    if request.method == "POST" and configured:
        if login_blocked(db):
            abort(429)
        if check_admin_password(db, request.form.get("password", "")):
            login_succeeded(db)
            return redirect(safe_next(request.args.get("next")))
        login_failed(db)
        error = "Mot de passe incorrect."
    return render_template("admin/login.html", configured=configured, error=error)


@bp.post("/deconnexion")
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


# --- tableau de bord ------------------------------------------------------

@bp.get("/")
@admin_required
def dashboard():
    db = get_db()
    services.expire_orders(db)
    events = db.execute("SELECT * FROM events ORDER BY starts_at DESC, id DESC").fetchall()
    rows = []
    for e in events:
        stats = services.event_stats(db, e["id"])
        awaiting = db.execute(
            "SELECT COUNT(*) AS n FROM orders WHERE event_id = ? AND status = 'pending' "
            "AND pay_submitted_at IS NOT NULL", (e["id"],)).fetchone()["n"]
        rows.append({"event": e, "stats": stats, "awaiting": awaiting})
    published = [r for r in rows if r["event"]["status"] == "published"]
    summary = {
        "published": len(published),
        "sold": sum(r["stats"]["sold"] for r in published),
        "left": sum(r["stats"]["capacity"] - r["stats"]["sold"] for r in published),
        "awaiting": sum(r["awaiting"] for r in rows),
    }
    return render_template("admin/dashboard.html", rows=rows, summary=summary)


# --- concerts -------------------------------------------------------------

def save_poster(storage) -> str:
    """Valide, réduit et ré-encode l'image envoyée. Retourne le nom du fichier enregistré."""
    data = storage.read()
    if not data:
        raise ValueError("Fichier vide.")
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > 40_000_000:
            raise ValueError("Image trop grande.")
        img.load()
    except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError("Ce fichier n'est pas une image valide (JPG ou PNG).") from None
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        img = background
    else:
        img = img.convert("RGB")
    img.thumbnail((1600, 1600))
    name = secrets.token_hex(12) + ".jpg"
    path = Path(current_app.config["UPLOAD_DIR"]) / name
    img.save(path, format="JPEG", quality=85, optimize=True)
    return name


def remove_poster(name: str | None) -> None:
    if not name:
        return
    path = Path(current_app.config["UPLOAD_DIR"]) / name
    if path.parent == Path(current_app.config["UPLOAD_DIR"]) and path.exists():
        try:
            path.unlink()
        except OSError:
            pass


def unique_slug(db, title: str, ignore_id: int | None = None) -> str:
    base = slugify(title)
    slug, n = base, 2
    while True:
        row = db.execute("SELECT id FROM events WHERE slug = ?", (slug,)).fetchone()
        if row is None or row["id"] == ignore_id:
            return slug
        slug = f"{base}-{n}"
        n += 1


def parse_event_form(form, existing_currency: str | None, locked_currency: bool):
    """Retourne (valeurs, catégories, erreurs)."""
    errors: dict[str, str] = {}
    values = {
        "title": (form.get("title") or "").strip(),
        "description": (form.get("description") or "").strip(),
        "city": (form.get("city") or "").strip(),
        "venue": (form.get("venue") or "").strip(),
        "date": (form.get("date") or "").strip(),
        "time": (form.get("time") or "").strip(),
        "currency": form.get("currency") or existing_currency or "GNF",
        "pay_om": 1 if form.get("pay_om") else 0,
        "pay_visa": 1 if form.get("pay_visa") else 0,
    }
    if not (2 <= len(values["title"]) <= 120):
        errors["title"] = "Indique le nom du concert (2 à 120 caractères)."
    if not (1 <= len(values["city"]) <= 80):
        errors["city"] = "Indique la ville."
    if len(values["venue"]) > 120:
        errors["venue"] = "Le nom du lieu est trop long."
    if len(values["description"]) > 4000:
        errors["description"] = "La description est trop longue (4 000 caractères maximum)."
    starts_at = parse_starts_at(values["date"], values["time"])
    if starts_at is None:
        errors["date"] = "Indique une date et une heure valides."
    values["starts_at"] = starts_at
    if values["currency"] not in CURRENCIES:
        errors["currency"] = "Devise invalide."
    if locked_currency and existing_currency and values["currency"] != existing_currency:
        errors["currency"] = "La devise ne peut plus changer : des commandes existent déjà."
        values["currency"] = existing_currency
    if not values["pay_om"] and not values["pay_visa"]:
        errors["pay"] = "Active au moins un mode de paiement."

    ids = form.getlist("cat_id")
    names = form.getlist("cat_name")
    prices = form.getlist("cat_price")
    caps = form.getlist("cat_capacity")
    cats = []
    for i in range(len(names)):
        name = names[i].strip()
        price_text = prices[i].strip() if i < len(prices) else ""
        cap_text = caps[i].strip() if i < len(caps) else ""
        if not name and not price_text and not cap_text:
            continue  # ligne vide
        entry = {"id": None, "name": name, "price": None, "capacity": None,
                 "price_text": price_text, "cap_text": cap_text, "error": None}
        if i < len(ids) and ids[i].isdigit():
            entry["id"] = int(ids[i])
        price = parse_price(price_text, values["currency"])
        try:
            capacity = int(cap_text)
        except ValueError:
            capacity = 0
        if not name or len(name) > 60:
            entry["error"] = "Nom de catégorie manquant ou trop long."
        elif price is None:
            entry["error"] = "Prix invalide."
        elif not (1 <= capacity <= 100000):
            entry["error"] = "Nombre de places invalide."
        entry["price"], entry["capacity"] = price, capacity
        cats.append(entry)
    if not cats:
        errors["cats"] = "Ajoute au moins une catégorie de billets."
    elif any(c["error"] for c in cats):
        errors["cats"] = "Corrige les catégories de billets signalées."
    if len(cats) > 8:
        errors["cats"] = "8 catégories au maximum."
    return values, cats, errors


def _event_form_context(event, cats, values, errors, locked):
    return dict(event=event, cats=cats, values=values, errors=errors, locked_currency=locked,
                visa_ok=visa_available(current_app.config))


@bp.route("/concerts/nouveau", methods=["GET", "POST"])
@admin_required
def event_new():
    db = get_db()
    visa_ok = visa_available(current_app.config)
    if request.method == "POST":
        values, cats, errors = parse_event_form(request.form, None, False)
        if not visa_ok:
            values["pay_visa"] = 0
            values["pay_om"] = 1
            errors.pop("pay", None)
        poster = request.files.get("poster")
        poster_name = None
        if not errors and poster and poster.filename:
            try:
                poster_name = save_poster(poster)
            except ValueError as exc:
                errors["poster"] = str(exc)
        if not errors:
            with transaction(db):
                cur = db.execute(
                    "INSERT INTO events(slug, title, description, city, venue, starts_at, currency, poster, "
                    "status, pay_om, pay_visa, created_at) VALUES(?,?,?,?,?,?,?,?, 'draft', ?,?,?)",
                    (unique_slug(db, values["title"]), values["title"], values["description"], values["city"],
                     values["venue"], values["starts_at"], values["currency"], poster_name,
                     values["pay_om"], values["pay_visa"], now_utc()))
                for pos, c in enumerate(cats):
                    db.execute("INSERT INTO categories(event_id, name, price, capacity, position) VALUES(?,?,?,?,?)",
                               (cur.lastrowid, c["name"], c["price"], c["capacity"], pos))
            flash("Concert enregistré en brouillon. Vérifie la page puis publie-le.", "ok")
            return redirect(url_for("admin.dashboard"))
        cats = cats or [{"id": None, "name": "", "price_text": "", "cap_text": "", "error": None}]
        return render_template("admin/event_form.html", **_event_form_context(None, cats, values, errors, False))
    values = {"title": "", "description": "", "city": "", "venue": "", "date": "", "time": "20:00",
              "currency": "GNF", "pay_om": 1, "pay_visa": 0}
    cats = [{"id": None, "name": "Standard", "price_text": "", "cap_text": "", "error": None}]
    return render_template("admin/event_form.html", **_event_form_context(None, cats, values, {}, False))


def _event_or_404(event_id: int):
    event = services.get_event(get_db(), event_id)
    if event is None:
        abort(404)
    return event


@bp.route("/concerts/<int:event_id>/modifier", methods=["GET", "POST"])
@admin_required
def event_edit(event_id):
    db = get_db()
    event = _event_or_404(event_id)
    locked = db.execute("SELECT 1 FROM orders WHERE event_id = ? LIMIT 1", (event_id,)).fetchone() is not None
    visa_ok = visa_available(current_app.config)
    existing = services.categories_with_availability(db, event_id)
    by_id = {c["id"]: c for c in existing}

    if request.method == "POST":
        values, cats, errors = parse_event_form(request.form, event["currency"], locked)
        if not visa_ok:
            values["pay_visa"] = 0
            if not values["pay_om"]:
                values["pay_om"] = 1
            errors.pop("pay", None)
        for c in cats:
            if c["id"] is not None and c["id"] not in by_id:
                c["id"] = None  # identifiant inconnu : traitée comme une nouvelle catégorie
            if c["id"] is not None and c["capacity"] and c["capacity"] < by_id[c["id"]]["sold"] + by_id[c["id"]]["reserved"]:
                c["error"] = f"Au moins {by_id[c['id']]['sold'] + by_id[c['id']]['reserved']} places (déjà vendues ou réservées)."
                errors["cats"] = "Corrige les catégories de billets signalées."
        kept_ids = {c["id"] for c in cats if c["id"] is not None}
        for cid, old in by_id.items():
            if cid not in kept_ids and (old["sold"] or old["reserved"] or db.execute(
                    "SELECT 1 FROM order_items WHERE category_id = ? LIMIT 1", (cid,)).fetchone()):
                errors["cats"] = f"La catégorie « {old['name']} » a déjà des commandes : modifie-la au lieu de la supprimer."
        poster = request.files.get("poster")
        new_poster = None
        if not errors and poster and poster.filename:
            try:
                new_poster = save_poster(poster)
            except ValueError as exc:
                errors["poster"] = str(exc)
        if not errors:
            old_poster = event["poster"]
            remove_old = bool(new_poster) or bool(request.form.get("remove_poster"))
            poster_value = new_poster or (None if request.form.get("remove_poster") else old_poster)
            with transaction(db):
                slug = event["slug"]
                db.execute(
                    "UPDATE events SET title=?, description=?, city=?, venue=?, starts_at=?, currency=?, poster=?, "
                    "pay_om=?, pay_visa=? WHERE id=?",
                    (values["title"], values["description"], values["city"], values["venue"], values["starts_at"],
                     values["currency"], poster_value, values["pay_om"], values["pay_visa"], event_id))
                for cid in set(by_id) - kept_ids:
                    db.execute("DELETE FROM categories WHERE id = ?", (cid,))
                for pos, c in enumerate(cats):
                    if c["id"] is None:
                        db.execute("INSERT INTO categories(event_id, name, price, capacity, position) VALUES(?,?,?,?,?)",
                                   (event_id, c["name"], c["price"], c["capacity"], pos))
                    else:
                        db.execute("UPDATE categories SET name=?, price=?, capacity=?, position=? WHERE id=? AND event_id=?",
                                   (c["name"], c["price"], c["capacity"], pos, c["id"], event_id))
            if remove_old and old_poster and old_poster != poster_value:
                remove_poster(old_poster)
            flash("Modifications enregistrées. Le prix ne change pas pour les commandes déjà passées.", "ok")
            return redirect(url_for("admin.dashboard"))
        for c in cats:
            c.setdefault("price_text", c.get("price_text", ""))
        return render_template("admin/event_form.html", **_event_form_context(event, cats, values, errors, locked))

    date_part, _, time_part = event["starts_at"].partition("T")
    values = {"title": event["title"], "description": event["description"], "city": event["city"],
              "venue": event["venue"], "date": date_part, "time": time_part, "currency": event["currency"],
              "pay_om": event["pay_om"], "pay_visa": event["pay_visa"]}
    from .util import price_to_input
    cats = [{"id": c["id"], "name": c["name"], "price_text": price_to_input(c["price"], event["currency"]),
             "cap_text": str(c["capacity"]), "error": None} for c in existing]
    return render_template("admin/event_form.html", **_event_form_context(event, cats, values, {}, locked))


@bp.post("/concerts/<int:event_id>/statut")
@admin_required
def event_status(event_id):
    db = get_db()
    event = _event_or_404(event_id)
    target = request.form.get("status")
    if target not in ("draft", "published", "closed"):
        abort(400)
    if target == "published":
        if not db.execute("SELECT 1 FROM categories WHERE event_id = ?", (event_id,)).fetchone():
            flash("Ajoute au moins une catégorie de billets avant de publier.", "error")
            return redirect(url_for("admin.dashboard"))
    db.execute("UPDATE events SET status = ? WHERE id = ?", (target, event_id))
    labels = {"published": "publié", "draft": "repassé en brouillon", "closed": "fermé à la vente"}
    flash(f"« {event['title']} » : {labels[target]}.", "ok")
    return redirect(url_for("admin.dashboard"))


@bp.post("/concerts/<int:event_id>/supprimer")
@admin_required
def event_delete(event_id):
    db = get_db()
    event = _event_or_404(event_id)
    if db.execute("SELECT 1 FROM orders WHERE event_id = ? LIMIT 1", (event_id,)).fetchone():
        flash("Ce concert a des commandes : ferme-le à la vente au lieu de le supprimer.", "error")
        return redirect(url_for("admin.dashboard"))
    with transaction(db):
        db.execute("DELETE FROM events WHERE id = ?", (event_id,))
    remove_poster(event["poster"])
    flash(f"« {event['title']} » supprimé.", "ok")
    return redirect(url_for("admin.dashboard"))


# --- commandes ------------------------------------------------------------

@bp.get("/concerts/<int:event_id>/commandes")
@admin_required
def orders(event_id):
    db = get_db()
    services.expire_orders(db)
    event = _event_or_404(event_id)
    flt = request.args.get("filtre", "a-verifier")
    where, params = "o.event_id = ?", [event_id]
    if flt == "a-verifier":
        where += " AND o.status = 'pending'"
    elif flt == "payees":
        where += " AND o.status = 'paid'"
    elif flt == "autres":
        where += " AND o.status IN ('rejected','expired')"
    else:
        flt = "toutes"
    rows = db.execute(
        f"SELECT o.* FROM orders o WHERE {where} "
        "ORDER BY (o.pay_submitted_at IS NULL), o.created_at DESC LIMIT 500", params).fetchall()
    items = []
    for o in rows:
        lines = services.order_lines(db, o["id"])
        items.append({
            "order": o,
            "lines": lines,
            "count": sum(line["qty"] for line in lines),
            "wa": notify.whatsapp_link(current_app.config, o, event) if o["status"] == "paid" else None,
        })
    counts = {r["status"]: r["n"] for r in db.execute(
        "SELECT status, COUNT(*) AS n FROM orders WHERE event_id = ? GROUP BY status", (event_id,))}
    return render_template("admin/orders.html", event=event, items=items, flt=flt, counts=counts,
                           smtp_ok=notify.smtp_configured(current_app.config))


def _order_for_event(event_id: int, order_id: int):
    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE id = ? AND event_id = ?", (order_id, event_id)).fetchone()
    if order is None:
        abort(404)
    return order


@bp.post("/concerts/<int:event_id>/commandes/<int:order_id>/confirmer")
@admin_required
def order_confirm(event_id, order_id):
    db = get_db()
    event = _event_or_404(event_id)
    order = _order_for_event(event_id, order_id)
    first_time = order["status"] != "paid"
    try:
        tickets = services.confirm_order(db, order_id)
    except services.OrderError as exc:
        messages = {
            "sold_out_since": "Impossible : le délai est dépassé et les places ont été vendues entre-temps.",
            "rejected": "Cette commande a été refusée. Elle ne peut plus être confirmée.",
        }
        flash(messages.get(exc.code, "Impossible de confirmer cette commande."), "error")
        return redirect(url_for("admin.orders", event_id=event_id))
    order = _order_for_event(event_id, order_id)
    if first_time:
        sent, message = notify.send_tickets_email(current_app.config, order, event, tickets)
        if sent:
            db.execute("UPDATE orders SET email_sent_at = ? WHERE id = ?", (now_utc(), order_id))
        flash(f"Commande {order['ref']} confirmée, {len(tickets)} billet(s) créé(s). {message}", "ok" if sent else "warn")
    else:
        flash(f"Commande {order['ref']} déjà confirmée.", "ok")
    return redirect(url_for("admin.orders", event_id=event_id, filtre="payees"))


@bp.post("/concerts/<int:event_id>/commandes/<int:order_id>/refuser")
@admin_required
def order_reject(event_id, order_id):
    order = _order_for_event(event_id, order_id)
    if services.reject_order(get_db(), order_id):
        flash(f"Commande {order['ref']} refusée. Les places sont libérées.", "ok")
    else:
        flash("Cette commande ne peut plus être refusée.", "error")
    return redirect(url_for("admin.orders", event_id=event_id))


@bp.post("/concerts/<int:event_id>/commandes/<int:order_id>/renvoyer")
@admin_required
def order_resend(event_id, order_id):
    db = get_db()
    event = _event_or_404(event_id)
    order = _order_for_event(event_id, order_id)
    if order["status"] != "paid":
        abort(400)
    sent, message = notify.send_tickets_email(current_app.config, order, event, services.order_tickets(db, order_id))
    if sent:
        db.execute("UPDATE orders SET email_sent_at = ? WHERE id = ?", (now_utc(), order_id))
    flash(message, "ok" if sent else "warn")
    return redirect(url_for("admin.orders", event_id=event_id, filtre="payees"))


@bp.route("/concerts/<int:event_id>/vente-directe", methods=["GET", "POST"])
@admin_required
def direct_sale(event_id):
    """Vente en main propre (espèces ou Orange Money reçu sur place) : billets créés tout de suite."""
    db = get_db()
    services.expire_orders(db)
    event = _event_or_404(event_id)
    cats = services.categories_with_availability(db, event_id)
    errors: dict[str, str] = {}
    if request.method == "POST":
        quantities = {}
        for c in cats:
            try:
                quantities[c["id"]] = max(0, min(int(request.form.get(f"qty_{c['id']}") or 0), 200))
            except ValueError:
                quantities[c["id"]] = 0
        name = (request.form.get("name") or "").strip() or "Vente sur place"
        phone = normalize_phone(request.form.get("phone") or "") or ""
        email = (request.form.get("email") or "").strip()
        try:
            order = services.create_order(
                db, event_id, quantities, {"name": name[:100], "email": email, "phone": phone},
                "om", "fr", 1, 200)
            tickets = services.confirm_order(db, order["id"])
        except services.OrderError as exc:
            errors["form"] = {"sold_out": "Pas assez de places dans une catégorie.",
                              "no_ticket": "Choisis au moins un billet."}.get(exc.code, "Vente impossible.")
        else:
            db.execute("UPDATE orders SET pay_reference = 'vente directe', pay_submitted_at = ? WHERE id = ?",
                       (now_utc(), order["id"]))
            flash(f"Vente enregistrée : {len(tickets)} billet(s). Montre ou envoie la page de commande au client.", "ok")
            return redirect(url_for("admin.orders", event_id=event_id, filtre="payees"))
    return render_template("admin/direct_sale.html", event=event, cats=cats, errors=errors)


@bp.get("/concerts/<int:event_id>/export.csv")
@admin_required
def export_csv(event_id):
    db = get_db()
    event = _event_or_404(event_id)
    rows = db.execute(
        """
        SELECT t.serial, t.code, c.name AS category, o.buyer_name, o.buyer_email, o.buyer_phone,
               o.ref, t.created_at, t.used_at
          FROM tickets t JOIN orders o ON o.id = t.order_id JOIN categories c ON c.id = t.category_id
         WHERE t.event_id = ? ORDER BY t.serial
        """, (event_id,)).fetchall()

    def safe(value) -> str:
        text = "" if value is None else str(value)
        return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["N°", "Code", "Catégorie", "Nom", "E-mail", "Téléphone", "Commande", "Créé le (UTC)", "Entré le (UTC)"])
    for r in rows:
        writer.writerow([r["serial"], r["code"], safe(r["category"]), safe(r["buyer_name"]), safe(r["buyer_email"]),
                         safe(r["buyer_phone"]), r["ref"], format_utc(r["created_at"]), format_utc(r["used_at"])])
    data = "﻿" + buf.getvalue()  # BOM : Excel lit bien les accents
    return Response(data, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="billets-{event["slug"]}.csv"'})


# --- contrôle d'entrée ----------------------------------------------------

@bp.get("/controle")
@admin_required
def scan():
    db = get_db()
    events = db.execute(
        "SELECT * FROM events WHERE status IN ('published','closed') ORDER BY starts_at, id").fetchall()
    try:
        selected = int(request.args.get("concert", ""))
    except ValueError:
        selected = events[0]["id"] if events else 0
    if events and selected not in {e["id"] for e in events}:
        selected = events[0]["id"]
    stats = services.event_stats(db, selected) if events else None
    return render_template("admin/scan.html", events=events, selected=selected, stats=stats)


@bp.post("/api/scan")
@admin_required
def api_scan():
    payload = request.get_json(silent=True) or {}
    code = str(payload.get("code", ""))[:80]
    try:
        event_id = int(payload.get("event_id"))
    except (TypeError, ValueError):
        return jsonify({"status": "error"}), 400
    db = get_db()
    result = services.scan_ticket(db, code, event_id)
    if result.get("used_at"):
        result["used_at"] = format_utc(result["used_at"])
    stats = services.event_stats(db, event_id)
    result["entered"] = stats["used"]
    result["sold"] = stats["sold"]
    return jsonify(result)


# --- réglages -------------------------------------------------------------

@bp.route("/reglages", methods=["GET", "POST"])
@admin_required
def settings():
    db = get_db()
    errors: dict[str, str] = {}
    if request.method == "POST":
        action = request.form.get("action")
        if action == "om":
            number = normalize_phone(request.form.get("om_number") or "")
            if number is None:
                errors["om_number"] = "Numéro invalide."
            else:
                set_setting(db, "om_number", number)
                flash("Numéro Orange Money enregistré.", "ok")
                return redirect(url_for("admin.settings"))
        elif action == "password":
            current, new, again = (request.form.get(k, "") for k in ("current", "new", "again"))
            if not check_admin_password(db, current):
                errors["current"] = "Mot de passe actuel incorrect."
            elif len(new) < MIN_PASSWORD:
                errors["new"] = f"Au moins {MIN_PASSWORD} caractères."
            elif new != again:
                errors["again"] = "Les deux mots de passe ne sont pas identiques."
            else:
                set_admin_password(db, new)
                flash("Mot de passe changé.", "ok")
                return redirect(url_for("admin.settings"))
    om = get_setting(db, "om_number") or current_app.config["ORANGE_MONEY_NUMBER"]
    return render_template("admin/settings.html", om_number=om, errors=errors,
                           smtp_ok=notify.smtp_configured(current_app.config),
                           base_url=current_app.config["BASE_URL"],
                           visa_ok=visa_available(current_app.config))
