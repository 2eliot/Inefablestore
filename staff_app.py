"""API de la app de vendedores (Android).

Los vendedores de WhatsApp registran aquí cada pago antes de recargar. Todo pasa
por las mismas funciones que una orden de la web: la venta se guarda como una
`Order` normal, así la web y los WhatsApp comparten un único registro de
referencias y un mismo pago no se puede usar dos veces.

Flujo:
  1. POST /staff/api/reference/check  -> lee la referencia del comprobante, dice si
     ya se usó (y dónde) y consulta el banco para mostrar el monto real.
  2. POST /staff/api/sales            -> crea la etiqueta (referencia + ID + canal)
     y la orden, y manda la recarga por Revendedores.
  3. GET  /staff/api/sales/<id>       -> resultado de la recarga.

Se registra desde app.py con `init_staff(app, db, globals())`; las funciones de
la tienda se toman de ese diccionario en el momento de usarlas.
"""
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote
from functools import wraps

from flask import g as flask_g
from flask import jsonify, make_response, render_template, request
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash

SESSION_DAYS = 30
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_MINUTES = 10
LOOKUP_MAX_AGE_MINUTES = 30
LOOKUP_KEEP_DAYS = 30
TAG_CONFLICT_DAYS = 15
MIN_REFERENCE_DIGITS = 6
MIN_PASSWORD_LENGTH = 8
PAGE_SIZE = 30
_VE = timezone(timedelta(hours=-4))
# Clave base del candado por referencia (pg_advisory_xact_lock); no choca con los
# candados 9110xx de los hilos ni con el de despacho por orden (5.000.000.000 + id).
_REF_LOCK_BASE = 7_300_000_000
LIVE_PRICES_TTL_S = 600
IVA_MODES = ("precio", "incluido", "ganancia")
_WEEKDAYS = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")

# --- CRM de WhatsApp
CRM_TIMEOUT_S = 5
CRM_LINK_TIMEOUT_S = 30
CRM_MEDIA_TIMEOUT_S = 15
CRM_TEXT_MAX = 4000
CRM_RATE_WINDOW_S = 60
CRM_RATE_MAX = 240  # por perfil y minuto (el sondeo cada 3 s gasta ~40)
CRM_MODES = ("flop", "persona", "auto")
CRM_ID_RE = re.compile(r"^[A-Za-z0-9_.:@=\-]+$")
CRM_MEDIA_TYPES = ("image/", "audio/", "video/", "application/pdf")


def _crm_http(method, url, headers, params=None, body=None, timeout=CRM_TIMEOUT_S):
    """Una sola llamada HTTP; los tests la sustituyen por un puente falso.
    Devuelve (status, content_type, bytes)."""
    import requests
    r = requests.request(method, url, headers=headers, params=params, json=body if method in ("POST", "PUT") else None,
                         timeout=timeout, allow_redirects=False)
    return r.status_code, r.headers.get("Content-Type", ""), r.content


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _ref6(value) -> str:
    return _digits(value)[-6:]


def _ve_text(dt) -> str:
    if not dt:
        return ""
    try:
        return dt.replace(tzinfo=timezone.utc).astimezone(_VE).strftime("%d/%m %H:%M")
    except Exception:
        return ""


def init_staff(app, db, store):
    """`store` es el globals() de app.py."""

    def F(name):
        return store[name]

    Order = store["Order"]
    BankPayment = store["BankPayment"]
    StorePackage = store["StorePackage"]
    GamePackageItem = store["GamePackageItem"]
    RevendedoresItemMapping = store["RevendedoresItemMapping"]

    class StaffProfile(db.Model):
        __tablename__ = "staff_profiles"
        id = db.Column(db.Integer, primary_key=True)
        name = db.Column(db.String(60), unique=True, nullable=False)
        password_hash = db.Column(db.String(300), nullable=False)
        is_admin = db.Column(db.Boolean, default=False)
        active = db.Column(db.Boolean, default=True)
        failed_logins = db.Column(db.Integer, default=0)
        locked_until = db.Column(db.DateTime, nullable=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow)

    class StaffSession(db.Model):
        __tablename__ = "staff_sessions"
        id = db.Column(db.Integer, primary_key=True)
        token_hash = db.Column(db.String(64), unique=True, nullable=False)
        profile_id = db.Column(db.Integer, nullable=False, index=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        expires_at = db.Column(db.DateTime, nullable=False)

    class StaffLookup(db.Model):
        """Consulta de una referencia: lo que respondió el banco, guardado en el
        servidor para que la venta no dependa de lo que diga el teléfono."""
        __tablename__ = "staff_lookups"
        id = db.Column(db.Integer, primary_key=True)
        token = db.Column(db.String(64), unique=True, nullable=False)
        profile_id = db.Column(db.Integer, nullable=False)
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        reference = db.Column(db.String(40), default="")
        reference_source = db.Column(db.String(10), default="")  # capture | manual
        capture_path = db.Column(db.String(500), default="")
        pay_date = db.Column(db.String(10), default="")
        payer_phone = db.Column(db.String(20), default="")
        payer_bank = db.Column(db.String(4), default="")
        provider = db.Column(db.String(20), default="")
        bank_status = db.Column(db.String(20), default="")  # encontrado | no_encontrado | desconocido | error
        bank_amount = db.Column(db.Float, nullable=True)
        bank_message = db.Column(db.String(300), default="")
        verification_id = db.Column(db.String(120), default="")
        used_order_id = db.Column(db.Integer, nullable=True)

    class StaffRefTag(db.Model):
        """Etiqueta: qué referencia se usó, para qué ID, por qué canal. No se borra
        cuando la limpieza elimina la orden vieja."""
        __tablename__ = "staff_ref_tags"
        id = db.Column(db.Integer, primary_key=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        request_id = db.Column(db.String(80), unique=True, nullable=True)
        reference = db.Column(db.String(40), default="")
        ref6 = db.Column(db.String(6), default="", index=True)
        status = db.Column(db.String(12), default="activa")  # activa | liberada
        profile_id = db.Column(db.Integer, nullable=False)
        channel = db.Column(db.String(60), default="")  # nombre del perfil
        order_id = db.Column(db.Integer, nullable=True, index=True)
        store_package_id = db.Column(db.Integer, nullable=True)
        game_name = db.Column(db.String(200), default="")
        item_title = db.Column(db.String(200), default="")
        qty = db.Column(db.Integer, default=1)
        customer_id = db.Column(db.String(120), default="", index=True)
        customer_zone = db.Column(db.String(120), default="")
        player_nick = db.Column(db.String(200), default="")
        price_usd = db.Column(db.Float, default=0.0)
        expected_bs = db.Column(db.Float, default=0.0)
        paid_bs = db.Column(db.Float, nullable=True)
        amount_short = db.Column(db.Boolean, default=False)
        result_state = db.Column(db.String(24), default="verificando_pago")
        result_message = db.Column(db.String(400), default="")
        released_by = db.Column(db.String(60), default="")
        released_at = db.Column(db.DateTime, nullable=True)
        # Ganancia del vendedor: costo total congelado al vender (catálogo) o
        # ganancia neta del paquete manual elegido.
        cost_usd = db.Column(db.Float, nullable=True)
        manual_profit_usd = db.Column(db.Float, nullable=True)
        manual_package_id = db.Column(db.Integer, nullable=True)

    class StaffManualPackage(db.Model):
        """Paquete de recarga manual con su ganancia neta (lo crean los vendedores)."""
        __tablename__ = "staff_manual_packages"
        id = db.Column(db.Integer, primary_key=True)
        name = db.Column(db.String(120), nullable=False)
        profit_usd = db.Column(db.Float, default=0.0)
        active = db.Column(db.Boolean, default=True)
        created_by_id = db.Column(db.Integer, nullable=True)
        created_by = db.Column(db.String(60), default="")
        created_at = db.Column(db.DateTime, default=datetime.utcnow)

    with app.app_context():
        for model in (StaffProfile, StaffSession, StaffLookup, StaffRefTag, StaffManualPackage):
            try:
                model.__table__.create(db.engine, checkfirst=True)
            except Exception:
                pass  # otro worker la creó a la vez
        try:
            have = {c["name"] for c in sa_inspect(db.engine).get_columns("staff_ref_tags")}
            for col, ddl in (("cost_usd", "FLOAT"), ("manual_profit_usd", "FLOAT"), ("manual_package_id", "INTEGER")):
                if col not in have:
                    try:
                        db.session.execute(text(f"ALTER TABLE staff_ref_tags ADD COLUMN {col} {ddl}"))
                        db.session.commit()
                    except Exception:
                        db.session.rollback()  # otro worker la añadió a la vez
        except Exception:
            db.session.rollback()
        try:
            boot_pw = (os.environ.get("STAFF_ADMIN_PASSWORD") or "").strip()
            if len(boot_pw) >= MIN_PASSWORD_LENGTH and StaffProfile.query.count() == 0:
                db.session.add(StaffProfile(
                    name=(os.environ.get("STAFF_ADMIN_NAME") or "Inefable").strip()[:60],
                    password_hash=generate_password_hash(boot_pw), is_admin=True, active=True,
                ))
                db.session.commit()
        except Exception:
            db.session.rollback()

    # ------------------------------------------------------------------ sesión
    def _err(message, status=400, **extra):
        return jsonify({"ok": False, "error": message, **extra}), status

    def _verificar_id() -> bool:
        """Ajuste `staff_verificar_id` ('0' = la app de vendedores recarga sin verificar el ID del jugador; p. ej.
        cuando el verificador está caído, 25-dic-2026). Por defecto se verifica."""
        try:
            return (F("get_config_value")("staff_verificar_id", "1") or "1").strip() != "0"
        except Exception:
            return True

    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def staff_auth(admin=False):
        def deco(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                header = request.headers.get("Authorization") or ""
                token = header[7:].strip() if header.lower().startswith("bearer ") else ""
                if not token:
                    return _err("Inicia sesión", 401)
                sess = StaffSession.query.filter_by(token_hash=_token_hash(token)).first()
                if not sess or sess.expires_at < datetime.utcnow():
                    return _err("Sesión vencida, entra de nuevo", 401)
                profile = StaffProfile.query.get(sess.profile_id)
                if not profile or not profile.active:
                    return _err("Perfil desactivado", 401)
                if admin and not profile.is_admin:
                    return _err("Solo el administrador puede hacer esto", 403)
                flask_g.staff = profile
                return fn(*args, **kwargs)
            return wrapper
        return deco

    def _profile_json(p):
        return {"id": p.id, "name": p.name, "is_admin": bool(p.is_admin), "active": bool(p.active)}

    @app.route("/staff/api/profiles", methods=["GET"])
    def staff_profiles_public():
        rows = StaffProfile.query.filter_by(active=True).order_by(StaffProfile.is_admin.desc(), StaffProfile.name).all()
        return jsonify({"ok": True, "profiles": [{"id": p.id, "name": p.name, "is_admin": bool(p.is_admin)} for p in rows]})

    @app.route("/staff/api/login", methods=["POST"])
    def staff_login():
        data = request.get_json(silent=True) or {}
        try:
            profile = StaffProfile.query.get(int(data.get("profile_id") or 0))
        except (TypeError, ValueError):
            profile = None
        if not profile or not profile.active:
            return _err("Perfil no disponible", 401)
        now = datetime.utcnow()
        if profile.locked_until and profile.locked_until > now:
            mins = int((profile.locked_until - now).total_seconds() // 60) + 1
            return _err(f"Demasiados intentos. Espera {mins} min.", 429)
        if not check_password_hash(profile.password_hash, str(data.get("password") or "")):
            profile.failed_logins = int(profile.failed_logins or 0) + 1
            if profile.failed_logins >= LOGIN_MAX_FAILS:
                profile.locked_until = now + timedelta(minutes=LOGIN_LOCK_MINUTES)
                profile.failed_logins = 0
            db.session.commit()
            return _err("Clave incorrecta", 401)
        profile.failed_logins = 0
        profile.locked_until = None
        token = secrets.token_urlsafe(32)
        db.session.add(StaffSession(token_hash=_token_hash(token), profile_id=profile.id,
                                    expires_at=now + timedelta(days=SESSION_DAYS)))
        StaffSession.query.filter(StaffSession.expires_at < now).delete(synchronize_session=False)
        db.session.commit()
        return jsonify({"ok": True, "token": token, "profile": _profile_json(profile)})

    @app.route("/staff/api/logout", methods=["POST"])
    @staff_auth()
    def staff_logout():
        header = request.headers.get("Authorization") or ""
        StaffSession.query.filter_by(token_hash=_token_hash(header[7:].strip())).delete(synchronize_session=False)
        db.session.commit()
        return jsonify({"ok": True})

    @app.route("/staff/api/me", methods=["GET"])
    @staff_auth()
    def staff_me():
        return jsonify({"ok": True, "profile": _profile_json(flask_g.staff)})

    # ------------------------------------------------------- perfiles (admin)
    @app.route("/staff/api/admin/profiles", methods=["GET"])
    @staff_auth(admin=True)
    def staff_admin_profiles():
        rows = StaffProfile.query.order_by(StaffProfile.id).all()
        return jsonify({"ok": True, "profiles": [_profile_json(p) for p in rows]})

    @app.route("/staff/api/admin/profiles", methods=["POST"])
    @staff_auth(admin=True)
    def staff_admin_profile_create():
        data = request.get_json(silent=True) or {}
        name = str(data.get("name") or "").strip()[:60]
        password = str(data.get("password") or "")
        if not name:
            return _err("Escribe el nombre del perfil")
        if len(password) < MIN_PASSWORD_LENGTH:
            return _err(f"La clave debe tener al menos {MIN_PASSWORD_LENGTH} caracteres")
        if StaffProfile.query.filter(db.func.lower(StaffProfile.name) == name.lower()).first():
            return _err("Ya existe un perfil con ese nombre")
        p = StaffProfile(name=name, password_hash=generate_password_hash(password),
                         is_admin=bool(data.get("is_admin")), active=True)
        db.session.add(p)
        db.session.commit()
        return jsonify({"ok": True, "profile": _profile_json(p)})

    @app.route("/staff/api/admin/profiles/<int:pid>", methods=["POST"])
    @staff_auth(admin=True)
    def staff_admin_profile_update(pid: int):
        p = StaffProfile.query.get(pid)
        if not p:
            return _err("No existe", 404)
        data = request.get_json(silent=True) or {}
        if "password" in data and str(data.get("password") or ""):
            if len(str(data["password"])) < MIN_PASSWORD_LENGTH:
                return _err(f"La clave debe tener al menos {MIN_PASSWORD_LENGTH} caracteres")
            p.password_hash = generate_password_hash(str(data["password"]))
            p.failed_logins = 0
            p.locked_until = None
            # Cambiar la clave cierra las sesiones abiertas de ese perfil.
            StaffSession.query.filter_by(profile_id=p.id).delete(synchronize_session=False)
        if "active" in data:
            if not data["active"] and p.id == flask_g.staff.id:
                return _err("No puedes desactivar tu propio perfil")
            p.active = bool(data["active"])
            if not p.active:
                StaffSession.query.filter_by(profile_id=p.id).delete(synchronize_session=False)
        db.session.commit()
        return jsonify({"ok": True, "profile": _profile_json(p)})

    # ------------------------------------------------------ ganancia por venta
    def _earn_settings() -> dict:
        """Descuento opcional sobre la ganancia. Por defecto 0: la comisión del
        banco la paga el cliente aparte y no entra como ganancia."""
        try:
            pct = float(F("get_config_value")("staff_iva_percent", "0") or 0)
        except Exception:
            pct = 0.0
        mode = str(F("get_config_value")("staff_iva_mode", "precio") or "precio")
        return {"iva_percent": max(pct, 0.0), "iva_mode": mode if mode in IVA_MODES else "precio"}

    _live = {"ts": 0.0, "prices": {}}

    def _live_prices() -> dict:
        """Precios que Revendedores cobra AHORA, por (producto, paquete). Se piden
        al catálogo de Revendedores y se guardan 10 min en memoria; la copia de la
        BD (que solo se refresca a mano desde el panel) puede estar vieja."""
        now = time.time()
        if now - _live["ts"] < LIVE_PRICES_TTL_S:
            return _live["prices"]
        _live["ts"] = now  # aunque falle se espera el TTL: no se insiste en cada venta
        try:
            base_url, api_key, _, _ = F("_revendedores_env")()
            if not base_url or not api_key:
                return _live["prices"]
            for path in F("_revendedores_catalog_paths")():
                resp = F("_requests_lib").get(f"{base_url}{path}", headers={"X-API-Key": api_key}, timeout=12)
                if not resp.ok:
                    continue
                fresh = {}
                for ent in F("_normalize_rev_catalog_payload")(resp.json()) or []:
                    try:
                        raw = json.loads(ent.get("raw_json") or "{}") or {}
                        # "cost" = lo que Revendedores le paga al proveedor (solo lo
                        # recibe esta tienda); si un paquete no lo trae, su precio.
                        price = float(raw.get("cost") or 0) or float(raw.get("price") or 0)
                    except Exception:
                        price = 0.0
                    if price > 0:
                        fresh[(ent.get("remote_product_id"), ent.get("remote_package_id"))] = price
                if fresh:
                    _live["prices"] = fresh
                    break
        except Exception as exc:
            print(f"[StaffApp] No se pudieron leer los precios de Revendedores: {exc}")
        return _live["prices"]

    def _remote_costs() -> dict:
        """{store_item_id: precio en Revendedores}: el precio en vivo y, si
        Revendedores no responde, el de la copia del catálogo en la BD."""
        out = {}
        try:
            Catalog = store["RevendedoresCatalogItem"]
            prices = {}
            for c in Catalog.query.all():
                try:
                    price = float((json.loads(c.raw_json or "{}") or {}).get("price") or 0)
                except Exception:
                    price = 0.0
                if price > 0:
                    prices[(c.remote_product_id, c.remote_package_id)] = price
            prices.update(_live_prices())
            for m in RevendedoresItemMapping.query.filter(RevendedoresItemMapping.active == True).all():  # noqa: E712
                price = prices.get((m.remote_product_id, m.remote_package_id))
                if price:
                    out[m.store_item_id] = price
        except Exception:
            db.session.rollback()
        return out

    def _item_cost(item, remote=None):
        """Costo por unidad: SIEMPRE el precio de Revendedores (catálogo). Solo si
        el paquete no está conectado a Revendedores se usa el costo del panel.
        None = sin costo conocido."""
        price = (remote if remote is not None else _remote_costs()).get(item.id)
        if price:
            return float(price)
        saved = float(item.profit_net_usd or 0.0)
        return saved if saved > 0 else None

    def _lines_cost(lines):
        remote = _remote_costs()
        total = 0.0
        for it, q in lines:
            cost = _item_cost(it, remote)
            if cost is None:
                return None
            total += cost * q
        return round(total, 4)

    def _profit_parts(price, cost, settings) -> dict:
        if cost is None:
            return {"price_usd": round(price, 2), "cost_usd": None, "iva_usd": 0.0, "profit_usd": 0.0,
                    "cost_missing": True}
        pct = settings["iva_percent"] / 100.0
        if settings["iva_mode"] == "incluido":
            iva = price - price / (1 + pct)
        elif settings["iva_mode"] == "ganancia":
            iva = max(price - cost, 0.0) * pct
        else:
            iva = price * pct
        return {"price_usd": round(price, 2), "cost_usd": round(cost, 4), "iva_usd": round(iva, 4),
                "profit_usd": round(price - cost - iva, 4), "cost_missing": False}

    def _tag_profit(tag, settings=None) -> dict:
        if tag.order_id is None:  # recarga manual: ganancia neta del paquete elegido
            profit = tag.manual_profit_usd
            return {"price_usd": 0.0, "cost_usd": None, "iva_usd": 0.0,
                    "profit_usd": round(float(profit), 2) if profit is not None else None, "cost_missing": False}
        return _profit_parts(float(tag.price_usd or 0.0), tag.cost_usd, settings or _earn_settings())

    # ---------------------------------------------------------------- catálogo
    def _fee_bs(amount_bs) -> int:
        try:
            return int(F("_pm_fee_for")(amount_bs)) if F("_pm_fee_percent")() > 0 else 0
        except Exception:
            return 0

    @app.route("/staff/api/catalog", methods=["GET"])
    @staff_auth()
    def staff_catalog():
        auto_ids = {
            m.store_item_id for m in RevendedoresItemMapping.query.filter(RevendedoresItemMapping.active == True).all()  # noqa: E712
            if m.auto_enabled or m.direct_to_script
        }
        games = []
        packages = (StorePackage.query.filter_by(active=True)
                    .order_by(StorePackage.sort_order.asc(), StorePackage.id.asc()).all())
        for pkg in packages:
            items = (GamePackageItem.query.filter_by(store_package_id=pkg.id, active=True)
                     .order_by(GamePackageItem.sort_order.asc(), GamePackageItem.id.asc()).all())
            if not items:
                continue
            out_items = []
            for it in items:
                base_bs = F("amount_from_usd")(float(it.price or 0), "BSD")
                out_items.append({
                    "id": it.id, "title": it.title, "subtitle": it.subtitle or "",
                    "price_usd": round(float(it.price or 0), 2),
                    "price_bs": base_bs, "price_bs_with_fee": base_bs + _fee_bs(base_bs),
                    "auto": it.id in auto_ids, "group_b": bool(it.is_subcat_b),
                })
            needs_id = not (pkg.direct_to_pin or (pkg.category or "") == "gift")
            games.append({
                "id": pkg.id, "name": pkg.name, "image": pkg.image_path or "", "category": pkg.category or "",
                "needs_id": needs_id,
                "requires_zone": bool(F("_package_effective_requires_zone")(pkg.id)),
                "has_verification": bool(F("_package_has_verification")(pkg.id)) and _verificar_id(),
                "label_a": pkg.subcat_label_a or "", "label_b": pkg.subcat_label_b or "",
                "items": out_items,
            })
        return jsonify({"ok": True, "rate": F("_current_rate_bs_per_usd")(), "games": games})

    @app.route("/staff/api/verify-player", methods=["GET"])
    @staff_auth()
    def staff_verify_player():
        payload, status = F("_resolve_player_nick")(
            request.args.get("gid") or "", request.args.get("uid") or "", request.args.get("zid") or "")
        return jsonify(payload), status

    # ------------------------------------------------- ¿dónde se usó la referencia?
    def _usage_from_tag(tag) -> dict:
        who = f"WhatsApp de {tag.channel}"
        manual = tag.order_id is None
        how = f"en una recarga manual de {who}" if manual else f"por {who}"
        return {
            "where": "whatsapp", "channel": tag.channel, "order_id": tag.order_id, "tag_id": tag.id,
            "customer_id": tag.customer_id, "game": tag.game_name, "item": tag.item_title,
            "when": _ve_text(tag.created_at), "manual": manual,
            "message": f"Recarga fallida: esta referencia ya se usó {how}"
                       + (f": {tag.item_title}" if manual and tag.item_title else "")
                       + (f" para el ID {tag.customer_id}" if tag.customer_id else "")
                       + (f" ({_ve_text(tag.created_at)})" if tag.created_at else ""),
        }

    def _manual_ref_used(reference) -> bool:
        """¿Esta referencia quedó registrada como recarga manual (sin orden)?
        Lo consulta la tienda antes de aprobar una orden de la web."""
        ref = _digits(reference)
        if len(ref) < MIN_REFERENCE_DIGITS:
            return False
        since = datetime.utcnow() - timedelta(days=TAG_CONFLICT_DAYS)
        return db.session.query(StaffRefTag.id).filter(
            StaffRefTag.ref6 == ref[-6:], StaffRefTag.status == "activa",
            StaffRefTag.order_id.is_(None), StaffRefTag.created_at >= since,
        ).first() is not None

    def _usage_from_order(order) -> dict:
        tag = StaffRefTag.query.filter_by(order_id=order.id).first()
        if tag is not None:
            return _usage_from_tag(tag)
        pkg = StorePackage.query.get(order.store_package_id) if order.store_package_id else None
        return {
            "where": "web", "channel": "Web", "order_id": order.id, "tag_id": None,
            "customer_id": order.customer_id or "", "game": pkg.name if pkg else "", "item": "",
            "when": _ve_text(order.created_at),
            "message": f"Recarga fallida: esta referencia ya se usó en la web (orden #{order.id}"
                       + (f", ID {order.customer_id}" if order.customer_id else "") + ")",
        }

    def _find_usage(reference: str, *, exclude_order_id=None):
        """Devuelve dónde se usó ya esta referencia (web o un WhatsApp) o None."""
        ref = _digits(reference)
        if len(ref) < MIN_REFERENCE_DIGITS:
            return None
        since = datetime.utcnow() - timedelta(days=TAG_CONFLICT_DAYS)
        q = StaffRefTag.query.filter(StaffRefTag.ref6 == ref[-6:], StaffRefTag.status == "activa",
                                     StaffRefTag.created_at >= since)
        if exclude_order_id:
            q = q.filter(db.or_(StaffRefTag.order_id.is_(None), StaffRefTag.order_id != exclude_order_id))
        for tag in q.order_by(StaffRefTag.id.asc()).all():
            # Si su orden fue rechazada mientras tanto, la etiqueta se libera aquí.
            if tag.order_id and _sale_state(tag).get("tag_status") != "activa":
                continue
            return _usage_from_tag(tag)
        statuses = F("_ACTIVE_REFERENCE_ORDER_STATUSES")
        order = (F("_find_existing_order_by_reference")(ref, exclude_order_id=exclude_order_id, statuses=statuses)
                 or F("_find_existing_order_by_capture_reference")(ref, exclude_order_id=exclude_order_id, statuses=statuses))
        if order is not None:
            return _usage_from_order(order)
        # Pago del banco ya aplicado a una orden (aunque la orden tenga otra referencia escrita)
        day_since = (datetime.utcnow() - timedelta(days=TAG_CONFLICT_DAYS)).strftime("%Y-%m-%d")
        bq = BankPayment.query.filter(BankPayment.order_id.isnot(None), BankPayment.pay_date >= day_since)
        if exclude_order_id:
            bq = bq.filter(BankPayment.order_id != exclude_order_id)
        for row in bq.all():
            if F("_bdv_refs_match")(ref, row.reference_digits):
                order = Order.query.get(row.order_id)
                if order is not None:
                    return _usage_from_order(order)
                return {"where": "web", "channel": "Web", "order_id": row.order_id, "tag_id": None,
                        "customer_id": "", "game": "", "item": "", "when": _ve_text(row.matched_at),
                        "message": f"Recarga fallida: esta referencia ya se usó en la web (orden #{row.order_id})"}
        return None

    # ------------------------------------------------------- consulta al banco
    def _ve_today():
        return datetime.now(_VE).date()

    def _bank_lookup(reference: str, pay_date: str, payer_phone: str, payer_bank: str) -> dict:
        """Busca el pago en el banco SIN consumirlo. Devuelve status + monto."""
        provider = F("_payment_verification_provider")()
        base = {"provider": provider, "status": "desconocido", "amount": None, "date": "",
                "verification_id": "", "message": ""}
        if provider == "pabilo":
            dates = [pay_date] if pay_date else [_ve_today().isoformat(), (_ve_today() - timedelta(days=1)).isoformat()]
            last = {}
            for day in dates:
                # Orden temporal (no se guarda): solo para armar la consulta a Pabilo.
                probe = Order(
                    store_package_id=0, status="pending", currency="BSD", amount=0.01,
                    method=str(F("_pabilo_config")().get("method") or "pm"),
                    reference=reference, capture_reference="", payment_capture="", items_json="",
                    automation_json="", phone="", email="", payer_dni_type="", payer_dni_number="",
                    payer_bank_origin=payer_bank, payer_phone=payer_phone, payer_payment_date=day,
                    payer_movement_type="",
                )
                probe.created_at = datetime.utcnow()
                try:
                    last = F("_pabilo_verify_payment_once")(probe, max_attempts=1, retry_delay_seconds=0) or {}
                finally:
                    try:
                        db.session.expunge(probe)
                    except Exception:
                        pass
                validation = last.get("validation") or {}
                if last.get("verified"):
                    resp = last.get("response") if isinstance(last.get("response"), dict) else {}
                    data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
                    ubp = data.get("user_bank_payment") if isinstance(data.get("user_bank_payment"), dict) else {}
                    amount = F("_ubii_parse_amount")(ubp.get("amount")) if ubp.get("amount") is not None else None
                    if amount is None:
                        candidates = [c for c in (validation.get("amount_candidates") or []) if c is not None]
                        amount = min(candidates) if candidates else None
                    if amount is None or amount <= 0:
                        return {**base, "status": "error", "message": "Pabilo confirmó el pago pero no devolvió el monto"}
                    return {**base, "status": "encontrado", "amount": float(amount), "date": day,
                            "verification_id": str(last.get("verification_id") or ""),
                            "message": "Pago encontrado en el banco"}
                if validation.get("payment_date_verdict") in ("old", "unknown"):
                    return {**base, "status": "no_encontrado",
                            "message": "El pago existe pero es anterior a la fecha mínima permitida"}
                if not last.get("ok"):
                    return {**base, "status": "error", "message": str(last.get("message") or "No se pudo consultar el banco")}
            return {**base, "status": "no_encontrado",
                    "message": str(last.get("message") or "El pago no aparece en el banco")}
        if provider == "bdv":
            cfg = F("_bdv_config")()
            today = _ve_today()
            try:
                day = datetime.strptime(pay_date, "%Y-%m-%d").date() if pay_date else today
            except ValueError:
                day = today
            can_sync = bool(cfg.get("account") and cfg.get("movements_api_key"))
            if can_sync:
                try:
                    F("_bdv_sync_movements")(min(day - timedelta(days=1), today), today)
                except Exception:
                    db.session.rollback()
            since = (min(day, today) - timedelta(days=4)).isoformat()
            free = [r for r in BankPayment.query.filter(BankPayment.pay_date >= since, BankPayment.amount > 0,
                                                         BankPayment.order_id.is_(None)).all()
                    if F("_bdv_refs_match")(reference, r.reference_digits)]
            if len(free) == 1:
                return {**base, "status": "encontrado", "amount": float(free[0].amount), "date": free[0].pay_date,
                        "message": "Pago encontrado en el banco"}
            if len(free) > 1:
                return {**base, "status": "error",
                        "message": "Hay varios pagos con esos dígitos: escribe la referencia completa"}
            if can_sync or cfg.get("webhook_key"):
                return {**base, "status": "no_encontrado", "message": "El pago todavía no aparece en el banco"}
            return {**base, "message": "El banco se consultará al enviar la recarga"}
        return {**base, "message": "No hay verificación de pagos activa: el pago se revisa a mano"}

    def _cleanup_old_lookups():
        try:
            # Se guardan 30 días: sirven para ver qué referencias consultó un
            # vendedor sin registrar la recarga.
            limit = datetime.utcnow() - timedelta(days=LOOKUP_KEEP_DAYS)
            for row in StaffLookup.query.filter(StaffLookup.created_at < limit).limit(50).all():
                if row.capture_path and not row.used_order_id:
                    F("_delete_capture")(row.capture_path)
                db.session.delete(row)
            db.session.commit()
        except Exception:
            db.session.rollback()

    @app.route("/staff/api/reference/check", methods=["POST"])
    @staff_auth()
    def staff_reference_check():
        form = request.form if request.form else (request.get_json(silent=True) or {})
        typed = _digits(form.get("reference"))
        pay_date = str(form.get("pay_date") or "").strip()
        if pay_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pay_date):
            return _err("Fecha inválida")
        payer_phone = F("_bdv_normalize_phone")(form.get("payer_phone")) or ""
        payer_bank = _digits(form.get("payer_bank"))[:4]
        _cleanup_old_lookups()

        capture_path = ""
        capture = request.files.get("capture")
        if capture and capture.filename:
            if not F("_allowed_file")(capture.filename):
                return _err("Formato de imagen no permitido")
            capture_path = F("_save_capture")(capture)
            if not capture_path:
                return _err("No se pudo guardar el comprobante")
        reference, source = typed, "manual"
        if not reference:
            if not capture_path:
                return _err("Sube el comprobante o escribe la referencia")
            extracted, status = F("_extract_capture_reference")(capture_path)
            reference, source = _digits(extracted), "capture"
            if not reference:
                F("_delete_capture")(capture_path)
                detail = F("_capture_reference_status_error_message")(status) or "No se pudo leer la referencia del comprobante"
                return _err(detail + ". Escríbela a mano.", 422, need_manual_reference=True)
        if len(reference) < MIN_REFERENCE_DIGITS:
            if capture_path:
                F("_delete_capture")(capture_path)
            return _err(f"La referencia debe tener al menos {MIN_REFERENCE_DIGITS} dígitos")
        if len(reference) > 21:
            reference = reference[-21:]

        usage = _find_usage(reference)
        if usage is not None:
            if capture_path:
                F("_delete_capture")(capture_path)
            return jsonify({"ok": True, "used": True, "reference": reference, "reference_source": source,
                            "usage": usage})

        try:
            bank = _bank_lookup(reference, pay_date, payer_phone, payer_bank)
        except Exception as exc:
            db.session.rollback()
            bank = {"provider": "", "status": "error", "amount": None, "date": "", "verification_id": "",
                    "message": f"No se pudo consultar el banco ({type(exc).__name__})"}
        row = StaffLookup(
            token=secrets.token_urlsafe(24), profile_id=flask_g.staff.id, reference=reference,
            reference_source=source, capture_path=capture_path, pay_date=str(bank.get("date") or pay_date or ""),
            payer_phone=payer_phone, payer_bank=payer_bank, provider=str(bank.get("provider") or ""),
            bank_status=str(bank.get("status") or ""), bank_amount=bank.get("amount"),
            bank_message=str(bank.get("message") or "")[:300], verification_id=str(bank.get("verification_id") or "")[:120],
        )
        db.session.add(row)
        db.session.commit()
        return jsonify({
            "ok": True, "used": False, "lookup_token": row.token, "reference": reference,
            "reference_source": source,
            "bank": {"status": row.bank_status, "amount": row.bank_amount, "date": row.pay_date,
                     "message": row.bank_message},
            # Sin pago confirmado no se puede enviar la recarga, salvo que el banco
            # solo se pueda consultar al crear la orden ("desconocido").
            "can_sell": row.bank_status in ("encontrado", "desconocido"),
        })

    # ------------------------------------------------------------------ venta
    def _sale_state(tag, order=None) -> dict:
        """Estado de la recarga de una etiqueta, leído de su orden."""
        if order is None and tag.order_id:
            order = Order.query.get(tag.order_id)
        pins, units_out = [], []
        if order is None:
            state, message = tag.result_state or "sin_orden", tag.result_message or ""
        else:
            status = (order.status or "").lower()
            pay = F("_pabilo_get_payment_state")(order) or {}
            auto = F("_load_order_automation_state")(order) or {}
            units = [u for u in (auto.get("units") or []) if isinstance(u, dict)]
            for u in units:
                codes = [str(p).strip() for p in (u.get("pins") or []) if str(p).strip()]
                if not codes and str(u.get("pin_code") or "").strip():
                    codes = [str(u.get("pin_code")).strip()]
                if (u.get("status") or "") == "completed":
                    pins.extend(codes)
                units_out.append({"title": str(u.get("title") or ""), "status": str(u.get("status") or ""),
                                  "error": str(u.get("error") or ""), "player_name": str(u.get("player_name") or "")})
            statuses = [u["status"] for u in units_out]
            has_auto = bool(F("_order_has_auto_recharges")(order))
            if status == "rejected":
                state = "rechazada"
                message = str(pay.get("auto_reject_reason") or "") or "Orden rechazada: el pago no se pudo confirmar"
            elif status == "delivered" or (units_out and all(s == "completed" for s in statuses)):
                state, message = "exitosa", "Recarga exitosa"
            elif status == "approved":
                if not has_auto and not units_out:
                    state, message = "manual", "Pago verificado. Este paquete se entrega a mano desde el panel."
                elif any(s == "failed" for s in statuses) and not any(s in ("processing", "pending") for s in statuses):
                    err = next((u["error"] for u in units_out if u["status"] == "failed" and u["error"]), "")
                    state, message = "fallida", "Recarga fallida" + (f": {err}" if err else "")
                else:
                    state, message = "recargando", "Pago verificado. Enviando la recarga…"
            elif order.payment_verified_at:
                if has_auto:
                    state, message = "recargando", "Pago verificado. Enviando la recarga…"
                else:
                    state, message = "manual", "Pago verificado. Falta aprobar y entregar a mano desde el panel."
            elif int(pay.get("attempts") or 0) > 0:
                state = "pago_no_verificado"
                message = str(pay.get("message") or "El pago todavía no aparece en el banco")
            else:
                state, message = "verificando_pago", "Verificando el pago en el banco…"
            if state != tag.result_state or message[:400] != (tag.result_message or ""):
                tag.result_state, tag.result_message = state, message[:400]
            if state == "rechazada" and tag.status == "activa":
                # Orden rechazada = el pago no se usó: la referencia queda libre.
                tag.status, tag.released_by, tag.released_at = "liberada", "sistema", datetime.utcnow()
            if db.session.is_modified(tag):
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
        return {
            "id": tag.id, "order_id": tag.order_id, "state": state, "message": message,
            "done": state in ("exitosa", "rechazada", "manual", "sin_orden", "manual_lista"),
            "tag_status": tag.status, "reference": tag.reference, "channel": tag.channel,
            "game": tag.game_name, "item": tag.item_title, "qty": tag.qty,
            "customer_id": tag.customer_id, "customer_zone": tag.customer_zone, "player_nick": tag.player_nick,
            "price_usd": tag.price_usd, "expected_bs": tag.expected_bs, "paid_bs": tag.paid_bs,
            "amount_short": bool(tag.amount_short), "when": _ve_text(tag.created_at),
            "units": units_out, "pins": pins, "profit_usd": _tag_profit(tag)["profit_usd"],
        }

    def _start_sale_thread(order_id: int, lookup_verified: bool, verification_id: str, bank_amount):
        def _runner():
            try:
                with app.app_context():
                    order = Order.query.get(order_id)
                    if not order or (order.status or "").lower() != "pending":
                        return
                    if lookup_verified:
                        # El banco ya confirmó este pago en la consulta (guardada en el
                        # servidor): no se vuelve a consultar, se aprueba y se despacha.
                        now = datetime.utcnow()
                        order.payment_verified_at = now
                        order.payment_last_verification_at = now
                        order.payment_verification_attempts = 1
                        order.payment_verification_id = str(verification_id or f"staff:{order.reference}")
                        state = F("_pabilo_get_payment_state")(order) or {}
                        state.update({
                            "provider": F("_payment_verification_provider")() or "pabilo", "verified": True,
                            "verification_id": order.payment_verification_id, "source": "staff_app",
                            "message": "Pago verificado desde la app de vendedores", "attempts": 1,
                            "last_checked_at": now.isoformat(), "matched_reference": order.reference,
                            "expected_amount": f"{float(order.amount or 0):.2f}",
                            "reported_amount": f"{float(bank_amount or 0):.2f}",
                        })
                        F("_pabilo_set_payment_state")(order, state)
                        db.session.commit()
                        if F("_order_has_auto_recharges")(order):
                            F("_auto_approve_order")(order, source_label="StaffApp")
                        return
                    if F("_pabilo_request_info")(order).get("requestable"):
                        F("_pabilo_verify_and_update_order")(
                            order,
                            auto_approve_on_verified=bool(F("_pabilo_eligibility_info")(order).get("eligible")),
                            source="staff_app",
                        )
            except Exception as exc:
                print(f"[StaffApp] Error procesando la orden #{order_id}: {exc}")
                try:
                    db.session.rollback()
                except Exception:
                    pass
        threading.Thread(target=_runner, daemon=True, name=f"staff-sale-{order_id}").start()

    @app.route("/staff/api/sales", methods=["POST"])
    @staff_auth()
    def staff_sale_create():
        data = request.get_json(silent=True) or {}
        profile = flask_g.staff
        request_id = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("request_id") or ""))[:60]
        if len(request_id) < 8:
            return _err("Falta el identificador de la venta")
        existing = StaffRefTag.query.filter_by(request_id=request_id).first()
        if existing is not None:
            return jsonify({"ok": True, "sale": _sale_state(existing), "repeated": True})

        lookup = StaffLookup.query.filter_by(token=str(data.get("lookup_token") or "")).first()
        if not lookup or lookup.profile_id != profile.id or lookup.used_order_id:
            return _err("Consulta la referencia de nuevo", 409, code="lookup_invalido")
        if lookup.created_at < datetime.utcnow() - timedelta(minutes=LOOKUP_MAX_AGE_MINUTES):
            return _err("La consulta venció. Consulta la referencia de nuevo.", 409, code="lookup_invalido")
        if lookup.bank_status not in ("encontrado", "desconocido"):
            return _err("El banco no confirmó ese pago: no se puede enviar la recarga", 409, code="sin_pago")

        # Varios paquetes del mismo juego con un solo pago (como el "+" de la web):
        # items = [{item_id, qty}, ...]. Se acepta también item_id + qty sueltos.
        raw_items = data.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raw_items = [{"item_id": data.get("item_id"), "qty": data.get("qty")}]
        try:
            gid = int(data.get("store_package_id") or 0)
            wanted = {}
            for entry in raw_items:
                iid = int((entry or {}).get("item_id") or 0)
                wanted[iid] = wanted.get(iid, 0) + max(int((entry or {}).get("qty") or 1), 1)
        except (TypeError, ValueError, AttributeError):
            return _err("Paquete inválido")
        if sum(wanted.values()) > 20:
            return _err("Demasiadas recargas en una sola venta (máximo 20)")
        pkg = StorePackage.query.get(gid)
        if not pkg or not pkg.active:
            return _err("Ese juego ya no está disponible")
        lines = []  # [(item, qty)]
        for iid, line_qty in wanted.items():
            line_item = GamePackageItem.query.get(iid)
            if not line_item or not line_item.active or line_item.store_package_id != pkg.id:
                return _err("Uno de los paquetes ya no está disponible")
            lines.append((line_item, line_qty))
        item, qty = lines[0][0], sum(q for _, q in lines)
        items_title = " + ".join(f"{it.title}" + (f" ×{q}" if q > 1 else "") for it, q in lines)[:200]

        customer_id = str(data.get("customer_id") or "").strip()
        customer_zone = str(data.get("customer_zone") or "").strip()
        needs_id = not (pkg.direct_to_pin or (pkg.category or "") == "gift")
        if needs_id and not customer_id:
            return _err("Escribe el ID del jugador")
        if customer_id and not customer_id.isdigit():
            return _err("El ID del jugador debe ser numérico")
        if customer_zone and not customer_zone.isdigit():
            return _err("La zona debe ser numérica")
        if needs_id and F("_package_effective_requires_zone")(pkg.id) and not customer_zone:
            return _err("Este juego necesita la zona (Zone ID)")
        nick = ""
        if needs_id and _verificar_id():
            estado, nick = F("_server_verify_player")(pkg.id, customer_id, customer_zone)
            if estado == "not_found":
                return _err("ID no encontrado en el juego", 400, code="id_invalido")
            if estado == "error":
                return _err("No se pudo verificar el ID ahora. Intenta de nuevo.", 503, code="verificador_caido")
            nick = str(nick or "") if estado == "ok" else ""

        # Precio SIEMPRE desde la base de datos.
        total_usd_raw = sum(float(it.price or 0) * q for it, q in lines)
        price_usd = round(sum(round(float(it.price or 0), 2) * q for it, q in lines), 2)
        expected_bs = F("amount_from_usd")(total_usd_raw, "BSD")
        if price_usd <= 0 or expected_bs <= 0:
            return _err("No se pudo calcular el precio (revisa la tasa)")
        bank_amount = float(lookup.bank_amount) if lookup.bank_amount is not None else None
        # En WhatsApp los precios no son los de la web: el vendedor ve cuánto llegó
        # al banco y decide. El precio web queda solo como referencia (expected_bs).
        amount_short = False

        # Candado por referencia: dos vendedores con el mismo pago, solo uno pasa.
        if db.engine.dialect.name == "postgresql":
            db.session.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                               {"k": _REF_LOCK_BASE + int(_ref6(lookup.reference) or 0)})
        usage = _find_usage(lookup.reference)
        if usage is not None:
            db.session.rollback()
            return jsonify({"ok": False, "error": usage["message"], "code": "referencia_usada", "usage": usage}), 409

        order = Order(
            store_package_id=pkg.id, item_id=item.id, method="pm", currency="BSD",
            amount=bank_amount if bank_amount is not None else float(expected_bs),
            price=price_usd, reference=lookup.reference,
            capture_reference=lookup.reference[-6:] if lookup.reference_source == "capture" else "",
            payment_capture=lookup.capture_path or "",
            name=f"WhatsApp {profile.name}"[:200], email="", phone=str(data.get("customer_phone") or "").strip()[:80],
            customer_id=customer_id, customer_zone=customer_zone,
            customer_name=(nick or customer_id or f"WhatsApp {profile.name}")[:200],
            status="pending", special_code="", idempotency_key=f"staff-{request_id}",
            payer_dni_type="", payer_dni_number="", payer_bank_origin=lookup.payer_bank or "",
            payer_phone=lookup.payer_phone or "", payer_payment_date=lookup.pay_date or "",
            payer_movement_type="", points_awarded=-1,
            items_json=json.dumps([{
                "item_id": it.id, "qty": q, "title": it.title,
                "price": round(float(it.price or 0), 2), "cost_unit_usd": float(it.profit_net_usd or 0.0),
            } for it, q in lines]),
        )
        F("_fill_order_fiscal_amounts")(order)
        try:
            db.session.add(order)
            db.session.flush()
            tag = StaffRefTag(
                request_id=request_id, reference=lookup.reference, ref6=_ref6(lookup.reference),
                profile_id=profile.id, channel=profile.name, order_id=order.id, store_package_id=pkg.id,
                game_name=pkg.name or "", item_title=items_title, qty=qty, customer_id=customer_id,
                customer_zone=customer_zone, player_nick=nick[:200], price_usd=price_usd,
                expected_bs=float(expected_bs), paid_bs=bank_amount, amount_short=bool(amount_short),
                cost_usd=_lines_cost(lines),
            )
            db.session.add(tag)
            lookup.used_order_id = order.id
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            repeated = StaffRefTag.query.filter_by(request_id=request_id).first()
            if repeated is not None:
                return jsonify({"ok": True, "sale": _sale_state(repeated), "repeated": True})
            return _err(f"No se pudo registrar la venta ({type(exc).__name__})", 500)

        _start_sale_thread(order.id, lookup.bank_status == "encontrado" and lookup.provider == "pabilo",
                           lookup.verification_id, bank_amount)
        return jsonify({"ok": True, "sale": _sale_state(tag, order)})

    @app.route("/staff/api/sales/manual", methods=["POST"])
    @staff_auth()
    def staff_sale_manual():
        """Recarga manual (algo que no está en el catálogo): no crea orden ni manda
        nada a Revendedores; solo deja el pago registrado para que no se use otra vez."""
        data = request.get_json(silent=True) or {}
        profile = flask_g.staff
        request_id = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("request_id") or ""))[:60]
        if len(request_id) < 8:
            return _err("Falta el identificador de la venta")
        existing = StaffRefTag.query.filter_by(request_id=request_id).first()
        if existing is not None:
            return jsonify({"ok": True, "sale": _sale_state(existing), "repeated": True})
        description = " ".join(str(data.get("description") or "").split())[:200]
        manual_pkg = None
        if data.get("manual_package_id") not in (None, "", 0):
            try:
                manual_pkg = StaffManualPackage.query.get(int(data.get("manual_package_id")))
            except (TypeError, ValueError):
                manual_pkg = None
            if manual_pkg is None or not manual_pkg.active:
                return _err("Ese paquete manual ya no está disponible")
            if len(description) < 3:
                description = manual_pkg.name[:200]
            elif description != manual_pkg.name:
                description = f"{manual_pkg.name} — {description}"[:200]
        if len(description) < 3:
            return _err("Escribe qué se recargó")
        customer_id = str(data.get("customer_id") or "").strip()[:120]

        lookup = StaffLookup.query.filter_by(token=str(data.get("lookup_token") or "")).first()
        if not lookup or lookup.profile_id != profile.id or lookup.used_order_id:
            return _err("Consulta la referencia de nuevo", 409, code="lookup_invalido")
        if lookup.created_at < datetime.utcnow() - timedelta(minutes=LOOKUP_MAX_AGE_MINUTES):
            return _err("La consulta venció. Consulta la referencia de nuevo.", 409, code="lookup_invalido")
        if lookup.bank_status not in ("encontrado", "desconocido"):
            return _err("El banco no confirmó ese pago: no se puede registrar", 409, code="sin_pago")

        if db.engine.dialect.name == "postgresql":
            db.session.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                               {"k": _REF_LOCK_BASE + int(_ref6(lookup.reference) or 0)})
        usage = _find_usage(lookup.reference)
        if usage is not None:
            db.session.rollback()
            return jsonify({"ok": False, "error": usage["message"], "code": "referencia_usada", "usage": usage}), 409
        bank_amount = float(lookup.bank_amount) if lookup.bank_amount is not None else None
        verified = lookup.bank_status == "encontrado"
        try:
            tag = StaffRefTag(
                request_id=request_id, reference=lookup.reference, ref6=_ref6(lookup.reference),
                profile_id=profile.id, channel=profile.name, order_id=None, store_package_id=None,
                game_name="Recarga manual", item_title=description, qty=1, customer_id=customer_id,
                paid_bs=bank_amount, expected_bs=0.0, price_usd=0.0, result_state="manual_lista",
                manual_package_id=manual_pkg.id if manual_pkg is not None else None,
                manual_profit_usd=float(manual_pkg.profit_usd or 0.0) if manual_pkg is not None else None,
                result_message="Recarga manual registrada" + ("" if verified else " (pago sin confirmar en el banco)"),
            )
            db.session.add(tag)
            lookup.used_order_id = -1  # consulta consumida (no hay orden)
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            repeated = StaffRefTag.query.filter_by(request_id=request_id).first()
            if repeated is not None:
                return jsonify({"ok": True, "sale": _sale_state(repeated), "repeated": True})
            return _err(f"No se pudo registrar ({type(exc).__name__})", 500)
        return jsonify({"ok": True, "sale": _sale_state(tag)})

    @app.route("/staff/api/sales/<int:tag_id>", methods=["GET"])
    @staff_auth()
    def staff_sale_get(tag_id: int):
        tag = StaffRefTag.query.get(tag_id)
        if not tag:
            return _err("No existe", 404)
        return jsonify({"ok": True, "sale": _sale_state(tag)})

    @app.route("/staff/api/sales", methods=["GET"])
    @staff_auth()
    def staff_sales_list():
        """Historial de etiquetas de todos los canales (buscar por referencia o ID)."""
        q = StaffRefTag.query
        term = _digits(request.args.get("q"))
        if term:
            like = f"%{term}%"
            q = q.filter(db.or_(StaffRefTag.reference.like(like), StaffRefTag.customer_id.like(like)))
        channel = str(request.args.get("channel") or "").strip()
        if channel:
            q = q.filter(StaffRefTag.channel == channel)
        try:
            page = max(int(request.args.get("page") or 1), 1)
        except ValueError:
            page = 1
        rows = q.order_by(StaffRefTag.id.desc()).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1).all()
        has_more = len(rows) > PAGE_SIZE
        out = []
        for tag in rows[:PAGE_SIZE]:
            fresh = tag.result_state not in ("exitosa", "rechazada", "sin_orden") and tag.status == "activa"
            if fresh and tag.created_at and tag.created_at > datetime.utcnow() - timedelta(days=3):
                out.append(_sale_state(tag))
            else:
                out.append(_sale_state_snapshot(tag))
        return jsonify({"ok": True, "sales": out, "page": page, "has_more": has_more})

    def _sale_state_snapshot(tag) -> dict:
        """Estado guardado en la etiqueta, sin tocar la orden (historial viejo)."""
        return {
            "id": tag.id, "order_id": tag.order_id, "state": tag.result_state or "", "message": tag.result_message or "",
            "done": True, "tag_status": tag.status, "reference": tag.reference, "channel": tag.channel,
            "game": tag.game_name, "item": tag.item_title, "qty": tag.qty, "customer_id": tag.customer_id,
            "customer_zone": tag.customer_zone, "player_nick": tag.player_nick, "price_usd": tag.price_usd,
            "expected_bs": tag.expected_bs, "paid_bs": tag.paid_bs, "amount_short": bool(tag.amount_short),
            "when": _ve_text(tag.created_at), "units": [], "pins": [], "profit_usd": _tag_profit(tag)["profit_usd"],
        }

    @app.route("/staff/api/admin/tags/<int:tag_id>/release", methods=["POST"])
    @staff_auth(admin=True)
    def staff_admin_tag_release(tag_id: int):
        """Libera una referencia registrada por error para que se pueda volver a usar.
        No se permite si su orden ya cobró el pago (aprobada o entregada)."""
        tag = StaffRefTag.query.get(tag_id)
        if not tag:
            return _err("No existe", 404)
        order = Order.query.get(tag.order_id) if tag.order_id else None
        if order is not None and (order.status or "").lower() in ("approved", "delivered"):
            return _err("Esa referencia ya se cobró en una orden aprobada: no se puede liberar")
        if order is not None and (order.status or "").lower() == "pending":
            F("_auto_reject_order")(order, reason="Liberada por el administrador desde la app",
                                    source_label="StaffApp")
            if (order.status or "").lower() != "rejected":
                return _err("La orden cambió de estado; revisa de nuevo")
        tag.status, tag.released_by, tag.released_at = "liberada", flask_g.staff.name, datetime.utcnow()
        db.session.commit()
        return jsonify({"ok": True, "sale": _sale_state(tag)})

    # ---------------------------------------------------------------- ganancias
    def _manual_pkg_json(p) -> dict:
        me = getattr(flask_g, "staff", None)
        can_edit = bool(me and (me.is_admin or me.id == p.created_by_id))
        return {"id": p.id, "name": p.name, "profit_usd": round(float(p.profit_usd or 0), 2),
                "active": bool(p.active), "created_by": p.created_by or "", "can_edit": can_edit}

    def _parse_manual_pkg(data, *, partial=False):
        out = {}
        if "name" in data or not partial:
            name = " ".join(str(data.get("name") or "").split())[:120]
            if len(name) < 3:
                return None, "Escribe el nombre del paquete"
            out["name"] = name
        if "profit_usd" in data or not partial:
            try:
                profit = round(float(str(data.get("profit_usd")).replace(",", ".")), 2)
            except (TypeError, ValueError):
                return None, "Ganancia inválida"
            if not (0 <= profit <= 500):
                return None, "La ganancia debe estar entre 0 y 500 USD"
            out["profit_usd"] = profit
        if "active" in data:
            out["active"] = bool(data.get("active"))
        return out, ""

    @app.route("/staff/api/manual-packages", methods=["GET"])
    @staff_auth()
    def staff_manual_packages():
        rows = StaffManualPackage.query.filter_by(active=True).order_by(StaffManualPackage.name.asc()).all()
        return jsonify({"ok": True, "packages": [_manual_pkg_json(p) for p in rows]})

    @app.route("/staff/api/manual-packages", methods=["POST"])
    @staff_auth()
    def staff_manual_package_create():
        vals, error = _parse_manual_pkg(request.get_json(silent=True) or {})
        if vals is None:
            return _err(error)
        if StaffManualPackage.query.filter(db.func.lower(StaffManualPackage.name) == vals["name"].lower(),
                                           StaffManualPackage.active == True).first():  # noqa: E712
            return _err("Ya existe un paquete manual con ese nombre")
        p = StaffManualPackage(name=vals["name"], profit_usd=vals["profit_usd"], active=True,
                               created_by_id=flask_g.staff.id, created_by=flask_g.staff.name)
        db.session.add(p)
        db.session.commit()
        return jsonify({"ok": True, "package": _manual_pkg_json(p)})

    @app.route("/staff/api/manual-packages/<int:pid>", methods=["POST"])
    @staff_auth()
    def staff_manual_package_update(pid: int):
        p = StaffManualPackage.query.get(pid)
        if not p:
            return _err("No existe", 404)
        if not (flask_g.staff.is_admin or flask_g.staff.id == p.created_by_id):
            return _err("Solo quien lo creó o el administrador puede cambiarlo", 403)
        vals, error = _parse_manual_pkg(request.get_json(silent=True) or {}, partial=True)
        if vals is None:
            return _err(error)
        for key, value in vals.items():
            setattr(p, key, value)
        db.session.commit()
        return jsonify({"ok": True, "package": _manual_pkg_json(p)})

    @app.route("/staff/api/admin/earnings/settings", methods=["POST"])
    @staff_auth(admin=True)
    def staff_earnings_settings_save():
        data = request.get_json(silent=True) or {}
        try:
            pct = round(float(str(data.get("iva_percent")).replace(",", ".")), 2)
        except (TypeError, ValueError):
            return _err("Porcentaje inválido")
        mode = str(data.get("iva_mode") or "precio")
        if not (0 <= pct <= 50) or mode not in IVA_MODES:
            return _err("Ajuste inválido")
        F("set_config_values")({"staff_iva_percent": str(pct), "staff_iva_mode": mode})
        return jsonify({"ok": True, "settings": _earn_settings()})

    @app.route("/staff/api/earnings/packages", methods=["GET"])
    @staff_auth()
    def staff_earnings_packages():
        settings = _earn_settings()
        remote = _remote_costs()
        games = []
        for pkg in (StorePackage.query.filter_by(active=True)
                    .order_by(StorePackage.sort_order.asc(), StorePackage.id.asc()).all()):
            items = (GamePackageItem.query.filter_by(store_package_id=pkg.id, active=True)
                     .order_by(GamePackageItem.sort_order.asc(), GamePackageItem.id.asc()).all())
            if not items:
                continue
            out = []
            for it in items:
                cost = _item_cost(it, remote)
                out.append({"id": it.id, "title": it.title,
                            **_profit_parts(round(float(it.price or 0), 2), cost, settings)})
            games.append({"id": pkg.id, "name": pkg.name, "items": out})
        manual = (StaffManualPackage.query.filter_by(active=True)
                  .order_by(StaffManualPackage.name.asc()).all())
        return jsonify({"ok": True, "settings": settings, "games": games,
                        "manual_packages": [_manual_pkg_json(p) for p in manual]})

    @app.route("/staff/api/earnings", methods=["GET"])
    @staff_auth()
    def staff_earnings():
        """Ganancia por día de la semana (lunes a domingo, hora de Venezuela)."""
        me = flask_g.staff
        today = _ve_today()
        this_monday = today - timedelta(days=today.weekday())
        try:
            asked = datetime.strptime(str(request.args.get("week") or ""), "%Y-%m-%d").date()
            monday = min(asked - timedelta(days=asked.weekday()), this_monday)
        except ValueError:
            monday = this_monday
        days = [monday + timedelta(days=i) for i in range(7)]
        start_utc = datetime(monday.year, monday.month, monday.day) + timedelta(hours=4)
        q = StaffRefTag.query.filter(StaffRefTag.created_at >= start_utc,
                                     StaffRefTag.created_at < start_utc + timedelta(days=7),
                                     StaffRefTag.status == "activa")
        if not me.is_admin:
            q = q.filter(StaffRefTag.profile_id == me.id)
        tags = q.order_by(StaffRefTag.id.asc()).all()
        remote = None
        for tag in tags:
            # ventas que nadie volvió a mirar: refrescar su estado
            if tag.order_id and tag.result_state not in ("exitosa", "rechazada", "sin_orden"):
                try:
                    _sale_state(tag)
                except Exception:
                    db.session.rollback()
            # ventas sin costo guardado (anteriores a este apartado o sin costo ese día)
            if tag.order_id and tag.cost_usd is None:
                try:
                    order = Order.query.get(tag.order_id)
                    entries = json.loads(order.items_json or "[]") if order is not None else []
                    remote = _remote_costs() if remote is None else remote
                    lines = [(GamePackageItem.query.get(int(e.get("item_id") or 0)), int(e.get("qty") or 1))
                             for e in entries if isinstance(e, dict)]
                    if lines and all(it is not None for it, _ in lines):
                        total, known = 0.0, True
                        for it, q in lines:
                            cost = _item_cost(it, remote)
                            known = known and cost is not None
                            total += (cost or 0.0) * q
                        if known:
                            tag.cost_usd = round(total, 4)
                            db.session.commit()
                except Exception:
                    db.session.rollback()
        settings = _earn_settings()
        profiles = [me] if not me.is_admin else StaffProfile.query.order_by(StaffProfile.id.asc()).all()
        out = []
        for p in profiles:
            mine = [t for t in tags if t.profile_id == p.id and t.status == "activa"
                    and t.result_state in ("exitosa", "manual_lista")]
            if me.is_admin and not p.active and not mine:
                continue
            per_day = {d.isoformat(): {"usd": 0.0, "count": 0} for d in days}
            sales = []
            for t in mine:
                day = (t.created_at - timedelta(hours=4)).date().isoformat()
                parts = _tag_profit(t, settings)
                if day in per_day:
                    per_day[day]["usd"] += parts["profit_usd"] or 0.0
                    per_day[day]["count"] += 1
                sales.append({"id": t.id, "when": _ve_text(t.created_at), "day": day, "game": t.game_name,
                              "item": t.item_title, "qty": t.qty, "manual": t.order_id is None, **parts,
                              "profit_usd": parts["profit_usd"] or 0.0})
            out.append({
                "profile_id": p.id, "name": p.name, "count": len(mine),
                "total_usd": round(sum(v["usd"] for v in per_day.values()), 2),
                "days": [{"date": d.isoformat(), "weekday": _WEEKDAYS[d.weekday()],
                          "usd": round(per_day[d.isoformat()]["usd"], 2),
                          "count": per_day[d.isoformat()]["count"]} for d in days],
                "sales": sales[::-1],
            })
        return jsonify({
            "ok": True, "week_start": monday.isoformat(), "week_end": days[-1].isoformat(),
            "prev_week": (monday - timedelta(days=7)).isoformat(),
            "next_week": (monday + timedelta(days=7)).isoformat() if monday < this_monday else None,
            "today": today.isoformat(), "is_admin": bool(me.is_admin), "settings": settings, "profiles": out,
        })

    # ====================================================== CRM de WhatsApp
    # Proxy hacia el puente de WhatsApp (PUENTE_*) y hacia los turnos de Flop (FLOP_*).
    # Los tokens viven solo en el servidor: el navegador solo manda su token de perfil.
    crm_log = logging.getLogger("staff_crm")
    _crm_hits = {}
    _crm_hits_lock = threading.Lock()

    def _crm_limited(profile_id) -> bool:
        now = time.time()
        with _crm_hits_lock:
            q = [t for t in _crm_hits.get(profile_id, []) if now - t < CRM_RATE_WINDOW_S]
            if len(q) >= CRM_RATE_MAX:
                _crm_hits[profile_id] = q
                return True
            q.append(now)
            _crm_hits[profile_id] = q
            if len(_crm_hits) > 500:
                for k in [k for k, v in _crm_hits.items() if not v or now - v[-1] > CRM_RATE_WINDOW_S]:
                    _crm_hits.pop(k, None)
        return False

    def _crm_env(kind):
        """(base_url, cabeceras) o None si falta el token."""
        if kind == "puente":
            token = (os.environ.get("PUENTE_TOKEN") or "").strip()
            base = (os.environ.get("PUENTE_URL") or "http://127.0.0.1:5011").strip().rstrip("/")
            return (base, {"Authorization": f"Bearer {token}"}) if token else None
        token = (os.environ.get("FLOP_ADMIN_TOKEN") or "").strip()
        base = (os.environ.get("FLOP_URL") or "http://127.0.0.1:8765").strip().rstrip("/")
        return (base, {"X-Flop-Admin": token}) if token else None

    def _crm_call(kind, method, path, params=None, body=None, timeout=CRM_TIMEOUT_S, raw=False):
        """Llama al puente/Flop. Devuelve (respuesta_flask_de_error | None, datos).
        Con raw=True los datos son (bytes, content_type)."""
        env = _crm_env(kind)
        nombre = "el puente de WhatsApp" if kind == "puente" else "Flop"
        if not env:
            return _err(f"El CRM no está configurado en el servidor (falta el token de {nombre}).", 503), None
        base, headers = env
        try:
            status, ctype, content = _crm_http(method, base + path, headers, params, body, timeout)
        except Exception as exc:
            crm_log.warning("CRM %s %s sin respuesta: %s", kind, method, type(exc).__name__)
            return _err(f"No responde {nombre}. Inténtalo en unos segundos.", 503), None
        if status >= 400:
            crm_log.warning("CRM %s %s %s -> %s", kind, method, path.split("?")[0][:60], status)
            if status == 404:
                return _err("No encontrado", 404), None
            if status in (400, 422):
                return _err("El servicio rechazó la petición", 400), None
            return _err(f"{nombre[0].upper() + nombre[1:]} devolvió un error ({status}).", 502), None
        if raw:
            return None, (content, ctype)
        try:
            return None, json.loads(content.decode("utf-8") or "null")
        except Exception:
            return _err(f"Respuesta no válida de {nombre}.", 502), None

    def crm_route(rule, methods, admin=False):
        """Ruta del CRM: autenticación de perfiles + límite de peticiones por perfil."""
        def deco(fn):
            @app.route(rule, methods=methods, endpoint="crm_" + fn.__name__)
            @staff_auth(admin=admin)
            @wraps(fn)
            def wrapper(*a, **kw):
                if _crm_limited(flask_g.staff.id):
                    return _err("Demasiadas peticiones, espera un momento.", 429)
                return fn(*a, **kw)
            return wrapper
        return deco

    def _crm_id(value, maxlen=64):
        v = str(value or "")
        return v if CRM_ID_RE.match(v) and len(v) <= maxlen else None

    def _crm_ts(value):
        v = str(value or "").strip()
        return v if v.isdigit() and len(v) <= 16 else None

    @crm_route("/staff/api/crm/numeros", ["GET"])
    def numeros_list():
        bad, data = _crm_call("puente", "GET", "/crm/numeros")
        if bad:
            return bad
        return jsonify({"ok": True, "numeros": data if isinstance(data, list) else []})

    @crm_route("/staff/api/crm/numeros", ["POST"], admin=True)
    def numeros_vincular():
        data = request.get_json(silent=True) or {}
        if data.get("modo") == "qr":
            bad, res = _crm_call("puente", "POST", "/crm/numeros", body={"modo": "qr"}, timeout=CRM_LINK_TIMEOUT_S)
            if bad:
                return bad
            crm_log.info("CRM vincular por QR por %s", flask_g.staff.name)
            return jsonify({"ok": True, "id": _crm_id(res.get("id") if isinstance(res, dict) else None), **_crm_qr_fields(res)})
        tel = _digits(data.get("telefono"))
        if not (8 <= len(tel) <= 15):
            return _err("Escribe el número con código de país, solo dígitos (ej. 58412…)")
        bad, res = _crm_call("puente", "POST", "/crm/numeros", body={"telefono": tel}, timeout=CRM_LINK_TIMEOUT_S)
        if bad:
            return bad
        crm_log.info("CRM vincular numero=%s por %s", tel, flask_g.staff.name)
        res = res if isinstance(res, dict) else {}
        return jsonify({"ok": True, "id": res.get("id"), "codigo": str(res.get("codigo") or "")[:20]})

    def _crm_qr_fields(res):
        res = res if isinstance(res, dict) else {}
        png = res.get("qr_png")
        if not (isinstance(png, str) and png.startswith("data:image/png;base64,") and len(png) < 200000):
            png = None
        tel = _digits(res.get("telefono"))[:20] or None
        qr = res.get("qr")
        return {"qr_png": png, "qr": qr[:600] if isinstance(qr, str) else None, "telefono": tel}

    @crm_route("/staff/api/crm/numeros/<nid>/qr", ["GET"], admin=True)
    def numeros_qr(nid):
        nid = _crm_id(nid)
        if not nid:
            return _err("Número no válido")
        bad, res = _crm_call("puente", "GET", f"/crm/numeros/{quote(nid, safe='')}/qr")
        if bad:
            return bad
        estado = res.get("estado") if isinstance(res, dict) else None
        if estado not in ("vinculando", "conectado", "cerrado"):
            estado = "vinculando"
        return jsonify({"ok": True, "estado": estado, **_crm_qr_fields(res)})

    @crm_route("/staff/api/crm/numeros/<nid>", ["DELETE"], admin=True)
    def numeros_borrar(nid):
        nid = _crm_id(nid)
        if not nid:
            return _err("Número no válido")
        bad, _ = _crm_call("puente", "DELETE", f"/crm/numeros/{quote(nid, safe='')}")
        if bad:
            return bad
        crm_log.info("CRM borrar numero=%s por %s", nid, flask_g.staff.name)
        return jsonify({"ok": True})

    @crm_route("/staff/api/crm/chats", ["GET"])
    def chats_list():
        params = {}
        numero = request.args.get("numero")
        if numero:
            numero = _crm_id(numero)
            if not numero:
                return _err("Número no válido")
            params["numero"] = numero
        q = (request.args.get("q") or "").strip()[:80]
        if q:
            params["q"] = q
        bad, data = _crm_call("puente", "GET", "/crm/chats", params=params)
        if bad:
            return bad
        return jsonify({"ok": True, "chats": data if isinstance(data, list) else []})

    @crm_route("/staff/api/crm/chats/<numero>/<chat>/mensajes", ["GET"])
    def chat_mensajes(numero, chat):
        numero, chat = _crm_id(numero), _crm_id(chat, 80)
        if not numero or not chat:
            return _err("Chat no válido")
        params = {}
        antes = request.args.get("antes")
        if antes:
            antes = _crm_ts(antes)
            if not antes:
                return _err("Parámetro «antes» no válido")
            params["antes"] = antes
        try:
            params["limite"] = max(1, min(int(request.args.get("limite") or 50), 100))
        except ValueError:
            return _err("Parámetro «limite» no válido")
        bad, data = _crm_call("puente", "GET", f"/crm/chats/{quote(numero, safe='')}/{quote(chat, safe='')}/mensajes", params=params)
        if bad:
            return bad
        return jsonify({"ok": True, "mensajes": data if isinstance(data, list) else []})

    @crm_route("/staff/api/crm/media/<mid>", ["GET"])
    def chat_media(mid):
        mid = _crm_id(mid, 128)
        if not mid:
            return _err("Archivo no válido")
        bad, res = _crm_call("puente", "GET", f"/crm/media/{quote(mid, safe='')}", timeout=CRM_MEDIA_TIMEOUT_S, raw=True)
        if bad:
            return bad
        content, ctype = res
        ctype = (ctype or "").split(";")[0].strip().lower()
        if not ctype.startswith(CRM_MEDIA_TYPES):
            ctype = "application/octet-stream"
        resp = flask_g_response(content, ctype)
        return resp

    def flask_g_response(content, ctype):
        from flask import Response
        resp = Response(content, mimetype=ctype)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @crm_route("/staff/api/crm/chats/<numero>/<chat>/enviar", ["POST"])
    def chat_enviar(numero, chat):
        numero, chat = _crm_id(numero), _crm_id(chat, 80)
        if not numero or not chat:
            return _err("Chat no válido")
        data = request.get_json(silent=True) or {}
        texto = str(data.get("texto") or "").strip()
        if not texto:
            return _err("Escribe un mensaje")
        if len(texto) > CRM_TEXT_MAX:
            return _err(f"El mensaje es muy largo (máximo {CRM_TEXT_MAX} caracteres)")
        autor = flask_g.staff.name
        bad, res = _crm_call("puente", "POST", f"/crm/chats/{quote(numero, safe='')}/{quote(chat, safe='')}/enviar",
                             body={"texto": texto, "autor": autor})
        if bad:
            return bad
        crm_log.info("CRM enviar perfil=%s numero=%s chat=%s largo=%d", autor, numero, chat, len(texto))
        return jsonify({"ok": True, "id": (res or {}).get("id") if isinstance(res, dict) else None})

    @crm_route("/staff/api/crm/chats/<numero>/<chat>/leido", ["POST"])
    def chat_leido(numero, chat):
        numero, chat = _crm_id(numero), _crm_id(chat, 80)
        if not numero or not chat:
            return _err("Chat no válido")
        bad, _ = _crm_call("puente", "POST", f"/crm/chats/{quote(numero, safe='')}/{quote(chat, safe='')}/leido", body={})
        if bad:
            return bad
        return jsonify({"ok": True})

    @crm_route("/staff/api/crm/turno/<chat>", ["GET"])
    def turno_get(chat):
        chat = _crm_id(chat, 80)
        if not chat:
            return _err("Chat no válido")
        bad, data = _crm_call("flop", "GET", "/api/wa/turnos", params={"de": chat})
        if bad:
            return bad
        data = data if isinstance(data, dict) else {}
        return jsonify({"ok": True, "modo": data.get("modo") or "auto",
                        "bot_activo": data.get("bot_activo"), "pausa": data.get("pausa")})

    @crm_route("/staff/api/crm/turno/<chat>", ["POST"])
    def turno_set(chat):
        chat = _crm_id(chat, 80)
        if not chat:
            return _err("Chat no válido")
        modo = str((request.get_json(silent=True) or {}).get("modo") or "")
        if modo not in CRM_MODES:
            return _err("Modo no válido (flop, persona o auto)")
        bad, _ = _crm_call("flop", "POST", "/api/wa/turno", body={"de": chat, "modo": modo})
        if bad:
            return bad
        crm_log.info("CRM turno perfil=%s chat=%s modo=%s", flask_g.staff.name, chat, modo)
        return jsonify({"ok": True, "modo": modo})

    @crm_route("/staff/api/crm/config", ["GET"])
    def config_get():
        bad, data = _crm_call("flop", "GET", "/api/wa/config")
        if bad:
            return bad
        return jsonify({"ok": True, "solo_noche": bool((data or {}).get("solo_noche")) if isinstance(data, dict) else False})

    @crm_route("/staff/api/crm/config", ["POST"], admin=True)
    def config_set():
        data = request.get_json(silent=True) or {}
        if not isinstance(data.get("solo_noche"), bool):
            return _err("«solo_noche» debe ser verdadero o falso")
        bad, _ = _crm_call("flop", "POST", "/api/wa/config", body={"solo_noche": data["solo_noche"]})
        if bad:
            return bad
        crm_log.info("CRM config solo_noche=%s por %s", data["solo_noche"], flask_g.staff.name)
        return jsonify({"ok": True, "solo_noche": data["solo_noche"]})

    # Página del CRM (la página no lleva datos: todo entra por la API con el token del perfil).
    @app.route("/staff/crm", methods=["GET"])
    def staff_crm_page():
        resp = make_response(render_template("staff_crm.html"))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/staff/crm/manifest.json", methods=["GET"])
    def staff_crm_manifest():
        resp = jsonify({
            "name": "CRM WhatsApp - Inefable", "short_name": "CRM", "start_url": "/staff/crm",
            "scope": "/staff/", "display": "standalone", "background_color": "#050609", "theme_color": "#050609",
            "icons": [{"src": "/staff/crm/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
        })
        resp.mimetype = "application/manifest+json"
        return resp

    @app.route("/staff/crm/icon.svg", methods=["GET"])
    def staff_crm_icon():
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect width="96" height="96" rx="20" fill="#050609"/>'
               '<path d="M20 26h56a6 6 0 0 1 6 6v28a6 6 0 0 1-6 6H44L28 80V66h-8a6 6 0 0 1-6-6V32a6 6 0 0 1 6-6z" fill="#3ee07f"/></svg>')
        from flask import Response
        resp = Response(svg, mimetype="image/svg+xml")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    return {"StaffProfile": StaffProfile, "StaffSession": StaffSession, "StaffLookup": StaffLookup,
            "StaffRefTag": StaffRefTag, "find_usage": _find_usage, "bank_lookup": _bank_lookup,
            "manual_ref_used": _manual_ref_used, "crm_hits": _crm_hits}
