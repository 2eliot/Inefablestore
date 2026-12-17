"""Entrada de la app Android «Inefable Juegos» con la cuenta de la tienda.

La app no registra nada en Google: abre el navegador del teléfono en
/app/entrar, el cliente inicia sesión ahí igual que en la web (Google incluido)
y la página lo devuelve a la app con un código de un solo uso.

  1. La app genera un `verifier` secreto y abre
     /app/entrar?challenge=<sha256(verifier) en base64url>&state=<azar>
  2. Con sesión de cliente, la página ofrece «Volver a la app» →
     inefablejuegos://auth?code=...&state=...
  3. La app cambia el código en POST /app/canjear {code, verifier}: recibe la
     sesión de la tienda (cookie) y un `app_token` de 30 días.
  4. Cuando la cookie vence (3 h), POST /app/renovar {app_token} la repone sin
     volver a pedir Google.

El código va firmado con SECRET_KEY, dura 3 minutos, sirve una sola vez y solo
lo puede canjear quien tenga el `verifier` (otra app que intercepte el enlace
no lo tiene). Del `app_token` se guarda solo su SHA-256.
"""

import base64
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta

from flask import jsonify, render_template, request, session
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

APP_SCHEME = "inefablejuegos"
# Apps que pueden usar este puente: valor de ?app= → (esquema de vuelta, nombre visible).
APP_TARGETS = {
    "": (APP_SCHEME, "Inefable Juegos"),
    "tienda": ("inefablestore", "Inefablestore"),
}
CODE_MAX_AGE_SECONDS = 180
TOKEN_DAYS = 30
MAX_TOKENS_PER_USER = 5

_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_STATE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_VERIFIER_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
_DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

# Contador de personas en la app: cuenta teléfonos con señal en esta ventana.
PRESENCE_WINDOW_SECONDS = 75
PRESENCE_MAX_PER_IP = 5


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def init_app_login(app, db, store):
    """`store` es el globals() de app.py."""

    User = store["User"]

    class AppLoginCode(db.Model):
        """Códigos ya canjeados: garantiza un solo uso."""
        __tablename__ = "app_login_codes"
        id = db.Column(db.Integer, primary_key=True)
        code_hash = db.Column(db.String(64), unique=True, nullable=False)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    class AppLoginToken(db.Model):
        __tablename__ = "app_login_tokens"
        id = db.Column(db.Integer, primary_key=True)
        token_hash = db.Column(db.String(64), unique=True, nullable=False)
        user_id = db.Column(db.Integer, nullable=False, index=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        expires_at = db.Column(db.DateTime, nullable=False)

    with app.app_context():
        for model in (AppLoginCode, AppLoginToken):
            try:
                model.__table__.create(db.engine, checkfirst=True)
            except Exception:
                pass  # otro worker la creó a la vez

    def _serializer():
        return URLSafeTimedSerializer(app.secret_key, salt="app-login-code")

    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _err(message, status=400):
        return jsonify({"ok": False, "error": message}), status

    def _session_customer():
        """Usuario cliente de la sesión web (no admin, contador ni afiliado)."""
        u = session.get("user") or {}
        if u.get("role") != "user" or not u.get("user_id"):
            return None
        try:
            return db.session.get(User, int(u["user_id"]))
        except Exception:
            return None

    def _set_session(user_row):
        session["user"] = {"email": user_row.email, "role": "user",
                           "user_id": user_row.id, "name": user_row.name}
        return session["user"]

    def _no_store(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.route("/app/entrar", methods=["GET"])
    def app_login_page():
        challenge = (request.args.get("challenge") or "").strip()
        state = (request.args.get("state") or "").strip()
        valid = bool(_CHALLENGE_RE.match(challenge) and _STATE_RE.match(state))
        user_row = _session_customer() if valid else None
        other_role = bool(valid and not user_row and (session.get("user") or {}).get("role"))
        # ?app=tienda → app «Inefablestore» (compras); sin parámetro → «Inefable Juegos».
        app_key = (request.args.get("app") or "").strip().lower()
        if app_key != "tienda":
            # «Inefable Juegos» se desactivó el 2026-12-17 (sus juegos están en la app Inefablestore).
            return _no_store(app.make_response((
                "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>App no disponible</title><body style='margin:0;background:#050609;color:#eaeaea;"
                "font-family:system-ui,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;padding:24px'>"
                "<div style='max-width:360px;text-align:center'><h2 style='margin:0 0 10px'>Esta app ya no está disponible</h2>"
                "<p style='color:#9ca3af;line-height:1.5'>«Inefable Juegos» dejó de funcionar. Los minijuegos ahora están en "
                "la app <b style='color:#3ee07f'>Inefablestore</b>, que llegará pronto a Google Play.</p>"
                "<a href='https://inefablestor.com/' style='display:inline-block;margin-top:10px;padding:12px 18px;border-radius:12px;"
                "background:#3ee07f;color:#06130b;font-weight:800;text-decoration:none'>Ir a la tienda</a></div></body>", 410)))
        scheme, app_name = APP_TARGETS.get(app_key, APP_TARGETS[""])
        back_url = ""
        if user_row:
            code = _serializer().dumps({"u": int(user_row.id), "c": challenge})
            back_url = f"{scheme}://auth?code={code}&state={state}"
        resp = app.make_response(render_template(
            "app_entrar.html", valid=valid, user_row=user_row, back_url=back_url,
            other_role=other_role, app_name=app_name,
        ))
        return _no_store(resp)

    @app.route("/app/canjear", methods=["POST"])
    def app_login_exchange():
        data = request.get_json(silent=True) or {}
        code = str(data.get("code") or "").strip()
        verifier = str(data.get("verifier") or "").strip()
        if not code or len(code) > 600 or not _VERIFIER_RE.match(verifier):
            return _err("Solicitud inválida")
        try:
            payload = _serializer().loads(code, max_age=CODE_MAX_AGE_SECONDS)
        except BadData:
            return _err("El enlace venció. Vuelve a iniciar sesión desde la app.", 401)
        expected = str((payload or {}).get("c") or "")
        if not hmac.compare_digest(challenge_for(verifier), expected):
            return _err("Este inicio de sesión no pertenece a esta app.", 401)

        now = datetime.utcnow()
        try:
            db.session.add(AppLoginCode(code_hash=_hash(code)))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return _err("Este enlace ya se usó. Vuelve a iniciar sesión desde la app.", 401)

        user_row = db.session.get(User, int(payload.get("u") or 0))
        if not user_row:
            return _err("Cuenta no encontrada", 401)

        token = secrets.token_urlsafe(32)
        db.session.add(AppLoginToken(token_hash=_hash(token), user_id=user_row.id,
                                     expires_at=now + timedelta(days=TOKEN_DAYS)))
        db.session.commit()
        try:
            # Limpieza: códigos viejos, tokens vencidos y los más antiguos del usuario.
            AppLoginCode.query.filter(AppLoginCode.created_at < now - timedelta(days=1)).delete(synchronize_session=False)
            AppLoginToken.query.filter(AppLoginToken.expires_at < now).delete(synchronize_session=False)
            keep = [r.id for r in AppLoginToken.query.filter_by(user_id=user_row.id)
                    .order_by(AppLoginToken.id.desc()).limit(MAX_TOKENS_PER_USER).all()]
            if keep:
                AppLoginToken.query.filter(AppLoginToken.user_id == user_row.id,
                                           ~AppLoginToken.id.in_(keep)).delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            db.session.rollback()

        return _no_store(jsonify({"ok": True, "user": _set_session(user_row), "app_token": token}))

    def _token_row(data):
        token = str((data or {}).get("app_token") or "").strip()
        if not token or len(token) > 200:
            return None
        return AppLoginToken.query.filter_by(token_hash=_hash(token)).first()

    @app.route("/app/renovar", methods=["POST"])
    def app_login_renew():
        row = _token_row(request.get_json(silent=True))
        if not row or row.expires_at < datetime.utcnow():
            return _err("Sesión vencida, entra de nuevo", 401)
        user_row = db.session.get(User, int(row.user_id))
        if not user_row:
            return _err("Cuenta no encontrada", 401)
        return _no_store(jsonify({"ok": True, "user": _set_session(user_row)}))

    @app.route("/app/salir", methods=["POST"])
    def app_login_logout():
        row = _token_row(request.get_json(silent=True))
        if row:
            db.session.delete(row)
            db.session.commit()
        session.pop("user", None)
        return jsonify({"ok": True})

    # ------------------------------------------------------- personas en la app
    class AppPresence(db.Model):
        """Último latido de cada teléfono con la app abierta."""
        __tablename__ = "app_presence"
        id = db.Column(db.Integer, primary_key=True)
        device_hash = db.Column(db.String(64), unique=True, nullable=False)
        ip = db.Column(db.String(64), default="", index=True)
        last_seen = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    with app.app_context():
        try:
            AppPresence.__table__.create(db.engine, checkfirst=True)
        except Exception:
            pass

    client_ip = store.get("_gift_client_ip") or (lambda: request.remote_addr or "")

    @app.route("/app/presencia", methods=["POST"])
    def app_presence_ping():
        """La app lo llama cada ~30 s mientras está en pantalla. Devuelve cuántos
        teléfonos distintos dieron señal en la última ventana."""
        device = str((request.get_json(silent=True) or {}).get("device") or "").strip()
        if not _DEVICE_RE.match(device):
            return _err("Solicitud inválida")
        now = datetime.utcnow()
        since = now - timedelta(seconds=PRESENCE_WINDOW_SECONDS)
        dev_hash = _hash(device)
        ip = str(client_ip() or "")[:64]
        try:
            updated = AppPresence.query.filter_by(device_hash=dev_hash).update(
                {AppPresence.last_seen: now, AppPresence.ip: ip}, synchronize_session=False)
            if not updated:
                # Tope por conexión: un mismo origen no puede inflar el contador.
                same_ip = AppPresence.query.filter(AppPresence.ip == ip, AppPresence.last_seen >= since).count()
                if same_ip < PRESENCE_MAX_PER_IP:
                    db.session.add(AppPresence(device_hash=dev_hash, ip=ip, last_seen=now))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()  # dos latidos a la vez del mismo teléfono
        except Exception:
            db.session.rollback()
        try:
            if secrets.randbelow(50) == 0:
                AppPresence.query.filter(AppPresence.last_seen < now - timedelta(days=1)).delete(synchronize_session=False)
                db.session.commit()
        except Exception:
            db.session.rollback()
        try:
            online = AppPresence.query.filter(AppPresence.last_seen >= since).count()
        except Exception:
            db.session.rollback()
            online = 0
        return _no_store(jsonify({"ok": True, "online": max(int(online), 1)}))

    # ------------------------------------------------------- ranking de compradores
    RANKING_DAYS = 7          # las órdenes se archivan a los ~7 días: ranking semanal
    RANKING_TOP = 10
    RANKING_CACHE_SECONDS = 300
    _ranking_cache = {"at": None, "rows": []}

    def _ranking_mask(text):
        raw = str(text or "").strip()
        if "@" in raw:
            raw = raw.split("@")[0].strip()
        return f"{raw[:2]}***" if raw else "an***"

    def _ranking_rows():
        now = datetime.utcnow()
        cached_at = _ranking_cache["at"]
        if cached_at and (now - cached_at).total_seconds() < RANKING_CACHE_SECONDS:
            return _ranking_cache["rows"]
        Order = store["Order"]
        cnt = db.func.count(Order.id)
        rows = (db.session.query(Order.user_id, cnt)
                .filter(Order.user_id.isnot(None),
                        Order.status.in_(("approved", "delivered")),
                        Order.created_at >= now - timedelta(days=RANKING_DAYS))
                .group_by(Order.user_id)
                .order_by(cnt.desc(), db.func.max(Order.id).asc())
                .all())
        ids = [int(uid) for uid, _ in rows[:RANKING_TOP]]
        names = {u.id: (u.name or u.email or "") for u in User.query.filter(User.id.in_(ids)).all()} if ids else {}
        out = [{"user_id": int(uid), "count": int(n)} for uid, n in rows]
        for r in out[:RANKING_TOP]:
            r["name"] = _ranking_mask(names.get(r["user_id"], ""))
        _ranking_cache["at"], _ranking_cache["rows"] = now, out
        return out

    @app.route("/app/ranking", methods=["GET"])
    def app_buyers_ranking():
        """Top de compradores de la semana (compras aprobadas/entregadas).
        Nombres censurados; con sesión de cliente incluye su propio puesto."""
        try:
            rows = _ranking_rows()
        except Exception:
            db.session.rollback()
            rows = []
        top = [{"pos": i + 1, "name": r["name"], "count": r["count"]}
               for i, r in enumerate(rows[:RANKING_TOP])]
        me = None
        u = session.get("user") or {}
        if u.get("role") == "user" and u.get("user_id"):
            for i, r in enumerate(rows):
                if r["user_id"] == int(u["user_id"]):
                    me = {"pos": i + 1, "count": r["count"]}
                    break
        resp = jsonify({"ok": True, "days": RANKING_DAYS, "top": top, "me": me})
        resp.headers["Cache-Control"] = "private, max-age=60"
        return resp

    # ------------------------------------------------------- borrar cuenta (Play Store)
    @app.route("/app/borrar-cuenta", methods=["POST"])
    def app_delete_account():
        """Borra la cuenta del cliente con sesión. Se anonimiza la fila (nombre, correo,
        teléfono, contraseña, Google, puntos) y se cierran sus sesiones de la app.
        Los pedidos se conservan sin cambios como registro de ventas (obligación contable).
        Solo JSON (evita envíos de formularios desde otros sitios) y con confirmación escrita."""
        if not request.is_json:
            return _err("Solicitud inválida")
        data = request.get_json(silent=True) or {}
        if str(data.get("confirm") or "").strip().upper() != "BORRAR":
            return _err("Escribe BORRAR para confirmar")
        user_row = _session_customer()
        if not user_row:
            return _err("Inicia sesión para borrar tu cuenta", 401)
        uid = int(user_row.id)
        try:
            user_row.name = ""
            user_row.email = f"borrada-{uid}-{secrets.token_hex(6)}@cuenta-borrada.invalid"
            user_row.phone = ""
            user_row.password_hash = generate_password_hash(secrets.token_urlsafe(48))  # contraseña imposible de adivinar
            user_row.google_sub = ""
            if hasattr(user_row, "pm_bank"):
                user_row.pm_bank = ""
            if hasattr(user_row, "points"):
                user_row.points = 0
            AppLoginToken.query.filter_by(user_id=uid).delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            db.session.rollback()
            return _err("No se pudo borrar la cuenta ahora. Intenta de nuevo o escríbenos.", 500)
        session.pop("user", None)
        return _no_store(jsonify({"ok": True}))

    @app.route("/borrar-cuenta", methods=["GET"])
    def delete_account_page():
        """Página pública para pedir el borrado (requisito de Google Play)."""
        user_row = _session_customer()
        return _no_store(app.make_response(render_template("borrar_cuenta.html", user_row=user_row)))

    @app.route("/privacidad", methods=["GET"])
    def privacy_page():
        return render_template("privacidad.html")

    @app.route("/terminos", methods=["GET"])
    def store_terms_page():
        return render_template("terminos.html")

    @app.route("/cookies", methods=["GET"])
    def cookies_page():
        return render_template("cookies.html")

    @app.route("/bases", methods=["GET"])
    def minigames_rules_page():
        """Bases de los minijuegos y sorteos (gratuitos, premios de regalo)."""
        return render_template("bases.html")

    return {"challenge_for": challenge_for}
