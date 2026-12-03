"""Tests de bout en bout : `python -m unittest discover -s tests -v`."""

from __future__ import annotations

import io
import re
import tempfile
import threading
import unittest
from pathlib import Path

from safebillet import create_app, services
from safebillet.db import get_db, transaction
from safebillet.util import normalize_code, now_utc, parse_price

PASSWORD = "mot-de-passe-de-test"


def make_app(tmp: str, **extra):
    config = {
        "TESTING": False,
        "DATABASE": str(Path(tmp) / "t.db"),
        "UPLOAD_DIR": str(Path(tmp) / "uploads"),
        "ADMIN_PASSWORD": PASSWORD,
        "SECRET_KEY": "test-secret",
        "BASE_URL": "http://localhost:5000",
        "SESSION_COOKIE_SECURE": False,
    }
    config.update(extra)
    return create_app(config)


def csrf_from(html: str) -> str:
    return re.search(r'name="csrf" content="([^"]+)"', html).group(1)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = make_app(self._tmp.name)
        self.client = self.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    # -- aides ----------------------------------------------------------
    def token(self, client=None, path="/admin/connexion") -> str:
        client = client or self.client
        return csrf_from(client.get(path).get_data(as_text=True))

    def login(self, client=None):
        client = client or self.client
        token = self.token(client)
        resp = client.post("/admin/connexion", data={"password": PASSWORD, "csrf_token": token})
        self.assertEqual(resp.status_code, 302)
        return client

    def create_event(self, publish=True, cats=(("Standard", "150000", "100"), ("VIP", "350000", "10")),
                     title="Nuit Afro-Fusion", currency="GNF"):
        self.login()
        token = self.token(path="/admin/concerts/nouveau")
        data = {
            "csrf_token": token, "title": title, "date": "2099-02-13", "time": "20:00",
            "city": "Conakry", "venue": "Salle test", "description": "Un super concert.",
            "currency": currency, "pay_om": "1",
            "cat_id": [""] * len(cats), "cat_name": [c[0] for c in cats],
            "cat_price": [c[1] for c in cats], "cat_capacity": [c[2] for c in cats],
        }
        resp = self.client.post("/admin/concerts/nouveau", data=data)
        self.assertEqual(resp.status_code, 302, resp.get_data(as_text=True)[:2000])
        with self.app.app_context():
            event = get_db().execute("SELECT * FROM events ORDER BY id DESC LIMIT 1").fetchone()
        if publish:
            token = self.token(path="/admin/")
            self.client.post(f"/admin/concerts/{event['id']}/statut", data={"csrf_token": token, "status": "published"})
        return event

    def order(self, event, qtys: dict[int, int], client=None, name="Aïssatou Sall", phone="+224 622 11 22 33",
              email="a@example.com"):
        client = client or self.app.test_client()
        page = client.get(f"/concert/{event['slug']}")
        self.assertEqual(page.status_code, 200)
        token = csrf_from(page.get_data(as_text=True))
        data = {"csrf_token": token, "name": name, "phone": phone, "email": email, "method": "om"}
        for cat_id, qty in qtys.items():
            data[f"qty_{cat_id}"] = str(qty)
        return client, client.post(f"/concert/{event['slug']}/commander", data=data)

    def cat_ids(self, event):
        with self.app.app_context():
            return [r["id"] for r in get_db().execute(
                "SELECT id FROM categories WHERE event_id = ? ORDER BY position", (event["id"],))]

    def confirm(self, event, order_token):
        with self.app.app_context():
            order = services.get_order_by_token(get_db(), order_token)
        self.login()
        token = self.token(path="/admin/")
        return self.client.post(f"/admin/concerts/{event['id']}/commandes/{order['id']}/confirmer",
                                data={"csrf_token": token})


class FlowTests(Base):
    def test_full_purchase_and_scan(self):
        event = self.create_event()
        std, vip = self.cat_ids(event)

        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("Nuit Afro-Fusion", home)

        buyer, resp = self.order(event, {std: 2, vip: 1})
        self.assertEqual(resp.status_code, 302)
        order_url = resp.headers["Location"]
        page = buyer.get(order_url).get_data(as_text=True)
        self.assertIn("+224629400769", page)           # numéro Orange Money affiché
        self.assertIn("650", page)                      # 2×150 000 + 350 000 = 650 000
        token = order_url.rsplit("/", 1)[1]

        # le client donne sa référence de paiement
        csrf = csrf_from(page)
        r = buyer.post(f"/commande/{token}/paiement", data={"csrf_token": csrf, "reference": "OM250102.1234.A56789"})
        self.assertEqual(r.status_code, 302)

        # sans confirmation de l'organisateur : pas de billets
        self.assertNotIn("SB-", buyer.get(order_url).get_data(as_text=True).replace("SB" + order_url, ""))
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"], 0)

        # l'organisateur confirme
        self.assertEqual(self.confirm(event, token).status_code, 302)
        with self.app.app_context():
            tickets = get_db().execute("SELECT * FROM tickets ORDER BY serial").fetchall()
        self.assertEqual(len(tickets), 3)
        self.assertEqual(len({t["code"] for t in tickets}), 3)
        # confirmer deux fois ne crée pas de billets en double
        self.confirm(event, token)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"], 3)

        paid = buyer.get(order_url).get_data(as_text=True)
        code = tickets[0]["code"]
        self.assertIn(code, paid)
        self.assertIn("<svg", paid)

        # image QR : décodable et contient bien le code
        png = buyer.get(f"/billet/{code}/qr.png")
        self.assertEqual(png.mimetype, "image/png")
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(png.data, np.uint8), cv2.IMREAD_GRAYSCALE)
        decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
        self.assertEqual(decoded, code)

        # contrôle d'entrée
        admin = self.login(self.app.test_client())
        tok = self.token(admin, "/admin/controle")

        def scan(c, event_id=event["id"]):
            r = admin.post("/admin/api/scan", json={"code": c, "event_id": event_id}, headers={"X-CSRF-Token": tok})
            return r.get_json()

        first = scan(code)
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["entered"], 1)
        second = scan(code)
        self.assertEqual(second["status"], "used")
        self.assertEqual(second["entered"], 1)
        self.assertEqual(scan(code.lower().replace("-", " "))["status"], "used")   # saisie manuelle tolérante
        self.assertEqual(scan("SB-AAAA-AAAA-AAAA-AAAA")["status"], "unknown")
        self.assertEqual(scan("n'importe quoi")["status"], "invalid")

        # billet d'un autre concert
        other = self.create_event(title="Autre soirée")
        self.assertEqual(scan(tickets[1]["code"], other["id"])["status"], "wrong_event")

    def test_no_oversell(self):
        event = self.create_event(cats=(("Standard", "1000", "3"),))
        (std,) = self.cat_ids(event)
        _, r1 = self.order(event, {std: 2})
        self.assertEqual(r1.status_code, 302)
        _, r2 = self.order(event, {std: 2})
        self.assertEqual(r2.status_code, 200)                      # refusé, page rechargée avec erreur
        self.assertIn("pas assez de places", r2.get_data(as_text=True))
        _, r3 = self.order(event, {std: 1})
        self.assertEqual(r3.status_code, 302)                      # la dernière place passe
        _, r4 = self.order(event, {std: 1})
        self.assertNotEqual(r4.status_code, 302)

    def test_expired_order_frees_seats(self):
        event = self.create_event(cats=(("Standard", "1000", "2"),))
        (std,) = self.cat_ids(event)
        _, r1 = self.order(event, {std: 2})
        self.assertEqual(r1.status_code, 302)
        with self.app.app_context():
            db = get_db()
            db.execute("UPDATE orders SET expires_at = '2000-01-01T00:00:00Z'")
        _, r2 = self.order(event, {std: 2})
        self.assertEqual(r2.status_code, 302)                      # places libérées

    def test_confirm_after_expiry_checks_seats(self):
        event = self.create_event(cats=(("Standard", "1000", "2"),))
        (std,) = self.cat_ids(event)
        _, r1 = self.order(event, {std: 2})
        t1 = r1.headers["Location"].rsplit("/", 1)[1]
        with self.app.app_context():
            get_db().execute("UPDATE orders SET expires_at = '2000-01-01T00:00:00Z'")
        _, r2 = self.order(event, {std: 2})
        t2 = r2.headers["Location"].rsplit("/", 1)[1]
        self.confirm(event, t2)                                    # le 2e client paie en premier
        self.confirm(event, t1)                                    # le 1er arrive trop tard : plus de places
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"], 2)
            status = get_db().execute("SELECT status FROM orders WHERE token = ?", (t1,)).fetchone()["status"]
        self.assertNotEqual(status, "paid")

    def test_draft_event_is_hidden(self):
        event = self.create_event(publish=False)
        self.assertNotIn("Nuit Afro-Fusion", self.client.get("/").get_data(as_text=True))
        self.assertEqual(self.app.test_client().get(f"/concert/{event['slug']}").status_code, 404)

    def test_direct_sale_creates_tickets(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        token = self.token(path="/admin/")
        r = self.client.post(f"/admin/concerts/{event['id']}/vente-directe",
                             data={"csrf_token": token, f"qty_{std}": "2", "name": "Client sur place"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"], 2)

    def test_reject_frees_seats(self):
        event = self.create_event(cats=(("Standard", "1000", "1"),))
        (std,) = self.cat_ids(event)
        _, r1 = self.order(event, {std: 1})
        t1 = r1.headers["Location"].rsplit("/", 1)[1]
        with self.app.app_context():
            order = services.get_order_by_token(get_db(), t1)
        token = self.token(path="/admin/")
        self.client.post(f"/admin/concerts/{event['id']}/commandes/{order['id']}/refuser", data={"csrf_token": token})
        _, r2 = self.order(event, {std: 1})
        self.assertEqual(r2.status_code, 302)
        # une commande refusée ne peut plus être confirmée
        self.confirm(event, t1)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"], 0)


class SecurityTests(Base):
    def test_admin_requires_login(self):
        for path in ("/admin/", "/admin/controle", "/admin/reglages", "/admin/concerts/nouveau"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertIn("/admin/connexion", r.headers["Location"])
        r = self.client.post("/admin/api/scan", json={"code": "x", "event_id": 1})
        self.assertIn(r.status_code, (400, 401))

    def test_wrong_password_and_lockout(self):
        token = self.token()
        for _ in range(5):
            r = self.client.post("/admin/connexion", data={"password": "faux", "csrf_token": token})
            self.assertEqual(r.status_code, 200)
        r = self.client.post("/admin/connexion", data={"password": PASSWORD, "csrf_token": token})
        self.assertEqual(r.status_code, 429)                       # bloqué après 5 essais

    def test_csrf_required(self):
        self.login()
        r = self.client.post("/admin/deconnexion", data={})
        self.assertEqual(r.status_code, 400)
        r = self.app.test_client().post("/concert/x/commander", data={"name": "a"})
        self.assertEqual(r.status_code, 400)

    def test_open_redirect_blocked(self):
        token = self.token()
        r = self.client.post("/admin/connexion?next=https://evil.example/", data={"password": PASSWORD, "csrf_token": token})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].startswith("/admin"))
        token = self.token()
        r = self.client.post("/admin/connexion?next=//evil.example", data={"password": PASSWORD, "csrf_token": token})
        self.assertTrue(r.headers["Location"].startswith("/admin"))

    def test_headers_and_no_inline_styles(self):
        r = self.client.get("/")
        csp = r.headers["Content-Security-Policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        event = self.create_event()
        pages = ["/", f"/concert/{event['slug']}", "/admin/", "/admin/concerts/nouveau", "/admin/controle",
                 "/admin/reglages", f"/admin/concerts/{event['id']}/commandes", f"/admin/concerts/{event['id']}/vente-directe",
                 f"/admin/concerts/{event['id']}/modifier"]
        for path in pages:
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotRegex(html, r'\sstyle="', f"style en ligne sur {path}")
            self.assertNotRegex(html, r'\son[a-z]+="', f"gestionnaire en ligne sur {path}")
            self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>", f"script en ligne sur {path}")

    def test_scan_page_allows_only_cdnjs_extra(self):
        self.login()
        csp = self.client.get("/admin/controle").headers["Content-Security-Policy"]
        self.assertIn("cdnjs.cloudflare.com", csp)
        csp_home = self.client.get("/").headers["Content-Security-Policy"]
        self.assertNotIn("cdnjs.cloudflare.com", csp_home)

    def test_ticket_codes_are_unguessable_and_private(self):
        self.assertEqual(self.client.get("/billet/SB-AAAA-AAAA-AAAA-AAAA").status_code, 404)
        self.assertEqual(self.client.get("/commande/pas-un-vrai-jeton").status_code, 404)
        self.assertIsNone(normalize_code("SB-0000-0000-0000-0000"))  # alphabet sans 0/1/I/L/O/U

    def test_html_is_escaped(self):
        event = self.create_event(title="<script>alert(1)</script>")
        html = self.client.get(f"/concert/{event['slug']}").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_honeypot_blocks_bots(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        client = self.app.test_client()
        token = csrf_from(client.get(f"/concert/{event['slug']}").get_data(as_text=True))
        r = client.post(f"/concert/{event['slug']}/commander", data={
            "csrf_token": token, "website": "http://spam", "name": "Bot", "phone": "+224622112233", f"qty_{std}": "1"})
        self.assertEqual(r.status_code, 400)

    def test_order_validation(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        _, r = self.order(event, {std: 1}, name="", phone="abc", email="pas-un-email")
        self.assertEqual(r.status_code, 200)
        _, r = self.order(event, {std: 0})
        self.assertEqual(r.status_code, 200)
        _, r = self.order(event, {std: 50})
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"], 0)

    def test_visa_unavailable(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        client = self.app.test_client()
        token = csrf_from(client.get(f"/concert/{event['slug']}").get_data(as_text=True))
        r = client.post(f"/concert/{event['slug']}/commander", data={
            "csrf_token": token, "name": "Test", "phone": "+224622112233", f"qty_{std}": "1", "method": "visa"})
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"], 0)

    def test_csv_export_neutralises_formulas(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        _, r = self.order(event, {std: 1}, name="=HYPERLINK(\"http://x\")")
        t = r.headers["Location"].rsplit("/", 1)[1]
        self.confirm(event, t)
        csv = self.client.get(f"/admin/concerts/{event['id']}/export.csv").get_data(as_text=True)
        self.assertIn("'=HYPERLINK", csv)
        self.assertNotIn(";=HYPERLINK", csv)


class ConcurrencyTests(Base):
    def test_simultaneous_scans_admit_only_once(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        _, r = self.order(event, {std: 1})
        self.confirm(event, r.headers["Location"].rsplit("/", 1)[1])
        with self.app.app_context():
            code = get_db().execute("SELECT code FROM tickets").fetchone()["code"]
        results = []

        def worker():
            with self.app.app_context():
                results.append(services.scan_ticket(get_db(), code, event["id"])["status"])

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(results.count("used"), 11)

    def test_simultaneous_orders_never_oversell(self):
        event = self.create_event(cats=(("Standard", "1000", "5"),))
        (std,) = self.cat_ids(event)
        outcomes = []

        def worker(i):
            with self.app.app_context():
                try:
                    services.create_order(get_db(), event["id"], {std: 1},
                                          {"name": f"Client {i}", "email": "", "phone": "+224622112233"},
                                          "om", "fr", 12, 6)
                    outcomes.append("ok")
                except services.OrderError as exc:
                    outcomes.append(exc.code)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(15)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(outcomes.count("ok"), 5)
        self.assertEqual(outcomes.count("sold_out"), 10)


class EventAdminTests(Base):
    def test_poster_upload_and_rejects_non_images(self):
        from PIL import Image
        self.login()
        buf = io.BytesIO()
        Image.new("RGB", (800, 1200), (200, 30, 30)).save(buf, "PNG")
        buf.seek(0)
        token = self.token(path="/admin/concerts/nouveau")
        base = {"csrf_token": token, "title": "Avec affiche", "date": "2099-03-01", "time": "19:00", "city": "Paris",
                "currency": "EUR", "pay_om": "1", "cat_id": [""], "cat_name": ["Standard"], "cat_price": ["25,50"],
                "cat_capacity": ["50"]}
        r = self.client.post("/admin/concerts/nouveau", data={**base, "poster": (buf, "affiche.png")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            ev = get_db().execute("SELECT * FROM events WHERE title = 'Avec affiche'").fetchone()
            cat = get_db().execute("SELECT * FROM categories WHERE event_id = ?", (ev["id"],)).fetchone()
        self.assertTrue(ev["poster"].endswith(".jpg"))
        self.assertEqual(cat["price"], 2550)                       # 25,50 € stockés en centimes
        self.assertTrue((Path(self.app.config["UPLOAD_DIR"]) / ev["poster"]).exists())
        bad = self.client.post("/admin/concerts/nouveau",
                               data={**base, "title": "Faux fichier", "poster": (io.BytesIO(b"<?php echo 1;"), "x.png")},
                               content_type="multipart/form-data")
        self.assertEqual(bad.status_code, 200)
        self.assertIn("pas une image valide", bad.get_data(as_text=True))

    def test_validation_errors(self):
        self.login()
        token = self.token(path="/admin/concerts/nouveau")
        r = self.client.post("/admin/concerts/nouveau", data={
            "csrf_token": token, "title": "", "date": "pas une date", "time": "", "city": "", "currency": "GNF",
            "pay_om": "1", "cat_id": [""], "cat_name": ["Std"], "cat_price": ["-5"], "cat_capacity": ["0"]})
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Indique le nom du concert", html)
        self.assertIn("Prix invalide", html)

    def test_edit_keeps_old_orders_price_and_blocks_capacity_below_sold(self):
        event = self.create_event(cats=(("Standard", "1000", "10"),))
        (std,) = self.cat_ids(event)
        _, r = self.order(event, {std: 4})
        t = r.headers["Location"].rsplit("/", 1)[1]
        self.confirm(event, t)
        token = self.token(path=f"/admin/concerts/{event['id']}/modifier")
        form = {"csrf_token": token, "title": event["title"], "date": "2099-02-13", "time": "20:00", "city": "Conakry",
                "currency": "GNF", "pay_om": "1", "cat_id": [str(std)], "cat_name": ["Standard"],
                "cat_price": ["2000"], "cat_capacity": ["3"]}
        r = self.client.post(f"/admin/concerts/{event['id']}/modifier", data=form)
        self.assertEqual(r.status_code, 200)                       # 3 places < 4 vendues : refusé
        form["cat_capacity"] = ["10"]
        r = self.client.post(f"/admin/concerts/{event['id']}/modifier", data=form)
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            order = get_db().execute("SELECT total FROM orders").fetchone()
            cat = get_db().execute("SELECT price FROM categories").fetchone()
        self.assertEqual(order["total"], 4000)                     # ancienne commande inchangée
        self.assertEqual(cat["price"], 2000)

    def test_cannot_delete_event_with_orders(self):
        event = self.create_event()
        std, _ = self.cat_ids(event)
        self.order(event, {std: 1})
        token = self.token(path="/admin/")
        self.client.post(f"/admin/concerts/{event['id']}/supprimer", data={"csrf_token": token})
        with self.app.app_context():
            self.assertIsNotNone(services.get_event(get_db(), event["id"]))

    def test_change_password_and_om_number(self):
        self.login()
        token = self.token(path="/admin/reglages")
        self.client.post("/admin/reglages", data={"csrf_token": token, "action": "om", "om_number": "+224 621 00 00 00"})
        page = self.client.get("/admin/reglages").get_data(as_text=True)
        self.assertIn("+224621000000", page)
        r = self.client.post("/admin/reglages", data={"csrf_token": token, "action": "password", "current": PASSWORD,
                                                      "new": "un-nouveau-mot-de-passe", "again": "un-nouveau-mot-de-passe"})
        self.assertEqual(r.status_code, 302)
        fresh = self.app.test_client()
        t = csrf_from(fresh.get("/admin/connexion").get_data(as_text=True))
        ok = fresh.post("/admin/connexion", data={"password": "un-nouveau-mot-de-passe", "csrf_token": t})
        self.assertEqual(ok.status_code, 302)


class UtilTests(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(parse_price("150 000", "GNF"), 150000)
        self.assertEqual(parse_price("150000,5", "GNF"), None)     # pas de centimes en GNF
        self.assertEqual(parse_price("25,5", "EUR"), 2550)
        self.assertEqual(parse_price("0", "GNF"), None)
        self.assertEqual(parse_price("abc", "GNF"), None)

    def test_codes(self):
        from safebillet.util import new_ticket_code
        code = new_ticket_code()
        self.assertEqual(normalize_code(code), code)
        self.assertEqual(normalize_code(code.lower().replace("-", "")), code)


if __name__ == "__main__":
    unittest.main()
