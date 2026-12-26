"""Pruebas de multi-ID (una orden con recargas para varios jugadores).
No requiere Flask ni base de datos: extrae las funciones por ast y las ejecuta con dobles.
Uso: python3 test_multi_id.py"""
import ast, json, types, unittest


def _extract(path, names, nested_in=None):
    tree = ast.parse(open(path, encoding="utf-8").read())
    scope = tree.body
    if nested_in:
        scope = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == nested_in).body
    nodes = [n for n in scope if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == set(names), names
    return ast.Module(body=nodes, type_ignores=[])


class Order:
    def __init__(self, **kw):
        self.id = 7; self.customer_id = ""; self.customer_zone = ""; self.items_json = ""; self.item_id = None
        self.__dict__.update(kw)


class Mapping:
    remote_product_id = 1; remote_package_id = 2; remote_label = "x"
    direct_to_script = False; direct_to_pin = False


def load_app_funcs():
    g = {"json": json, "_load_order_automation_state": lambda o: {},
         "_get_auto_mappings_for_item_ids": lambda ids: {i: Mapping() for i in ids},
         "_unit_delivery_source": lambda u: "revendedores_api",
         "GamePackageItem": types.SimpleNamespace(query=types.SimpleNamespace(get=lambda i: None)),
         "StorePackage": None, "db": types.SimpleNamespace(session=types.SimpleNamespace(
             query=lambda *a: (_ for _ in ()).throw(Exception("sin db")))),
         }
    names = ["_unit_player", "_order_player_groups", "_order_players_text", "_get_order_item_entries",
             "_entry_player_fields", "_legacy_auto_unit_seed", "_build_order_auto_recharge_units", "_parse_raw_order_items"]
    exec(compile(_extract("app.py", names), "app.py", "exec"), g)
    return g


class MultiId(unittest.TestCase):
    def setUp(self):
        self.g = load_app_funcs()

    def order(self, items, cid="111", zone=""):
        return Order(customer_id=cid, customer_zone=zone, items_json=json.dumps(items))

    def test_units_por_id(self):
        o = self.order([{"item_id": 1, "qty": 2, "title": "100"},
                        {"item_id": 2, "qty": 1, "title": "520", "customer_id": "222", "customer_zone": "9"}])
        units = self.g["_build_order_auto_recharge_units"](o)
        self.assertEqual([(u["player_id"], u["player_zone"]) for u in units],
                         [("111", ""), ("111", ""), ("222", "9")])
        self.assertEqual([u["external_order_id"] for u in units], ["INE-7-1", "INE-7-2", "INE-7-3"])
        self.assertEqual(self.g["_order_players_text"](o), "ID 111: 2× 100 · ID 222/9: 1× 520")

    def test_estado_guardado_no_pisa_player_id(self):
        o = self.order([{"item_id": 2, "qty": 1, "customer_id": "222"}])
        state = {"units": [{"unit_key": "1:2:1", "status": "completed", "player_id": "999"}]}
        u = self.g["_build_order_auto_recharge_units"](o, state)[0]
        self.assertEqual(u["player_id"], "222"); self.assertEqual(u["status"], "completed")

    def test_compat_sin_customer_id_en_items(self):
        o = self.order([{"item_id": 1, "qty": 2}], zone="5")
        units = self.g["_build_order_auto_recharge_units"](o)
        self.assertTrue(all(u["player_id"] == "111" and u["player_zone"] == "5" for u in units))
        self.assertEqual(self.g["_order_players_text"](o), "")
        self.assertEqual(self.g["_unit_player"]({}, o), ("111", "5"))  # unidad vieja/minijuego

    def test_validacion(self):
        f = self.g["_entry_player_fields"]
        self.assertEqual(f({"customer_id": " 12 "}), ("12", "", None))
        self.assertIsNotNone(f({"customer_id": "ab"})[2])
        self.assertIsNotNone(f({"customer_id": "1", "customer_zone": "x"})[2])
        self.assertIsNotNone(f({"customer_zone": "1"})[2])
        self.assertEqual(f({"item_id": 1}), ("", "", None))


class LevelPass(unittest.TestCase):
    def setUp(self):
        src = _extract("level_pass.py", ["order_error", "_order_error_one"], nested_in="init_level_pass")
        item = lambda i: types.SimpleNamespace(id=i)
        self.rows = {"111": types.SimpleNamespace(levels="1,2"), "222": types.SimpleNamespace(levels="1")}
        self.calls = []
        class Q:
            def __init__(s, rows): s.rows = rows
            def filter_by(s, player_id): return types.SimpleNamespace(first=lambda: s.rows.get(player_id))
        g = {"enabled_for": lambda gid: True,
             "GamePackageItem": types.SimpleNamespace(query=types.SimpleNamespace(get=lambda i: item(int(i)))),
             "item_level_for": lambda it: it.id,  # item_id == nivel
             "LevelPassCheck": types.SimpleNamespace(query=Q(self.rows)),
             "_is_fresh_result": lambda r: True,
             "_from_csv": lambda v: [int(x) for x in v.split(",") if x],
             "OPEN_ORDER_HOURS": 1, "datetime": __import__("datetime").datetime,
             "timedelta": __import__("datetime").timedelta,
             "Order": types.SimpleNamespace(customer_id=None, items_json=types.SimpleNamespace(like=lambda x: None),
                                            status=types.SimpleNamespace(in_=lambda x: None),
                                            created_at=types.SimpleNamespace(__gt__=lambda s, o: None)),
             "db": types.SimpleNamespace(or_=lambda *a: None)}
        # Se evita la consulta de órdenes abiertas sustituyéndola por una lista vacía.
        code = compile(src, "level_pass.py", "exec")
        exec(code, g)
        self.g = g

    def test_cada_pase_contra_su_id(self):
        import re
        # Sustituye la consulta de órdenes abiertas (requiere BD) por vacío.
        self.g["Order"] = types.SimpleNamespace(
            customer_id=1, items_json=types.SimpleNamespace(like=lambda x: 1),
            status=types.SimpleNamespace(in_=lambda x: 1), created_at=types.SimpleNamespace(__gt__=lambda *a: 1))
        class Dummy:  # Order.query.filter(...).all()
            pass
        self.g["Order"].query = types.SimpleNamespace(filter=lambda *a: types.SimpleNamespace(all=lambda: []))
        oe = self.g["order_error"]
        self.g["Order"].created_at = types.SimpleNamespace()
        # created_at > since necesita comparación: usamos un objeto con __gt__
        class Col:
            def __gt__(self, o): return 1
        self.g["Order"].created_at = Col()
        ok = [{"item_id": 2, "qty": 1}, {"item_id": 1, "qty": 1, "customer_id": "222"}]
        self.assertIsNone(oe(5, "111", ok))
        bad = [{"item_id": 2, "qty": 1, "customer_id": "222"}]  # 222 solo tiene el pase 1
        self.assertIn("2", oe(5, "111", bad) or "")
        self.assertIsNone(oe(5, "111", [{"item_id": 2, "qty": 1}]))  # compat: un solo ID


if __name__ == "__main__":
    unittest.main()
