"""Pruebas de «Corregir ID» (/admin/orders/<id>/player-id): orden con la recarga fallida por ID incorrecto.
Sin Flask ni base de datos: extrae las funciones por ast y las ejecuta con dobles.
Uso: python3 test_corregir_id.py"""
import ast, json, re, types, unittest
from datetime import datetime

import test_multi_id as base


def load():
    g = base.load_app_funcs()
    tree = ast.parse(open("app.py", encoding="utf-8").read())
    nodes = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in (
        "admin_orders_update_player_id", "_load_order_automation_state", "_save_order_automation_state"))
        or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "_ADMIN_PLAYER_ID_RE" for t in n.targets))]
    assert len(nodes) == 4
    g.update(re=re, datetime=datetime, app=types.SimpleNamespace(route=lambda *a, **k: (lambda f: f)),
             jsonify=lambda d: d)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "app.py", "exec"), g)
    return g


class CorregirId(unittest.TestCase):
    def setUp(self):
        self.g = load()
        self.enviados, self.commits = [], []
        self.orden = base.Order(id=5181, customer_id="268206245", status="approved", customer_name="x",
                                items_json=json.dumps([{"item_id": 4, "qty": 1, "title": "1060"}]))
        self.orden.automation_json = json.dumps({"units": [{
            "unit_key": "1:4:1", "status": "failed", "attempt_count": 9, "external_order_id": "INE-5181",
            "error": "ID de jugador incorrecto o no encontrado."}]})
        g = self.g
        g["session"] = {"user": {"role": "admin", "email": "admin@x"}}
        g["Order"] = types.SimpleNamespace(query=types.SimpleNamespace(get=lambda i: self.orden))
        g["db"] = types.SimpleNamespace(session=types.SimpleNamespace(refresh=lambda o: None,
                                                                      commit=lambda: self.commits.append(1)))
        g["_order_dispatch_lock_acquire"] = lambda oid: True
        g["_order_dispatch_lock_release"] = lambda h, oid: None
        g["_send_order_completed_email_if_needed"] = lambda o: None

        def enviar(o, binance_auto=False):
            u = json.loads(o.automation_json)["units"][0]
            self.enviados.append((o.customer_id, u["external_order_id"], u["attempt_count"]))
            return {"ok": True, "summary": {"total_units": 1, "completed_units": 1}}
        g["_dispatch_order_auto_recharges"] = enviar

    def llamar(self, datos, res=None):
        self.g["request"] = types.SimpleNamespace(get_json=lambda silent=True: datos)
        r = self.g["admin_orders_update_player_id"](5181)
        return r if isinstance(r, dict) else r[0]

    def test_corrige_y_reenvia_con_id_externo_nuevo(self):
        r = self.llamar({"player_id": "2682063245"})
        self.assertTrue(r["ok"] and r["dispatched"])
        self.assertEqual(self.orden.customer_id, "2682063245")
        self.assertEqual(self.orden.customer_name, "")
        self.assertEqual(self.enviados, [("2682063245", "INE-5181-ID1", 0)])
        estado = json.loads(self.orden.automation_json)
        self.assertEqual(estado["player_id_changes"][0]["old"], "268206245")
        # una segunda corrección no repite el id externo
        self.orden.automation_json = json.dumps({**estado, "units": [{**estado["units"][0], "status": "failed"}]})
        self.llamar({"player_id": "2682063246"})
        self.assertEqual(self.enviados[-1][1], "INE-5181-ID2")

    def test_no_toca_recargas_entregadas_ni_en_curso(self):
        for estado in ("completed", "processing"):
            self.orden.automation_json = json.dumps({"units": [{"unit_key": "1:4:1", "status": estado}]})
            r = self.llamar({"player_id": "2682063245"})
            self.assertFalse(r["ok"], estado)
            self.assertEqual(self.orden.customer_id, "268206245")
        self.assertEqual(self.enviados, [])

    def test_orden_pendiente_cambia_sin_enviar(self):
        self.orden.status = "pending"
        r = self.llamar({"player_id": "2682063245"})
        self.assertTrue(r["ok"])
        self.assertFalse(r["dispatched"])
        self.assertEqual(self.enviados, [])

    def test_varios_ids_cambia_solo_el_indicado(self):
        self.orden.items_json = json.dumps([{"item_id": 4, "qty": 1, "customer_id": "111"},
                                            {"item_id": 5, "qty": 1, "customer_id": "222"}])
        self.orden.customer_id = "111"
        self.orden.automation_json = json.dumps({"units": [
            {"unit_key": "1:4:1", "status": "completed", "external_order_id": "INE-5181-1"},
            {"unit_key": "2:5:1", "status": "failed", "external_order_id": "INE-5181-2", "attempt_count": 8}]})
        r = self.llamar({"player_id": "3333", "old_player_id": "222"})
        self.assertTrue(r["ok"])
        items = json.loads(self.orden.items_json)
        self.assertEqual([i["customer_id"] for i in items], ["111", "3333"])
        units = json.loads(self.orden.automation_json)["units"]
        self.assertEqual(units[0]["external_order_id"], "INE-5181-1")
        self.assertEqual(units[1]["external_order_id"], "INE-5181-2-ID1")

    def test_id_invalido_y_no_admin(self):
        self.assertFalse(self.llamar({"player_id": "12 3;drop"})["ok"])
        self.g["session"] = {"user": {"role": "user"}}
        self.assertFalse(self.llamar({"player_id": "2682063245"})["ok"])


if __name__ == "__main__":
    unittest.main()
