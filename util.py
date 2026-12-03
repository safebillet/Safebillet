"""Petites fonctions utilitaires : argent, dates, téléphones, codes."""

from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

CURRENCIES = {
    "GNF": {"decimals": 0, "label": "GNF (franc guinéen)"},
    "EUR": {"decimals": 2, "label": "EUR (euro)"},
    "USD": {"decimals": 2, "label": "USD (dollar)"},
}

NBSP = " "
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

MONTHS = {
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre"],
    "en": ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"],
}
MONTHS_SHORT = {
    "fr": ["JAN", "FÉV", "MAR", "AVR", "MAI", "JUIN", "JUIL", "AOÛ", "SEP", "OCT", "NOV", "DÉC"],
    "en": ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"],
}
WEEKDAYS = {
    "fr": ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."],
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
}


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_plus_hours(hours: int) -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- argent ---------------------------------------------------------------

def format_money(amount: int, currency: str, locale: str = "fr") -> str:
    """`amount` est en plus petite unité (GNF : 1 ; EUR et USD : centimes)."""
    decimals = CURRENCIES.get(currency, CURRENCIES["GNF"])["decimals"]
    if decimals == 0:
        return f"{amount:,}".replace(",", NBSP) + NBSP + currency
    whole, cents = divmod(amount, 10 ** decimals)
    sym = "€" if currency == "EUR" else "$"
    if locale == "en":
        number = f"{whole:,}" + (f".{cents:02d}" if cents else "")
        return f"{sym}{number}"
    number = f"{whole:,}".replace(",", NBSP) + (f",{cents:02d}" if cents else "")
    return f"{number}{NBSP}{sym}"


def parse_price(text: str, currency: str) -> int | None:
    """Convertit un prix saisi ('150000', '25,50') en plus petite unité. None si invalide."""
    if currency not in CURRENCIES:
        return None
    cleaned = (text or "").replace(NBSP, "").replace(" ", "").replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    decimals = CURRENCIES[currency]["decimals"]
    scaled = value * (10 ** decimals)
    if scaled != scaled.to_integral_value() or scaled <= 0 or scaled > 10 ** 12:
        return None
    return int(scaled)


def price_to_input(amount: int, currency: str) -> str:
    decimals = CURRENCIES.get(currency, CURRENCIES["GNF"])["decimals"]
    if decimals == 0:
        return str(amount)
    whole, cents = divmod(amount, 10 ** decimals)
    return f"{whole}" + (f",{cents:02d}" if cents else "")


# --- dates ----------------------------------------------------------------

def parse_starts_at(date_text: str, time_text: str) -> str | None:
    try:
        parsed = datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return None
    return parsed.strftime("%Y-%m-%dT%H:%M")


def _parse(starts_at: str) -> datetime:
    return datetime.strptime(starts_at, "%Y-%m-%dT%H:%M")


def format_datetime(starts_at: str, locale: str = "fr") -> str:
    d = _parse(starts_at)
    wd = WEEKDAYS[locale][d.weekday()]
    month = MONTHS[locale][d.month - 1]
    if locale == "en":
        return f"{wd} {d.day} {month} {d.year}, {d:%H:%M}"
    return f"{wd} {d.day} {month} {d.year}, {d:%H:%M}"


def day_and_month(starts_at: str, locale: str = "fr") -> tuple[str, str]:
    d = _parse(starts_at)
    return f"{d.day:02d}", MONTHS_SHORT[locale][d.month - 1]


def format_utc(value: str | None) -> str:
    """Affiche un horodatage UTC enregistré par le site (sans conversion de fuseau)."""
    if not value:
        return ""
    try:
        d = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return value
    return d.strftime("%d/%m/%Y %H:%M UTC")


# --- identifiants ---------------------------------------------------------

def new_ticket_code() -> str:
    groups = ["".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(4)]
    return "SB-" + "-".join(groups)


def new_order_ref() -> str:
    return "SB" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def new_token() -> str:
    return secrets.token_urlsafe(24)


def normalize_code(text: str) -> str | None:
    """Accepte 'sb-abcd-...' avec ou sans tirets/espaces. Retourne le format canonique ou None."""
    raw = re.sub(r"[^A-Za-z0-9]", "", text or "").upper()
    if len(raw) != 18 or not raw.startswith("SB"):
        return None
    body = raw[2:]
    if any(c not in CODE_ALPHABET for c in body):
        return None
    return "SB-" + "-".join(body[i:i + 4] for i in range(0, 16, 4))


def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return slug[:60] or "concert"


# --- coordonnées ----------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_email(text: str) -> bool:
    return bool(text) and len(text) <= 254 and bool(_EMAIL_RE.match(text))


def normalize_phone(text: str) -> str | None:
    raw = re.sub(r"[\s().\-]", "", text or "")
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    if re.fullmatch(r"6\d{8}", raw):  # numéro guinéen sans indicatif
        raw = "+224" + raw
    if re.fullmatch(r"\+?\d{8,15}", raw):
        return raw
    return None


def phone_digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")
