"""Pases de nivel de Free Fire: qué pases puede comprar cada ID de jugador.

Un pase de nivel solo se puede comprar una vez por cuenta. Antes de vender uno,
la tienda pregunta qué pases tiene disponibles ese ID. La consulta la hace un
navegador en la PC del dueño (repite una acción grabada y lee el texto de la
página); aquí solo se guarda la cola de consultas y el resultado.

  cliente  -> POST /store/levelpass/check    pide revisar su ID (o recibe lo guardado)
  cliente  -> GET  /store/levelpass/status   pregunta si ya está el resultado
  navegador-> GET  /bot/levelpass/next       toma el siguiente ID a revisar
  navegador-> POST /bot/levelpass/result     entrega el texto leído

El ID solo se revisa la primera vez. Después manda lo guardado: cada pase que
Revendedores entrega se descuenta de la lista de ese ID (`consume_units`).

Se engancha al final de app.py con `init_level_pass(app, db, globals())`.
"""

import hmac
import json
import re
import threading
import time
from datetime import datetime, timedelta

from flask import jsonify, request

# Texto que entrega la página consultada: "Paquete de Aumento de Nivel - Nivel 15"
_TEXT_LEVEL_RE = re.compile(r"aumento\s+de\s+nivel\D{0,20}?(\d{1,3})", re.IGNORECASE)
# Título del ítem en la tienda: "Pase de nivel 15"
_ITEM_LEVEL_RE = re.compile(r"pase\s+de\s+nivel\s*(\d{1,3})", re.IGNORECASE)
_PLAYER_ID_RE = re.compile(r"^\d{5,15}$")

PENDING_MAX_SECONDS = 150      # sin señales del navegador en este tiempo: está apagado
QUEUE_MAX_SECONDS = 900        # espera máxima en la fila, aunque el navegador esté trabajando
JOB_SECONDS = 40               # lo que tarda una consulta, para calcular la espera
RUNNING_MAX_SECONDS = 240      # el navegador la tomó pero no entregó nada
EMPTY_RESULT_HOURS = 6         # un resultado sin ningún pase se vuelve a revisar pasado este tiempo
QUEUE_MAX = 25                 # consultas en espera a la vez
IP_CHECK_LIMIT = 8             # consultas nuevas por IP...
IP_CHECK_WINDOW = 600          # ...en estos segundos
OPEN_ORDER_HOURS = 48          # una orden en curso con el mismo pase bloquea otra compra igual

MSG_OFFLINE = "El buscador de pases no está disponible en este momento. Intenta de nuevo en unos minutos."
MSG_FAILED = "No se pudo revisar ese ID. Intenta de nuevo."

_api = {}


def parse_levels(text):
    """Niveles de pase que aparecen en el texto leído por el navegador."""
    found = {int(m) for m in _TEXT_LEVEL_RE.findall(text or "")}
    return sorted(level for level in found if 1 <= level <= 200)


def item_level(title):
    """Nivel del pase según el título del ítem, o None si no es un pase de nivel."""
    match = _ITEM_LEVEL_RE.search(str(title or ""))
    return int(match.group(1)) if match else None


def _csv(levels):
    return ",".join(str(level) for level in sorted(set(levels)))


def _from_csv(value):
    return sorted({int(part) for part in str(value or "").split(",") if part.strip().isdigit()})


def init_level_pass(app, db, g):
    get_config_value = g["get_config_value"]
    set_config_value = g["set_config_value"]
    GamePackageItem = g["GamePackageItem"]
    Order = g["Order"]
    client_ip = g.get("_gift_client_ip") or (lambda: request.remote_addr or "")

    class LevelPassCheck(db.Model):
        __tablename__ = "level_pass_checks"
        id = db.Column(db.Integer, primary_key=True)
        player_id = db.Column(db.String(40), nullable=False, unique=True)
        status = db.Column(db.String(20), nullable=False, default="pending")  # pending|running|done|error
        levels = db.Column(db.String(200), default="")         # pases que todavía puede comprar
        found_levels = db.Column(db.String(200), default="")   # lo que leyó el navegador la primera vez
        error = db.Column(db.String(300), default="")
        requested_at = db.Column(db.DateTime, default=datetime.utcnow)
        claimed_at = db.Column(db.DateTime, nullable=True)
        checked_at = db.Column(db.DateTime, nullable=True)

    with app.app_context():
        try:
            LevelPassCheck.__table__.create(db.engine, checkfirst=True)
        except Exception:
            db.session.rollback()   # otro worker la creó al mismo tiempo

    # ------------------------------------------------------------ utilidades
    def package_ids():
        raw = str(get_config_value("levelpass_package_ids", "1") or "")
        return {int(part) for part in raw.replace(";", ",").split(",") if part.strip().isdigit()}

    def enabled_for(gid):
        try:
            return int(gid) in package_ids()
        except Exception:
            return False

    def item_level_for(item):
        """Nivel del pase si el ítem es un pase de nivel de un juego con la función activa."""
        if not item or not enabled_for(getattr(item, "store_package_id", 0)):
            return None
        return item_level(item.title)

    def _age(moment):
        return (datetime.utcnow() - moment).total_seconds() if moment else 10 ** 9

    _seen = {"saved": 0.0}

    def _mark_bot_seen():
        """Apunta que el navegador dio señales de vida (como mucho una vez cada 20 s)."""
        if time.time() - _seen["saved"] < 20:
            return
        _seen["saved"] = time.time()
        try:
            set_config_value("levelpass_bot_seen", datetime.utcnow().isoformat())
        except Exception:
            db.session.rollback()

    def _bot_alive():
        """El navegador está conectado: preguntó hace poco o está haciendo una consulta."""
        try:
            seen = datetime.fromisoformat(str(get_config_value("levelpass_bot_seen", "") or ""))
            if _age(seen) < PENDING_MAX_SECONDS:
                return True
        except Exception:
            pass
        working = LevelPassCheck.query.filter(
            LevelPassCheck.status == "running",
            LevelPassCheck.claimed_at > datetime.utcnow() - timedelta(seconds=RUNNING_MAX_SECONDS)).first()
        return working is not None

    def _position(row):
        """Puesto en la fila: 1 = es el siguiente (o se está revisando ahora)."""
        if row.status == "running":
            return 1
        since = datetime.utcnow() - timedelta(seconds=QUEUE_MAX_SECONDS)
        ahead = LevelPassCheck.query.filter(
            LevelPassCheck.id != row.id,
            db.or_(
                db.and_(LevelPassCheck.status == "pending", LevelPassCheck.requested_at > since,
                        LevelPassCheck.requested_at < row.requested_at),
                db.and_(LevelPassCheck.status == "running",
                        LevelPassCheck.claimed_at > datetime.utcnow() - timedelta(seconds=RUNNING_MAX_SECONDS)),
            )).count()
        return ahead + 1

    def _settle(row):
        """Cierra como fallida una consulta que el navegador nunca atendió."""
        waited = _age(row.requested_at)
        if row.status == "pending" and (waited > QUEUE_MAX_SECONDS or (
                waited > PENDING_MAX_SECONDS and not _bot_alive())):
            row.status, row.error = "error", MSG_OFFLINE
        elif row.status == "running" and _age(row.claimed_at) > RUNNING_MAX_SECONDS:
            row.status, row.error = "error", MSG_FAILED
        else:
            return
        db.session.commit()

    def _is_fresh_result(row):
        if row.status != "done":
            return False
        if _from_csv(row.found_levels):
            return True   # ya se leyó una vez con pases: vale para siempre
        return _age(row.checked_at) < EMPTY_RESULT_HOURS * 3600

    def _payload(row):
        if row is None:
            return {"ok": True, "status": "none", "levels": []}
        if row.status == "done":
            return {"ok": True, "status": "done", "levels": _from_csv(row.levels)}
        if row.status == "error":
            return {"ok": True, "status": "error", "levels": [], "error": row.error or MSG_FAILED}
        position = _position(row)
        return {"ok": True, "status": "pending", "levels": [], "position": position,
                "wait_seconds": position * JOB_SECONDS}

    _ip_hits = {}
    _ip_lock = threading.Lock()

    def _ip_allowed(ip):
        now = time.time()
        with _ip_lock:
            hits = [t for t in _ip_hits.get(ip, []) if now - t < IP_CHECK_WINDOW]
            allowed = len(hits) < IP_CHECK_LIMIT
            if allowed:
                hits.append(now)
            _ip_hits[ip] = hits
            if len(_ip_hits) > 5000:
                for key in [k for k, v in _ip_hits.items() if not v or now - v[-1] > IP_CHECK_WINDOW]:
                    _ip_hits.pop(key, None)
        return allowed

    def _bot_authorized():
        token = str(get_config_value("levelpass_bot_token", "") or "").strip()
        sent = str(request.headers.get("X-Bot-Token") or "").strip()
        return bool(token and sent and hmac.compare_digest(sent.encode(), token.encode()))

    # ------------------------------------------------------- rutas del cliente
    @app.route("/store/levelpass/check", methods=["POST"])
    def store_levelpass_check():
        data = request.get_json(silent=True) or {}
        player_id = str(data.get("player_id") or "").strip()
        if not enabled_for(data.get("gid")):
            return jsonify({"ok": False, "error": "Este juego no tiene pases de nivel."}), 400
        if not _PLAYER_ID_RE.match(player_id):
            return jsonify({"ok": False, "error": "Escribe un ID de jugador válido."}), 400

        row = LevelPassCheck.query.filter_by(player_id=player_id).first()
        if row is not None:
            _settle(row)
            if _is_fresh_result(row) or row.status in ("pending", "running"):
                return jsonify(_payload(row))

        # Hay que mandar el ID al navegador: es lo único costoso, así que se limita.
        if not _ip_allowed(client_ip()):
            return jsonify({"ok": False, "error": "Demasiadas búsquedas seguidas. Espera unos minutos."}), 429
        waiting = LevelPassCheck.query.filter(
            LevelPassCheck.status == "pending",
            LevelPassCheck.requested_at > datetime.utcnow() - timedelta(seconds=QUEUE_MAX_SECONDS),
        ).count()
        if waiting >= QUEUE_MAX:
            return jsonify({"ok": False, "error": "Hay muchas búsquedas en espera. Intenta en un minuto."}), 429
        try:
            if row is None:
                row = LevelPassCheck(player_id=player_id)
                db.session.add(row)
            row.status, row.error = "pending", ""
            row.requested_at, row.claimed_at = datetime.utcnow(), None
            db.session.commit()
        except Exception:
            db.session.rollback()   # dos pedidos a la vez del mismo ID: gana el primero
            row = LevelPassCheck.query.filter_by(player_id=player_id).first()
        return jsonify(_payload(row))

    @app.route("/store/levelpass/status")
    def store_levelpass_status():
        player_id = str(request.args.get("player_id") or "").strip()
        if not _PLAYER_ID_RE.match(player_id):
            return jsonify({"ok": False, "error": "ID inválido"}), 400
        row = LevelPassCheck.query.filter_by(player_id=player_id).first()
        if row is not None:
            _settle(row)
            if row.status == "done" and not _is_fresh_result(row):
                row = None   # resultado vacío ya viejo: hay que volver a buscar
        return jsonify(_payload(row))

    # ----------------------------------------------------- rutas del navegador
    @app.route("/bot/levelpass/next")
    def bot_levelpass_next():
        if not _bot_authorized():
            return jsonify({"ok": False, "error": "No autorizado"}), 403
        _mark_bot_seen()
        fresh = datetime.utcnow() - timedelta(seconds=QUEUE_MAX_SECONDS)
        for _ in range(3):
            row = (LevelPassCheck.query
                   .filter(LevelPassCheck.status == "pending", LevelPassCheck.requested_at > fresh)
                   .order_by(LevelPassCheck.requested_at.asc()).first())
            if row is None:
                break
            # Solo un navegador se lleva cada consulta.
            taken = LevelPassCheck.query.filter_by(id=row.id, status="pending").update(
                {"status": "running", "claimed_at": datetime.utcnow()}, synchronize_session=False)
            db.session.commit()
            if taken:
                return jsonify({"ok": True, "job": {"id": row.id, "player_id": row.player_id}})
        return jsonify({"ok": True, "job": None})

    @app.route("/bot/levelpass/result", methods=["POST"])
    def bot_levelpass_result():
        if not _bot_authorized():
            return jsonify({"ok": False, "error": "No autorizado"}), 403
        data = request.get_json(silent=True) or {}
        try:
            row = LevelPassCheck.query.get(int(data.get("job_id")))
        except Exception:
            row = None
        _mark_bot_seen()
        if row is None:
            return jsonify({"ok": False, "error": "Consulta desconocida"}), 404
        if row.status != "running":
            # Entrega repetida o fuera de tiempo: lo guardado no se pisa.
            return jsonify({"ok": True, "summary": "consulta ya cerrada"})
        levels = parse_levels(data.get("text")) if isinstance(data.get("text"), str) else []
        # «Sin pases» solo vale si la página llegó a mostrar ese ID. Si no aparece
        # (p. ej. una ventana antibots tapó la página y no se entró a la cuenta),
        # es una consulta fallida: así el cliente puede volver a buscar.
        id_seen = isinstance(data.get("text"), str) and row.player_id in data["text"]
        if data.get("ok") and isinstance(data.get("text"), str) and (levels or id_seen):
            row.status, row.error = "done", ""
            row.levels = row.found_levels = _csv(levels)
            row.checked_at = datetime.utcnow()
            summary = f"ID {row.player_id}: " + (
                "pases " + ", ".join(str(level) for level in levels) if levels else "sin pases disponibles")
        else:
            row.status = "error"
            row.error = MSG_FAILED
            summary = f"ID {row.player_id}: consulta fallida"
        db.session.commit()
        return jsonify({"ok": True, "summary": summary})

    # ------------------------------------------- enganches con las órdenes
    def order_error(gid, player_id, entries, exclude_order_id=None):
        """Motivo por el que la orden no puede llevar esos pases, o None si puede.

        `entries` es la lista de ítems de la orden: [{"item_id", "qty", ...}].
        """
        if not enabled_for(gid):
            return None
        # Multi-ID: cada entrada puede traer su "customer_id"; se valida cada grupo
        # contra su propio ID (las entradas sin ID usan `player_id`).
        groups = {}
        for entry in entries or []:
            own = str((entry or {}).get("customer_id") or "").strip() if isinstance(entry, dict) else ""
            groups.setdefault(own or str(player_id or "").strip(), []).append(entry)
        if groups:
            for group_id, group_entries in groups.items():
                error = _order_error_one(gid, group_id, group_entries, exclude_order_id)
                if error:
                    return error
            return None
        return _order_error_one(gid, player_id, entries, exclude_order_id)  # sin entradas

    def _order_error_one(gid, player_id, entries, exclude_order_id=None):
        wanted = {}
        for entry in entries or []:
            try:
                item = GamePackageItem.query.get(int(entry.get("item_id")))
                qty = max(int(entry.get("qty") or 1), 1)
            except Exception:
                continue
            level = item_level_for(item)
            if level is None:
                continue
            wanted[level] = wanted.get(level, 0) + qty
            wanted.setdefault(("item", level), item.id)
        levels = sorted(key for key in wanted if isinstance(key, int))
        if not levels:
            return None
        if any(wanted[level] > 1 for level in levels):
            return "Cada pase de nivel solo se puede comprar una vez por cuenta."
        player_id = str(player_id or "").strip()
        row = LevelPassCheck.query.filter_by(player_id=player_id).first() if player_id else None
        if row is None or not _is_fresh_result(row):
            return 'Primero toca el pase de nivel y verifica tu ID para ver qué pases puedes comprar.'
        available = set(_from_csv(row.levels))
        missing = [level for level in levels if level not in available]
        if missing:
            return f"Este ID no tiene disponible el pase de nivel {missing[0]}."
        # Una orden del mismo ID que todavía no termina y ya lleva ese pase.
        since = datetime.utcnow() - timedelta(hours=OPEN_ORDER_HOURS)
        item_ids = {wanted[("item", level)]: level for level in levels}
        open_orders = Order.query.filter(
            db.or_(Order.customer_id == player_id,
                   Order.items_json.like(f'%"customer_id": "{player_id}"%')),
            Order.status.in_(("pending", "approved")),
            Order.created_at > since).all()
        for other in open_orders:
            if exclude_order_id and other.id == exclude_order_id:
                continue
            try:
                other_entries = json.loads(other.items_json or "[]") or []
            except Exception:
                other_entries = []
            other_ids = {int(e.get("item_id") or 0) for e in other_entries if isinstance(e, dict)}
            other_ids.add(int(other.item_id or 0))
            for item_id, level in item_ids.items():
                if item_id in other_ids:
                    return f"Ya tienes una orden en curso con el pase de nivel {level} para este ID."
        return None

    def consume_units(order_obj, units):
        """Descuenta del ID los pases de nivel que Revendedores ya entregó.

        Se llama cada vez que se actualizan las unidades de una orden; repetirlo
        no cambia nada. Nunca debe tumbar el cierre de la orden.
        """
        try:
            if not enabled_for(getattr(order_obj, "store_package_id", 0)):
                return
            order_pid = str(getattr(order_obj, "customer_id", "") or "").strip()
            done_by_player = {}
            for unit in units or []:
                if str(unit.get("status") or "") != "completed":
                    continue
                level = item_level_for(GamePackageItem.query.get(int(unit.get("store_item_id") or 0)))
                if level is not None:
                    # Multi-ID: cada unidad descuenta del ID de su jugador.
                    pid = str(unit.get("player_id") or "").strip() or order_pid
                    done_by_player.setdefault(pid, set()).add(level)
            for player_id, done in done_by_player.items():
                if not done or not player_id:
                    continue
                row = LevelPassCheck.query.filter_by(player_id=player_id).first()
                if row is None:
                    continue
                left = [level for level in _from_csv(row.levels) if level not in done]
                if _csv(left) != (row.levels or ""):
                    row.levels = _csv(left)   # se guarda con el commit de la orden
        except Exception as exc:
            try:
                app.logger.warning("level_pass consume_units: %s", exc)
            except Exception:
                pass

    _api.update(order_error=order_error, consume_units=consume_units, item_level_for=item_level_for,
                enabled_for=enabled_for, model=LevelPassCheck)
    return _api
