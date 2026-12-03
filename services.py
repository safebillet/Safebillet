"""Règles métier : places, commandes, billets, contrôle d'entrée."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .db import log_scan, transaction
from .util import (new_order_ref, new_ticket_code, new_token, normalize_code,
                   now_utc, utc_plus_hours)


class OrderError(Exception):
    """Erreur métier ; `code` sert à choisir le message affiché."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


# --- concerts et places ---------------------------------------------------

def get_event(db: sqlite3.Connection, event_id: int):
    return db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()


def get_event_by_slug(db: sqlite3.Connection, slug: str):
    return db.execute("SELECT * FROM events WHERE slug = ?", (slug,)).fetchone()


def expire_orders(db: sqlite3.Connection) -> None:
    """Libère les places des commandes non payées dont le délai est dépassé."""
    db.execute(
        "UPDATE orders SET status = 'expired' WHERE status = 'pending' AND expires_at <= ?",
        (now_utc(),),
    )


def categories_with_availability(db: sqlite3.Connection, event_id: int) -> list[dict]:
    rows = db.execute(
        """
        SELECT c.*,
          (SELECT COUNT(*) FROM tickets t WHERE t.category_id = c.id) AS sold,
          (SELECT COALESCE(SUM(oi.qty), 0)
             FROM order_items oi JOIN orders o ON o.id = oi.order_id
            WHERE oi.category_id = c.id AND o.status = 'pending' AND o.expires_at > ?) AS reserved
        FROM categories c WHERE c.event_id = ? ORDER BY c.position, c.id
        """,
        (now_utc(), event_id),
    ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["left"] = max(0, d["capacity"] - d["sold"] - d["reserved"])
        result.append(d)
    return result


def list_public_events(db: sqlite3.Connection) -> list[sqlite3.Row]:
    limit = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    return db.execute(
        "SELECT * FROM events WHERE status IN ('published','closed') AND starts_at >= ? "
        "ORDER BY starts_at, id",
        (limit,),
    ).fetchall()


def min_price(db: sqlite3.Connection, event_id: int) -> int | None:
    row = db.execute("SELECT MIN(price) AS p FROM categories WHERE event_id = ?", (event_id,)).fetchone()
    return row["p"] if row else None


# --- commandes ------------------------------------------------------------

def create_order(db: sqlite3.Connection, event_id: int, quantities: dict[int, int], buyer: dict,
                 method: str, locale: str, hold_hours: int, max_tickets: int) -> sqlite3.Row:
    """Crée une commande en attente et réserve les places. Lève OrderError."""
    with transaction(db):
        event = get_event(db, event_id)
        if event is None or event["status"] != "published":
            raise OrderError("unavailable")
        cats = {c["id"]: c for c in categories_with_availability(db, event_id)}
        lines = []
        total = 0
        count = 0
        for cat_id, qty in quantities.items():
            if qty <= 0:
                continue
            cat = cats.get(cat_id)
            if cat is None:
                raise OrderError("invalid")
            if qty > cat["left"]:
                raise OrderError("sold_out", cat["name"])
            lines.append((cat_id, qty, cat["price"]))
            total += qty * cat["price"]
            count += qty
        if count == 0:
            raise OrderError("no_ticket")
        if count > max_tickets:
            raise OrderError("too_many", str(max_tickets))

        created = now_utc()
        for _ in range(8):
            try:
                cur = db.execute(
                    "INSERT INTO orders(ref, token, event_id, buyer_name, buyer_email, buyer_phone, locale, "
                    "method, status, total, currency, created_at, expires_at) "
                    "VALUES(?,?,?,?,?,?,?,?, 'pending', ?,?,?,?)",
                    (new_order_ref(), new_token(), event_id, buyer["name"], buyer["email"], buyer["phone"],
                     locale, method, total, event["currency"], created, utc_plus_hours(hold_hours)),
                )
                break
            except sqlite3.IntegrityError:
                continue
        else:
            raise OrderError("try_again")
        order_id = cur.lastrowid
        for cat_id, qty, price in lines:
            db.execute(
                "INSERT INTO order_items(order_id, category_id, qty, unit_price) VALUES(?,?,?,?)",
                (order_id, cat_id, qty, price),
            )
    return db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()


def get_order_by_token(db: sqlite3.Connection, token: str):
    return db.execute("SELECT * FROM orders WHERE token = ?", (token,)).fetchone()


def order_lines(db: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT oi.qty, oi.unit_price, c.name FROM order_items oi "
        "JOIN categories c ON c.id = oi.category_id WHERE oi.order_id = ? ORDER BY c.position, c.id",
        (order_id,),
    ).fetchall()


def order_tickets(db: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT t.*, c.name AS category_name FROM tickets t "
        "JOIN categories c ON c.id = t.category_id WHERE t.order_id = ? ORDER BY t.serial",
        (order_id,),
    ).fetchall()


def submit_payment_proof(db: sqlite3.Connection, order_id: int, reference: str, pay_phone: str) -> None:
    db.execute(
        "UPDATE orders SET pay_reference = ?, pay_phone = ?, pay_submitted_at = ? "
        "WHERE id = ? AND status IN ('pending','expired')",
        (reference, pay_phone, now_utc(), order_id),
    )


def confirm_order(db: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    """Marque la commande payée et crée les billets (une seule fois). Lève OrderError."""
    with transaction(db):
        order = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise OrderError("not_found")
        if order["status"] == "paid":
            return order_tickets(db, order_id)
        if order["status"] == "rejected":
            raise OrderError("rejected")

        items = db.execute("SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
        if order["status"] == "expired" or order["expires_at"] <= now_utc():
            # Les places ont été libérées : on vérifie qu'il en reste.
            cats = {c["id"]: c for c in categories_with_availability(db, order["event_id"])}
            for item in items:
                cat = cats.get(item["category_id"])
                if cat is None or item["qty"] > cat["left"]:
                    raise OrderError("sold_out_since")

        serial = db.execute(
            "SELECT COALESCE(MAX(serial), 0) AS s FROM tickets WHERE event_id = ?", (order["event_id"],)
        ).fetchone()["s"]
        created = now_utc()
        for item in items:
            for _ in range(item["qty"]):
                serial += 1
                for _attempt in range(8):
                    try:
                        db.execute(
                            "INSERT INTO tickets(order_id, event_id, category_id, code, serial, created_at) "
                            "VALUES(?,?,?,?,?,?)",
                            (order_id, order["event_id"], item["category_id"], new_ticket_code(), serial, created),
                        )
                        break
                    except sqlite3.IntegrityError:
                        continue
                else:
                    raise OrderError("try_again")
        db.execute("UPDATE orders SET status = 'paid', paid_at = ? WHERE id = ?", (created, order_id))
    return order_tickets(db, order_id)


def reject_order(db: sqlite3.Connection, order_id: int) -> bool:
    cur = db.execute(
        "UPDATE orders SET status = 'rejected' WHERE id = ? AND status IN ('pending','expired')", (order_id,)
    )
    return cur.rowcount == 1


# --- billets et contrôle --------------------------------------------------

def get_ticket_by_code(db: sqlite3.Connection, code: str):
    return db.execute(
        """
        SELECT t.*, e.title AS event_title, e.starts_at, e.city, e.venue, e.poster,
               c.name AS category_name, o.buyer_name, o.ref AS order_ref, o.locale
          FROM tickets t
          JOIN events e ON e.id = t.event_id
          JOIN categories c ON c.id = t.category_id
          JOIN orders o ON o.id = t.order_id
         WHERE t.code = ?
        """,
        (code,),
    ).fetchone()


def scan_ticket(db: sqlite3.Connection, raw_code: str, event_id: int | None) -> dict:
    """Valide un billet à l'entrée. Le passage de « non utilisé » à « utilisé » est atomique."""
    code = normalize_code(raw_code)
    if code is None:
        log_scan(db, event_id, raw_code or "", "invalid")
        return {"status": "invalid"}
    ticket = get_ticket_by_code(db, code)
    if ticket is None:
        log_scan(db, event_id, code, "unknown")
        return {"status": "unknown", "code": code}
    info = {
        "code": code,
        "category": ticket["category_name"],
        "buyer": ticket["buyer_name"],
        "serial": ticket["serial"],
        "event": ticket["event_title"],
    }
    if event_id is not None and ticket["event_id"] != event_id:
        log_scan(db, event_id, code, "wrong_event")
        return {"status": "wrong_event", **info}
    cur = db.execute(
        "UPDATE tickets SET used_at = ? WHERE id = ? AND used_at IS NULL", (now_utc(), ticket["id"])
    )
    if cur.rowcount == 1:
        log_scan(db, ticket["event_id"], code, "ok")
        return {"status": "ok", **info}
    used = db.execute("SELECT used_at FROM tickets WHERE id = ?", (ticket["id"],)).fetchone()["used_at"]
    log_scan(db, ticket["event_id"], code, "used")
    return {"status": "used", "used_at": used, **info}


# --- statistiques ---------------------------------------------------------

def event_stats(db: sqlite3.Connection, event_id: int) -> dict:
    cats = categories_with_availability(db, event_id)
    capacity = sum(c["capacity"] for c in cats)
    sold = sum(c["sold"] for c in cats)
    used = db.execute("SELECT COUNT(*) AS n FROM tickets WHERE event_id = ? AND used_at IS NOT NULL",
                      (event_id,)).fetchone()["n"]
    pending = db.execute(
        "SELECT COUNT(*) AS n FROM orders WHERE event_id = ? AND status = 'pending' AND expires_at > ?",
        (event_id, now_utc()),
    ).fetchone()["n"]
    revenue = db.execute(
        "SELECT COALESCE(SUM(total), 0) AS s FROM orders WHERE event_id = ? AND status = 'paid'",
        (event_id,),
    ).fetchone()["s"]
    return {"capacity": capacity, "sold": sold, "used": used, "pending": pending,
            "revenue": revenue, "categories": cats}
