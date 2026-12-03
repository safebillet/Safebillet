"""Base de données SQLite : connexion, schéma, réglages, limitation de débit."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from flask import current_app, g

from .util import now_utc

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slug        TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    city        TEXT NOT NULL,
    venue       TEXT NOT NULL DEFAULT '',
    starts_at   TEXT NOT NULL,
    currency    TEXT NOT NULL CHECK (currency IN ('GNF','EUR','USD')),
    poster      TEXT,
    status      TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','closed')),
    pay_om      INTEGER NOT NULL DEFAULT 1,
    pay_visa    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    name     TEXT NOT NULL,
    price    INTEGER NOT NULL CHECK (price > 0),
    capacity INTEGER NOT NULL CHECK (capacity > 0),
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ref           TEXT NOT NULL UNIQUE,
    token         TEXT NOT NULL UNIQUE,
    event_id      INTEGER NOT NULL REFERENCES events(id),
    buyer_name    TEXT NOT NULL,
    buyer_email   TEXT NOT NULL DEFAULT '',
    buyer_phone   TEXT NOT NULL,
    locale        TEXT NOT NULL DEFAULT 'fr',
    method        TEXT NOT NULL CHECK (method IN ('om','visa')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','paid','rejected','expired')),
    total         INTEGER NOT NULL,
    currency      TEXT NOT NULL,
    pay_reference TEXT NOT NULL DEFAULT '',
    pay_phone     TEXT NOT NULL DEFAULT '',
    pay_submitted_at TEXT,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    paid_at       TEXT,
    email_sent_at TEXT
);

CREATE TABLE IF NOT EXISTS order_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    qty         INTEGER NOT NULL CHECK (qty > 0),
    unit_price  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    event_id    INTEGER NOT NULL REFERENCES events(id),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    code        TEXT NOT NULL UNIQUE,
    serial      INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    used_at     TEXT
);

CREATE TABLE IF NOT EXISTS scan_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id  INTEGER,
    code      TEXT NOT NULL,
    result    TEXT NOT NULL,
    at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rate_limits (
    key          TEXT PRIMARY KEY,
    count        INTEGER NOT NULL,
    window_start INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_categories_event ON categories(event_id);
CREATE INDEX IF NOT EXISTS idx_orders_event ON orders(event_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_tickets_order ON tickets(order_id);
CREATE INDEX IF NOT EXISTS idx_tickets_event ON tickets(event_id);
"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)  # transactions gérées à la main
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 8000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.DatabaseError:
        pass
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path: str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    finally:
        conn.close()


@contextmanager
def transaction(db: sqlite3.Connection):
    """Transaction exclusive : évite que deux achats vendent la même dernière place."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    else:
        db.execute("COMMIT")


# --- réglages -------------------------------------------------------------

def get_setting(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# --- limitation de débit (partagée entre les processus) -------------------

def rate_limited(db: sqlite3.Connection, key: str, limit: int, window_seconds: int, now_ts: int) -> bool:
    """Compte un essai ; True si la limite est dépassée dans la fenêtre courante."""
    with transaction(db):
        row = db.execute("SELECT count, window_start FROM rate_limits WHERE key = ?", (key,)).fetchone()
        if row is None or now_ts - row["window_start"] >= window_seconds:
            db.execute(
                "INSERT INTO rate_limits(key, count, window_start) VALUES(?, 1, ?) "
                "ON CONFLICT(key) DO UPDATE SET count = 1, window_start = excluded.window_start",
                (key, now_ts),
            )
            return False
        db.execute("UPDATE rate_limits SET count = count + 1 WHERE key = ?", (key,))
        return row["count"] + 1 > limit


def rate_peek(db: sqlite3.Connection, key: str, limit: int, window_seconds: int, now_ts: int) -> bool:
    """True si la limite est déjà atteinte (sans compter un essai de plus)."""
    row = db.execute("SELECT count, window_start FROM rate_limits WHERE key = ?", (key,)).fetchone()
    if row is None or now_ts - row["window_start"] >= window_seconds:
        return False
    return row["count"] >= limit


def rate_reset(db: sqlite3.Connection, key: str) -> None:
    db.execute("DELETE FROM rate_limits WHERE key = ?", (key,))


def log_scan(db: sqlite3.Connection, event_id, code: str, result: str) -> None:
    db.execute(
        "INSERT INTO scan_log(event_id, code, result, at) VALUES(?, ?, ?, ?)",
        (event_id, code[:64], result, now_utc()),
    )
