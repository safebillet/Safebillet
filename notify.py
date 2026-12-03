"""Envoi des billets : e-mail (SMTP) et lien WhatsApp prérempli."""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import quote

from .qr import encode_text
from .util import (format_datetime, format_money, phone_digits, valid_email)


def smtp_configured(config) -> bool:
    return bool(config["SMTP_HOST"] and config["SMTP_FROM"])


def order_url(config, order) -> str:
    return f"{config['BASE_URL']}/commande/{order['token']}"


def ticket_url(config, code: str) -> str:
    return f"{config['BASE_URL']}/billet/{code}"


def whatsapp_link(config, order, event) -> str | None:
    digits = phone_digits(order["buyer_phone"])
    if len(digits) < 8:
        return None
    return f"https://wa.me/{digits}?text={quote(whatsapp_text(config, order, event))}"


def whatsapp_text(config, order, event) -> str:
    when = format_datetime(event["starts_at"], order["locale"])
    link = order_url(config, order)
    if order["locale"] == "en":
        return (f"Hello {order['buyer_name']}, your payment is confirmed. "
                f"Your tickets for {event['title']} ({when}, {event['city']}):\n{link}\n"
                f"Show the QR code at the entrance. {config['SITE_NAME']}")
    return (f"Bonjour {order['buyer_name']}, ton paiement est confirmé. "
            f"Tes billets pour {event['title']} ({when}, {event['city']}) :\n{link}\n"
            f"Montre le code QR à l'entrée. {config['SITE_NAME']}")


def build_email(config, order, event, tickets) -> EmailMessage:
    locale = order["locale"]
    msg = EmailMessage()
    msg["From"] = formataddr((config["SITE_NAME"], config["SMTP_FROM"]))
    msg["To"] = order["buyer_email"]
    when = format_datetime(event["starts_at"], locale)
    total = format_money(order["total"], order["currency"], locale)
    link = order_url(config, order)
    if locale == "en":
        msg["Subject"] = f"Your tickets: {event['title']}"
        body = (f"Hello {order['buyer_name']},\n\nYour payment of {total} is confirmed.\n\n"
                f"{event['title']}\n{when}\n{event['city']}"
                f"{' · ' + event['venue'] if event['venue'] else ''}\n\n"
                f"Your {len(tickets)} ticket(s) are attached, and available here:\n{link}\n\n"
                f"Show the QR code on your phone at the entrance. Each ticket works only once.\n\n"
                f"{config['SITE_NAME']}\n")
    else:
        msg["Subject"] = f"Tes billets : {event['title']}"
        body = (f"Bonjour {order['buyer_name']},\n\nTon paiement de {total} est confirmé.\n\n"
                f"{event['title']}\n{when}\n{event['city']}"
                f"{' · ' + event['venue'] if event['venue'] else ''}\n\n"
                f"Tes {len(tickets)} billet(s) sont en pièce jointe, et disponibles ici :\n{link}\n\n"
                f"Montre le code QR sur ton téléphone à l'entrée. Chaque billet ne fonctionne qu'une fois.\n\n"
                f"{config['SITE_NAME']}\n")
    msg.set_content(body)
    for t in tickets:
        png = encode_text(t["code"], "M").to_png(scale=8)
        msg.add_attachment(png, maintype="image", subtype="png", filename=f"{t['code']}.png")
    return msg


def send_tickets_email(config, order, event, tickets) -> tuple[bool, str]:
    """Retourne (envoyé, message). Ne lève jamais d'exception : l'admin voit le résultat."""
    if not valid_email(order["buyer_email"]):
        return False, "Pas d'adresse e-mail pour cette commande."
    if not smtp_configured(config):
        return False, "L'envoi d'e-mails n'est pas configuré (SMTP). Utilise le lien WhatsApp."
    try:
        msg = build_email(config, order, event, tickets)
        host, port, mode = config["SMTP_HOST"], config["SMTP_PORT"], config["SMTP_SECURITY"]
        context = ssl.create_default_context()
        if mode == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
        with server:
            if mode == "starttls":
                server.starttls(context=context)
            if config["SMTP_USER"]:
                server.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
            server.send_message(msg)
        return True, "E-mail envoyé."
    except Exception as exc:  # noqa: BLE001 - on veut afficher n'importe quelle panne d'envoi
        return False, f"L'e-mail n'a pas pu être envoyé ({type(exc).__name__})."
