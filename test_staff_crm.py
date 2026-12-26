"""Pruebas del CRM de WhatsApp de staff_app con un puente falso (sin base real).

    python -m unittest test_staff_crm
"""
import json
import os
import unittest

os.environ.setdefault("PUENTE_TOKEN", "tok-puente-secreto")
os.environ.setdefault("FLOP_ADMIN_TOKEN", "tok-flop-secreto")

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash

import staff_app


class FakeModel:  # modelos de la tienda que init_staff solo necesita como nombres
    pass


def build():
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False)
    db = SQLAlchemy(app)
    store = {k: FakeModel for k in ("Order", "BankPayment", "StorePackage", "GamePackageItem", "RevendedoresItemMapping")}
    store["get_config_value"] = lambda k, d="": d
    parts = staff_app.init_staff(app, db, store)
    with app.app_context():
        P = parts["StaffProfile"]
        db.session.add_all([P(name="Inefable", password_hash=generate_password_hash("claveadmin1"), is_admin=True),
                            P(name="Ander", password_hash=generate_password_hash("claveander1"), is_admin=False)])
        db.session.commit()
    app.parts = parts
    return app


class CrmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = build()

    def setUp(self):
        self.c = self.app.test_client()
        self.calls = []
        self.app.parts["crm_hits"].clear()
        self.reply = lambda m, u, p, b: (200, "application/json", b"[]")

        def fake(method, url, headers, params=None, body=None, timeout=5):
            self.calls.append((method, url, headers, params, body, timeout))
            return self.reply(method, url, params, body)
        self._orig = staff_app._crm_http
        staff_app._crm_http = fake

    def tearDown(self):
        staff_app._crm_http = self._orig

    def login(self, pid):
        r = self.c.post("/staff/api/login", json={"profile_id": pid, "password": "claveadmin1" if pid == 1 else "claveander1"})
        return {"Authorization": "Bearer " + r.get_json()["token"]}

    def test_requires_auth(self):
        self.assertEqual(self.c.get("/staff/api/crm/numeros").status_code, 401)

    def test_numeros_and_admin_only(self):
        self.reply = lambda *a: (200, "application/json", json.dumps([{"id": "n1", "telefono": "58412", "estado": "conectado"}]).encode())
        ander = self.login(2)
        r = self.c.get("/staff/api/crm/numeros", headers=ander)
        self.assertEqual(r.get_json()["numeros"][0]["id"], "n1")
        self.assertEqual(self.c.post("/staff/api/crm/numeros", json={"telefono": "584121234567"}, headers=ander).status_code, 403)
        self.assertEqual(self.c.delete("/staff/api/crm/numeros/n1", headers=ander).status_code, 403)
        self.assertEqual(self.c.post("/staff/api/crm/config", json={"solo_noche": True}, headers=ander).status_code, 403)
        # el token del puente va al puente, nunca al navegador
        self.assertEqual(self.calls[0][2]["Authorization"], "Bearer tok-puente-secreto")
        self.assertNotIn("tok-puente-secreto", r.get_data(as_text=True))

    def test_vincular(self):
        adm = self.login(1)
        self.reply = lambda *a: (200, "application/json", b'{"id":"n2","codigo":"ABCD-EFGH"}')
        bad = self.c.post("/staff/api/crm/numeros", json={"telefono": "12"}, headers=adm)
        self.assertEqual(bad.status_code, 400)
        ok = self.c.post("/staff/api/crm/numeros", json={"telefono": "+58 412-123 4567"}, headers=adm)
        self.assertEqual(ok.get_json()["codigo"], "ABCD-EFGH")
        self.assertEqual(self.calls[-1][4], {"telefono": "584121234567"})
        self.assertEqual(self.calls[-1][5], 30)

    def test_vincular_qr(self):
        png = "data:image/png;base64,AAAA"
        self.reply = lambda *a: (200, "application/json", json.dumps({"id": "qr-0123456789ab", "qr_png": png, "qr": "TXT"}).encode())
        self.assertEqual(self.c.post("/staff/api/crm/numeros", json={"modo": "qr"}, headers=self.login(2)).status_code, 403)
        adm = self.login(1)
        r = self.c.post("/staff/api/crm/numeros", json={"modo": "qr"}, headers=adm).get_json()
        self.assertEqual((r["id"], r["qr_png"], r["qr"]), ("qr-0123456789ab", png, "TXT"))
        self.assertEqual(self.calls[-1][4], {"modo": "qr"})
        self.assertEqual(self.calls[-1][5], 30)
        # un png que no sea data:image/png se descarta
        self.reply = lambda *a: (200, "application/json", b'{"id":"qr-0123456789ab","qr_png":"javascript:x"}')
        self.assertIsNone(self.c.post("/staff/api/crm/numeros", json={"modo": "qr"}, headers=adm).get_json()["qr_png"])

    def test_qr_estado(self):
        url = "/staff/api/crm/numeros/qr-0123456789ab/qr"
        self.assertEqual(self.c.get(url, headers=self.login(2)).status_code, 403)
        adm = self.login(1)
        self.reply = lambda *a: (200, "application/json", b'{"estado":"vinculando","qr_png":"data:image/png;base64,BB","qr":"T","telefono":null}')
        r = self.c.get(url, headers=adm).get_json()
        self.assertEqual((r["estado"], r["qr_png"], r["telefono"]), ("vinculando", "data:image/png;base64,BB", None))
        self.assertEqual(self.calls[-1][:2], ("GET", self.calls[-1][1]))
        self.assertTrue(self.calls[-1][1].endswith("/crm/numeros/qr-0123456789ab/qr"))
        self.reply = lambda *a: (200, "application/json", b'{"estado":"conectado","telefono":"584121234567"}')
        r = self.c.get(url, headers=adm).get_json()
        self.assertEqual((r["estado"], r["telefono"], r["qr_png"]), ("conectado", "584121234567", None))
        self.assertEqual(self.c.get("/staff/api/crm/numeros/a%20b/qr", headers=adm).status_code in (400, 404), True)
        self.reply = lambda *a: (404, "application/json", b'{"error":{"message":"x"}}')
        self.assertGreaterEqual(self.c.get(url, headers=adm).status_code, 400)

    def test_enviar_valida_y_pone_autor(self):
        ander = self.login(2)
        self.reply = lambda *a: (200, "application/json", b'{"id":"m1"}')
        url = "/staff/api/crm/chats/n1/584120000000/enviar"
        self.assertEqual(self.c.post(url, json={"texto": "  "}, headers=ander).status_code, 400)
        self.assertEqual(self.c.post(url, json={"texto": "x" * 4001}, headers=ander).status_code, 400)
        r = self.c.post(url, json={"texto": "hola", "autor": "Inefable"}, headers=ander)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(self.calls[-1][4], {"texto": "hola", "autor": "Ander"})
        self.assertEqual(self.c.post("/staff/api/crm/chats/n1/..%2Fx/enviar", json={"texto": "a"}, headers=ander).status_code in (400, 404), True)

    def test_mensajes_params(self):
        ander = self.login(2)
        self.c.get("/staff/api/crm/chats/n1/5841/mensajes?antes=1700000000&limite=500", headers=ander)
        self.assertEqual(self.calls[-1][3], {"antes": "1700000000", "limite": 100})
        self.assertEqual(self.c.get("/staff/api/crm/chats/n1/5841/mensajes?antes=abc", headers=ander).status_code, 400)

    def test_media_proxy(self):
        ander = self.login(2)
        self.reply = lambda *a: (200, "image/jpeg; charset=x", b"\xff\xd8bytes")
        r = self.c.get("/staff/api/crm/media/wamid.ABC", headers=ander)
        self.assertEqual((r.status_code, r.mimetype, r.data), (200, "image/jpeg", b"\xff\xd8bytes"))
        self.reply = lambda *a: (200, "text/html", b"<script>")
        self.assertEqual(self.c.get("/staff/api/crm/media/x1", headers=ander).mimetype, "application/octet-stream")

    def test_turno_y_config(self):
        adm = self.login(1)
        self.reply = lambda *a: (200, "application/json", b'{"modo":"persona","bot_activo":false,"pausa":true}')
        self.assertEqual(self.c.get("/staff/api/crm/turno/5841", headers=adm).get_json()["modo"], "persona")
        self.assertEqual(self.calls[-1][2]["X-Flop-Admin"], "tok-flop-secreto")
        self.assertEqual(self.c.post("/staff/api/crm/turno/5841", json={"modo": "x"}, headers=adm).status_code, 400)
        self.assertTrue(self.c.post("/staff/api/crm/turno/5841", json={"modo": "flop"}, headers=adm).get_json()["ok"])
        self.assertEqual(self.calls[-1][4], {"de": "5841", "modo": "flop"})
        self.assertEqual(self.c.post("/staff/api/crm/config", json={"solo_noche": "si"}, headers=adm).status_code, 400)
        self.assertTrue(self.c.post("/staff/api/crm/config", json={"solo_noche": True}, headers=adm).get_json()["solo_noche"])

    def test_upstream_down_and_missing_env(self):
        adm = self.login(1)

        def boom(*a):
            raise ConnectionError("down")
        self.reply = boom
        r = self.c.get("/staff/api/crm/chats", headers=adm)
        self.assertEqual(r.status_code, 503)
        saved = os.environ.pop("PUENTE_TOKEN")
        try:
            r = self.c.get("/staff/api/crm/chats", headers=adm)
            self.assertEqual(r.status_code, 503)
            self.assertIn("no está configurado", r.get_json()["error"])
        finally:
            os.environ["PUENTE_TOKEN"] = saved

    def test_pagina_y_manifest(self):
        r = self.c.get("/staff/crm")
        self.assertEqual(r.status_code, 200)
        self.assertIn("manifest.json", r.get_data(as_text=True))
        self.assertEqual(self.c.get("/staff/crm/manifest.json").get_json()["start_url"], "/staff/crm")
        self.assertEqual(self.c.get("/staff/crm/icon.svg").mimetype, "image/svg+xml")

    def test_rate_limit(self):
        adm = self.login(1)
        codes = {self.c.get("/staff/api/crm/numeros", headers=adm).status_code for _ in range(staff_app.CRM_RATE_MAX + 5)}
        self.assertIn(429, codes)


if __name__ == "__main__":
    unittest.main()
