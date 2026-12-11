"""Ruleta en vivo de la app «Inefable Juegos».

Los clientes inscriben su ID de jugador (verificado) y cada inscrito ocupa un
gajo de la rueda. El dueño la lanza desde la app y el servidor elige al ganador.

Premio:
  - "auto":   una recarga del catálogo. Al ganar se crea una orden gratis y sale
              por la misma vía que el sorteo diario (recarga automática).
  - "manual": texto libre. El dueño lo entrega por su cuenta y pulsa «Aprobar».

Quién gestiona: las cuentas de APP_WHEEL_ADMIN_EMAILS (por defecto
yorbitub@gmail.com), y solo si la cuenta está enlazada a Google: así el correo
está demostrado (una cuenta de contraseña se puede registrar con cualquier
correo sin verificarlo).

Garantías: un ID por ronda (UNIQUE), una ronda se lanza una sola vez (UPDATE
condicional open → drawing) y el premio automático se crea una sola vez por
ronda (UPDATE condicional sobre order_id).
"""

import os
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import jsonify, request, session
from sqlalchemy.exc import IntegrityError

MAX_PUBLIC_NAMES = 60
MAX_ADMIN_ENTRIES = 500
MAX_ENTRIES_PER_ROUND = 5000
MAX_REGS_PER_IP = 5
ORDER_NONE, ORDER_RESERVED = 0, -1


def _ms(dt) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000) if dt else 0


def init_app_wheel(app, db, store):
    """`store` es el globals() de app.py."""

    User = store["User"]
    Order = store["Order"]
    StorePackage = store["StorePackage"]
    GamePackageItem = store["GamePackageItem"]
    BlockedCustomer = store["BlockedCustomer"]
    GiftCode = store["GiftCode"]

    def F(name):
        return store[name]

    admin_emails = {
        e.strip().lower()
        for e in (os.environ.get("APP_WHEEL_ADMIN_EMAILS") or "yorbitub@gmail.com").split(",")
        if e.strip()
    }

    class WheelRound(db.Model):
        __tablename__ = "app_wheel_rounds"
        id = db.Column(db.Integer, primary_key=True)
        status = db.Column(db.String(12), default="open", index=True)  # open | drawing | done
        store_package_id = db.Column(db.Integer, nullable=False)
        prize_type = db.Column(db.String(8), default="manual")  # auto | manual
        prize_item_id = db.Column(db.Integer, nullable=True)
        prize_title = db.Column(db.String(200), default="")
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        drawn_at = db.Column(db.DateTime, nullable=True)
        drawing_at = db.Column(db.DateTime, nullable=True)
        participants = db.Column(db.Integer, default=0)
        winner_entry_id = db.Column(db.Integer, nullable=True)
        winner_player_id = db.Column(db.String(120), default="")
        winner_zone_id = db.Column(db.String(120), default="")
        winner_nickname = db.Column(db.String(200), default="")
        order_id = db.Column(db.Integer, default=ORDER_NONE)  # 0 sin orden, -1 creándose
        delivered = db.Column(db.Boolean, default=False)
        delivered_at = db.Column(db.DateTime, nullable=True)
        delivery_note = db.Column(db.String(300), default="")

    class WheelEntry(db.Model):
        __tablename__ = "app_wheel_entries"
        __table_args__ = (db.UniqueConstraint("round_id", "player_id", name="uq_app_wheel_round_player"),)
        id = db.Column(db.Integer, primary_key=True)
        round_id = db.Column(db.Integer, nullable=False, index=True)
        player_id = db.Column(db.String(120), nullable=False)
        zone_id = db.Column(db.String(120), default="")
        nickname = db.Column(db.String(200), default="")
        user_id = db.Column(db.Integer, nullable=True)
        ip = db.Column(db.String(64), default="", index=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow)

    with app.app_context():
        for model in (WheelRound, WheelEntry):
            try:
                model.__table__.create(db.engine, checkfirst=True)
            except Exception:
                pass  # otro worker la creó a la vez

    # ------------------------------------------------------------- utilidades
    def _err(message, status=400):
        return jsonify({"ok": False, "error": message}), status

    def _cfg():
        g = F("get_config_value")

        def _int(key):
            try:
                return int(g(key, "0") or 0)
            except Exception:
                return 0

        ptype = (g("app_wheel_prize_type", "manual") or "manual").strip()
        return {
            "enabled": g("app_wheel_enabled", "0") == "1",
            "gid": max(_int("app_wheel_gid"), 0),
            "prize_type": ptype if ptype in ("auto", "manual") else "manual",
            "prize_item_id": max(_int("app_wheel_prize_item_id"), 0),
            "prize_text": (g("app_wheel_prize_text", "") or "").strip()[:200],
        }

    def _is_admin() -> bool:
        u = session.get("user") or {}
        if u.get("role") != "user" or not u.get("user_id"):
            return False
        try:
            row = db.session.get(User, int(u["user_id"]))
        except Exception:
            return False
        return bool(row and (row.email or "").strip().lower() in admin_emails
                    and (row.google_sub or "").strip())

    def _item_title(item) -> str:
        title = (item.title or "").strip()
        if (item.subtitle or "").strip():
            title = f"{title} {item.subtitle.strip()}".strip()
        return title

    def _requires_zone(gid) -> bool:
        try:
            return bool(F("_package_effective_requires_zone")(int(gid)))
        except Exception:
            return False

    def _current_round():
        """La ronda en curso: la última (abierta, sorteándose o ya sorteada)."""
        rnd = WheelRound.query.order_by(WheelRound.id.desc()).first()
        # Un lanzamiento que quedó a medias (el proceso murió) vuelve a abrirse solo.
        if (rnd and rnd.status == "drawing" and rnd.drawing_at
                and rnd.drawing_at < datetime.utcnow() - timedelta(seconds=30)):
            WheelRound.query.filter(WheelRound.id == rnd.id, WheelRound.status == "drawing").update(
                {WheelRound.status: "open"}, synchronize_session=False)
            db.session.commit()
            db.session.refresh(rnd)
        return rnd

    def _public_name(nick, player_id):
        return F("_sorteo_public_name")(nick, player_id)

    def _mask(player_id):
        return F("_sorteo_mask_id")(player_id)

    def _prize_payload(rnd):
        image = ""
        if rnd.prize_type == "auto" and rnd.prize_item_id:
            item = db.session.get(GamePackageItem, int(rnd.prize_item_id))
            pkg = db.session.get(StorePackage, int(rnd.store_package_id))
            if item:
                image = item.icon_path or (pkg.image_path if pkg else "") or ""
        return {"type": rnd.prize_type, "title": rnd.prize_title or "", "image": image}

    def _open_round(cfg):
        """Abre una ronda con la configuración vigente. Devuelve (ronda, error)."""
        pkg = db.session.get(StorePackage, int(cfg["gid"] or 0)) if cfg["gid"] else None
        if not pkg:
            return None, "Elige el juego de la ruleta."
        if cfg["prize_type"] == "auto":
            item = db.session.get(GamePackageItem, int(cfg["prize_item_id"] or 0)) if cfg["prize_item_id"] else None
            if (not item or int(item.store_package_id or 0) != int(pkg.id)
                    or not F("_gift_item_is_eligible")(item.id)):
                return None, "Elige una recarga de ese juego como premio automático."
            title, item_id = _item_title(item), int(item.id)
        else:
            if not cfg["prize_text"]:
                return None, "Escribe cuál es el premio manual."
            title, item_id = cfg["prize_text"], None
        rnd = WheelRound(status="open", store_package_id=int(pkg.id), prize_type=cfg["prize_type"],
                         prize_item_id=item_id, prize_title=title[:200])
        db.session.add(rnd)
        db.session.commit()
        return rnd, None

    # ---------------------------------------------------------------- público
    @app.route("/app/rueda/estado", methods=["GET"])
    def app_wheel_state():
        cfg = _cfg()
        rnd = _current_round()
        out_round = None
        # Una ronda abierta solo se muestra con la ruleta activa; una ya sorteada se sigue viendo.
        if rnd and (cfg["enabled"] or rnd.status == "done"):
            pkg = db.session.get(StorePackage, int(rnd.store_package_id))
            rows = (WheelEntry.query.filter_by(round_id=rnd.id)
                    .order_by(WheelEntry.id.desc()).limit(MAX_PUBLIC_NAMES).all())
            names = [_public_name(e.nickname, e.player_id) for e in rows]
            winner = None
            if rnd.status == "done" and rnd.winner_player_id:
                wname = _public_name(rnd.winner_nickname, rnd.winner_player_id)
                index = next((i for i, e in enumerate(rows) if e.id == rnd.winner_entry_id), -1)
                if index < 0:  # el ganador no está entre los 60 más nuevos: se le hace sitio
                    names = [wname] + names[:MAX_PUBLIC_NAMES - 1]
                    index = 0
                winner = {"nickname": wname, "id_mask": _mask(rnd.winner_player_id), "index": index,
                          "drawn_ms": _ms(rnd.drawn_at), "delivered": bool(rnd.delivered)}
            out_round = {
                "id": rnd.id,
                "status": "done" if rnd.status == "done" else "open",
                "gid": int(rnd.store_package_id),
                "game": pkg.name if pkg else "",
                "requires_zone": _requires_zone(rnd.store_package_id),
                "prize": _prize_payload(rnd),
                "participants": int(rnd.participants or 0) if rnd.status == "done"
                else WheelEntry.query.filter_by(round_id=rnd.id).count(),
                "names": names,
                "winner": winner,
            }
        past = (WheelRound.query.filter(WheelRound.status == "done", WheelRound.winner_player_id != "")
                .order_by(WheelRound.id.desc()).limit(10).all())
        resp = jsonify({
            "ok": True,
            "enabled": bool(cfg["enabled"]),
            "is_admin": _is_admin(),
            "server_ms": _ms(datetime.utcnow()),
            "round": out_round,
            "winners": [{
                "round_id": r.id,
                "nickname": _public_name(r.winner_nickname, r.winner_player_id),
                "id_mask": _mask(r.winner_player_id),
                "prize": r.prize_title or "",
                "drawn_ms": _ms(r.drawn_at),
                "delivered": bool(r.delivered),
            } for r in past],
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def _read_player(rnd):
        """Valida ID y zona del cuerpo contra la ronda. Devuelve (player_id, zone_id, error)."""
        data = request.get_json(silent=True) or {}
        player_id = str(data.get("player_id") or "").strip()
        zone_id = str(data.get("zone_id") or "").strip()
        if not player_id:
            return "", "", _err("Escribe tu ID de jugador.")
        if len(player_id) > 30 or not player_id.isdigit():
            return "", "", _err("Ese ID no es válido.")
        if zone_id and (not zone_id.isdigit() or len(zone_id) > 12):
            return "", "", _err("La Zona ID debe ser numérica.")
        if _requires_zone(rnd.store_package_id) and not zone_id:
            return "", "", _err("La Zona ID es requerida para este juego.")
        return player_id, zone_id, None

    def _verify(rnd, player_id, zone_id, ip):
        """Verifica el ID contra el juego de la ronda. Devuelve (nick, error)."""
        estado, nick = F("_server_verify_player")(rnd.store_package_id, player_id, zone_id)
        ver_error = F("_verified_player_error")(estado)
        if ver_error:
            if estado == "not_found":
                F("_gift_register_failed_attempt")(ip)
            return "", ver_error
        return (nick or "").strip()[:200], None

    def _open_round_or_error():
        cfg = _cfg()
        rnd = _current_round()
        if not cfg["enabled"] or not rnd:
            return None, _err("La ruleta en vivo no está activa por ahora.", 403)
        if rnd.status != "open":
            return None, _err("Esta ronda ya se lanzó. Espera la próxima.", 409)
        return rnd, None

    @app.route("/app/rueda/verificar", methods=["POST"])
    def app_wheel_verify():
        rnd, error = _open_round_or_error()
        if error:
            return error
        ip = F("_gift_client_ip")()
        if F("_gift_is_rate_limited")(ip):
            return _err(F("GIFT_RATE_LIMIT_MESSAGE"), 429)
        player_id, zone_id, error = _read_player(rnd)
        if error:
            return error
        nick, error = _verify(rnd, player_id, zone_id, ip)
        if error:
            return error
        return jsonify({"ok": True, "nickname": _public_name(nick, player_id)})

    @app.route("/app/rueda/registrar", methods=["POST"])
    def app_wheel_register():
        rnd, error = _open_round_or_error()
        if error:
            return error
        ip = F("_gift_client_ip")()
        if F("_gift_is_rate_limited")(ip):
            return _err(F("GIFT_RATE_LIMIT_MESSAGE"), 429)
        player_id, zone_id, error = _read_player(rnd)
        if error:
            return error
        if WheelEntry.query.filter_by(round_id=rnd.id, player_id=player_id).first():
            return _err("Este ID ya está inscrito en esta ronda.", 409)
        if WheelEntry.query.filter_by(round_id=rnd.id, ip=ip[:64]).count() >= MAX_REGS_PER_IP:
            return _err("Ya se inscribieron varios IDs desde esta conexión en esta ronda.", 429)
        if WheelEntry.query.filter_by(round_id=rnd.id).count() >= MAX_ENTRIES_PER_ROUND:
            return _err("La ronda está llena.", 409)
        try:
            blocked = BlockedCustomer.query.filter(
                db.func.lower(BlockedCustomer.customer_id) == player_id.lower(),
                BlockedCustomer.active == True,  # noqa: E712
            ).first()
        except Exception:
            blocked = None
        if blocked:
            return _err("Este ID de jugador está bloqueado. Contacta soporte", 403)

        nick, error = _verify(rnd, player_id, zone_id, ip)
        if error:
            return error

        user_id = None
        u = session.get("user") or {}
        if u.get("role") == "user" and u.get("user_id"):
            user_id = int(u["user_id"])
        db.session.add(WheelEntry(round_id=rnd.id, player_id=player_id, zone_id=zone_id,
                                  nickname=nick, user_id=user_id, ip=ip[:64]))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return _err("Este ID ya está inscrito en esta ronda.", 409)
        # Si la lanzaron justo mientras se verificaba el ID, la inscripción ya no cuenta.
        db.session.refresh(rnd)
        if rnd.status != "open":
            WheelEntry.query.filter_by(round_id=rnd.id, player_id=player_id).delete(synchronize_session=False)
            db.session.commit()
            return _err("Esta ronda ya se lanzó. Espera la próxima.", 409)
        name = _public_name(nick, player_id)
        return jsonify({
            "ok": True,
            "nickname": name,
            "participants": WheelEntry.query.filter_by(round_id=rnd.id).count(),
            "message": f"ID verificado: {name}. Ya estás en la ruleta. ¡Suerte!",
        })

    # ------------------------------------------------------------------ dueño
    def _admin_guard():
        if not session.get("user"):
            return _err("Inicia sesión", 401)
        if not _is_admin():
            return _err("Solo el administrador de la ruleta puede hacer esto", 403)
        return None

    def _winner_json(rnd):
        return {
            "round_id": rnd.id,
            "player_id": rnd.winner_player_id or "",
            "zone_id": rnd.winner_zone_id or "",
            "nickname": _public_name(rnd.winner_nickname, rnd.winner_player_id),
            "prize": rnd.prize_title or "",
            "prize_type": rnd.prize_type,
            "drawn_ms": _ms(rnd.drawn_at),
            "delivered": bool(rnd.delivered),
            "order_id": max(int(rnd.order_id or 0), 0),
            "delivery_note": rnd.delivery_note or "",
        }

    def _eligible_games():
        games = {}
        try:
            rows = (F("_gift_eligible_item_query")()
                    .order_by(StorePackage.name, GamePackageItem.price, GamePackageItem.id).all())
        except Exception:
            rows = []
        for item, pkg in rows:
            g = games.setdefault(int(pkg.id), {"id": int(pkg.id), "name": pkg.name or "",
                                               "requires_zone": _requires_zone(pkg.id), "items": []})
            g["items"].append({"id": int(item.id), "title": _item_title(item)})
        return list(games.values())

    def _admin_payload():
        cfg = _cfg()
        rnd = _current_round()
        out_round = None
        if rnd:
            entries = (WheelEntry.query.filter_by(round_id=rnd.id)
                       .order_by(WheelEntry.id.desc()).limit(MAX_ADMIN_ENTRIES).all())
            out_round = {
                "id": rnd.id,
                "status": "done" if rnd.status == "done" else "open",
                "participants": WheelEntry.query.filter_by(round_id=rnd.id).count(),
                "entries": [{"id": e.id, "player_id": e.player_id, "zone_id": e.zone_id or "",
                             "nickname": _public_name(e.nickname, e.player_id),
                             "created_ms": _ms(e.created_at)} for e in entries],
                "winner": _winner_json(rnd) if (rnd.status == "done" and rnd.winner_player_id) else None,
            }
        past = (WheelRound.query.filter(WheelRound.status == "done", WheelRound.winner_player_id != "")
                .order_by(WheelRound.id.desc()).limit(30).all())
        resp = jsonify({
            "ok": True,
            "enabled": bool(cfg["enabled"]),
            "config": {"gid": cfg["gid"], "prize_type": cfg["prize_type"],
                       "prize_item_id": cfg["prize_item_id"], "prize_text": cfg["prize_text"]},
            "games": _eligible_games(),
            "round": out_round,
            "history": [_winner_json(r) for r in past],
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/app/rueda/admin", methods=["GET"])
    def app_wheel_admin():
        return _admin_guard() or _admin_payload()

    @app.route("/app/rueda/admin/config", methods=["POST"])
    def app_wheel_admin_config():
        guard = _admin_guard()
        if guard:
            return guard
        data = request.get_json(silent=True) or {}
        try:
            gid = int(data.get("gid") or 0)
            item_id = int(data.get("prize_item_id") or 0)
        except (TypeError, ValueError):
            return _err("Datos inválidos")
        cfg = {
            "enabled": bool(data.get("enabled")),
            "gid": gid,
            "prize_type": "auto" if str(data.get("prize_type") or "") == "auto" else "manual",
            "prize_item_id": item_id,
            "prize_text": str(data.get("prize_text") or "").strip()[:200],
        }
        rnd = _current_round()
        is_open = bool(rnd and rnd.status == "open")
        if rnd and rnd.status == "drawing":
            return _err("La ruleta se está lanzando. Espera un momento.", 409)
        if is_open and int(rnd.store_package_id) != gid and WheelEntry.query.filter_by(round_id=rnd.id).count() > 0:
            return _err("Ya hay inscritos verificados con el otro juego: lanza esta ronda o quítalos antes de cambiar de juego.", 409)

        # Validar antes de guardar: si se activa o hay ronda abierta, la config debe servir.
        if cfg["enabled"] or is_open:
            pkg = db.session.get(StorePackage, gid) if gid else None
            if not pkg:
                return _err("Elige el juego de la ruleta.")
            if cfg["prize_type"] == "auto":
                item = db.session.get(GamePackageItem, item_id) if item_id else None
                if (not item or int(item.store_package_id or 0) != gid
                        or not F("_gift_item_is_eligible")(item.id)):
                    return _err("Elige una recarga de ese juego como premio automático.")
            elif not cfg["prize_text"]:
                return _err("Escribe cuál es el premio manual.")

        F("set_config_values")({
            "app_wheel_enabled": "1" if cfg["enabled"] else "0",
            "app_wheel_gid": str(cfg["gid"]),
            "app_wheel_prize_type": cfg["prize_type"],
            "app_wheel_prize_item_id": str(cfg["prize_item_id"]),
            "app_wheel_prize_text": cfg["prize_text"],
        })
        if is_open:
            # La ronda abierta toma el premio nuevo (todavía no se ha lanzado).
            rnd.store_package_id = gid
            rnd.prize_type = cfg["prize_type"]
            if cfg["prize_type"] == "auto":
                item = db.session.get(GamePackageItem, item_id)
                rnd.prize_item_id = int(item.id)
                rnd.prize_title = _item_title(item)[:200]
            else:
                rnd.prize_item_id = None
                rnd.prize_title = cfg["prize_text"]
            db.session.commit()
        elif cfg["enabled"] and not rnd:
            _, error = _open_round(cfg)
            if error:
                return _err(error)
        return _admin_payload()

    def _deliver_auto(round_id):
        """Crea y despacha la orden del premio automático (una sola vez por ronda)."""
        with app.app_context():
            try:
                # Reserva: solo un hilo pasa de 0 a -1.
                took = WheelRound.query.filter(
                    WheelRound.id == round_id, WheelRound.status == "done",
                    WheelRound.prize_type == "auto", WheelRound.order_id == ORDER_NONE,
                ).update({WheelRound.order_id: ORDER_RESERVED}, synchronize_session=False)
                db.session.commit()
                if not took:
                    return
                rnd = db.session.get(WheelRound, round_id)
                item = db.session.get(GamePackageItem, int(rnd.prize_item_id or 0))
                if not item:
                    rnd.order_id = ORDER_NONE
                    rnd.delivery_note = "El paquete del premio ya no existe: entrégalo a mano y aprueba."
                    db.session.commit()
                    return

                class _Winner:  # lo que espera _sorteo_deliver
                    player_id = rnd.winner_player_id
                    zone_id = rnd.winner_zone_id
                    nickname = rnd.winner_nickname

                order_id, entregado = F("_sorteo_deliver")(_Winner, item, f"· Ruleta en vivo #{rnd.id}")
                rnd = db.session.get(WheelRound, round_id)
                rnd.order_id = int(order_id or 0)
                if entregado:
                    rnd.delivered = True
                    rnd.delivered_at = datetime.utcnow()
                    rnd.delivery_note = ""
                elif order_id:
                    rnd.delivery_note = (f"La recarga no salió sola. Revisa la orden #{order_id} en el panel "
                                         "de la tienda y aprueba cuando esté entregada.")
                else:
                    rnd.delivery_note = "No se pudo crear la orden del premio: entrégalo a mano y aprueba."
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                print(f"[Ruleta en vivo] Error entregando el premio de la ronda #{round_id}: {exc}")
            finally:
                db.session.remove()

    @app.route("/app/rueda/admin/lanzar", methods=["POST"])
    def app_wheel_admin_spin():
        guard = _admin_guard()
        if guard:
            return guard
        rnd = _current_round()
        if not rnd or rnd.status != "open":
            return _err("No hay una ronda abierta para lanzar.", 409)
        round_id = rnd.id
        # Solo una petición gana el paso open → drawing (doble toque, dos teléfonos).
        took = WheelRound.query.filter(WheelRound.id == round_id, WheelRound.status == "open").update(
            {WheelRound.status: "drawing", WheelRound.drawing_at: datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        if not took:
            return _err("La ruleta ya se lanzó.", 409)
        try:
            entries = WheelEntry.query.filter_by(round_id=round_id).order_by(WheelEntry.id).all()
            try:
                blocked = {
                    (b.customer_id or "").strip().lower()
                    for b in BlockedCustomer.query.filter(BlockedCustomer.active == True).all()  # noqa: E712
                }
            except Exception:
                blocked = set()
            pool = [e for e in entries if e.player_id.lower() not in blocked]
            if not pool:
                WheelRound.query.filter(WheelRound.id == round_id).update(
                    {WheelRound.status: "open"}, synchronize_session=False)
                db.session.commit()
                return _err("No hay inscritos válidos para lanzar la ruleta.", 409)
            winner = secrets.SystemRandom().choice(pool)
            rnd = db.session.get(WheelRound, round_id)
            rnd.participants = len(entries)
            rnd.winner_entry_id = winner.id
            rnd.winner_player_id = winner.player_id
            rnd.winner_zone_id = winner.zone_id or ""
            rnd.winner_nickname = winner.nickname or ""
            rnd.drawn_at = datetime.utcnow()
            rnd.status = "done"
            if rnd.prize_type == "manual":
                rnd.delivery_note = "Premio manual: entrégalo y pulsa Aprobar."
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            WheelRound.query.filter(WheelRound.id == round_id, WheelRound.status == "drawing").update(
                {WheelRound.status: "open"}, synchronize_session=False)
            db.session.commit()
            print(f"[Ruleta en vivo] Error lanzando la ronda #{round_id}: {exc}")
            return _err("No se pudo lanzar la ruleta. Intenta de nuevo.", 500)

        if rnd.prize_type == "auto":
            threading.Thread(target=_deliver_auto, args=(round_id,), daemon=True).start()
        name = _public_name(rnd.winner_nickname, rnd.winner_player_id)
        return jsonify({
            "ok": True,
            "winner": {"player_id": rnd.winner_player_id, "zone_id": rnd.winner_zone_id or "", "nickname": name},
            "message": f"Ganó {name} (ID {rnd.winner_player_id}).",
        })

    @app.route("/app/rueda/admin/aprobar", methods=["POST"])
    def app_wheel_admin_approve():
        guard = _admin_guard()
        if guard:
            return guard
        try:
            round_id = int((request.get_json(silent=True) or {}).get("round_id") or 0)
        except (TypeError, ValueError):
            round_id = 0
        rnd = db.session.get(WheelRound, round_id) if round_id else None
        if not rnd or rnd.status != "done" or not rnd.winner_player_id:
            return _err("Esa ronda no tiene ganador.", 404)
        if int(rnd.order_id or 0) == ORDER_RESERVED:
            return _err("El premio automático se está enviando. Espera un momento.", 409)
        if not rnd.delivered:
            rnd.delivered = True
            rnd.delivered_at = datetime.utcnow()
            rnd.delivery_note = "Aprobado por el administrador."
            db.session.commit()
        return _admin_payload()

    @app.route("/app/rueda/admin/nueva", methods=["POST"])
    def app_wheel_admin_new():
        guard = _admin_guard()
        if guard:
            return guard
        rnd = _current_round()
        if rnd and rnd.status != "done":
            return _err("La ronda actual todavía no se ha lanzado.", 409)
        _, error = _open_round(_cfg())
        if error:
            return _err(error)
        return _admin_payload()

    @app.route("/app/rueda/admin/quitar", methods=["POST"])
    def app_wheel_admin_remove():
        guard = _admin_guard()
        if guard:
            return guard
        try:
            entry_id = int((request.get_json(silent=True) or {}).get("entry_id") or 0)
        except (TypeError, ValueError):
            entry_id = 0
        rnd = _current_round()
        if not rnd or rnd.status != "open":
            return _err("Solo se puede quitar inscritos de una ronda abierta.", 409)
        WheelEntry.query.filter_by(id=entry_id, round_id=rnd.id).delete(synchronize_session=False)
        db.session.commit()
        return _admin_payload()

    @app.route("/app/admin/canjes", methods=["GET"])
    def app_admin_gift_history():
        """Historial de códigos canjeados (para la cuenta que gestiona la app)."""
        guard = _admin_guard()
        if guard:
            return guard
        rows = (GiftCode.query.filter(GiftCode.is_used == True)  # noqa: E712
                .order_by(GiftCode.used_at.desc()).limit(200).all())
        pkgs = {}
        items = []
        for g in rows:
            pid = int(g.store_package_id or 0)
            if pid and pid not in pkgs:
                pkg = db.session.get(StorePackage, pid)
                pkgs[pid] = (pkg.name if pkg else "")
            items.append({
                "code": F("_gift_format_code")(g.code),
                "prize": g.prize_title or "",
                "game": pkgs.get(pid, ""),
                "player_id": g.used_player_id or "",
                "zone_id": g.used_zone_id or "",
                "nickname": g.used_nickname or "",
                "used_ms": _ms(g.used_at),
                "order_id": int(g.order_id or 0),
                "delivered": bool(g.delivered),
                "batch": g.batch or "",
                "source": g.source or "",
            })
        since = datetime.utcnow() - timedelta(days=1)
        resp = jsonify({
            "ok": True,
            "items": items,
            "total_used": GiftCode.query.filter(GiftCode.is_used == True).count(),  # noqa: E712
            "used_24h": GiftCode.query.filter(GiftCode.is_used == True, GiftCode.used_at >= since).count(),  # noqa: E712
            "available": GiftCode.query.filter(GiftCode.is_used == False, GiftCode.active == True).count(),  # noqa: E712
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return {"deliver_auto": _deliver_auto, "WheelRound": WheelRound, "WheelEntry": WheelEntry}
