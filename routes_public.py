"""Pages publiques : concerts, achat, suivi de commande, billets."""

from __future__ import annotations

import time

from flask import (Blueprint, Response, abort, current_app, g, redirect, render_template,
                   request, send_from_directory, url_for)

from . import services
from .db import get_db, get_setting, rate_limited
from .payments import visa_available
from .qr import encode_text
from .util import normalize_code, normalize_phone, valid_email

bp = Blueprint("public", __name__)

ORDER_LIMIT = 10          # commandes par heure et par adresse IP
ORDER_WINDOW = 3600

ORDER_ERRORS = {
    "unavailable": ("Ce concert n'est plus disponible à la vente.", "This concert is no longer on sale."),
    "invalid": ("Choix de billets invalide.", "Invalid ticket selection."),
    "sold_out": ("Il ne reste pas assez de places dans cette catégorie.", "Not enough seats left in this category."),
    "no_ticket": ("Choisis au moins un billet.", "Choose at least one ticket."),
    "too_many": ("Nombre de billets trop élevé pour une seule commande.", "Too many tickets for a single order."),
    "try_again": ("Une erreur est survenue, réessaie.", "Something went wrong, please try again."),
}


def _msg(pair) -> str:
    return pair[1] if g.locale == "en" else pair[0]


def om_number() -> str:
    return get_setting(get_db(), "om_number") or current_app.config["ORANGE_MONEY_NUMBER"]


def _event_or_404(slug: str):
    db = get_db()
    event = services.get_event_by_slug(db, slug)
    if event is None or event["status"] == "draft":
        abort(404)
    return event


@bp.get("/")
def index():
    db = get_db()
    services.expire_orders(db)
    cards = []
    for event in services.list_public_events(db):
        cards.append({
            "event": event,
            "from_price": services.min_price(db, event["id"]),
            "left": sum(c["left"] for c in services.categories_with_availability(db, event["id"])),
        })
    sample_qr = encode_text("SB-DEMO-0000-0000", "M").to_svg(border=2)
    return render_template("index.html", cards=cards, sample_qr=sample_qr)


@bp.get("/concert/<slug>")
def event_page(slug):
    db = get_db()
    services.expire_orders(db)
    event = _event_or_404(slug)
    cats = services.categories_with_availability(db, event["id"])
    return render_template(
        "event.html", event=event, cats=cats, form={}, errors={},
        visa_ok=visa_available(current_app.config),
        max_tickets=current_app.config["MAX_TICKETS_PER_ORDER"],
        on_sale=event["status"] == "published" and any(c["left"] > 0 for c in cats),
    )


@bp.post("/concert/<slug>/commander")
def place_order(slug):
    db = get_db()
    services.expire_orders(db)
    event = _event_or_404(slug)
    cats = services.categories_with_availability(db, event["id"])
    max_tickets = current_app.config["MAX_TICKETS_PER_ORDER"]
    form = request.form
    errors: dict[str, str] = {}

    def fail(status=200):
        return render_template(
            "event.html", event=event, cats=cats, form=form, errors=errors,
            visa_ok=visa_available(current_app.config), max_tickets=max_tickets,
            on_sale=event["status"] == "published" and any(c["left"] > 0 for c in cats),
        ), status

    if form.get("website"):  # champ piège : seul un robot le remplit
        abort(400)
    if event["status"] != "published":
        errors["form"] = _msg(ORDER_ERRORS["unavailable"])
        return fail()

    quantities: dict[int, int] = {}
    for cat in cats:
        raw = (form.get(f"qty_{cat['id']}") or "0").strip()
        try:
            qty = int(raw)
        except ValueError:
            qty = 0
        quantities[cat["id"]] = max(0, min(qty, 99))
    if sum(quantities.values()) == 0:
        errors["qty"] = _msg(ORDER_ERRORS["no_ticket"])
    elif sum(quantities.values()) > max_tickets:
        errors["qty"] = _msg(ORDER_ERRORS["too_many"]).rstrip(".") + f" ({max_tickets} max)."

    name = (form.get("name") or "").strip()
    email = (form.get("email") or "").strip()
    phone_raw = (form.get("phone") or "").strip()
    phone = normalize_phone(phone_raw)
    if len(name) < 2 or len(name) > 100:
        errors["name"] = "Indique ton nom." if g.locale == "fr" else "Enter your name."
    if email and not valid_email(email):
        errors["email"] = "Adresse e-mail invalide." if g.locale == "fr" else "Invalid e-mail address."
    if phone is None:
        errors["phone"] = ("Indique un numéro WhatsApp ou de téléphone valide (ex. +224 6XX XX XX XX)."
                           if g.locale == "fr" else "Enter a valid phone or WhatsApp number (e.g. +224 6XX XX XX XX).")
    if not email and phone is None:
        errors["email"] = "Indique au moins un e-mail ou un numéro." if g.locale == "fr" else "Enter an e-mail or a number."

    method = form.get("method", "om")
    if method not in ("om", "visa"):
        method = "om"
    if method == "visa" and not (visa_available(current_app.config) and event["pay_visa"]):
        errors["method"] = ("La carte Visa n'est pas encore disponible." if g.locale == "fr"
                            else "Card payment is not available yet.")
    if method == "om" and not event["pay_om"]:
        errors["method"] = ("Ce mode de paiement n'est pas disponible pour ce concert." if g.locale == "fr"
                            else "This payment method is not available for this concert.")
    if errors:
        return fail()

    if rate_limited(db, f"order:{request.remote_addr}", ORDER_LIMIT, ORDER_WINDOW, int(time.time())):
        abort(429)

    try:
        order = services.create_order(
            db, event["id"], quantities, {"name": name, "email": email, "phone": phone or ""},
            method, g.locale, current_app.config["ORDER_HOLD_HOURS"], max_tickets,
        )
    except services.OrderError as exc:
        pair = ORDER_ERRORS.get(exc.code, ORDER_ERRORS["try_again"])
        errors["form"] = _msg(pair) + (f" ({exc.detail})" if exc.detail and exc.code == "sold_out" else "")
        # recharge les disponibilités pour l'affichage
        cats = services.categories_with_availability(db, event["id"])
        return fail()
    return redirect(url_for("public.order_page", token=order["token"]))


def _load_order(token: str):
    db = get_db()
    services.expire_orders(db)
    order = services.get_order_by_token(db, token)
    if order is None:
        abort(404)
    return order


@bp.get("/commande/<token>")
def order_page(token):
    db = get_db()
    order = _load_order(token)
    event = services.get_event(db, order["event_id"])
    tickets = services.order_tickets(db, order["id"]) if order["status"] == "paid" else []
    qrs = {t["code"]: encode_text(t["code"], "M").to_svg(border=2) for t in tickets}
    return render_template(
        "order.html", order=order, event=event, lines=services.order_lines(db, order["id"]),
        tickets=tickets, qrs=qrs, om_number=om_number(), error=request.args.get("e"),
    )


@bp.post("/commande/<token>/paiement")
def submit_payment(token):
    db = get_db()
    order = _load_order(token)
    if order["status"] not in ("pending", "expired"):
        return redirect(url_for("public.order_page", token=token))
    reference = (request.form.get("reference") or "").strip()
    pay_phone = normalize_phone(request.form.get("pay_phone") or "") or ""
    if len(reference) < 4 or len(reference) > 60:
        return redirect(url_for("public.order_page", token=token, e="ref") + "#paiement")
    services.submit_payment_proof(db, order["id"], reference, pay_phone)
    return redirect(url_for("public.order_page", token=token, ok="1") + "#paiement")


@bp.get("/billet/<code>")
def ticket_page(code):
    db = get_db()
    canonical = normalize_code(code)
    ticket = services.get_ticket_by_code(db, canonical) if canonical else None
    if ticket is None:
        abort(404)
    svg = encode_text(ticket["code"], "M").to_svg(border=2)
    return render_template("ticket.html", ticket=ticket, qr=svg)


@bp.get("/billet/<code>/qr.png")
def ticket_qr_png(code):
    canonical = normalize_code(code)
    if canonical is None or services.get_ticket_by_code(get_db(), canonical) is None:
        abort(404)
    png = encode_text(canonical, "M").to_png(scale=10)
    return Response(png, mimetype="image/png",
                    headers={"Content-Disposition": f'inline; filename="{canonical}.png"'})


@bp.get("/uploads/<name>")
def uploads(name):
    return send_from_directory(current_app.config["UPLOAD_DIR"], name, max_age=60 * 60 * 24 * 7)


@bp.get("/sante")
def health():
    get_db().execute("SELECT 1").fetchone()
    return {"status": "ok"}
