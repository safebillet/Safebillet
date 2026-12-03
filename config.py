"""Configuration lue depuis les variables d'environnement."""

from __future__ import annotations

import os
import secrets
from pathlib import Path


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "oui", "on")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _secret_key(instance_path: Path) -> str:
    """Clé secrète : variable SECRET_KEY, sinon fichier généré une seule fois."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    key_file = instance_path / "secret.key"
    if key_file.exists():
        return key_file.read_text().strip()
    key = secrets.token_hex(32)
    key_file.write_text(key)
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    return key


def load_config(instance_path: Path) -> dict:
    instance_path.mkdir(parents=True, exist_ok=True)
    base_url = os.environ.get("BASE_URL", "http://localhost:5000").rstrip("/")
    upload_dir = Path(os.environ.get("UPLOAD_DIR", instance_path / "uploads"))
    upload_dir.mkdir(parents=True, exist_ok=True)
    return {
        "SECRET_KEY": _secret_key(instance_path),
        "DATABASE": os.environ.get("DATABASE_PATH", str(instance_path / "safebillet.db")),
        "UPLOAD_DIR": str(upload_dir),
        "BASE_URL": base_url,
        "SITE_NAME": os.environ.get("SITE_NAME", "Safe Billet"),
        # Numéro Orange Money qui reçoit les paiements (modifiable ensuite dans l'admin).
        "ORANGE_MONEY_NUMBER": os.environ.get("ORANGE_MONEY_NUMBER", "+224629400769"),
        # Tant qu'aucun prestataire n'est branché, la carte Visa reste désactivée.
        "VISA_ENABLED": env_bool("VISA_ENABLED", False),
        "ORDER_HOLD_HOURS": env_int("ORDER_HOLD_HOURS", 12),
        "MAX_TICKETS_PER_ORDER": env_int("MAX_TICKETS_PER_ORDER", 6),
        "ADMIN_PASSWORD": os.environ.get("ADMIN_PASSWORD", ""),
        "SMTP_HOST": os.environ.get("SMTP_HOST", ""),
        "SMTP_PORT": env_int("SMTP_PORT", 587),
        "SMTP_USER": os.environ.get("SMTP_USER", ""),
        "SMTP_PASSWORD": os.environ.get("SMTP_PASSWORD", ""),
        "SMTP_FROM": os.environ.get("SMTP_FROM", ""),
        "SMTP_SECURITY": os.environ.get("SMTP_SECURITY", "starttls"),  # starttls | ssl | none
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": base_url.startswith("https://"),
        "PERMANENT_SESSION_LIFETIME": 60 * 60 * 12,
        "MAX_CONTENT_LENGTH": 6 * 1024 * 1024,
        "JSON_AS_ASCII": False,
    }
