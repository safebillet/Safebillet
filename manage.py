#!/usr/bin/env python3
"""Commandes utiles : mot de passe organisateur, concert de démonstration, vérification.

    python manage.py set-password      définit (ou change) le mot de passe organisateur
    python manage.py demo              crée un concert de démonstration publié
    python manage.py check             vérifie la configuration
    python manage.py run               lance le site en local (http://localhost:5000)
"""

from __future__ import annotations

import getpass
import sys

from safebillet import create_app
from safebillet import services
from safebillet.db import get_db, transaction
from safebillet.notify import smtp_configured
from safebillet.security import set_admin_password
from safebillet.util import now_utc


def cmd_set_password(app) -> int:
    with app.app_context():
        password = getpass.getpass("Nouveau mot de passe organisateur (10 caractères au moins) : ")
        if len(password) < 10:
            print("Trop court : 10 caractères au minimum.")
            return 1
        if password != getpass.getpass("Encore une fois : "):
            print("Les deux saisies sont différentes.")
            return 1
        set_admin_password(get_db(), password)
        print("Mot de passe enregistré.")
    return 0


def cmd_demo(app) -> int:
    with app.app_context():
        db = get_db()
        if services.get_event_by_slug(db, "nuit-afro-fusion-demo"):
            print("Le concert de démonstration existe déjà.")
            return 0
        with transaction(db):
            cur = db.execute(
                "INSERT INTO events(slug, title, description, city, venue, starts_at, currency, status, pay_om, "
                "pay_visa, created_at) VALUES('nuit-afro-fusion-demo', 'Nuit Afro-Fusion (démo)', "
                "'Concert de démonstration pour tester le site.', 'Conakry', 'Salle de démonstration', "
                "'2099-02-13T20:00', 'GNF', 'published', 1, 0, ?)", (now_utc(),))
            db.execute("INSERT INTO categories(event_id, name, price, capacity, position) VALUES(?, 'Standard', 150000, 100, 0)", (cur.lastrowid,))
            db.execute("INSERT INTO categories(event_id, name, price, capacity, position) VALUES(?, 'VIP', 350000, 20, 1)", (cur.lastrowid,))
        print("Concert de démonstration créé et publié.")
    return 0


def cmd_check(app) -> int:
    cfg = app.config
    problems = 0

    def line(ok: bool, text: str) -> None:
        nonlocal problems
        print(("[ok]   " if ok else "[À FAIRE] ") + text)
        if not ok:
            problems += 1

    with app.app_context():
        from safebillet.security import admin_password_configured
        line(cfg["BASE_URL"].startswith("https://"), f"BASE_URL = {cfg['BASE_URL']} (doit commencer par https:// en ligne)")
        line(admin_password_configured(get_db()), "Mot de passe organisateur défini")
        line(bool(cfg["ORANGE_MONEY_NUMBER"]), f"Numéro Orange Money : {cfg['ORANGE_MONEY_NUMBER']}")
        line(smtp_configured(cfg), "Envoi d'e-mails (SMTP) configuré (facultatif : sinon WhatsApp)")
        print(f"Base de données : {cfg['DATABASE']}")
        print(f"Affiches : {cfg['UPLOAD_DIR']}")
    return 0 if problems == 0 else 2


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("set-password", "demo", "check", "run"):
        print(__doc__)
        return 1
    app = create_app()
    if argv[1] == "set-password":
        return cmd_set_password(app)
    if argv[1] == "demo":
        return cmd_demo(app)
    if argv[1] == "check":
        return cmd_check(app)
    app.run(host="127.0.0.1", port=5000, debug=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
