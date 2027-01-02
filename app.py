import os
import mimetypes
import json
import re
import time
import zlib
import sqlite3
import urllib.request
import urllib.error
import urllib.parse
import html as _html
import hashlib
import hmac as _hmac_module
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone
from flask import Flask, render_template, request, jsonify, redirect, url_for, session, send_from_directory, current_app, Response, make_response
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
import smtplib
import threading
import uuid
from email.utils import formatdate, make_msgid
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import secrets
import requests as _requests_lib
import google.generativeai as genai
from google.api_core import exceptions as google_api_exceptions
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

# Create Flask app
app = Flask(__name__, instance_relative_config=True)
load_dotenv()

# Deploy version — se actualiza automáticamente al hacer git pull (usa el timestamp del .git/HEAD)
import subprocess, pathlib
_DEPLOY_VERSION = None
def _get_deploy_version():
    global _DEPLOY_VERSION
    if _DEPLOY_VERSION is not None:
        return _DEPLOY_VERSION
    try:
        # Deploys sin git (copia de archivos): el deploy escribe el commit en .deploy_version
        version_file = pathlib.Path(app.root_path) / ".deploy_version"
        if version_file.exists():
            _DEPLOY_VERSION = version_file.read_text().strip()[:12] or "0"
            return _DEPLOY_VERSION
        head = pathlib.Path(app.root_path) / ".git" / "HEAD"
        if head.exists():
            ref = head.read_text().strip()
            if ref.startswith("ref: "):
                ref_path = pathlib.Path(app.root_path) / ".git" / ref[5:]
                if ref_path.exists():
                    _DEPLOY_VERSION = ref_path.read_text().strip()[:12]
                    return _DEPLOY_VERSION
        _DEPLOY_VERSION = str(int(head.stat().st_mtime))
    except Exception:
        _DEPLOY_VERSION = "0"
    return _DEPLOY_VERSION
DEPLOY_VERSION = _get_deploy_version()

# Configure Venezuela timezone (GMT-4)
VE_TIMEZONE = timezone(timedelta(hours=-4))

# ... (rest of the code remains the same)
def now_ve():
    """Return current datetime in Venezuela timezone (GMT-4)"""
    return datetime.now(VE_TIMEZONE)

MINIGAME_TIER_THRESHOLDS = ((1, 60), (2, 120), (3, 300))
MINIGAME_CYCLE_SIZE = 300
MINIGAME_GLOBAL_COUNT_KEY = "minigame_global_order_count"
MINIGAME_CYCLE_PROGRESS_KEY = "minigame_cycle_progress"
MINIGAME_PENDING_TIERS_KEY = "minigame_pending_tiers"
MINIGAME_STATE_KEY = "minigame"
# Make now_ve available in all templates
@app.context_processor
def inject_now_ve():
    return dict(now_ve=now_ve)

# Ensure instance folder exists for local SQLite default
os.makedirs(app.instance_path, exist_ok=True)

# Basic configuration with DATABASE_URL (Postgres) or persistent Disk (SQLite)
DB_URL = os.environ.get("DATABASE_URL", "").strip()
if DB_URL:
    # Normalize scheme for SQLAlchemy/psycopg (v3)
    if DB_URL.startswith("postgres://"):
        DB_URL = DB_URL.replace("postgres://", "postgresql+psycopg://", 1)
    elif DB_URL.startswith("postgresql://") and "+" not in DB_URL.split("://", 1)[0]:
        DB_URL = DB_URL.replace("postgresql://", "postgresql+psycopg://", 1)
    elif "postgresql+psycopg2://" in DB_URL:
        DB_URL = DB_URL.replace("postgresql+psycopg2://", "postgresql+psycopg://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = DB_URL
else:
    SQLITE_PATH = os.environ.get("SQLITE_PATH", "").strip()
    if SQLITE_PATH:
        try:
            os.makedirs(os.path.dirname(SQLITE_PATH), exist_ok=True)
        except Exception:
            pass
        app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{SQLITE_PATH}"
    else:
        app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(app.instance_path, "inefablestore.sqlite")

app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-key")
# Session lifetime: keep login active for 3 hours
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=3)

@app.before_request
def _make_session_permanent():
    # Marcar la sesión la da por modificada y Flask manda Set-Cookie; en imágenes
    # y estáticos eso impedía que Cloudflare los cacheara (BYPASS).
    path = request.path or ""
    upload_prefix = (app.config.get("UPLOAD_URL_PREFIX") or "/uploads").rstrip("/") + "/"
    if path.startswith(("/static/", "/uploads/", "/favicon.ico")) or path.startswith(upload_prefix):
        return
    try:
        session.permanent = True
    except Exception:
        pass


# ─── Modo mantenimiento ──────────────────────────────────────────────────────
# Se prende y apaga con el botón del panel (/admin/maintenance). Con él puesto
# el público ve maintenance.html (503); el panel, su login, los estáticos, las
# imágenes subidas y los webhooks de pago/Revendedores siguen andando, y el
# admin logueado puede recorrer la tienda para revisarla antes de abrirla.
MAINTENANCE_CFG_KEY = "maintenance_mode"
MAINTENANCE_ALLOWED_PREFIXES = (
    "/admin", "/auth/login", "/auth/logout", "/auth/session",
    "/static/", "/uploads/", "/favicon.ico",
    "/webhook-ubii", "/webhook-binance-pay", "/api/v1/webhook-status",
    "/webhook-bdv", "/contador",
)
# Cache corto por worker: sin esto cada request pegaría una consulta a la base
# (que está en el servidor A, por túnel). El worker que cambia el valor lo
# actualiza al instante; los demás lo ven en unos segundos.
_MAINTENANCE_CACHE_TTL = 5.0
_maintenance_cache = {"value": False, "at": 0.0}


def _maintenance_enabled(force: bool = False) -> bool:
    now = time.monotonic()
    if not force and now - _maintenance_cache["at"] < _MAINTENANCE_CACHE_TTL:
        return _maintenance_cache["value"]
    try:
        value = (get_config_value(MAINTENANCE_CFG_KEY, "0") or "0").strip() == "1"
    except Exception:
        # Si la base no responde, mejor seguir con el último valor conocido
        # que tumbar la tienda o abrirla por error.
        db.session.rollback()
        value = _maintenance_cache["value"]
    _maintenance_cache.update(value=value, at=now)
    return value


@app.before_request
def _maintenance_gate():
    path = request.path or "/"
    upload_prefix = (app.config.get("UPLOAD_URL_PREFIX") or "/uploads").rstrip("/") + "/"
    if path.startswith(MAINTENANCE_ALLOWED_PREFIXES) or path.startswith(upload_prefix):
        return None
    if not _maintenance_enabled():
        return None
    user = session.get("user") or {}
    if user.get("role") == "admin":
        return None
    message = "La tienda está en mantenimiento. Vuelve a intentarlo en unos minutos."
    wants_html = request.method == "GET" and "text/html" in (request.headers.get("Accept") or "")
    if not wants_html:
        return jsonify({"ok": False, "error": message, "maintenance": True}), 503
    site_name = get_config_value("site_name", "InefableStore")
    response = make_response(render_template("maintenance.html", site_name=site_name), 503)
    response.headers["Retry-After"] = "300"
    return response


@app.after_request
def _disable_admin_cache(response):
    try:
        req_path = (request.path or "").strip()
        if req_path == "/admin" or req_path.endswith("/admin") or req_path == "/static/js/admin.js":
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif req_path.startswith("/static/") and request.args.get("v") and response.status_code == 200:
            # static_url() agrega ?v=<deploy>: cada deploy cambia la URL, así que
            # el archivo versionado se puede cachear sin miedo a servir uno viejo.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    except Exception:
        pass
    return response

DEFAULT_UPLOAD = os.path.join(app.root_path, "static", "uploads")
app.config["UPLOAD_FOLDER"] = os.environ.get("UPLOAD_FOLDER", DEFAULT_UPLOAD)
# Public URL prefix that points to where images are served from.
# If using persistent Disk (outside static), set UPLOAD_URL_PREFIX=/uploads and UPLOAD_FOLDER to the mounted path.
app.config["UPLOAD_URL_PREFIX"] = os.environ.get("UPLOAD_URL_PREFIX", "/static/uploads")
try:
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
except Exception:
    pass
app.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024  # 60MB (permite subir el video de fondo)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # Disable static caching in debug
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
VIDEO_ALLOWED_EXTENSIONS = {"mp4", "webm", "m4v", "mov"}
BG_VIDEO_MAX_BYTES = 50 * 1024 * 1024  # 50MB máximo para el video de fondo
FAVICON_FILENAME = "561553627_18409264204136226_1099017029378111495_n.ico"
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@inefablestore.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "123456")
# Usuario del contador: solo puede ver y descargar el libro de ventas (/contador).
CONTADOR_EMAIL = (os.environ.get("CONTADOR_EMAIL") or "").strip()
CONTADOR_PASSWORD = os.environ.get("CONTADOR_PASSWORD") or ""
# Login con Google vía Firebase Authentication. Son los datos públicos de la
# "app web" del proyecto Firebase; sin ellos el botón de Google no aparece.
FIREBASE_API_KEY = (os.environ.get("FIREBASE_API_KEY") or "").strip()
FIREBASE_AUTH_DOMAIN = (os.environ.get("FIREBASE_AUTH_DOMAIN") or "").strip()
FIREBASE_PROJECT_ID = (os.environ.get("FIREBASE_PROJECT_ID") or "").strip()
FIREBASE_APP_ID = (os.environ.get("FIREBASE_APP_ID") or "").strip()


def _google_login_enabled() -> bool:
    return bool(FIREBASE_API_KEY and FIREBASE_AUTH_DOMAIN and FIREBASE_PROJECT_ID)


def _firebase_web_config() -> dict:
    if not _google_login_enabled():
        return {}
    cfg = {"apiKey": FIREBASE_API_KEY, "authDomain": FIREBASE_AUTH_DOMAIN, "projectId": FIREBASE_PROJECT_ID}
    if FIREBASE_APP_ID:
        cfg["appId"] = FIREBASE_APP_ID
    return cfg


def _login_required_to_buy() -> bool:
    return (get_config_value("require_login_to_buy", "1") or "1") == "1"


def _safe_next_path(raw) -> str:
    """Solo rutas internas (evita redirecciones a otros sitios)."""
    value = str(raw or "").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    return value[:500]
# Email settings (use app password)
MAIL_USER = os.environ.get("MAIL_USER", "")
MAIL_APP_PASSWORD = os.environ.get("MAIL_APP_PASSWORD", "")
MAIL_SMTP_HOST = os.environ.get("MAIL_SMTP_HOST", "smtp.gmail.com")
MAIL_SMTP_PORT = int(os.environ.get("MAIL_SMTP_PORT", "587"))
ADMIN_NOTIFY_EMAIL = os.environ.get("ADMIN_NOTIFY_EMAIL", "")  # default destination for new order alerts
ADMIN_MANUAL_APPROVE_PIN = os.environ.get("ADMIN_MANUAL_APPROVE_PIN", "8812")  # PIN requerido para aprobar una orden manualmente (sin verificación de Pabilo)

# ── Binance Pay Auto-Verification ──
BINANCE_API_KEY = os.environ.get("BINANCE_API_KEY", "").strip()
BINANCE_API_SECRET = os.environ.get("BINANCE_API_SECRET", "").strip()
BINANCE_PROXY = os.environ.get("BINANCE_PROXY", "").strip()
BINANCE_REQUEST_TIMEOUT = float(os.environ.get("BINANCE_REQUEST_TIMEOUT_SECONDS", "4"))
BINANCE_TOTAL_TIMEOUT = float(os.environ.get("BINANCE_TOTAL_TIMEOUT_SECONDS", "8"))
# ── Binance Pay Merchant (checkout directo) ──
BINANCE_PAY_API_KEY = os.environ.get("BINANCE_PAY_API_KEY", "").strip()
BINANCE_PAY_SECRET_KEY = os.environ.get("BINANCE_PAY_SECRET_KEY", "").strip()
BINANCE_PAY_BASE_URL = (os.environ.get("BINANCE_PAY_BASE_URL", "https://bpay.binanceapi.com") or "https://bpay.binanceapi.com").strip().rstrip("/")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
GENAI_API_KEY = (
    os.environ.get("GENAI_API_KEY", "")
    or os.environ.get("GEMINI_API_KEY", "")
    or os.environ.get("GOOGLE_API_KEY", "")
).strip()
GENAI_MODEL_NAME = (os.environ.get("GENAI_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash").strip()
_GENAI_MODEL = None
_GENAI_MODEL_READY = False
_CAPTURE_REFERENCE_CACHE = {}
_CAPTURE_REFERENCE_CACHE_LOCK = threading.Lock()
_GENAI_COOLDOWN_UNTIL = 0.0
_GENAI_COOLDOWN_REASON = ""
_CAPTURE_REFERENCE_CACHE_TTL_SECONDS = max(int(os.environ.get("CAPTURE_REFERENCE_CACHE_TTL_SECONDS", "43200") or 43200), 60)
_GENAI_RETRY_COOLDOWN_SECONDS = max(int(os.environ.get("GENAI_RETRY_COOLDOWN_SECONDS", "90") or 90), 15)

db = SQLAlchemy(app)

_PLAYER_SCRAPE_CACHE = {}
_PLAYER_LOOKUP_INFLIGHT = {}
_PLAYER_LOOKUP_LOCK = threading.Lock()
_FFMANIA_TIMEOUT = (
    float(os.environ.get("FFMANIA_CONNECT_TIMEOUT_SECONDS", "2.5")),
    float(os.environ.get("FFMANIA_READ_TIMEOUT_SECONDS", "3.5")),
)
_FFMANIA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8,pt-BR;q=0.7",
    "Cache-Control": "no-cache",
}
_FFMANIA_SESSION = _requests_lib.Session()
try:
    _ffmania_adapter = _requests_lib.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=20, max_retries=0)
    _FFMANIA_SESSION.mount("https://", _ffmania_adapter)
    _FFMANIA_SESSION.mount("http://", _ffmania_adapter)
except Exception:
    pass


def _player_cache_get(key: str):
    try:
        ent = _PLAYER_SCRAPE_CACHE.get(key)
        if not ent:
            return None
        exp = float(ent.get("exp") or 0)
        if exp and time.time() > exp:
            _PLAYER_SCRAPE_CACHE.pop(key, None)
            return None
        return ent.get("val")
    except Exception:
        return None


def _player_cache_set(key: str, val, ttl_seconds: int = 600):
    try:
        _PLAYER_SCRAPE_CACHE[key] = {"val": val, "exp": time.time() + int(ttl_seconds or 0)}
    except Exception:
        pass


def _player_lookup_singleflight(key: str, loader, wait_timeout: float = 6.5):
    created = False
    with _PLAYER_LOOKUP_LOCK:
        state = _PLAYER_LOOKUP_INFLIGHT.get(key)
        if not state:
            state = {"event": threading.Event(), "result": None, "error": None}
            _PLAYER_LOOKUP_INFLIGHT[key] = state
            created = True
    if created:
        try:
            state["result"] = loader()
            return state["result"]
        except Exception as exc:
            state["error"] = exc
            raise
        finally:
            state["event"].set()
            with _PLAYER_LOOKUP_LOCK:
                _PLAYER_LOOKUP_INFLIGHT.pop(key, None)
    state["event"].wait(wait_timeout)
    if state.get("error"):
        raise state["error"]
    return state.get("result")


def _extract_ffmania_nick(raw_html: str) -> str:
    if not raw_html:
        return ""
    direct_patterns = [
        r'"nick"\s*:\s*"([^"\\]+(?:\\.[^"\\]*)*)"',
        r'"nickname"\s*:\s*"([^"\\]+(?:\\.[^"\\]*)*)"',
        r'class="nome"[^>]*>\s*([^<]+?)\s*</',
        # Rediseño FFMania ~2026-08: el nick también aparece en <h1>/<title>
        r'(?i)<h1[^>]*>\s*Perfil\s+d[eo]l?\s+J[ou]gador\s+(.+?)\s+[ne][nm]\s+Free\s+Fire\s*</h1>',
        r'(?i)<title>\s*(.+?)\s*\(ID\s*\d+\)',
        r'<strong>[^<]*(?:Nombre|Nome|Nick)\s*:?\s*</strong>\s*([^<]+?)\s*</',
        r'(?is)<[^>]*>\s*(?:Nombre|Nome|Nick)\s*:?\s*</[^>]*>\s*<[^>]*>\s*([^<]+?)\s*</',
        r'(?im)\b(?:Nombre|Nome|Nick)\s*:\s*([^\n<]+)',
    ]
    for pat in direct_patterns:
        m = re.search(pat, raw_html, flags=re.IGNORECASE)
        if m:
            nick = (m.group(1) or "").replace('\\/', '/').replace('\\"', '"')
            nick = _html.unescape(nick)
            nick = re.sub(r"\s+", " ", nick).strip()
            # Placeholder de página sin datos: "ID 123456" no es un nick real
            if nick and re.fullmatch(r"(?i)ID\s*\d+", nick):
                continue
            if nick:
                return nick

    txt = raw_html
    txt = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", txt)
    txt = re.sub(r"(?i)<br\s*/?>", "\n", txt)
    txt = re.sub(r"(?i)</(p|div|tr|li|h1|h2|h3|table|section|article|span)>", "\n", txt)
    txt = re.sub(r"(?is)<[^>]+>", " ", txt)
    txt = _html.unescape(txt)
    txt = re.sub(r"[\t\r]+", " ", txt)
    txt = re.sub(r"[ ]{2,}", " ", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)

    fallback_patterns = [
        r"(?im)^\s*Nombre\s*:\s*(.+?)\s*$",
        r"(?im)^\s*Nome\s*:\s*(.+?)\s*$",
        r"(?im)^\s*Nick\s*:\s*(.+?)\s*$",
    ]
    for pat in fallback_patterns:
        m = re.search(pat, txt, flags=re.IGNORECASE)
        if m:
            nick = re.sub(r"\s+", " ", (m.group(1) or "")).strip()
            if nick:
                return nick
    return ""


def _ffmania_check_id(uid: str):
    """Endpoint JSON de FFMania (flujo vigente desde ~2026-08).

    El patrón viejo /cuenta/{uid}.html ya no hace lookup en vivo: solo
    responde para perfiles que FFMania tiene cacheados; IDs nuevos dan 404.
    Devuelve (found, nick):
      - (True, nick)  → jugador encontrado
      - (False, "")   → la API confirmó que el ID no existe
      - (None, "")    → el endpoint falló; usar el fallback HTML /cuenta/
    """
    try:
        resp = _FFMANIA_SESSION.post(
            "https://www.freefiremania.com.br/paginas/perfil-free-fire-check-id.php",
            data={"id": uid},
            headers={
                **_FFMANIA_HEADERS,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://www.freefiremania.com.br",
                "Referer": "https://www.freefiremania.com.br/perfil-free-fire-id.html",
            },
            timeout=(_FFMANIA_TIMEOUT[0], max(_FFMANIA_TIMEOUT[1], 6.0)),
        )
        if resp.status_code != 200:
            return None, ""
        data = resp.json()
        if not data.get("success"):
            return None, ""
        if not data.get("found"):
            return False, ""
        nick = re.sub(r"\s+", " ", str((data.get("player") or {}).get("nickname") or "")).strip()
        if nick:
            return True, nick
        return None, ""
    except Exception:
        return None, ""


def _scrape_ffmania_nick(uid: str) -> str:
    """Prueba primero el scraping HTML de /cuenta/{uid}.html: no dispara el
    bloqueo por captcha que a veces cae sobre el endpoint JSON (visto
    2026-08-24, probablemente por el volumen acumulado de las webs que
    comparten la IP del VPS -- perfil-free-fire-check-id.php empezó a
    responder 422 {"error":"captcha_required"} para toda consulta) y ya
    cubre la gran mayoría de los casos reales: casi todo jugador que
    alguien va a verificar ya tiene su perfil cacheado en FFMania de una
    consulta anterior de cualquiera, no solo nuestra.

    Si el HTML no lo tiene (ID nuevo o muy poco consultado, /cuenta/ da
    404), se intenta el endpoint JSON como último recurso -- es el único
    camino con lookup en vivo, aunque en ese momento puede estar bloqueado
    por el mismo captcha."""
    url = f"https://www.freefiremania.com.br/cuenta/{uid}.html"
    try:
        resp = _FFMANIA_SESSION.get(url, headers=_FFMANIA_HEADERS, timeout=_FFMANIA_TIMEOUT)
        resp.raise_for_status()
        nick = _extract_ffmania_nick(resp.text or "")
        if nick:
            return nick
    except Exception:
        pass  # 404 (ID nuevo, sin cachear), timeout, lo que sea: se prueba el fallback JSON antes de rendirse

    found, nick = _ffmania_check_id(uid)
    if found is True:
        return nick
    return ""


# Timeout de lectura del verify-name de Revendedores: el primer lookup de un ID
# pasa por el bot con Playwright (~15-45s); los repetidos salen del cache de
# Revendedores (7 días) en <1s.
_VERIFY_NAME_TIMEOUT_S = float(os.environ.get("REVENDEDORES_VERIFY_NAME_TIMEOUT_SECONDS", "75"))


def _revendedores_verify_name_nick(uid: str) -> str:
    """Consulta el nick de Free Fire vía la API de Revendedores
    (POST /api/v1/freefire-id/verify-name, add-on 'API Verif. ID').

    Reemplaza el scraping de FFMania: la fuente ahora es la verificación real
    contra Hype a través de Revendedores, sin depender del índice/captcha de
    freefiremania.com.br. Devuelve "" si el ID no existe según Hype; lanza
    excepción si el servicio no está disponible (para responder 502 sin
    cachear un negativo falso).
    """
    base_url = (os.environ.get("REVENDEDORES_BASE_URL") or os.environ.get("WEBB_URL") or "").strip().rstrip("/")
    api_key = (os.environ.get("REVENDEDORES_API_KEY") or os.environ.get("WEBB_API_KEY") or "").strip()
    if not base_url or not api_key:
        raise RuntimeError("REVENDEDORES_BASE_URL/REVENDEDORES_API_KEY no configurados")

    resp = _requests_lib.post(
        f"{base_url}/api/v1/freefire-id/verify-name",
        json={"player_id": str(uid).strip()},
        headers={"X-API-Key": api_key, "Content-Type": "application/json"},
        timeout=(5, _VERIFY_NAME_TIMEOUT_S),
    )
    if resp.status_code == 404:
        return ""  # Hype confirmó que el ID no existe
    if resp.status_code == 200:
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if data.get("ok"):
            return str(data.get("player_name") or "").strip()
        return ""
    # 403 (add-on apagado), 429 (rate limit), 5xx (bot caído): servicio no
    # disponible — que el caller responda 502 sin cachear negativo.
    raise RuntimeError(f"verify-name HTTP {resp.status_code}: {(resp.text or '')[:200]}")


# ==============================
# Verificación de ID por Revendedores (por juego, desde el admin)
# ==============================
# Config 'rev_verify_games' = JSON {"<id juego tienda>": "freefire|bloodstrike|mobilelegends"}.
# Tiene prioridad sobre Smile.One y sobre la config legada (active_login_game_id, bs/ml_package_id).
REV_VERIFY_GAMES = {
    "freefire": {"label": "Free Fire", "requires_zone": False},
    "bloodstrike": {"label": "Blood Strike", "requires_zone": False},
    "mobilelegends": {"label": "Mobile Legends", "requires_zone": True},
}


def _rev_verify_map() -> dict:
    try:
        raw = json.loads(get_config_value("rev_verify_games", "") or "{}")
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if v in REV_VERIFY_GAMES}


def _rev_verify_game_for(gid) -> str:
    """Tipo de juego de Revendedores con el que se verifica este juego de la tienda, o \"\"."""
    try:
        return _rev_verify_map().get(str(int(gid)), "")
    except (TypeError, ValueError):
        return ""


def _rev_verify_cache_key(game: str, uid: str, zid: str = "") -> str:
    if game == "freefire":
        return f"ffid_verify:{uid}"  # misma caché que el verificador legado de Free Fire
    key = f"revv_{game}:{uid}"
    if REV_VERIFY_GAMES[game]["requires_zone"]:
        key += f":{zid}"
    return key


def _revendedores_verify_name_game(game: str, uid: str, zid: str = "") -> str:
    """POST /api/v1/verify-name de Revendedores (multi-juego). Misma semántica que
    _revendedores_verify_name_nick: \"\" si el ID no existe, excepción si el servicio falla."""
    base_url = (os.environ.get("REVENDEDORES_BASE_URL") or os.environ.get("WEBB_URL") or "").strip().rstrip("/")
    api_key = (os.environ.get("REVENDEDORES_API_KEY") or os.environ.get("WEBB_API_KEY") or "").strip()
    if not base_url or not api_key:
        raise RuntimeError("REVENDEDORES_BASE_URL/REVENDEDORES_API_KEY no configurados")
    body = {"game": game, "player_id": str(uid).strip()}
    if zid:
        body["player_id2"] = str(zid).strip()
    resp = _requests_lib.post(
        f"{base_url}/api/v1/verify-name",
        json=body,
        headers={"X-API-Key": api_key, "Content-Type": "application/json"},
        timeout=(5, _VERIFY_NAME_TIMEOUT_S),
    )
    if resp.status_code == 404:
        return ""
    if resp.status_code == 200:
        try:
            data = resp.json()
        except ValueError:
            data = {}
        return str(data.get("player_name") or "").strip() if data.get("ok") else ""
    raise RuntimeError(f"verify-name HTTP {resp.status_code}: {(resp.text or '')[:200]}")


def _rev_verify_lookup(game: str, uid: str, zid: str = ""):
    """Devuelve (payload, status) con la forma de /store/verify-player."""
    uid = (uid or "").strip()
    zid = (zid or "").strip()
    needs_zone = REV_VERIFY_GAMES[game]["requires_zone"]
    if not uid or not uid.isdigit():
        return {"ok": False, "error": "ID invalido"}, 400
    if needs_zone and (not zid or not zid.isdigit()):
        return {"ok": False, "error": "Zona ID requerida", "requires_zone": True}, 422
    if not needs_zone:
        zid = ""
    cache_key = _rev_verify_cache_key(game, uid, zid)
    extra = {"zid": zid} if needs_zone else {}
    cached = _player_cache_get(cache_key)
    if cached:
        return {"ok": True, "uid": uid, "nick": cached, "cached": True, **extra}, 200
    try:
        nick = _player_lookup_singleflight(
            cache_key,
            lambda: _revendedores_verify_name_game(game, uid, zid),
            wait_timeout=_VERIFY_NAME_TIMEOUT_S + 10,
        )
    except Exception:
        return {"ok": False, "error": "No se pudo verificar el ID"}, 502
    if not nick:
        _player_cache_set(cache_key, nick, ttl_seconds=45)
        return {"ok": False, "error": "ID no encontrado"}, 404
    _player_cache_set(cache_key, nick, ttl_seconds=600)
    return {"ok": True, "uid": uid, "nick": nick, "cached": False, **extra}, 200


def _smileone_is_valid_username(value: str) -> bool:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return False
    lower = text.lower()
    invalid_fragments = [
        "id inválido",
        "id invalido",
        "user id",
        "não existe",
        "nao existe",
        "not found",
        "network",
        "conexión de la red",
        "conexao de rede",
        "inténtalo de nuevo",
        "tente novamente",
        "try again",
        "problem with the network",
        "erro",
        "error",
        "inválido",
        "invalido",
    ]
    return not any(fragment in lower for fragment in invalid_fragments)


def _smileone_extract_username(resp_json: dict) -> str:
    candidates = [
        (resp_json.get("data") or {}).get("username"),
        (resp_json.get("data") or {}).get("nickname"),
        (resp_json.get("data") or {}).get("name"),
        resp_json.get("username"),
        resp_json.get("nickname"),
        resp_json.get("name"),
    ]
    for candidate in candidates:
        text = re.sub(r"\s+", " ", str(candidate or "")).strip()
        if _smileone_is_valid_username(text):
            return text
    info_text = re.sub(r"\s+", " ", str(resp_json.get("info") or "")).strip()
    if _smileone_is_valid_username(info_text):
        return info_text
    return ""


def _scrape_smileone_bloodstrike_nick(role_id: str) -> str:
    """Consulta la API interna de Smile.One Brasil para obtener el nickname de Blood Strike."""
    try:
        sess = _requests_lib.Session()
        sess.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        })
        # Step 1: GET the Blood Strike page to obtain session cookies + CSRF token
        page_url = "https://www.smile.one/br/merchant/game/bloodstrike?source=other"
        page = sess.get(page_url, timeout=8)
        print(f"[BS] page status={page.status_code} cookies={dict(sess.cookies)}")
        # Extract CSRF token from _csrf cookie (Yii2 PHP serialized format)
        # Cookie value: "...%3Bs%3A32%3A%220ze4k_...%22%7D" -> extract the 32-char token
        csrf = ""
        raw_csrf_cookie = sess.cookies.get("_csrf", "")
        try:
            import urllib.parse as _urlparse
            decoded = _urlparse.unquote(raw_csrf_cookie)
            # PHP serialized: i:1;s:32:"TOKEN_HERE";}
            m = re.search(r'i:1;s:\d+:"([^"]+)"', decoded)
            if m:
                csrf = m.group(1)
        except Exception:
            pass
        # Fallback: search in HTML
        if not csrf:
            for pat in [r'name="_csrf"\s+value="([^"]+)"', r'"csrf"\s*:\s*"([^"]+)"']:
                m = re.search(pat, page.text)
                if m:
                    csrf = m.group(1)
                    break
        print(f"[BS] csrf={csrf!r}")
        # Step 2: POST checkrole with session cookies + CSRF header
        post_headers = {
            "Referer": page_url,
            "Origin": "https://www.smile.one",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        }
        if csrf:
            post_headers["X-CSRF-Token"] = csrf
        bs_pid = get_config_value("bs_package_id", "") or ""
        bs_sid = get_config_value("bs_server_id", "-1") or "-1"
        post_data = {
            "uid": role_id,
            "sid": bs_sid,
            "pid": bs_pid,
            "product": "bloodstrike",
            "checkrole": "1",
        }
        if csrf:
            post_data["_csrf"] = csrf
        # Try known endpoint variants
        for _endpoint in [
            "https://www.smile.one/br/merchant/game/checkrole?product=bloodstrike",
            "https://www.smile.one/merchant/bloodstrike/checkrole",
            "https://www.smile.one/merchant/checkrole",
        ]:
            resp = sess.post(_endpoint, data=post_data, headers=post_headers, timeout=8)
            print(f"[BS] {_endpoint} -> {resp.status_code} {resp.text[:150]}")
            if resp.status_code == 200:
                break
        if resp.status_code != 200:
            return ""
        try:
            data = resp.json()
        except Exception:
            # Some responses may be plain text
            txt = resp.text.strip()
            if txt.startswith('{"code":'):
                data = json.loads(txt)
            else:
                return ""
        # Extract username from various possible structures
        username = _smileone_extract_username(data)
        if username:
            return username
        # Handle error codes only after checking whether the API still returned a nickname.
        if int(data.get("code") or 0) != 200:
            # 201 = USER ID não existe, 404 = not found, etc.
            print(f"[BS] API error: {data.get('info', '')}")
            return ""
        print(f"[BS] JSON completo: {data}")
        return ""
    except Exception as e:
        print(f"[BS] Error: {e}")
        return ""


def _scrape_smileone_mobilelegends_nick(role_id: str, zone_id: str) -> str:
    """Consulta la API interna de Smile.One para obtener el nickname de Mobile Legends."""
    try:
        sess = _requests_lib.Session()
        sess.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        })
        page_url = "https://www.smile.one/merchant/mobilelegends?source=other"
        page = sess.get(page_url, timeout=8)
        print(f"[ML] page status={page.status_code} cookies={dict(sess.cookies)}")

        csrf = ""
        raw_csrf_cookie = sess.cookies.get("_csrf", "")
        try:
            import urllib.parse as _urlparse
            decoded = _urlparse.unquote(raw_csrf_cookie)
            m = re.search(r'i:1;s:\d+:"([^"]+)"', decoded)
            if m:
                csrf = m.group(1)
        except Exception:
            pass
        if not csrf:
            for pat in [r'name="_csrf"\s+value="([^"]+)"', r'"csrf"\s*:\s*"([^"]+)"']:
                m = re.search(pat, page.text)
                if m:
                    csrf = m.group(1)
                    break
        print(f"[ML] csrf={csrf!r}")

        post_headers = {
            "Referer": page_url,
            "Origin": "https://www.smile.one",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        }
        if csrf:
            post_headers["X-CSRF-Token"] = csrf

        ml_pid = (
            get_config_value("ml_smile_pid", "")
            or get_config_value("ml_package_id", "")
            or ""
        )

        payload_variants = [
            {"user_id": role_id, "zone_id": zone_id},
            {"uid": role_id, "sid": zone_id},
            {"uid": role_id, "zoneid": zone_id},
        ]

        endpoints = [
            "https://www.smile.one/merchant/mobilelegends/checkrole",
            "https://www.smile.one/merchant/checkrole",
        ]

        for endpoint in endpoints:
            for payload in payload_variants:
                # Exact payload matching Smile.One's real checkrole form
                post_data = {
                    "checkrole": "1",
                    "pid": ml_pid,
                    **payload,
                }
                if csrf:
                    post_data["_csrf"] = csrf

                resp = sess.post(endpoint, data=post_data, headers=post_headers, timeout=8)
                print(f"[ML] {endpoint} {payload} -> {resp.status_code} {resp.text[:200]}")
                if resp.status_code != 200:
                    continue

                # Smile.One may return HTML instead of JSON on some responses
                ct = (resp.headers.get("content-type") or "").lower()
                body = resp.text.strip()

                # Try JSON parse
                data_json = None
                try:
                    data_json = resp.json()
                except Exception:
                    if body.startswith("{"):
                        try:
                            data_json = json.loads(body)
                        except Exception:
                            pass

                if data_json is not None:
                    username = _smileone_extract_username(data_json)
                    if username:
                        return username
                    code = int(data_json.get("code") or 0)
                    print(f"[ML] JSON code={code} info={data_json.get('info','')}")
                    # code 200 with username found → already returned above
                    # code != 200 with this payload → try next variant
                    continue

                # Some endpoints return the nickname as plain text or in HTML
                if body and len(body) < 200 and "<" not in body:
                    return body.strip('" \t\r\n')

                print(f"[ML] non-JSON body len={len(body)}")

        return ""
    except Exception as e:
        print(f"[ML] Error: {e}")
        return ""


# ==============================
# Verificación de ID obligatoria en el servidor
# ==============================
def _server_verify_player(gid, uid: str, zid: str = ""):
    """Decide si el juego exige verificar el ID y lo confirma en el servidor.

    Devuelve (estado, nick). estado: "skip" (el juego no tiene verificador), "ok",
    "not_found" (el proveedor dice que el ID no existe) o "error" (no se pudo consultar).
    Usa los mismos verificadores y la misma caché que /store/player/verify*, así que si
    el cliente ya vio su nombre en pantalla, aquí no se vuelve a consultar al proveedor.
    """
    if (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() != "true"):
        return "skip", ""
    try:
        gid_str = str(int(gid))
    except (TypeError, ValueError):
        return "skip", ""
    uid = (uid or "").strip()
    zid = (zid or "").strip()

    so_conn = None
    try:
        so_conn = SmileOneConnection.query.filter_by(store_package_id=int(gid_str), active=True).first()
    except Exception:
        so_conn = None
    ml_id = (get_config_value("ml_package_id", "") or "").strip()
    bs_id = (get_config_value("bs_package_id", "") or "").strip()
    ff_id = (get_config_value("active_login_game_id", "") or "").strip()

    rev_game = _rev_verify_game_for(gid_str)
    if rev_game:
        payload, status = _rev_verify_lookup(rev_game, uid, zid)
        if status == 200:
            return "ok", payload.get("nick", "")
        if status in (400, 404, 422):
            return "not_found", ""
        return "error", ""

    # Mismo orden que static/js/details.js: Smile.One > Mobile Legends > Blood Strike > Free Fire
    if so_conn:
        cache_key = f"so_{so_conn.id}:{uid}" + (f":{zid}" if so_conn.requires_zone else "")
        loader = lambda: _scrape_smileone_generic(so_conn, uid, zid)
    elif ml_id and ml_id == gid_str:
        cache_key = f"ml_smileone:{uid}:{zid}"
        loader = lambda: _scrape_smileone_mobilelegends_nick(uid, zid)
    elif bs_id and bs_id == gid_str:
        cache_key = f"bs_smileone:{uid}"
        loader = lambda: _scrape_smileone_bloodstrike_nick(uid)
    elif ff_id and ff_id == gid_str:
        cache_key = f"ffid_verify:{uid}"
        loader = lambda: _player_lookup_singleflight(
            f"ffid_verify:{uid}",
            lambda: _revendedores_verify_name_nick(uid),
            wait_timeout=_VERIFY_NAME_TIMEOUT_S + 10,
        )
    else:
        return "skip", ""

    if not uid or not uid.isdigit():
        return "not_found", ""
    cached = _player_cache_get(cache_key)
    if cached:
        return "ok", cached
    try:
        nick = loader()
    except Exception:
        return "error", ""
    if not nick:
        return "not_found", ""
    _player_cache_set(cache_key, nick, ttl_seconds=600)
    return "ok", nick


def _verified_player_error(estado: str):
    """Respuesta al cliente cuando la verificación obligatoria no pasa (o None si pasa)."""
    if estado == "not_found":
        return jsonify({"ok": False, "error": "No encontramos ese ID de jugador. Revísalo: solo se puede recargar a un ID verificado."}), 400
    if estado == "error":
        return jsonify({"ok": False, "error": "No pudimos verificar tu ID en este momento. Intenta de nuevo en unos segundos."}), 503
    return None


@app.route("/store/player/verify/bloodstrike")
def store_player_verify_bloodstrike():
    scrape_enabled = (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() == "true")
    if not scrape_enabled:
        return jsonify({"ok": False, "error": "Verificación deshabilitada"}), 403

    uid = (request.args.get("uid") or "").strip()
    gid_raw = (request.args.get("gid") or "").strip()
    if not uid or not uid.isdigit():
        return jsonify({"ok": False, "error": "ID inválido"}), 400

    bs_package_id = (get_config_value("bs_package_id", "") or "").strip()
    if not bs_package_id or bs_package_id != gid_raw:
        return jsonify({"ok": False, "error": "Verificación no disponible para este juego"}), 403

    cache_key = f"bs_smileone:{uid}"
    cached = _player_cache_get(cache_key)
    if cached:
        return jsonify({"ok": True, "uid": uid, "nick": cached, "cached": True})

    nick = _scrape_smileone_bloodstrike_nick(uid)

    if not nick:
        return jsonify({"ok": False, "error": "ID no encontrado"}), 404
    _player_cache_set(cache_key, nick, ttl_seconds=600)
    return jsonify({"ok": True, "uid": uid, "nick": nick, "cached": False})


@app.route("/store/player/verify/mobilelegends")
def store_player_verify_mobilelegends():
    scrape_enabled = (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() == "true")
    if not scrape_enabled:
        return jsonify({"ok": False, "error": "Verificación deshabilitada"}), 403

    uid = (request.args.get("uid") or "").strip()
    zid = (request.args.get("zid") or request.args.get("zone") or "").strip()
    gid_raw = (request.args.get("gid") or "").strip()
    if not uid or not uid.isdigit():
        return jsonify({"ok": False, "error": "ID inválido"}), 400
    if not zid or not zid.isdigit():
        return jsonify({"ok": False, "error": "Zona ID inválida"}), 400

    ml_package_id = (get_config_value("ml_package_id", "") or "").strip()
    if not ml_package_id or ml_package_id != gid_raw:
        return jsonify({"ok": False, "error": "Verificación no disponible para este juego"}), 403

    cache_key = f"ml_smileone:{uid}:{zid}"
    cached = _player_cache_get(cache_key)
    if cached:
        return jsonify({"ok": True, "uid": uid, "zid": zid, "nick": cached, "cached": True})

    nick = _scrape_smileone_mobilelegends_nick(uid, zid)

    if not nick:
        return jsonify({"ok": False, "error": "ID no encontrado"}), 404
    _player_cache_set(cache_key, nick, ttl_seconds=600)
    return jsonify({"ok": True, "uid": uid, "zid": zid, "nick": nick, "cached": False})


# ==============================
# Generic Smile.One verification (dynamic connections)
# ==============================
def _scrape_smileone_generic(conn, uid: str, zid: str = "") -> str:
    """Generic Smile.One checkrole using a SmileOneConnection config."""
    try:
        sess = _requests_lib.Session()
        sess.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        })
        page_url = conn.page_url
        page = sess.get(page_url, timeout=8)
        print(f"[SO:{conn.name}] page status={page.status_code}")

        csrf = ""
        raw_csrf_cookie = sess.cookies.get("_csrf", "")
        try:
            import urllib.parse as _urlparse
            decoded = _urlparse.unquote(raw_csrf_cookie)
            m = re.search(r'i:1;s:\d+:"([^"]+)"', decoded)
            if m:
                csrf = m.group(1)
        except Exception:
            pass
        if not csrf:
            for pat in [r'name="_csrf"\s+value="([^"]+)"', r'"csrf"\s*:\s*"([^"]+)"']:
                m = re.search(pat, page.text)
                if m:
                    csrf = m.group(1)
                    break

        post_headers = {
            "Referer": page_url,
            "Origin": "https://www.smile.one",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        }
        if csrf:
            post_headers["X-CSRF-Token"] = csrf

        slug = (conn.product_slug or "").strip()
        pid = (conn.smile_pid or "").strip()
        sid = (conn.server_id or "-1").strip()

        # Fallback: derivar el slug de la URL si la conexión no lo tiene guardado
        # (versiones viejas del auto-detect descartaban slugs con guiones/números).
        if not slug:
            try:
                slug_part = page_url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
                if slug_part and re.fullmatch(r"[A-Za-z0-9_-]+", slug_part):
                    slug = slug_part
            except Exception:
                pass

        # Build payload variants depending on whether zone is needed
        if conn.requires_zone and zid:
            payload_variants = [
                {"user_id": uid, "zone_id": zid},
                {"uid": uid, "sid": zid},
                {"uid": uid, "zoneid": zid},
            ]
        else:
            payload_variants = [
                {"uid": uid, "sid": sid},
            ]

        # Derive checkrole endpoints from page_url
        # e.g. https://www.smile.one/br/merchant/game/bloodstrike -> checkrole
        base = page_url.split("?")[0].rstrip("/")
        base_dir = base.rsplit("/", 1)[0]
        endpoints = []
        if slug:
            # Primero el patrón que funciona en producción (Blood Strike):
            # el checkrole del MISMO directorio regional de la página + ?product=
            endpoints.append(f"{base_dir}/checkrole?product={slug}")
            endpoints.append(f"https://www.smile.one/br/merchant/game/checkrole?product={slug}")
            endpoints.append(f"https://www.smile.one/merchant/{slug}/checkrole")
        endpoints.append(base_dir + "/checkrole")
        endpoints.append("https://www.smile.one/merchant/checkrole")
        # Deduplicate while preserving order
        seen = set()
        unique_endpoints = []
        for ep in endpoints:
            if ep not in seen:
                seen.add(ep)
                unique_endpoints.append(ep)

        for endpoint in unique_endpoints:
            for payload in payload_variants:
                post_data = {
                    "checkrole": "1",
                    "pid": pid,
                    **payload,
                }
                if slug:
                    post_data["product"] = slug
                if csrf:
                    post_data["_csrf"] = csrf
                resp = sess.post(endpoint, data=post_data, headers=post_headers, timeout=8)
                print(f"[SO:{conn.name}] {endpoint} -> {resp.status_code} {resp.text[:150]}")
                if resp.status_code != 200:
                    continue
                try:
                    data = resp.json()
                except Exception:
                    body = resp.text.strip()
                    if body.startswith("{"):
                        try:
                            data = json.loads(body)
                        except Exception:
                            continue
                    else:
                        if body and len(body) < 200 and "<" not in body:
                            return body.strip('" \t\r\n')
                        continue
                username = _smileone_extract_username(data)
                if username:
                    return username
                code = int(data.get("code") or 0)
                print(f"[SO:{conn.name}] code={code} info={data.get('info','')}")
        return ""
    except Exception as e:
        print(f"[SO:{conn.name}] Error: {e}")
        return ""


def _resolve_player_nick(gid_raw, uid, zid=""):
    """Resuelve el nick de un ID con el scraper que corresponda al juego.

    Devuelve (payload, status) con la misma forma que responde
    /store/verify-player, para que la ruta pública y el panel de admin usen
    exactamente la misma lógica en vez de dos copias que se van separando.
    """
    scrape_enabled = (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() == "true")
    if not scrape_enabled:
        return {"ok": False, "error": "Verificacion deshabilitada"}, 403

    uid = (uid or "").strip()
    zid = (zid or "").strip()
    gid_raw = str(gid_raw or "").strip()

    if not uid or not uid.isdigit():
        return {"ok": False, "error": "ID invalido"}, 400
    if not gid_raw or not gid_raw.isdigit():
        return {"ok": False, "error": "Juego invalido"}, 400

    try:
        gid = int(gid_raw)
    except ValueError:
        return {"ok": False, "error": "Juego invalido"}, 400

    # 0) Verificación por Revendedores configurada en el admin (pestaña Verificación ID)
    rev_game = _rev_verify_game_for(gid)
    if rev_game:
        return _rev_verify_lookup(rev_game, uid, zid)

    # 1) Dynamic SmileOne connections (most flexible — check first)
    so_conn = SmileOneConnection.query.filter_by(store_package_id=gid, active=True).first()
    if so_conn:
        if so_conn.requires_zone and (not zid or not zid.isdigit()):
            return {"ok": False, "error": "Zona ID requerida", "requires_zone": True}, 422
        cache_key = f"so_{so_conn.id}:{uid}" + (f":{zid}" if so_conn.requires_zone else "")
        cached = _player_cache_get(cache_key)
        if cached:
            result = {"ok": True, "uid": uid, "nick": cached, "cached": True}
            if so_conn.requires_zone:
                result["zid"] = zid
            return result, 200
        nick = _scrape_smileone_generic(so_conn, uid, zid)
        if not nick:
            return {"ok": False, "error": "ID no encontrado"}, 404
        _player_cache_set(cache_key, nick, ttl_seconds=600)
        result = {"ok": True, "uid": uid, "nick": nick, "cached": False}
        if so_conn.requires_zone:
            result["zid"] = zid
        return result, 200

    # 2) Legacy config-based verification
    active_login_game_id = (get_config_value("active_login_game_id", "") or "").strip()
    bs_package_id = (get_config_value("bs_package_id", "") or "").strip()
    ml_package_id = (get_config_value("ml_package_id", "") or "").strip()

    # Free Fire (API verify-name de Revendedores; antes: freefiremania.com.br)
    if active_login_game_id and active_login_game_id == str(gid):
        cache_key = f"ffid_verify:{uid}"
        cached = _player_cache_get(cache_key)
        if cached:
            return {"ok": True, "uid": uid, "nick": cached, "cached": True}, 200
        try:
            # wait_timeout alto: el primer lookup de un ID puede tardar ~40s
            # (Playwright en el bot); los seguidores concurrentes deben esperar
            # el resultado real en vez de recibir None y cachear un 404 falso.
            nick = _player_lookup_singleflight(
                cache_key,
                lambda: _revendedores_verify_name_nick(uid),
                wait_timeout=_VERIFY_NAME_TIMEOUT_S + 10,
            )
        except Exception:
            return {"ok": False, "error": "No se pudo verificar el ID"}, 502
        if not nick:
            # 404 de Hype es autoritativo (a diferencia de FFMania), pero se
            # cachea corto por si fue una rareza transitoria del bot.
            _player_cache_set(cache_key, nick, ttl_seconds=45)
            return {"ok": False, "error": "ID no encontrado"}, 404
        _player_cache_set(cache_key, nick, ttl_seconds=600)
        return {"ok": True, "uid": uid, "nick": nick, "cached": False}, 200

    # Blood Strike (Smile.One)
    if bs_package_id and bs_package_id == str(gid):
        cache_key = f"bs_smileone:{uid}"
        cached = _player_cache_get(cache_key)
        if cached:
            return {"ok": True, "uid": uid, "nick": cached, "cached": True}, 200
        nick = _scrape_smileone_bloodstrike_nick(uid)
        if not nick:
            return {"ok": False, "error": "ID no encontrado"}, 404
        _player_cache_set(cache_key, nick, ttl_seconds=600)
        return {"ok": True, "uid": uid, "nick": nick, "cached": False}, 200

    # Mobile Legends (Smile.One, requires zone)
    if ml_package_id and ml_package_id == str(gid):
        if not zid or not zid.isdigit():
            return {"ok": False, "error": "Zona ID requerida", "requires_zone": True}, 422
        cache_key = f"ml_smileone:{uid}:{zid}"
        cached = _player_cache_get(cache_key)
        if cached:
            return {"ok": True, "uid": uid, "nick": cached, "zid": zid, "cached": True}, 200
        nick = _scrape_smileone_mobilelegends_nick(uid, zid)
        if not nick:
            return {"ok": False, "error": "ID no encontrado"}, 404
        _player_cache_set(cache_key, nick, ttl_seconds=600)
        return {"ok": True, "uid": uid, "nick": nick, "zid": zid, "cached": False}, 200

    return {"ok": False, "error": "Verificacion no disponible para este juego"}, 403


@app.route("/store/verify-player")
def store_verify_player_unified():
    """Unified player verification — auto-detects scraper from admin config.
    Frontend calls: GET /store/verify-player?gid=<package_id>&uid=<player_id>[&zid=<zone_id>]
    Returns: {"ok": true, "nick": "PlayerName", "uid": "123", "cached": false}
    """
    payload, status = _resolve_player_nick(
        request.args.get("gid") or "",
        request.args.get("uid") or "",
        request.args.get("zid") or request.args.get("zone") or "",
    )
    return jsonify(payload), status


@app.route("/store/player/verify/smileone")
def store_player_verify_smileone():
    """Dynamic Smile.One verification using admin-configured connections."""
    scrape_enabled = (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() == "true")
    if not scrape_enabled:
        return jsonify({"ok": False, "error": "Verificación deshabilitada"}), 403

    uid = (request.args.get("uid") or "").strip()
    zid = (request.args.get("zid") or request.args.get("zone") or "").strip()
    gid_raw = (request.args.get("gid") or "").strip()
    if not uid or not uid.isdigit():
        return jsonify({"ok": False, "error": "ID inválido"}), 400
    if not gid_raw or not gid_raw.isdigit():
        return jsonify({"ok": False, "error": "Juego inválido"}), 400

    rev_game = _rev_verify_game_for(gid_raw)
    if rev_game:
        payload, status = _rev_verify_lookup(rev_game, uid, zid)
        return jsonify(payload), status

    conn = SmileOneConnection.query.filter_by(
        store_package_id=int(gid_raw), active=True
    ).first()
    if not conn:
        return jsonify({"ok": False, "error": "Verificación no disponible para este juego"}), 403

    if conn.requires_zone and (not zid or not zid.isdigit()):
        return jsonify({"ok": False, "error": "Zona ID inválida"}), 400

    cache_key = f"so_{conn.id}:{uid}" + (f":{zid}" if conn.requires_zone else "")
    cached = _player_cache_get(cache_key)
    if cached:
        result = {"ok": True, "uid": uid, "nick": cached, "cached": True}
        if conn.requires_zone:
            result["zid"] = zid
        return jsonify(result)

    nick = _scrape_smileone_generic(conn, uid, zid)

    if not nick:
        return jsonify({"ok": False, "error": "ID no encontrado"}), 404
    _player_cache_set(cache_key, nick, ttl_seconds=600)
    result = {"ok": True, "uid": uid, "nick": nick, "cached": False}
    if conn.requires_zone:
        result["zid"] = zid
    return jsonify(result)


@app.route("/store/player/verify")
def store_player_verify():
    scrape_enabled = (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() == "true")
    if not scrape_enabled:
        return jsonify({"ok": False, "error": "Verificación deshabilitada"}), 403

    uid = (request.args.get("uid") or "").strip()
    gid_raw = (request.args.get("gid") or "").strip()
    if not uid or not uid.isdigit():
        return jsonify({"ok": False, "error": "ID inválido"}), 400
    if not gid_raw or not gid_raw.isdigit():
        return jsonify({"ok": False, "error": "Juego inválido"}), 400

    rev_game = _rev_verify_game_for(gid_raw)
    if rev_game:
        payload, status = _rev_verify_lookup(rev_game, uid, request.args.get("zid") or "")
        return jsonify(payload), status

    active_login_game_id = (get_config_value("active_login_game_id", "") or "").strip()
    if not active_login_game_id or active_login_game_id != gid_raw:
        return jsonify({"ok": False, "error": "Verificación no disponible para este juego"}), 403

    game = StorePackage.query.get(int(gid_raw))
    if not game or not getattr(game, "active", False):
        return jsonify({"ok": False, "error": "Juego no encontrado"}), 404

    cache_key = f"ffid_verify:{uid}"
    cached = _player_cache_get(cache_key)
    if cached:
        return jsonify({"ok": True, "uid": uid, "nick": cached, "cached": True})

    try:
        nick = _player_lookup_singleflight(
            cache_key,
            lambda: _revendedores_verify_name_nick(uid),
            wait_timeout=_VERIFY_NAME_TIMEOUT_S + 10,
        )
    except Exception:
        return jsonify({"ok": False, "error": "No se pudo verificar el ID"}), 502

    if not nick:
        # Corto a propósito, ver el mismo comentario en _resolve_player_nick.
        _player_cache_set(cache_key, nick, ttl_seconds=45)
        return jsonify({"ok": False, "error": "ID no encontrado"}), 404
    _player_cache_set(cache_key, nick, ttl_seconds=600)
    return jsonify({"ok": True, "uid": uid, "nick": nick, "cached": False})

# ==============================
# Serve uploaded files (runtime uploads)
# ==============================
# This enables serving files stored in UPLOAD_FOLDER under a public URL.
# Recommended for Render: set UPLOAD_FOLDER to a writable path (e.g. /var/tmp/uploads)
# and UPLOAD_URL_PREFIX to '/uploads'.
prefix = (app.config.get("UPLOAD_URL_PREFIX") or "/uploads").rstrip("/")
if prefix == "":
    prefix = "/uploads"

def _serve_upload_file(filename):
    # Cada subida lleva timestamp en el nombre y nunca se reescribe, así que se
    # puede cachear un año. Sin esto cada visita volvía a bajar todas las
    # imágenes desde el servidor (Kansas) y Cloudflare no las guardaba.
    # Los comprobantes de pago quedan solo en el navegador, no en Cloudflare.
    response = send_from_directory(app.config["UPLOAD_FOLDER"], filename, max_age=31536000)
    scope = "private" if filename.startswith("captures/") else "public"
    response.headers["Cache-Control"] = f"{scope}, max-age=31536000, immutable"
    return response


@app.route(f"{prefix}/<path:filename>")
def serve_uploads(filename):
    return _serve_upload_file(filename)


# Backward-compat: old deployments may have stored paths under either prefix.
# Keep both routes alive so existing DB image paths continue working.
if prefix != "/uploads":
    @app.route("/uploads/<path:filename>")
    def serve_uploads_legacy_uploads(filename):
        return _serve_upload_file(filename)

if prefix != "/static/uploads":
    @app.route("/static/uploads/<path:filename>")
    def serve_uploads_legacy_static_uploads(filename):
        return _serve_upload_file(filename)


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(app.root_path, "static"),
        FAVICON_FILENAME,
        mimetype="image/x-icon",
    )

# Models
class Order(db.Model):
    __tablename__ = "orders"
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default="pending")  # pending, approved, rejected
    # associations
    store_package_id = db.Column(db.Integer, nullable=False)
    item_id = db.Column(db.Integer, nullable=True)
    # buyer info
    customer_name = db.Column(db.String(200), default="")  # legacy support
    customer_id = db.Column(db.String(120), default="")  # game ID
    customer_zone = db.Column(db.String(120), default="")  # optional Zone ID
    name = db.Column(db.String(200), default="")
    email = db.Column(db.String(200), default="")
    phone = db.Column(db.String(80), default="")
    # Usuario logueado que hizo la compra (users.id); permite listar "Mis códigos"
    # aunque el correo del checkout sea distinto al de la cuenta.
    user_id = db.Column(db.Integer, nullable=True)
    # payment
    method = db.Column(db.String(20), default="")  # pm | binance
    currency = db.Column(db.String(10), default="USD")
    amount = db.Column(db.Float, default=0.0)
    reference = db.Column(db.String(120), default="")
    capture_reference = db.Column(db.String(120), default="")
    price = db.Column(db.Float, default=0.0)
    active = db.Column(db.Boolean, default=True)
    # Gift card or delivery code (for gift category)
    delivery_code = db.Column(db.String(200), default="")
    # Optional: multiple gift codes for gift card orders
    delivery_codes_json = db.Column(db.Text, default="")
    # Special referral code support
    special_code = db.Column(db.String(80), default="")
    idempotency_key = db.Column(db.String(120), nullable=True, default=None)
    special_user_id = db.Column(db.Integer, nullable=True)
    # Canje de credito: orden pagada con el saldo de un mini influencer.
    # Se guarda aparte de special_user_id a proposito: usar ese campo haria que
    # _credit_affiliate_commission le pague comision por su propia compra.
    credit_user_id = db.Column(db.Integer, nullable=True)
    credit_amount_usd = db.Column(db.Float, default=0.0)
    credit_refunded_at = db.Column(db.DateTime, nullable=True)
    # Puntos acreditados al comprador por esta orden (0 = pendiente de acreditar,
    # -1 = procesada sin puntos; premios/canjes se crean en -1 para no acumular)
    points_awarded = db.Column(db.Integer, default=0)
    # Optional: JSON string with multiple items: [{"item_id": int, "qty": int, "title": str, "price": float}]
    items_json = db.Column(db.Text, default="")
    # Revendedores API automation state (pending_verification, success, etc.)
    automation_json = db.Column(db.Text, default="")
    # Payment capture (voucher/comprobante image path relative to UPLOAD_FOLDER)
    payment_capture = db.Column(db.String(500), default="")
    payer_dni_type = db.Column(db.String(2), default="")
    payer_dni_number = db.Column(db.String(20), default="")
    payer_bank_origin = db.Column(db.String(20), default="")
    payer_phone = db.Column(db.String(20), default="")
    payer_payment_date = db.Column(db.String(10), default="")
    payer_movement_type = db.Column(db.String(20), default="")
    payment_verification_id = db.Column(db.String(120), default="")
    payment_verified_at = db.Column(db.DateTime, nullable=True)
    payment_verification_attempts = db.Column(db.Integer, default=0)
    payment_last_verification_at = db.Column(db.DateTime, nullable=True)
    # Contabilidad: tasa Bs/USD vigente al crear la orden y monto equivalente en Bs.
    # Se fijan una sola vez para que el libro de ventas no cambie si luego se edita la tasa.
    rate_bs_per_usd = db.Column(db.Float, default=0.0)
    amount_bs = db.Column(db.Float, default=0.0)
    # Comisión que pagó el cliente sobre el precio (Pago Móvil: Bs; Binance Pay: USD)
    fee_amount = db.Column(db.Float, default=0.0)


class FiscalSale(db.Model):
    """Libro de ventas: una fila por orden cobrada (approved/delivered).

    Es el registro que usa el contador. NO se borra cuando la limpieza elimina
    órdenes viejas; las órdenes anuladas después de registradas quedan marcadas
    como "anulada" en vez de desaparecer."""
    __tablename__ = "fiscal_sales"
    id = db.Column(db.Integer, primary_key=True)  # número de control interno correlativo
    order_id = db.Column(db.Integer, nullable=False, unique=True)
    sale_at = db.Column(db.DateTime, nullable=True)  # fecha de la orden (UTC)
    recorded_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default="vigente")  # vigente | anulada
    voided_at = db.Column(db.DateTime, nullable=True)
    void_reason = db.Column(db.String(300), default="")
    customer_name = db.Column(db.String(200), default="")
    customer_doc = db.Column(db.String(30), default="")  # V12345678 / J123456789
    customer_email = db.Column(db.String(200), default="")
    customer_phone = db.Column(db.String(80), default="")
    product = db.Column(db.String(300), default="")
    description = db.Column(db.Text, default="")
    quantity = db.Column(db.Integer, default=1)
    method = db.Column(db.String(20), default="")
    currency = db.Column(db.String(10), default="USD")
    amount_paid = db.Column(db.Float, default=0.0)  # en la moneda cobrada
    price_usd = db.Column(db.Float, default=0.0)
    rate_bs_per_usd = db.Column(db.Float, default=0.0)
    rate_source = db.Column(db.String(20), default="")  # orden | derivada | actual
    amount_bs = db.Column(db.Float, default=0.0)
    reference = db.Column(db.String(120), default="")
    payer_bank = db.Column(db.String(10), default="")
    payer_phone = db.Column(db.String(30), default="")
    payment_date = db.Column(db.String(10), default="")
    verified_by = db.Column(db.String(20), default="")  # bdv | pabilo | ubii | binance | manual
    verification_id = db.Column(db.String(120), default="")
    bank_response_json = db.Column(db.Text, default="")
    payment_capture = db.Column(db.String(500), default="")  # comprobante (se conserva)
    fee_bs = db.Column(db.Float, default=0.0)  # comisión bancaria cobrada al cliente, en Bs


class BankPayment(db.Model):
    """Pagos recibidos en la cuenta según el propio banco: llegan por la API
    Notificación de Pago (webhook) o por la API Consulta de Movimientos.
    Con esto una orden se valida solo con la referencia y el monto, y el
    contador ve también los pagos que no tienen orden."""
    __tablename__ = "bank_payments"
    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(20), default="")  # notificacion | movimientos
    dedup_key = db.Column(db.String(120), unique=True, nullable=False)
    reference = db.Column(db.String(40), default="")
    reference_digits = db.Column(db.String(40), default="")
    bank_code = db.Column(db.String(4), default="")
    payer_id = db.Column(db.String(20), default="")
    payer_phone = db.Column(db.String(20), default="")
    pay_date = db.Column(db.String(10), default="")  # YYYY-MM-DD (hora VE)
    pay_time = db.Column(db.String(8), default="")
    amount = db.Column(db.Float, default=0.0)
    description = db.Column(db.String(300), default="")
    raw_json = db.Column(db.Text, default="")
    received_at = db.Column(db.DateTime, default=datetime.utcnow)
    order_id = db.Column(db.Integer, nullable=True)  # orden a la que se aplicó (un pago, una orden)
    matched_at = db.Column(db.DateTime, nullable=True)


class OrderSummary(db.Model):
    __tablename__ = "order_summaries"
    id = db.Column(db.Integer, primary_key=True)
    period = db.Column(db.String(10), nullable=False)  # YYYY-MM-DD
    store_package_id = db.Column(db.Integer, nullable=False)
    item_id = db.Column(db.Integer, nullable=True)
    package_name = db.Column(db.String(200), default="")
    item_title = db.Column(db.String(200), default="")
    status = db.Column(db.String(20), default="")
    method = db.Column(db.String(20), default="")
    currency = db.Column(db.String(10), default="USD")
    order_count = db.Column(db.Integer, default=0)
    total_amount = db.Column(db.Float, default=0.0)
    total_price_usd = db.Column(db.Float, default=0.0)
    __table_args__ = (
        db.UniqueConstraint("period", "store_package_id", "item_id", "status", "method", "currency", name="uq_order_summary"),
    )


_ORDER_CLEANUP_DAYS = int(os.environ.get("ORDER_CLEANUP_DAYS", "7"))
_ORDER_CLEANUP_INTERVAL_HOURS = float(os.environ.get("ORDER_CLEANUP_INTERVAL_HOURS", "6"))


def _calculate_profit_components_for_order(order: 'Order', items_by_id: dict[int, 'GamePackageItem']) -> tuple[float, float]:
    # Un canje de código de regalo no cobra nada. Sin esto el fallback legacy
    # (`order.price or it.price`) le contaría el precio de venta como ingreso
    # y la ganancia saldría inflada por cada código redimido.
    if str(getattr(order, "method", "") or "").strip().lower() == "gift":
        return 0.0, 0.0
    use_affiliate = False
    su = None
    if order.special_user_id:
        su = SpecialUser.query.get(order.special_user_id)
    if (not su) and (order.special_code or ""):
        su = SpecialUser.query.filter(
            db.func.lower(SpecialUser.code) == (order.special_code or "").lower(),
            SpecialUser.active == True,
        ).first()
    if su and su.active:
        scope_ok = True
        sc = (su.scope or "all")
        if sc == "package":
            try:
                scope_ok = (su.scope_package_id == order.store_package_id)
            except Exception:
                scope_ok = False
        use_affiliate = scope_ok

    items_map = {}
    try:
        if (order.items_json or "").strip():
            payload = json.loads(order.items_json or "[]")
            if isinstance(payload, list):
                for ent in payload:
                    try:
                        iid = int(ent.get("item_id") or 0)
                    except Exception:
                        iid = 0
                    if iid <= 0:
                        continue
                    q = max(int(ent.get("qty") or 1), 1)
                    p = float(ent.get("price") or 0.0)
                    it = items_by_id.get(iid)
                    cost_unit = float(ent.get("cost_unit_usd") or (it.profit_net_usd if it else 0.0) or 0.0)
                    cur = items_map.get(iid) or {"qty": 0, "revenue": 0.0, "cost_total": 0.0}
                    cur["qty"] += q
                    cur["revenue"] += (p * q)
                    cur["cost_total"] += (cost_unit * q)
                    items_map[iid] = cur
    except Exception:
        items_map = {}

    if not items_map and order.item_id:
        try:
            iid = int(order.item_id)
            if iid > 0:
                it = items_by_id.get(iid)
                if it:
                    cur = items_map.get(iid) or {"qty": 0, "revenue": 0.0, "cost_total": 0.0}
                    cur["qty"] += 1
                    cur["revenue"] += float(order.price or it.price or 0.0)
                    cur["cost_total"] += float(it.profit_net_usd or 0.0)
                    items_map[iid] = cur
        except Exception:
            pass

    comm_pct = float(su.commission_percent or 0.0) if use_affiliate and su else 0.0
    profit_total = 0.0
    commission_total = 0.0
    for iid, agg in items_map.items():
        it = items_by_id.get(iid)
        if not it:
            continue
        qty = int(agg.get("qty") or 0)
        revenue = float(agg.get("revenue") or 0.0)
        cost_total = float(agg.get("cost_total") or 0.0)
        if qty <= 0 or cost_total <= 0.0:
            continue
        if use_affiliate and comm_pct > 0:
            commission_item = round(revenue * (comm_pct / 100.0), 2)
            commission_total += commission_item
            profit_val = revenue - cost_total - commission_item
        else:
            profit_val = revenue - cost_total
        if profit_val < 0.0:
            profit_val = 0.0
        profit_total += profit_val
    return profit_total, commission_total


def _snapshot_closed_periods_from_orders(orders: list['Order']) -> None:
    successful_orders = [o for o in orders if o.status in ("approved", "delivered") and o.created_at]
    if not successful_orders:
        return

    current_cutoff = get_stats_reset_cutoff()
    periods = {}
    for order in successful_orders:
        period_start, period_end = get_stats_period_bounds(order.created_at)
        if period_end >= current_cutoff:
            continue
        periods.setdefault((period_start, period_end), []).append(order)

    if not periods:
        return

    items_by_id = {it.id: it for it in GamePackageItem.query.all()}
    for (period_start, period_end), period_orders in periods.items():
        existing = ProfitSnapshot.query.filter_by(period_start=period_start, period_end=period_end).first()
        if existing:
            continue
        profit = 0.0
        commission = 0.0
        for order in period_orders:
            try:
                order_profit, order_commission = _calculate_profit_components_for_order(order, items_by_id)
                profit += order_profit
                commission += order_commission
            except Exception:
                continue
        db.session.add(ProfitSnapshot(
            period_start=period_start,
            period_end=period_end,
            profit_usd=round(profit, 2),
            commission_usd=round(commission, 2),
        ))


# ==============================
# Libro de ventas (contabilidad)
# ==============================

_FISCAL_RECORDED_STATUSES = ("approved", "delivered")
_BS_CURRENCIES = ("BSD", "VES", "BS")


def _current_rate_bs_per_usd() -> float:
    try:
        rate = float(get_config_value("exchange_rate_bsd_per_usd", "0") or 0)
    except Exception:
        rate = 0.0
    return rate if rate > 0 else 0.0


def _order_is_bs(order_obj) -> bool:
    return str(getattr(order_obj, "currency", "") or "").strip().upper() in _BS_CURRENCIES


def _fill_order_fiscal_amounts(order_obj) -> None:
    """Fija en la orden la tasa vigente y el monto en Bs (una sola vez, al crearla)."""
    rate = _current_rate_bs_per_usd()
    order_obj.rate_bs_per_usd = rate
    amount = float(order_obj.amount or 0.0)
    if _order_is_bs(order_obj):
        order_obj.amount_bs = round(amount, 2)
    else:
        order_obj.amount_bs = round(amount * rate, 2) if rate > 0 else 0.0


def _fiscal_rate_for_order(order_obj) -> tuple[float, str]:
    rate = float(getattr(order_obj, "rate_bs_per_usd", 0.0) or 0.0)
    if rate > 0:
        return rate, "orden"
    amount = float(order_obj.amount or 0.0)
    price = float(order_obj.price or 0.0)
    if _order_is_bs(order_obj) and amount > 0 and price > 0:
        # Órdenes anteriores a este registro: la tasa se deduce de lo cobrado.
        return round(amount / price, 4), "derivada"
    return _current_rate_bs_per_usd(), "actual"


def _fiscal_order_should_record(order_obj) -> bool:
    if str(order_obj.status or "").lower() not in _FISCAL_RECORDED_STATUSES:
        return False
    method = str(order_obj.method or "").strip().lower()
    if method == "gift":
        return False  # canje de código de regalo: no hubo cobro
    try:
        if _order_paid_with_credit(order_obj):
            return False  # pagada con saldo de influencer, no entra dinero
    except Exception:
        pass
    return float(order_obj.amount or 0.0) > 0


def _fiscal_order_product(order_obj, packages: dict, items: dict) -> tuple[str, str, int]:
    pkg = packages.get(int(order_obj.store_package_id or 0))
    pkg_name = str(getattr(pkg, "name", "") or "").strip()
    lines = []
    total_qty = 0
    try:
        parsed = json.loads(order_obj.items_json or "[]") if (order_obj.items_json or "").strip() else []
    except Exception:
        parsed = []
    if isinstance(parsed, list):
        for ent in parsed:
            if not isinstance(ent, dict):
                continue
            qty = max(int(ent.get("qty") or 1), 1)
            total_qty += qty
            lines.append(f"{qty} x {str(ent.get('title') or '').strip()} (${float(ent.get('price') or 0):.2f})")
    if not lines and order_obj.item_id:
        it = items.get(int(order_obj.item_id))
        total_qty = 1
        lines.append(f"1 x {str(getattr(it, 'title', '') or '').strip()}")
    description = "; ".join(lines)
    return pkg_name, description, max(total_qty, 1)


def _fiscal_build_sale(order_obj, packages: dict, items: dict) -> 'FiscalSale':
    rate, rate_source = _fiscal_rate_for_order(order_obj)
    # La comisión que paga el cliente solo cubre la del banco: no es venta
    # declarable, así que el libro registra el monto sin ella.
    fee = float(getattr(order_obj, "fee_amount", 0) or 0)
    amount = float(order_obj.amount or 0.0) - fee
    if _order_is_bs(order_obj):
        amount_bs = round(amount, 2)
    else:
        amount_bs = round(float(order_obj.amount_bs or 0.0) or (amount * rate), 2)
    pay_state = {}
    try:
        pay_state = _pabilo_get_payment_state(order_obj) or {}
    except Exception:
        pay_state = {}
    if pay_state.get("verified"):
        verified_by = str(pay_state.get("provider") or "").lower() or "auto"
    elif str(order_obj.method or "").lower() == "binance" and order_obj.payment_verified_at:
        verified_by = "binance"
    else:
        verified_by = "manual"
    bank_response = pay_state.get("last_response") if isinstance(pay_state, dict) else None
    doc = ""
    if str(order_obj.payer_dni_number or "").strip():
        doc = f"{str(order_obj.payer_dni_type or 'V').strip().upper()}{re.sub(r'[^0-9]', '', str(order_obj.payer_dni_number or ''))}"
    product, description, qty = _fiscal_order_product(order_obj, packages, items)
    return FiscalSale(
        order_id=order_obj.id,
        sale_at=order_obj.created_at,
        status="vigente",
        customer_name=str(order_obj.name or order_obj.customer_name or "")[:200],
        customer_doc=doc[:30],
        customer_email=str(order_obj.email or "")[:200],
        customer_phone=str(order_obj.phone or "")[:80],
        product=product[:300],
        description=description,
        quantity=qty,
        method=str(order_obj.method or "")[:20],
        currency=str(order_obj.currency or "USD")[:10],
        amount_paid=amount,
        price_usd=float(order_obj.price or 0.0),
        rate_bs_per_usd=rate,
        rate_source=rate_source,
        amount_bs=amount_bs,
        reference=str(order_obj.reference or "")[:120],
        payer_bank=str(order_obj.payer_bank_origin or "")[:10],
        payer_phone=str(order_obj.payer_phone or "")[:30],
        payment_date=str(order_obj.payer_payment_date or "")[:10],
        verified_by=verified_by[:20],
        verification_id=str(order_obj.payment_verification_id or pay_state.get("verification_id") or "")[:120],
        bank_response_json=json.dumps(bank_response, ensure_ascii=False) if bank_response else "",
        payment_capture=str(order_obj.payment_capture or "")[:500],
        fee_bs=round(float(getattr(order_obj, "fee_amount", 0) or 0) * (1.0 if _order_is_bs(order_obj) else rate), 2),
    )


def _fiscal_sync_orders(orders=None, *, commit: bool = True) -> int:
    """Registra en el libro de ventas las órdenes cobradas que aún no estén y
    marca como anuladas las que se rechazaron después de registradas.
    Devuelve cuántas ventas nuevas se registraron."""
    if orders is None:
        orders = Order.query.filter(Order.status.in_(("approved", "delivered", "rejected"))).all()
    orders = [o for o in (orders or []) if o is not None and o.id]
    if not orders:
        return 0
    ids = [o.id for o in orders]
    existing = {}
    for chunk_start in range(0, len(ids), 500):
        chunk = ids[chunk_start:chunk_start + 500]
        for row in FiscalSale.query.filter(FiscalSale.order_id.in_(chunk)).all():
            existing[int(row.order_id)] = row
    to_create = [o for o in orders if o.id not in existing and _fiscal_order_should_record(o)]
    created = 0
    if to_create:
        packages = {p.id: p for p in StorePackage.query.all()}
        item_ids = {int(o.item_id) for o in to_create if o.item_id}
        items = {it.id: it for it in GamePackageItem.query.filter(GamePackageItem.id.in_(item_ids)).all()} if item_ids else {}
        for o in sorted(to_create, key=lambda x: (x.created_at or datetime.min, x.id)):
            try:
                db.session.add(_fiscal_build_sale(o, packages, items))
                created += 1
            except Exception as exc:
                print(f"[Fiscal] No se pudo registrar la orden #{o.id}: {exc}")
    for o in orders:
        row = existing.get(o.id)
        if row and row.status == "vigente" and str(o.status or "").lower() == "rejected":
            row.status = "anulada"
            row.voided_at = datetime.utcnow()
            row.void_reason = "Orden rechazada después de cobrada"
    if commit:
        db.session.commit()
    return created


def _aggregate_and_cleanup_orders():
    """Aggregate old terminal-state orders into OrderSummary, then delete them.
    Keeps ALL pending orders and recent orders (< ORDER_CLEANUP_DAYS days).
    Las ventas cobradas quedan antes registradas en el libro de ventas (FiscalSale)."""
    try:
        cutoff = datetime.utcnow() - timedelta(days=_ORDER_CLEANUP_DAYS)
        terminal = ("approved", "rejected", "delivered")
        old_orders = Order.query.filter(
            Order.status.in_(terminal),
            Order.created_at < cutoff,
        ).all()

        if not old_orders:
            return 0

        # Nunca borrar una venta cobrada sin dejarla en el libro de ventas.
        _fiscal_sync_orders(old_orders, commit=True)

        _snapshot_closed_periods_from_orders(old_orders)

        # Aggregate into OrderSummary
        agg = {}
        for o in old_orders:
            period = o.created_at.strftime("%Y-%m-%d") if o.created_at else "unknown"
            pkg = StorePackage.query.get(o.store_package_id)
            it = GamePackageItem.query.get(o.item_id) if o.item_id else None
            key = (period, o.store_package_id, o.item_id, o.status, o.method, o.currency or "USD")
            if key not in agg:
                agg[key] = {
                    "period": period,
                    "store_package_id": o.store_package_id,
                    "item_id": o.item_id,
                    "package_name": pkg.name if pkg else "",
                    "item_title": it.title if it else "",
                    "status": o.status,
                    "method": o.method,
                    "currency": o.currency or "USD",
                    "order_count": 0,
                    "total_amount": 0.0,
                    "total_price_usd": 0.0,
                }
            agg[key]["order_count"] += 1
            agg[key]["total_amount"] += float(o.amount or 0)
            agg[key]["total_price_usd"] += float(o.price or 0)

        for key, data in agg.items():
            row = OrderSummary.query.filter_by(
                period=data["period"],
                store_package_id=data["store_package_id"],
                item_id=data["item_id"],
                status=data["status"],
                method=data["method"],
                currency=data["currency"],
            ).first()
            if row:
                row.order_count += data["order_count"]
                row.total_amount += data["total_amount"]
                row.total_price_usd += data["total_price_usd"]
            else:
                db.session.add(OrderSummary(**data))

        count = len(old_orders)
        for o in old_orders:
            if not _fiscal_order_should_record(o):
                _delete_capture(o.payment_capture)  # el comprobante de una venta cobrada se conserva
            db.session.delete(o)

        db.session.commit()
        return count
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"[OrderCleanup] Error: {exc}")
        return -1


# Distinct Postgres advisory-lock keys, one per background loop below.
_LOCK_ORDER_CLEANUP = 911001
_LOCK_BINANCE_VERIFY = 911002
_LOCK_REV_VERIFY = 911003
_LOCK_PABILO_VERIFY = 911004
_LOCK_BINANCE_PAY_SYNC = 911005
_LOCK_FISCAL_SYNC = 911006
_SINGLETON_LOCK_CONNS = {}


def _acquire_singleton_lock(lock_key: int) -> bool:
    """Claim exclusive ownership of a background loop across gunicorn workers.

    Each worker process runs its own copy of these daemon threads; without this,
    two workers would both poll/verify/dispatch the same pending orders at once,
    double-charging Revendedores or stomping each other's automation state. The
    Postgres advisory lock is held on a dedicated connection for the process
    lifetime, so if the holder dies (worker restart), Postgres auto-releases it
    and another worker's thread picks it up on its next retry.
    Under SQLite (single-process dev) there is nothing to arbitrate.
    """
    if lock_key in _SINGLETON_LOCK_CONNS:
        return True
    try:
        from sqlalchemy import text
        with app.app_context():
            if db.engine.dialect.name != "postgresql":
                return True
            # AUTOCOMMIT: el advisory lock es de SESIÓN (sobrevive sin transacción
            # abierta). Sin esto, SQLAlchemy deja la conexión "idle in transaction"
            # de por vida, fijando el horizonte xmin y bloqueando el autovacuum
            # de toda la base de datos.
            conn = db.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            got = conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key}).scalar()
        # conn is a raw checked-out Connection independent of the app context /
        # Flask-SQLAlchemy scoped session — it stays open (and the lock held)
        # after the `with` block above exits.
        if got:
            _SINGLETON_LOCK_CONNS[lock_key] = conn
            return True
        conn.close()
        return False
    except Exception as exc:
        print(f"[SingletonLock] Error acquiring lock {lock_key}: {exc}")
        return True  # fail open — better a rare duplicate run than none at all


def _order_cleanup_loop():
    """Background thread: periodically clean up old orders."""
    import time as _t
    _t.sleep(60)  # Wait for app startup
    while not _acquire_singleton_lock(_LOCK_ORDER_CLEANUP):
        _t.sleep(30)
    while True:
        try:
            with app.app_context():
                db.create_all()
                n = _aggregate_and_cleanup_orders()
                if n and n > 0:
                    print(f"[OrderCleanup] Eliminadas {n} órdenes antiguas (>{_ORDER_CLEANUP_DAYS} días)")
                elif n == 0:
                    pass  # Nothing to clean
        except Exception as exc:
            print(f"[OrderCleanup] Thread error: {exc}")
        _t.sleep(_ORDER_CLEANUP_INTERVAL_HOURS * 3600)


_cleanup_thread = threading.Thread(target=_order_cleanup_loop, daemon=True)
_cleanup_thread.start()


# ==============================
# Binance Pay Auto-Verification
# ==============================

_BINANCE_API_ENDPOINTS = [
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
    "https://api4.binance.com",
    "https://api.binance.com",
]


def _binance_create_signature(query_string: str) -> str:
    return _hmac_module.new(
        BINANCE_API_SECRET.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _binance_get_pay_transactions(start_time_ms: int, limit: int = 100):
    """Fetch Binance Pay transactions starting from start_time_ms (epoch ms).

    Returns a list of transaction dicts, or None on error.
    Uses BINANCE_PROXY env var and tries multiple Binance API endpoints.
    """
    if not BINANCE_API_KEY or not BINANCE_API_SECRET:
        return None
    proxies = {"https": BINANCE_PROXY, "http": BINANCE_PROXY} if BINANCE_PROXY else None
    timestamp_ms = int(time.time() * 1000)
    params = {
        "startTime": start_time_ms,
        "limit": limit,
        "timestamp": timestamp_ms,
    }
    query_string = "&".join(f"{k}={v}" for k, v in params.items())
    signature = _binance_create_signature(query_string)
    full_query = f"{query_string}&signature={signature}"
    headers = {"X-MBX-APIKEY": BINANCE_API_KEY}
    path = "/sapi/v1/pay/transactions"
    for base_url in _BINANCE_API_ENDPOINTS:
        try:
            resp = _requests_lib.get(
                f"{base_url}{path}?{full_query}",
                headers=headers,
                proxies=proxies,
                timeout=BINANCE_REQUEST_TIMEOUT,
            )
            if resp.ok:
                data = resp.json()
                # API may return {data: [...]} or {rows: [...]} depending on version
                return data.get("data") or data.get("rows") or []
        except Exception:
            continue
    return None


def _binance_verify_payment(order_reference: str, expected_usdt: float, since_ms: int):
    """Return True if a Binance Pay transaction matches the reference and amount.

    Looks for order_reference string inside the transaction's beneficiary note
    (orderMemo / remark / note fields) AND verifies exact USDT amount (±0.01).
    """
    txs = _binance_get_pay_transactions(start_time_ms=since_ms)
    if txs is None:
        return None  # API error — caller decides whether to retry
    if not txs:
        return False
    ref_upper = str(order_reference).upper().strip()
    for tx in txs:
        # Extract note written by payer
        tx_note = (
            tx.get("orderMemo")
            or tx.get("remark")
            or tx.get("note")
            or ""
        )
        tx_note_upper = str(tx_note).upper().strip()
        if not tx_note_upper:
            continue
        if ref_upper not in tx_note_upper:
            continue
        # Verify currency is USDT
        tx_currency = ""
        funds = tx.get("fundsDetail") or []
        if isinstance(funds, list) and funds:
            tx_currency = str(funds[0].get("currency") or "").upper()
        if not tx_currency:
            tx_currency = str(tx.get("transactedCurrency") or tx.get("currency") or "").upper()
        if tx_currency and tx_currency != "USDT":
            continue
        # Verify amount
        tx_amount = 0.0
        if isinstance(funds, list) and funds:
            try:
                tx_amount = float(funds[0].get("amount") or 0)
            except Exception:
                pass
        if tx_amount == 0.0:
            try:
                tx_amount = float(tx.get("transactedAmount") or tx.get("amount") or 0)
            except Exception:
                pass
        if abs(tx_amount - expected_usdt) <= 0.01:
            return True
    return False


def _try_transition_order_to_approved(order_obj) -> bool:
    """Atomically flip a pending order to 'approved'.

    Multiple gunicorn workers can race to auto-approve the same order (e.g. the
    checkout-time Pabilo check and the RevAutoVerify/Binance loops all call into
    this). A plain read-then-write of order.status lets two of them both pass the
    pending check and both dispatch the recharge. The conditional UPDATE only
    succeeds for whichever process gets there first; the loser sees rowcount=0
    and backs off instead of double-dispatching.
    """
    updated = db.session.query(Order).filter(
        Order.id == order_obj.id,
        Order.status == "pending",
    ).update({"status": "approved"}, synchronize_session=False)
    db.session.commit()
    if updated:
        order_obj.status = "approved"
    else:
        db.session.refresh(order_obj)
    return bool(updated)


def _auto_approve_order(order, *, source_label: str = "AutoApprove", binance_auto: bool = False):
    """Approve a pending order, credit affiliate commission, notify user, and dispatch auto recharges."""
    if (order.status or "").lower() != "pending":
        print(f"[{source_label}] Order #{order.id} is '{order.status}', not pending. Aborting auto-approve.")
        return
    if _is_reference_already_used(order.reference, exclude_order_id=order.id):
        print(f"[{source_label}] Reference '{order.reference}' already used in another approved order. Aborting auto-approve for order #{order.id}.")
        _auto_reject_order(order, reason="Esa referencia ya fue utilizada en otra orden", source_label=source_label)
        return
    try:
        if not _try_transition_order_to_approved(order):
            print(f"[{source_label}] Order #{order.id} was already transitioned by another process. Skipping.")
            return
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"[{source_label}] DB error approving order #{order.id}: {exc}")
        return

    _credit_affiliate_commission(order)

    has_auto_recharges = _order_has_auto_recharges(order)

    if not has_auto_recharges:
        try:
            if order.email:
                pkg = StorePackage.query.get(order.store_package_id)
                it = GamePackageItem.query.get(order.item_id) if order.item_id else None
                brand = _email_brand()
                html, text = build_order_approved_email(order, pkg, it)
                subject = _email_subject_for_order(order, pkg, brand)
                try:
                    send_email_html(order.email, subject, html, text)
                except Exception:
                    send_email_async(order.email, subject, text)
        except Exception:
            pass

    # Revendedores automation (only for auto_enabled items)
    try:
        result = _dispatch_order_auto_recharges(order, binance_auto=binance_auto)
        if result.get("summary", {}).get("total_units"):
            print(
                f"[{source_label}] Order #{order.id}: "
                f"{result['summary'].get('completed_units', 0)}/{result['summary'].get('total_units', 0)} completadas"
            )
        summary = result.get("summary") or {}
        if has_auto_recharges and summary.get("total_units", 0) > 0 and summary.get("completed_units", 0) >= summary.get("total_units", 0):
            _send_order_completed_email_if_needed(order)
    except Exception as exc:
        print(f"[{source_label}] Revendedores error for order #{order.id}: {exc}")


def _auto_reject_order(order, *, reason: str = "", source_label: str = "AutoReject") -> bool:
    """Rechaza una orden pendiente automáticamente (referencia/comprobante ya usados),
    reintegra el crédito si se pagó con saldo y notifica al comprador por correo."""
    if (order.status or "").lower() != "pending":
        return False
    try:
        updated = Order.query.filter(
            Order.id == order.id,
            Order.status == "pending",
        ).update({"status": "rejected"}, synchronize_session=False)
        db.session.commit()
        if not updated:
            db.session.refresh(order)
            return False
        order.status = "rejected"
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"[{source_label}] DB error rejecting order #{order.id}: {exc}")
        return False

    # Guardar el motivo para que la página de gracias se lo muestre al cliente
    try:
        pay_state = _pabilo_get_payment_state(order)
        pay_state["auto_reject_reason"] = str(reason or "")
        pay_state["auto_rejected_at"] = datetime.utcnow().isoformat()
        _pabilo_set_payment_state(order, pay_state)
        db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass

    if _order_paid_with_credit(order):
        try:
            _refund_order_credit(order, reason=reason or "Orden rechazada automáticamente")
        except Exception:
            pass

    try:
        if order.email:
            pkg = StorePackage.query.get(order.store_package_id)
            it = GamePackageItem.query.get(order.item_id) if order.item_id else None
            brand = _email_brand()
            html, text = build_order_rejected_email(order, pkg, it, reason=reason)
            subject = f"Orden #{order.id} rechazada - {brand}"
            try:
                send_email_html(order.email, subject, html, text)
            except Exception:
                send_email_async(order.email, subject, text)
    except Exception:
        pass
    print(f"[{source_label}] Order #{order.id} auto-rejected: {reason}")
    return True


def _binance_auto_approve(order):
    """Approve a Binance-paid order and trigger Revendedores automation.

    Mirrors the approval logic of admin_orders_set_status but is called from
    the background thread after Binance API payment confirmation.
    ONLY triggers for orders where the item has auto_enabled=True in the mapping.
    """
    if _is_reference_already_used(order.reference, exclude_order_id=order.id):
        print(f"[BinanceAuto] Reference '{order.reference}' already used in another approved order. Skipping auto-approve for order #{order.id}.")
        return
    _auto_approve_order(order, source_label="BinanceAuto", binance_auto=True)


def _binance_order_verification_loop():
    """Background thread: poll Binance Pay API every 30 s for pending Binance orders.

    For each pending Binance order whose item has auto_enabled=True in
    RevendedoresItemMapping, verify payment via Binance API. On confirmation,
    auto-approve and dispatch via Revendedores.
    """
    import time as _t
    _t.sleep(45)  # extra startup delay
    while not _acquire_singleton_lock(_LOCK_BINANCE_VERIFY):
        _t.sleep(30)
    while True:
        try:
            with app.app_context():
                enabled = get_config_value("binance_auto_enabled", "0")
                if enabled != "1":
                    _t.sleep(30)
                    continue
                if not BINANCE_API_KEY or not BINANCE_API_SECRET:
                    _t.sleep(60)
                    continue
                pending_orders = Order.query.filter_by(
                    method="binance", status="pending"
                ).all()
                for order in pending_orders:
                    try:
                        if _is_binance_pay_order(order):
                            continue  # las verifica el hilo de Binance Pay
                        if not _order_has_auto_recharges(order):
                            continue
                        if not order.reference:
                            continue
                        # Search from 5 minutes before order creation
                        since_ms = int(
                            (order.created_at - timedelta(minutes=5)).timestamp() * 1000
                        )
                        expected_usdt = float(order.amount or 0.0)
                        if expected_usdt <= 0:
                            continue
                        result = _binance_verify_payment(
                            order_reference=order.reference,
                            expected_usdt=expected_usdt,
                            since_ms=since_ms,
                        )
                        if result is True:
                            # Re-read from DB to avoid race with manual admin approval
                            db.session.refresh(order)
                            if (order.status or "").lower() != "pending":
                                print(f"[BinanceAuto] Order #{order.id} no longer pending (status={order.status}). Skipping.")
                                continue
                            print(f"[BinanceAuto] Payment verified for order #{order.id}. Auto-approving.")
                            _binance_auto_approve(order)
                        # None = API error, False = not found yet — both silently retry
                    except Exception as exc:
                        print(f"[BinanceAuto] Error processing order #{order.id}: {exc}")
                    _t.sleep(2)  # rate-limit between orders
        except Exception as exc:
            print(f"[BinanceAuto] Thread error: {exc}")
        _t.sleep(30)


_binance_thread = threading.Thread(target=_binance_order_verification_loop, daemon=True)
_binance_thread.start()


# ==============================
# Binance Pay Merchant (checkout directo)
# ==============================
# El cliente paga en la pantalla de Binance Pay; Binance nos avisa por webhook y
# además un hilo consulta el estado de las órdenes pendientes. En ambos casos el
# pago se confirma consultando la orden a la API (nunca confiando en el webhook).

_BINANCE_PAY_FINAL_FAIL_STATUSES = ("CANCELED", "EXPIRED", "ERROR")
_BINANCE_PAY_ORDER_TTL_MINUTES = 30


def _binance_pay_configured() -> bool:
    return bool(BINANCE_PAY_API_KEY and BINANCE_PAY_SECRET_KEY)


def _binance_pay_enabled() -> bool:
    return _binance_pay_configured() and get_config_value("binance_pay_enabled", "0") == "1"


def _binance_pay_fee_percent() -> float:
    try:
        pct = float(get_config_value("binance_pay_fee_percent", "1") or 0)
    except Exception:
        pct = 1.0
    return min(max(pct, 0.0), 20.0)


def _normalize_fee_percent(raw_value) -> str:
    try:
        pct = float(str(raw_value if raw_value is not None else "1").replace(",", ".").strip() or 0)
    except Exception:
        pct = 1.0
    return str(round(min(max(pct, 0.0), 20.0), 2))


def _binance_pay_fee_for(amount_usd: float) -> float:
    """Comisión que se suma al total, redondeada al centavo (mitad hacia arriba, igual que el checkout)."""
    fee = Decimal(str(amount_usd or 0)) * Decimal(str(_binance_pay_fee_percent())) / Decimal("100")
    return float(fee.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _pm_fee_percent() -> float:
    """Comisión bancaria del Pago Móvil que se suma al total (la cobra el BDV al comercio)."""
    try:
        pct = float(get_config_value("pm_fee_percent", "0") or 0)
    except Exception:
        pct = 0.0
    return min(max(pct, 0.0), 20.0)


def _pm_fee_for(amount_bs) -> int:
    """Comisión en Bs enteros, redondeo mitad hacia arriba (igual que el checkout)."""
    fee = Decimal(str(amount_bs or 0)) * Decimal(str(_pm_fee_percent())) / Decimal("100")
    return int(fee.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _is_binance_pay_order(order_obj) -> bool:
    if (getattr(order_obj, "method", "") or "").strip().lower() != "binance":
        return False
    try:
        return _pabilo_get_payment_state(order_obj).get("provider") == "binance_pay"
    except Exception:
        return False


def _binance_pay_request(path: str, payload: dict, timeout: float = 10.0) -> dict:
    """POST firmado a la API de Binance Pay. Devuelve el JSON o lanza RuntimeError."""
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    timestamp = str(int(time.time() * 1000))
    nonce = secrets.token_hex(16)  # 32 caracteres
    to_sign = f"{timestamp}\n{nonce}\n{body}\n"
    signature = _hmac_module.new(
        BINANCE_PAY_SECRET_KEY.encode("utf-8"),
        to_sign.encode("utf-8"),
        hashlib.sha512,
    ).hexdigest().upper()
    headers = {
        "Content-Type": "application/json",
        "BinancePay-Timestamp": timestamp,
        "BinancePay-Nonce": nonce,
        "BinancePay-Certificate-SN": BINANCE_PAY_API_KEY,
        "BinancePay-Signature": signature,
    }
    proxies = {"https": BINANCE_PROXY, "http": BINANCE_PROXY} if BINANCE_PROXY else None
    resp = _requests_lib.post(
        f"{BINANCE_PAY_BASE_URL}{path}",
        data=body.encode("utf-8"),
        headers=headers,
        proxies=proxies,
        timeout=timeout,
    )
    try:
        data = resp.json()
    except Exception:
        raise RuntimeError(f"Binance Pay HTTP {resp.status_code}: {resp.text[:200]}")
    if str(data.get("status") or "").upper() != "SUCCESS":
        raise RuntimeError(
            f"Binance Pay {data.get('code') or resp.status_code}: {data.get('errorMessage') or 'error desconocido'}"
        )
    return data.get("data") or {}


def _binance_pay_generate_trade_no() -> str:
    # Solo letras y dígitos (máx 32) — también se usa como referencia de la orden.
    return "BP" + secrets.token_hex(7).upper()


def _binance_pay_create_checkout(order_obj, base_url: str, *, fee: float = 0.0) -> dict:
    """Crea la orden en Binance Pay y guarda los datos en el estado de pago de la orden."""
    amount = round(float(order_obj.amount or 0.0), 2)
    pkg = StorePackage.query.get(order_obj.store_package_id) if order_obj.store_package_id else None
    entries = _get_order_item_entries(order_obj) or []
    title = " + ".join(
        f"{str(e.get('title') or '').strip()}" + (f" x{int(e.get('qty') or 1)}" if int(e.get("qty") or 1) > 1 else "")
        for e in entries if str(e.get("title") or "").strip()
    )
    pkg_name = (pkg.name or "").strip() if pkg else ""
    description = (f"{pkg_name} - {title}" if pkg_name and title else (title or pkg_name or f"Orden #{order_obj.id}"))[:250]
    goods_name = (title or pkg_name or f"Orden {order_obj.id}")[:250]
    thanks_url = f"{base_url}/gracias/{order_obj.id}"
    payload = {
        "env": {"terminalType": "WEB"},
        "merchantTradeNo": order_obj.reference,
        "orderAmount": amount,
        "currency": "USDT",
        "description": description,
        "goodsDetails": [{
            "goodsType": "02",
            "goodsCategory": "Z000",
            "referenceGoodsId": str(order_obj.item_id or order_obj.store_package_id or order_obj.id),
            "goodsName": goods_name,
        }],
        "returnUrl": thanks_url,
        "cancelUrl": thanks_url,
        "webhookUrl": f"{base_url}/webhook-binance-pay",
        "orderExpireTime": int((time.time() + _BINANCE_PAY_ORDER_TTL_MINUTES * 60) * 1000),
    }
    data = _binance_pay_request("/binancepay/openapi/v3/order", payload)
    checkout_url = str(data.get("universalUrl") or data.get("checkoutUrl") or "")
    state = _pabilo_get_payment_state(order_obj)
    _pabilo_set_payment_state(order_obj, {
        **state,
        "provider": "binance_pay",
        "binance_pay_prepay_id": str(data.get("prepayId") or ""),
        "binance_pay_checkout_url": checkout_url,
        "binance_pay_amount": amount,
        "binance_pay_fee": round(float(fee or 0.0), 2),
        "binance_pay_currency": "USDT",
        "binance_pay_status": "INITIAL",
    })
    db.session.commit()
    return {"checkout_url": checkout_url, "prepay_id": str(data.get("prepayId") or "")}


def _binance_pay_sync_order(order_obj, *, source_label: str = "BinancePay") -> str:
    """Consulta el estado en Binance Pay y aprueba/rechaza la orden. Devuelve el estado de Binance."""
    if not _binance_pay_configured() or not _is_binance_pay_order(order_obj):
        return ""
    if (order_obj.status or "").lower() != "pending":
        return ""
    try:
        data = _binance_pay_request(
            "/binancepay/openapi/v2/order/query",
            {"merchantTradeNo": order_obj.reference},
            timeout=6.0,
        )
    except Exception as exc:
        print(f"[{source_label}] Error consultando orden #{order_obj.id}: {exc}")
        return ""
    bp_status = str(data.get("status") or "").upper()
    state = _pabilo_get_payment_state(order_obj)
    state.update({
        "binance_pay_status": bp_status,
        "binance_pay_transaction_id": str(data.get("transactionId") or state.get("binance_pay_transaction_id") or ""),
        "last_checked_at": datetime.utcnow().isoformat(),
    })
    _pabilo_set_payment_state(order_obj, state)
    db.session.commit()

    if bp_status == "PAID":
        expected = float(state.get("binance_pay_amount") or order_obj.amount or 0.0)
        try:
            paid_amount = float(data.get("orderAmount") or 0.0)
        except Exception:
            paid_amount = 0.0
        paid_currency = str(data.get("currency") or "").upper()
        if paid_currency != "USDT" or abs(paid_amount - expected) > 0.01:
            print(f"[{source_label}] Orden #{order_obj.id}: monto/moneda no coinciden ({paid_amount} {paid_currency} vs {expected} USDT). Se deja pendiente.")
            return bp_status
        state["verified"] = True
        state["verification_id"] = state.get("binance_pay_transaction_id") or ""
        _pabilo_set_payment_state(order_obj, state)
        order_obj.payment_verified_at = datetime.utcnow()
        order_obj.capture_reference = (state.get("binance_pay_transaction_id") or "")[:120]
        db.session.commit()
        print(f"[{source_label}] Pago confirmado para la orden #{order_obj.id}. Aprobando.")
        _auto_approve_order(order_obj, source_label=source_label, binance_auto=True)
    elif bp_status in _BINANCE_PAY_FINAL_FAIL_STATUSES:
        _auto_reject_order(
            order_obj,
            reason="El pago con Binance Pay fue cancelado o expiró",
            source_label=source_label,
        )
    return bp_status


def _binance_pay_maybe_sync(order_obj, min_interval_seconds: int = 8) -> None:
    """Sincroniza bajo demanda (p. ej. desde la página de gracias) sin saturar la API."""
    if not _is_binance_pay_order(order_obj) or (order_obj.status or "").lower() != "pending":
        return
    last = str(_pabilo_get_payment_state(order_obj).get("last_checked_at") or "")
    try:
        if last and (datetime.utcnow() - datetime.fromisoformat(last)).total_seconds() < min_interval_seconds:
            return
    except Exception:
        pass
    _binance_pay_sync_order(order_obj, source_label="BinancePayPoll")


def _binance_pay_sync_loop():
    """Respaldo del webhook: consulta cada 20 s las órdenes Binance Pay pendientes."""
    import time as _t
    _t.sleep(40)
    while not _acquire_singleton_lock(_LOCK_BINANCE_PAY_SYNC):
        _t.sleep(30)
    while True:
        try:
            with app.app_context():
                if _binance_pay_configured():
                    since = datetime.utcnow() - timedelta(hours=3)
                    pending = Order.query.filter(
                        Order.method == "binance",
                        Order.status == "pending",
                        Order.created_at >= since,
                    ).all()
                    for order in pending:
                        try:
                            if _is_binance_pay_order(order):
                                _binance_pay_sync_order(order, source_label="BinancePaySync")
                        except Exception as exc:
                            try:
                                db.session.rollback()
                            except Exception:
                                pass
                            print(f"[BinancePaySync] Error en orden #{order.id}: {exc}")
                        _t.sleep(1)
        except Exception as exc:
            print(f"[BinancePaySync] Thread error: {exc}")
        _t.sleep(20)


_binance_pay_thread = threading.Thread(target=_binance_pay_sync_loop, daemon=True)
_binance_pay_thread.start()


def _ensure_automation_json_column():
    try:
        with app.app_context():
            inspector = db.inspect(db.engine)
            cols = [c['name'] for c in inspector.get_columns('orders')]
            if 'automation_json' not in cols:
                db.session.execute(db.text("ALTER TABLE orders ADD COLUMN automation_json TEXT DEFAULT ''"))
                db.session.commit()
                print("[Migration] Added automation_json column to orders table")
    except Exception as e:
        print(f"[Migration] automation_json check: {e}")

_ensure_automation_json_column()

def _ensure_direct_to_pin_column():
    try:
        with app.app_context():
            inspector = db.inspect(db.engine)
            cols = [c['name'] for c in inspector.get_columns('rev_item_mappings')]
            if 'direct_to_pin' not in cols:
                db.session.execute(db.text("ALTER TABLE rev_item_mappings ADD COLUMN direct_to_pin BOOLEAN DEFAULT FALSE"))
                db.session.commit()
                print("[Migration] Added direct_to_pin column to rev_item_mappings table")
    except Exception as e:
        print(f"[Migration] direct_to_pin check: {e}")

_ensure_direct_to_pin_column()


# ==============================
# Email helper
# ==============================
# ── Email anti-spam helpers ──────────────────────────────────────
def _friendly_from() -> str:
    """Return a 'Name <email>' From header using the site brand."""
    brand = get_config_value("site_name", "InefableStore")
    return f"{brand} <{MAIL_USER}>"


def _inject_deliverability_headers(msg) -> None:
    """Add standard headers that improve Gmail/Outlook deliverability."""
    if 'Message-ID' not in msg:
        msg['Message-ID'] = make_msgid(domain=MAIL_USER.split('@')[-1] if '@' in MAIL_USER else 'inefablestore.com')
    if 'Date' not in msg:
        msg['Date'] = formatdate(localtime=True)
    if 'Reply-To' not in msg:
        msg['Reply-To'] = MAIL_USER
    if 'X-Mailer' not in msg:
        msg['X-Mailer'] = 'InefableStore/1.0'
    if 'X-Auto-Response-Suppress' not in msg:
        msg['X-Auto-Response-Suppress'] = 'OOF, AutoReply, DR, NDR, RN, NRN'
    # List-Unsubscribe: Gmail valora positivamente este header incluso en transaccionales
    if 'List-Unsubscribe' not in msg:
        msg['List-Unsubscribe'] = f'<mailto:{MAIL_USER}?subject=unsubscribe>'
    if 'List-Id' not in msg:
        msg['List-Id'] = f'<{MAIL_USER.split("@")[-1] if "@" in MAIL_USER else "inefablestore.com"}>'
    # Overwrite From with friendly name if it's still raw
    if msg['From'] == MAIL_USER or not msg['From']:
        msg.replace_header('From', _friendly_from())
    # Make sure To is preserved


def _smtp_send_starttls(msg, to_email):
    # STARTTLS on port (default 587)
    with smtplib.SMTP(MAIL_SMTP_HOST, MAIL_SMTP_PORT, timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(MAIL_USER, (MAIL_APP_PASSWORD or '').replace(' ', ''))
        server.sendmail(MAIL_USER, to_email, msg.as_string())


def _smtp_send_ssl(msg, to_email):
    # SSL on 465 (fallback)
    port = 465
    with smtplib.SMTP_SSL(MAIL_SMTP_HOST, port, timeout=15) as server:
        server.login(MAIL_USER, (MAIL_APP_PASSWORD or '').replace(' ', ''))
        server.sendmail(MAIL_USER, to_email, msg.as_string())


def send_email(to_email: str, subject: str, body: str) -> bool:
    if not MAIL_USER or not MAIL_APP_PASSWORD or not to_email:
        return False
    try:
        msg = MIMEMultipart()
        msg['From'] = MAIL_USER
        msg['To'] = to_email
        msg['Subject'] = subject
        _inject_deliverability_headers(msg)
        msg.attach(MIMEText(body or "", 'plain'))
        try:
            _smtp_send_starttls(msg, to_email)
            return True
        except Exception:
            # Fallback to SSL 465
            _smtp_send_ssl(msg, to_email)
            return True
    except Exception:
        return False

def send_email_async(to_email: str, subject: str, body: str) -> None:
    def _runner():
        try:
            send_email(to_email, subject, body)
        except Exception:
            pass
    try:
        t = threading.Thread(target=_runner, daemon=True)
        t.start()
    except Exception:
        # fallback to sync (best effort)
        try:
            send_email(to_email, subject, body)
        except Exception:
            pass

# HTML email support
def send_email_html(to_email: str, subject: str, html_body: str, text_body: str = "") -> bool:
    if not MAIL_USER or not MAIL_APP_PASSWORD or not to_email:
        return False
    try:
        msg = MIMEMultipart('alternative')
        msg['From'] = MAIL_USER
        msg['To'] = to_email
        msg['Subject'] = subject
        _inject_deliverability_headers(msg)
        if text_body:
            msg.attach(MIMEText(text_body, 'plain', 'utf-8'))
        msg.attach(MIMEText(html_body or "", 'html', 'utf-8'))
        try:
            _smtp_send_starttls(msg, to_email)
            return True
        except Exception:
            _smtp_send_ssl(msg, to_email)
            return True
    except Exception:
        return False

def _email_style():
    """Color constants for Inefable Store email templates."""
    return {
        'bg': '#0b0f14',
        'card_bg': '#111827',
        'accent': '#1d4ed8',
        'accent_light': '#3b82f6',
        'text': '#e0e0e0',
        'muted': '#94a3b8',
        'border': '#1e293b',
        'success': '#10b981',
        'warning': '#f59e0b',
        'danger': '#ef4444',
        'white': '#ffffff',
        'font': "'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif",
    }


def _email_brand():
    return get_config_value("site_name", "InefableStore")


def _email_support_links():
    whatsapp = get_config_value("whatsapp_url", "")
    support = get_config_value("support_url", "")
    privacy = get_config_value("privacy_url", "")
    return {'whatsapp': whatsapp or '', 'support': support or '', 'privacy': privacy or ''}


def _email_wrap(title, body_content):
    """Wrap body content in a full HTML email structure."""
    s = _email_style()
    brand = _email_brand()
    sup = _email_support_links()

    links_html = ''
    if sup['whatsapp']:
        links_html += f'<a href="{sup["whatsapp"]}" style="color:{s["accent_light"]}; text-decoration:none; margin-right:16px;">WhatsApp</a>'
    if sup['support']:
        links_html += f'<a href="{sup["support"]}" style="color:{s["accent_light"]}; text-decoration:none; margin-right:16px;">Soporte</a>'
    if sup['privacy']:
        links_html += f'<a href="{sup["privacy"]}" style="color:{s["accent_light"]}; text-decoration:none;">Privacidad</a>'

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
</head>
<body style="margin:0; padding:0; background-color:{s['bg']}; font-family:{s['font']}; color:{s['text']}; -webkit-text-size-adjust:100%;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{s['bg']};">
<tr><td align="center" style="padding:24px 16px;">

<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px; width:100%; background-color:{s['card_bg']}; border-radius:12px; overflow:hidden; border:1px solid {s['border']};">

<!-- Header -->
<tr>
<td style="background: linear-gradient(135deg, {s['accent']} 0%, #1e40af 100%); padding:28px 32px; text-align:center;">
    <h1 style="margin:0; font-size:24px; font-weight:700; color:{s['white']}; letter-spacing:0.5px;">{brand}</h1>
</td>
</tr>

<!-- Body -->
<tr>
<td style="padding:32px 32px 24px 32px;">
    {body_content}
</td>
</tr>

<!-- Footer -->
<tr>
<td style="padding:20px 32px 28px 32px; border-top:1px solid {s['border']}; text-align:center;">
    {f'<p style="margin:0 0 8px 0; font-size:13px; color:{s["muted"]};">¿Necesitas ayuda?</p><p style="margin:0 0 12px 0; font-size:13px;">{links_html}</p>' if links_html else ''}
    <p style="margin:0; font-size:12px; color:{s['muted']};">&copy; {now_ve().year} {brand} &mdash; Todos los derechos reservados</p>
</td>
</tr>

</table>
</td></tr></table>
</body>
</html>"""


def _email_detail_row(label, value, value_color=None):
    """Single detail row for order info tables."""
    s = _email_style()
    vc = value_color or s['white']
    return f"""<tr>
<td style="padding:8px 0; color:{s['muted']}; font-size:14px; border-bottom:1px solid {s['border']}; width:40%;">{label}</td>
<td style="padding:8px 0; color:{vc}; font-size:14px; font-weight:600; border-bottom:1px solid {s['border']}; text-align:right;">{value}</td>
</tr>"""


def _email_status_badge(label, color):
    """Inline status badge."""
    return f'<span style="display:inline-block; padding:4px 14px; background-color:{color}; color:#fff; border-radius:20px; font-size:13px; font-weight:600; letter-spacing:0.3px;">{label}</span>'


def _email_code_block(codes):
    """Render delivery code(s) as a highlighted block."""
    s = _email_style()
    if not codes:
        return ''
    rows = []
    for idx, c in enumerate(codes, start=1):
        label = 'Tu codigo' if len(codes) == 1 else f'Codigo #{idx}'
        rows.append(f"""
<div style="margin:{('16' if idx > 1 else '24')}px 0 0 0; padding:20px; background-color:#0b0f14; border:2px dashed {s['accent']}; border-radius:10px; text-align:center;">
    <p style="margin:0 0 8px 0; font-size:13px; color:{s['muted']}; text-transform:uppercase; letter-spacing:1px;">{label}</p>
    <p style="margin:0; font-size:28px; font-weight:700; color:{s['accent_light']}; letter-spacing:2px; font-family:monospace;">{c}</p>
    <p style="margin:8px 0 0 0; font-size:12px; color:{s['muted']};">Copia este codigo y canjealo en la plataforma correspondiente</p>
</div>""")
    return "\n".join(rows)


def _email_items_rows(o):
    """Build detail rows and compute metadata for multi-item or single-item orders."""
    items_html = ''
    qty_total = 1
    try:
        if (o.items_json or '').strip():
            items = json.loads(o.items_json or '[]')
            if isinstance(items, list) and items:
                qty_total = sum(int(ent.get('qty') or 1) for ent in items)
                for ent in items:
                    t = ent.get('title', 'N/A')
                    q = int(ent.get('qty') or 1)
                    try:
                        p = float(ent.get('price') or 0.0)
                    except Exception:
                        p = 0.0
                    items_html += _email_detail_row(f'{q} x', f'{t} - ${p:.2f} c/u')
    except Exception:
        pass
    return items_html, qty_total


def _email_delivery_codes(o):
    """Extract delivery codes from an order."""
    codes = []
    try:
        if (o.delivery_codes_json or '').strip():
            parsed = json.loads(o.delivery_codes_json or '[]')
            if isinstance(parsed, list):
                codes = [str(x or '').strip() for x in parsed if str(x or '').strip()]
        if not codes and (o.delivery_code or '').strip():
            codes = [o.delivery_code.strip()]
    except Exception:
        pass
    if not codes:
        # Entrega automática (p. ej. Roblox vía Revendedores): los PINs quedan
        # en automation_json, no en delivery_codes_json.
        try:
            state = json.loads(o.automation_json or "{}")
            units = state.get("units") if isinstance(state, dict) else None
            for unit in units or []:
                if not isinstance(unit, dict) or (unit.get("status") or "") != "completed":
                    continue
                pins = unit.get("pins")
                unit_codes = [str(p).strip() for p in (pins if isinstance(pins, list) else []) if str(p).strip()]
                if not unit_codes and str(unit.get("pin_code") or "").strip():
                    unit_codes = [str(unit.get("pin_code")).strip()]
                for code in unit_codes:
                    if code not in codes:
                        codes.append(code)
        except Exception:
            pass
    return codes


# ──────────────────────────────────────────────────────────────────────
# Email subject helper — friendly subjects to avoid spam filters
# ──────────────────────────────────────────────────────────────────────

def _email_subject_for_order(order: 'Order', pkg: 'StorePackage' or None, brand: str) -> str:
    """Return a natural, non-spammy subject depending on order type."""
    is_gift = (pkg and pkg.category or '').lower() == 'gift' if pkg else False
    if is_gift:
        return f"Tu codigo de regalo - {brand}"
    return f"Orden #{order.id} aprobada - {brand}"


# ──────────────────────────────────────────────────────────────────────
# ORDEN APROBADA - se envia al cliente
# ──────────────────────────────────────────────────────────────────────

def build_order_approved_email(o: 'Order', pkg: 'StorePackage', it: 'GamePackageItem'):
    s = _email_style()
    brand = _email_brand()
    juego = (pkg.name if pkg else '').strip()
    item_t = (it.title if it else 'N/A')
    monto = f"{o.amount} {o.currency}"
    is_gift = (pkg.category or '').lower() == 'gift' if pkg else False

    codes = _email_delivery_codes(o)
    code_html = _email_code_block(codes)
    items_html, qty_total = _email_items_rows(o)
    qty_label = 'Cantidad de tarjetas' if is_gift else 'Recargas totales'

    body = f"""
<h2 style="margin:0 0 8px 0; font-size:20px; color:{s['white']};">{'Gift enviado' if is_gift else 'Recarga Exitosa'}</h2>
<p style="margin:0 0 20px 0; font-size:15px; color:{s['text']}; line-height:1.6;">
    Tu orden <strong style="color:{s['accent_light']};">#{o.id}</strong> ha sido procesada exitosamente.
    {('Aqui tienes tu codigo:' if codes else 'Tu recarga ha sido aplicada.')}
</p>

{_email_status_badge('Completada', s['success'])}

{code_html}

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:20px;">
{_email_detail_row('Orden', f'#{o.id}')}
{_email_detail_row('Juego', juego or 'N/A')}
{items_html if items_html else _email_detail_row('Paquete', item_t)}
{_email_detail_row(qty_label, str(qty_total))}
{_email_detail_row('Monto', monto, s['accent_light'])}
{_email_detail_row('Jugador', o.customer_name or o.customer_id or 'N/A') if o.customer_id else ''}
</table>

<p style="margin:24px 0 0 0; font-size:14px; color:{s['text']}; line-height:1.5;">
    Gracias por tu compra! Esperamos verte pronto de nuevo.
</p>
"""

    html = _email_wrap(f'Orden #{o.id} aprobada - {brand}', body)

    # Plain text fallback
    try:
        lines = [f"Orden #{o.id} aprobada\n", f"Juego: {juego}", f"Paquete: {item_t}"]
        if (o.items_json or '').strip():
            items = json.loads(o.items_json or '[]')
            if isinstance(items, list) and items:
                lines.append("Paquetes:")
                for ent in items:
                    t = ent.get('title')
                    q = int(ent.get('qty') or 1)
                    try:
                        p = float(ent.get('price') or 0.0)
                    except Exception:
                        p = 0.0
                    lines.append(f" - {q} x {t} (${p:.2f} c/u)")
        lines.append(f"{qty_label}: {qty_total}")
        lines.append(f"Monto: {monto}")
        if codes:
            for i, c in enumerate(codes, start=1):
                label = 'Codigo' if len(codes) == 1 else f'Codigo #{i}'
                lines.append(f"{label}: {c}")
        lines.append(f"\nGracias por tu compra!\n- {brand}")
        text = "\n".join(lines)
    except Exception:
        text = f"Orden #{o.id} aprobada - {juego} - {monto}\nGracias por tu compra!\n- {brand}"
    return html, text


# ──────────────────────────────────────────────────────────────────────
# ORDEN CREADA - se envia al cliente
# ──────────────────────────────────────────────────────────────────────

def build_order_created_email(o: 'Order', pkg: 'StorePackage', it: 'GamePackageItem'):
    s = _email_style()
    brand = _email_brand()
    juego = (pkg.name if pkg else '').strip()
    item_t = (it.title if it else 'N/A')
    monto = f"{o.amount} {o.currency}"

    body = f"""
<h2 style="margin:0 0 8px 0; font-size:20px; color:{s['white']};">Orden recibida!</h2>
<p style="margin:0 0 20px 0; font-size:15px; color:{s['text']}; line-height:1.6;">
    Hemos recibido tu orden <strong style="color:{s['accent_light']};">#{o.id}</strong>.
    Estamos verificando tu pago. Te notificaremos cuando sea procesada.
</p>

{_email_status_badge('Pendiente de verificacion', s['warning'])}

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:24px;">
{_email_detail_row('Orden', f'#{o.id}')}
{_email_detail_row('Juego', juego or 'N/A')}
{_email_detail_row('Paquete', item_t)}
{_email_detail_row('Monto', monto, s['accent_light'])}
{_email_detail_row('Metodo de pago', (o.method or '').upper())}
{_email_detail_row('Referencia', o.reference or 'N/A')}
{_email_detail_row('Jugador', o.customer_name or o.customer_id or 'N/A') if o.customer_id else ''}
</table>

<p style="margin:24px 0 0 0; font-size:13px; color:{s['muted']}; line-height:1.5;">
    El tiempo de procesamiento habitual es de <strong>5 a 30 minutos</strong> en horario de atencion.
    Recibiras un correo cuando tu orden sea aprobada.
</p>
"""

    html = _email_wrap(f'Orden #{o.id} recibida - {brand}', body)

    text = (
        f"Orden recibida!\n\n"
        f"Tu orden #{o.id} ha sido registrada.\n"
        f"Juego: {juego}\nPaquete: {item_t}\nMonto: {monto}\n"
        f"Metodo: {(o.method or '').upper()}\nReferencia: {o.reference or 'N/A'}\n\n"
        f"Estamos verificando tu pago. Te notificaremos cuando sea procesada.\n\n- {brand}"
    )
    return html, text


# ──────────────────────────────────────────────────────────────────────
# ORDEN RECHAZADA - se envia al cliente
# ──────────────────────────────────────────────────────────────────────

def build_order_rejected_email(o: 'Order', pkg: 'StorePackage', it: 'GamePackageItem', reason=''):
    s = _email_style()
    brand = _email_brand()
    juego = (pkg.name if pkg else '').strip()
    item_t = (it.title if it else 'N/A')
    monto = f"{o.amount} {o.currency}"
    reason_text = reason or ''

    reason_html = ''
    if reason_text:
        reason_html = f"""
<div style="margin:20px 0; padding:16px; background-color:rgba(239,68,68,0.1); border-left:4px solid {s['danger']}; border-radius:6px;">
    <p style="margin:0 0 4px 0; font-size:12px; color:{s['danger']}; text-transform:uppercase; letter-spacing:0.5px; font-weight:600;">Motivo</p>
    <p style="margin:0; font-size:14px; color:{s['text']}; line-height:1.5;">{reason_text}</p>
</div>
"""

    body = f"""
<h2 style="margin:0 0 8px 0; font-size:20px; color:{s['white']};">Orden rechazada</h2>
<p style="margin:0 0 20px 0; font-size:15px; color:{s['text']}; line-height:1.6;">
    Lamentamos informarte que tu orden <strong style="color:{s['accent_light']};">#{o.id}</strong>
    no pudo ser procesada.
</p>

{_email_status_badge('Rechazada', s['danger'])}

{reason_html}

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:20px;">
{_email_detail_row('Orden', f'#{o.id}')}
{_email_detail_row('Juego', juego or 'N/A')}
{_email_detail_row('Paquete', item_t)}
{_email_detail_row('Monto', monto, s['accent_light'])}
{_email_detail_row('Referencia', o.reference or 'N/A')}
</table>

<p style="margin:24px 0 0 0; font-size:14px; color:{s['text']}; line-height:1.5;">
    Si crees que esto es un error, por favor contactanos con tu numero de orden para que podamos revisar tu caso.
</p>
"""

    html = _email_wrap(f'Orden #{o.id} rechazada - {brand}', body)

    text = (
        f"Orden rechazada\n\n"
        f"Tu orden #{o.id} no pudo ser procesada.\n"
        + (f"Motivo: {reason_text}\n" if reason_text else "")
        + f"Juego: {juego}\nPaquete: {item_t}\nMonto: {monto}\n"
        f"Referencia: {o.reference or 'N/A'}\n\n"
        f"Si crees que es un error, contactanos con tu numero de orden.\n\n- {brand}"
    )
    return html, text


# ──────────────────────────────────────────────────────────────────────
# ADMIN - notificacion de nueva orden
# ──────────────────────────────────────────────────────────────────────

def build_admin_new_order_email(o: 'Order', pkg: 'StorePackage', it: 'GamePackageItem'):
    s = _email_style()
    brand = _email_brand()
    monto = f"{o.amount} {o.currency}"
    juego = (pkg.name if pkg else '').strip()
    item_t = (it.title if it else 'N/A')

    items_html, qty_total = _email_items_rows(o)

    body = f"""
<h2 style="margin:0 0 8px 0; font-size:20px; color:{s['white']};">Nueva orden recibida</h2>
<p style="margin:0 0 20px 0; font-size:15px; color:{s['text']}; line-height:1.6;">
    Se ha registrado una nueva orden <strong style="color:{s['accent_light']};">#{o.id}</strong>
    que requiere tu atencion.
</p>

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:16px;">
{_email_detail_row('Orden', f'#{o.id}')}
{_email_detail_row('Juego', juego or 'N/A')}
{items_html if items_html else _email_detail_row('Paquete', item_t)}
{_email_detail_row('Monto', monto, s['accent_light'])}
{_email_detail_row('Metodo', (o.method or '').upper())}
{_email_detail_row('Referencia', o.reference or 'N/A')}
{_email_detail_row('Email cliente', o.email or 'N/A')}
{_email_detail_row('Telefono', o.phone or 'N/A')}
{_email_detail_row('ID Jugador', o.customer_id or 'N/A') if o.customer_id else ''}
{_email_detail_row('Varios IDs', _order_players_text(o)) if _order_players_text(o) else ''}
{_email_detail_row('Nickname', o.customer_name or 'N/A') if o.customer_name else ''}
{_email_detail_row('Zona ID', o.customer_zone) if o.customer_zone else ''}
{_email_detail_row('Codigo afiliado', o.special_code) if o.special_code else ''}
</table>

<div style="margin-top:24px; text-align:center;">
    <p style="margin:0; font-size:14px; color:{s['muted']};">Ingresa al panel de administracion para procesar esta orden.</p>
</div>
"""

    html = _email_wrap(f'Nueva orden #{o.id} - {brand}', body)

    text = (
        f"Nueva orden recibida\n\n"
        f"Orden: #{o.id}\nJuego: {juego}\nPaquete: {item_t}\n"
        f"Monto: {monto}\nMetodo: {(o.method or '').upper()}\n"
        f"Referencia: {o.reference or 'N/A'}\nEmail: {o.email or 'N/A'}\n"
        + (f"Jugador: {o.customer_name or o.customer_id}\n" if o.customer_id else "")
        + (f"Codigo afiliado: {o.special_code}\n" if o.special_code else "")
        + f"\nIngresa al panel de administracion para procesar esta orden.\n\n- {brand}"
    )
    return html, text


def amount_to_usd(amount: float, currency: str) -> float:
    """Convert a numeric amount to USD using configured exchange rate when currency is local.

    Currently the store supports BsD as local currency using the key
    "exchange_rate_bsd_per_usd". If the currency is already USD or the
    rate is missing/invalid, the amount is returned as-is.
    """
    try:
        amt = float(amount or 0.0)
    except Exception:
        amt = 0.0
    cur = (currency or "USD").upper()
    if cur == "USD":
        return amt
    # Treat any non-USD as local (BsD/VES) and use configured rate
    try:
        rate_str = get_config_value("exchange_rate_bsd_per_usd", "0")
        rate = float(rate_str or 0.0)
    except Exception:
        rate = 0.0
    if rate <= 0:
        return 0.0
    return round(amt / rate, 2)


def amount_from_usd(amount_usd: float, currency: str) -> float:
    """Convert a USD amount into the order currency using the configured rate."""
    try:
        usd_amount = Decimal(str(amount_usd or 0.0))
    except Exception:
        usd_amount = Decimal("0")
    cur = (currency or "USD").upper()
    if cur == "USD":
        return float(usd_amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    try:
        rate = Decimal(str(get_config_value("exchange_rate_bsd_per_usd", "0") or "0"))
    except Exception:
        rate = Decimal("0")
    if rate <= 0:
        return 0.0
    return int((usd_amount * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def get_stats_period_bounds(for_dt: datetime | None = None) -> tuple[datetime, datetime]:
    """Return the weekly stats window [start, end) in naive UTC."""
    if for_dt is None:
        ve_now = now_ve()
    else:
        base_dt = for_dt
        if base_dt.tzinfo is None:
            base_dt = base_dt.replace(tzinfo=timezone.utc)
        ve_now = base_dt.astimezone(VE_TIMEZONE)

    days_since_sunday = (ve_now.weekday() - 6) % 7
    ve_candidate = ve_now.replace(hour=17, minute=0, second=0, microsecond=0) - timedelta(days=days_since_sunday)
    if ve_now < ve_candidate:
        ve_candidate = ve_candidate - timedelta(days=7)

    utc_start = ve_candidate.astimezone(timezone.utc).replace(tzinfo=None)
    utc_end = (ve_candidate + timedelta(days=7)).astimezone(timezone.utc).replace(tzinfo=None)
    return utc_start, utc_end


def get_stats_reset_cutoff() -> datetime:
    """Return the datetime (naive, UTC) of the last weekly reset at 17:00 VET (GMT-4).

    Regla de negocio: el corte semanal es el domingo a las 17:00 hora de Venezuela.
    Para comparar con columnas almacenadas como naive UTC (datetime.utcnow()),
    se convierte el corte a UTC y se retorna naive.
    """
    return get_stats_period_bounds()[0]


class StorePackage(db.Model):
    __tablename__ = "store_packages"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    image_path = db.Column(db.String(300), nullable=False)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # category: 'mobile' (JUEGOS MOBILE) or 'gift' (GIFT CARDS)
    category = db.Column(db.String(20), default="mobile")
    description = db.Column(db.Text, default="")
    # independent description for special items (shown in 'Leer')
    special_description = db.Column(db.Text, default="")
    # whether this game requires an extra Zone ID (INTEGER on PG via ALTER TABLE)
    requires_zone_id = db.Column(db.Integer, default=0)
    # whether this game delivers PINs directly (gift cards) — skips player ID in checkout
    direct_to_pin = db.Column(db.Integer, default=0)
    sort_order = db.Column(db.Integer, default=0)
    # Sub-category labels for the item filter tabs (e.g. "Diamantes" / "Tarjetas")
    subcat_label_a = db.Column(db.String(60), default="Diamantes")
    subcat_label_b = db.Column(db.String(60), default="Tarjetas")

class GamePackageItem(db.Model):
    __tablename__ = "game_packages"
    id = db.Column(db.Integer, primary_key=True)
    store_package_id = db.Column(db.Integer, db.ForeignKey("store_packages.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    subtitle = db.Column(db.String(200), default="")
    description = db.Column(db.Text, default="")
    price = db.Column(db.Float, default=0.0)
    profit_net_usd = db.Column(db.Float, default=0.0)
    # Optional small label/badge to show on the package (e.g., HOT, NEW)
    sticker = db.Column(db.String(50), default="")
    # Optional small icon shown next to the item title in details page
    icon_path = db.Column(db.String(300), default="")
    # When True, discount codes do not apply to this item
    no_discount = db.Column(db.Boolean, default=False)
    # Puntos que gana el comprador (con sesión) por cada unidad comprada
    points_reward = db.Column(db.Integer, default=0)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Sub-category: False = label_a (e.g. Diamantes), True = label_b (e.g. Tarjetas)
    is_subcat_b = db.Column(db.Boolean, default=False)
    # Posición del paquete dentro de su juego (menor = primero). Se edita con ↑↓ en el admin.
    sort_order = db.Column(db.Integer, default=0)


class RevendedoresCatalogItem(db.Model):
    __tablename__ = "rev_catalog_items"
    id = db.Column(db.Integer, primary_key=True)
    remote_product_id = db.Column(db.Integer, nullable=True)
    remote_product_name = db.Column(db.String(200), default="")
    remote_package_id = db.Column(db.Integer, nullable=False)
    remote_package_name = db.Column(db.String(250), default="")
    active = db.Column(db.Boolean, default=True)
    raw_json = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("remote_product_id", "remote_package_id", name="uq_rev_product_package"),
    )


class RevendedoresItemMapping(db.Model):
    __tablename__ = "rev_item_mappings"
    id = db.Column(db.Integer, primary_key=True)
    store_package_id = db.Column(db.Integer, nullable=False)
    store_item_id = db.Column(db.Integer, unique=True, nullable=False)
    remote_product_id = db.Column(db.Integer, nullable=True)
    remote_package_id = db.Column(db.Integer, nullable=False)
    remote_label = db.Column(db.String(250), default="")
    auto_enabled = db.Column(db.Boolean, default=False)
    direct_to_script = db.Column(db.Boolean, default=False)
    direct_to_pin = db.Column(db.Boolean, default=False)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class ImageAsset(db.Model):
    __tablename__ = "images"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    path = db.Column(db.String(300), nullable=False)  # relative path under static/img or uploads
    alt_text = db.Column(db.String(200), default="")
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)

class AppConfig(db.Model):
    __tablename__ = "config"
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False)
    value = db.Column(db.Text, default="")

class SpecialUser(db.Model):
    __tablename__ = "special_users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), default="")
    code = db.Column(db.String(80), unique=True, nullable=False)
    secondary_code = db.Column(db.String(80), unique=True, nullable=True)
    email = db.Column(db.String(200), unique=True, nullable=True)
    password_hash = db.Column(db.String(300), nullable=True)
    balance = db.Column(db.Float, default=0.0)  # earned commissions in USD
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Discount for the customer (applied to all products)
    discount_percent = db.Column(db.Float, default=0.0)  # percent discount the buyer gets
    # Commission for the affiliate (earned on each approved sale)
    commission_percent = db.Column(db.Float, default=10.0)  # percent the affiliate earns
    scope = db.Column(db.String(20), default="all")  # 'all' | 'package'
    scope_package_id = db.Column(db.Integer, nullable=True)
    # Mini influencer support
    kind = db.Column(db.String(20), default="affiliate")  # 'affiliate' | 'mini'
    status = db.Column(db.String(20), default="approved")  # 'pending' | 'approved' | 'rejected'
    channel_url = db.Column(db.String(400), default="")
    bonus_usd = db.Column(db.Float, default=0.0)  # cumulative bonuses granted by admin
    ranks_paid = db.Column(db.Text, default="")  # comma separated rank names already paid


class AffiliateWithdrawal(db.Model):
    __tablename__ = "affiliate_withdrawals"
    id = db.Column(db.Integer, primary_key=True)
    affiliate_id = db.Column(db.Integer, nullable=False)
    amount_usd = db.Column(db.Float, nullable=False, default=0.0)
    method = db.Column(db.String(20), default="pm")  # pm | binance | zinli
    pm_bank = db.Column(db.String(120), default="")
    pm_name = db.Column(db.String(200), default="")
    pm_phone = db.Column(db.String(80), default="")
    pm_id = db.Column(db.String(40), default="")
    binance_email = db.Column(db.String(200), default="")
    binance_phone = db.Column(db.String(80), default="")
    zinli_email = db.Column(db.String(200), default="")
    zinli_tag = db.Column(db.String(80), default="")
    status = db.Column(db.String(20), default="pending")  # pending | approved | rejected
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    processed_at = db.Column(db.DateTime, nullable=True)


class MiniVideo(db.Model):
    """A video link submitted by a mini influencer to prove reach."""
    __tablename__ = "mini_videos"
    id = db.Column(db.Integer, primary_key=True)
    special_user_id = db.Column(db.Integer, nullable=False)
    url = db.Column(db.String(500), nullable=False)
    platform = db.Column(db.String(20), default="")  # tiktok | youtube | instagram | otro
    views_declared = db.Column(db.Integer, default=0)
    status = db.Column(db.String(20), default="pending")  # pending | approved | rejected
    reward_usd = db.Column(db.Float, default=0.0)
    note = db.Column(db.String(300), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_at = db.Column(db.DateTime, nullable=True)


class SpecialCodeUsage(db.Model):
    __tablename__ = "special_code_usages"
    id = db.Column(db.Integer, primary_key=True)
    special_user_id = db.Column(db.Integer, nullable=False)
    code = db.Column(db.String(80), nullable=False)  # normalized (lower)
    customer_id = db.Column(db.String(120), nullable=False)
    order_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("code", "customer_id", name="uq_special_code_customer"),
    )


class ProfitSnapshot(db.Model):
    __tablename__ = "profit_snapshots"
    id = db.Column(db.Integer, primary_key=True)
    period_start = db.Column(db.DateTime, nullable=False)
    period_end = db.Column(db.DateTime, nullable=False)
    profit_usd = db.Column(db.Float, default=0.0)
    commission_usd = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class SmileOneConnection(db.Model):
    __tablename__ = "smileone_connections"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    page_url = db.Column(db.String(400), nullable=False)
    store_package_id = db.Column(db.Integer, nullable=False)
    smile_pid = db.Column(db.String(60), default="")
    server_id = db.Column(db.String(60), default="-1")
    product_slug = db.Column(db.String(120), default="")
    requires_zone = db.Column(db.Boolean, default=False)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def resolve_special_user_for_code(raw_code: str):
    code = (raw_code or "").strip()
    if not code:
        return None, False
    lowered = code.lower()
    su = SpecialUser.query.filter(
        db.func.lower(SpecialUser.code) == lowered,
        SpecialUser.active == True,
    ).first()
    if su:
        return su, False
    su = SpecialUser.query.filter(
        db.func.lower(SpecialUser.secondary_code) == lowered,
        SpecialUser.active == True,
    ).first()
    if su:
        return su, True
    return None, False


def _resolve_affiliate_for_order(order_obj):
    try:
        if getattr(order_obj, "special_user_id", None):
            su = SpecialUser.query.get(order_obj.special_user_id)
            if su:
                return su
    except Exception:
        pass
    try:
        if getattr(order_obj, "special_code", ""):
            su, _ = resolve_special_user_for_code(order_obj.special_code)
            return su
    except Exception:
        pass
    return None


def _affiliate_commission_subtotal_usd(order_obj) -> float:
    subtotal = 0.0
    try:
        if (order_obj.items_json or "").strip():
            items = json.loads(order_obj.items_json or "[]")
            if isinstance(items, list) and items:
                for ent in items:
                    qty = max(int(ent.get("qty") or 1), 1)
                    subtotal += float(ent.get("price") or 0.0) * qty
    except Exception:
        subtotal = 0.0

    if subtotal <= 0 and getattr(order_obj, "item_id", None):
        try:
            item = GamePackageItem.query.get(order_obj.item_id)
            if item:
                subtotal = float(item.price or 0.0)
        except Exception:
            pass

    if subtotal <= 0:
        try:
            subtotal = float(order_obj.price or 0.0)
        except Exception:
            subtotal = 0.0

    if subtotal <= 0:
        try:
            subtotal = float(amount_to_usd(order_obj.amount or 0.0, order_obj.currency or "USD") or 0.0)
        except Exception:
            subtotal = 0.0

    return round(max(subtotal, 0.0), 2)


def _credit_affiliate_commission(order_obj) -> bool:
    try:
        # Una orden pagada con credito no genera comision: seria pagarle al mini
        # por comprarse a si mismo, o sea crear saldo de la nada.
        if _order_paid_with_credit(order_obj):
            return False
        su = _resolve_affiliate_for_order(order_obj)
        if not su or not su.active:
            return False

        scope_ok = True
        if (su.scope or "all") == "package":
            try:
                scope_ok = (su.scope_package_id == order_obj.store_package_id)
            except Exception:
                scope_ok = False
        if not scope_ok:
            return False

        comm_pct = float(su.commission_percent or 0.0)
        subtotal = _affiliate_commission_subtotal_usd(order_obj)
        if comm_pct <= 0 or subtotal <= 0:
            return False

        inc = round(subtotal * (comm_pct / 100.0), 2)
        su.balance = round(float(su.balance or 0.0) + inc, 2)
        db.session.commit()
        return True
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        return False


def _special_code_uses(su) -> int:
    """How many approved/delivered orders were placed with this affiliate's codes."""
    try:
        from sqlalchemy import or_
        code_filters = [db.func.lower(Order.special_code) == (su.code or "").lower()]
        if (su.secondary_code or "").strip():
            code_filters.append(db.func.lower(Order.special_code) == su.secondary_code.lower())
        return int(Order.query.filter(
            Order.status.in_(["approved", "delivered"]),
            or_(Order.special_user_id == su.id, *code_filters)
        ).count())
    except Exception:
        return 0


def _mini_videos_pending_count(su_id: int) -> int:
    try:
        return int(MiniVideo.query.filter_by(special_user_id=su_id, status="pending").count())
    except Exception:
        return 0


def _detect_video_platform(url: str) -> str:
    u = (url or "").lower()
    if "tiktok." in u:
        return "tiktok"
    if "youtube." in u or "youtu.be" in u:
        return "youtube"
    if "instagram." in u:
        return "instagram"
    if "facebook." in u or "fb.watch" in u:
        return "facebook"
    if "kwai" in u:
        return "kwai"
    return "otro"


def _mini_video_payload(v, tiers=None) -> dict:
    views = int(v.views_declared or 0)
    tier = _tier_for_views(views, tiers)
    return {
        "id": v.id,
        "url": v.url,
        "platform": v.platform or "otro",
        "views_declared": views,
        "status": v.status or "pending",
        "reward_usd": float(v.reward_usd or 0.0),
        "note": v.note or "",
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "reviewed_at": v.reviewed_at.isoformat() if v.reviewed_at else None,
        # What the tier table says this view count is worth — a reference, not a payment
        "tier_reward_usd": float(tier["reward"]) if tier else 0.0,
        "tier_label": _tier_label(tier) if tier else "Sin tramo",
    }


def _tier_label(tier) -> str:
    if not tier:
        return "Sin tramo"
    if tier.get("max") is None:
        return f"{tier['min']:,}+".replace(",", ".")
    return f"{tier['min']:,} - {tier['max']:,}".replace(",", ".")


def _order_paid_with_credit(order_obj) -> bool:
    try:
        return bool(getattr(order_obj, "credit_user_id", None))
    except Exception:
        return False


def _try_debit_special_user_credit(su_id: int, amount_usd: float) -> bool:
    """Atomically take *amount_usd* out of the balance, only if it covers it.

    Same reasoning as _try_transition_order_to_approved: two tabs (or a double
    click, or two workers) can both read balance=10 and both think they can
    afford a $10 order. The conditional UPDATE only succeeds for whoever gets
    there first; the loser sees rowcount=0 and is told there are no funds.
    Does NOT commit: the caller commits the debit together with the order so a
    retry can never charge twice.
    """
    amount = round(float(amount_usd or 0.0), 2)
    if amount <= 0:
        return False
    updated = db.session.query(SpecialUser).filter(
        SpecialUser.id == su_id,
        SpecialUser.balance >= amount,
    ).update({"balance": SpecialUser.balance - amount}, synchronize_session=False)
    return bool(updated)


def _refund_order_credit(order_obj, *, reason: str = "") -> float:
    """Give the credit back for a redemption that could not be delivered.

    Idempotent: the conditional UPDATE on credit_refunded_at means a second
    call (retry, admin rejecting an already-refunded order) returns 0.0
    instead of paying twice.
    """
    try:
        if not _order_paid_with_credit(order_obj):
            return 0.0
        amount = round(float(getattr(order_obj, "credit_amount_usd", 0.0) or 0.0), 2)
        if amount <= 0:
            return 0.0
        marked = db.session.query(Order).filter(
            Order.id == order_obj.id,
            Order.credit_refunded_at.is_(None),
        ).update({"credit_refunded_at": datetime.utcnow()}, synchronize_session=False)
        if not marked:
            return 0.0
        db.session.query(SpecialUser).filter(
            SpecialUser.id == order_obj.credit_user_id,
        ).update({"balance": SpecialUser.balance + amount}, synchronize_session=False)
        db.session.commit()
        try:
            db.session.refresh(order_obj)
        except Exception:
            pass
        su = SpecialUser.query.get(order_obj.credit_user_id)
        try:
            if su and su.email:
                send_email(
                    su.email,
                    f"Te devolvimos el crédito de la orden #{order_obj.id}",
                    "\n".join([
                        f"No pudimos completar la recarga de la orden #{order_obj.id}.",
                        f"Te reintegramos ${amount:.2f} USD a tu saldo.",
                        f"Saldo actual: ${float(su.balance or 0.0):.2f} USD",
                        (f"Motivo: {reason}" if reason else ""),
                    ]).strip(),
                )
        except Exception:
            pass
        try:
            to_addr = get_config_value("admin_notify_email", ADMIN_NOTIFY_EMAIL or ADMIN_EMAIL)
            send_email(to_addr, f"Canje reintegrado: orden #{order_obj.id}", "\n".join([
                f"Se devolvio ${amount:.2f} USD de credito por la orden #{order_obj.id}.",
                f"Mini: {(su.name if su else '')} ({(su.code if su else '')})",
                (f"Motivo: {reason}" if reason else ""),
            ]).strip())
        except Exception:
            pass
        return amount
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        return 0.0


def _credit_special_user_bonus(su, amount_usd: float) -> float:
    """Add a bonus to an affiliate/mini: goes to the withdrawable balance and to the bonus tally."""
    inc = round(float(amount_usd or 0.0), 2)
    if inc <= 0:
        return 0.0
    su.balance = round(float(su.balance or 0.0) + inc, 2)
    su.bonus_usd = round(float(su.bonus_usd or 0.0) + inc, 2)
    return inc


# ==============================
# Mini influencer tiers
# Two ladders, both editable from the admin panel:
#   - view tiers: how much a video is worth according to its views
#   - ranks: a bonus unlocked by the number of times the code gets used
# The amounts are only a reference: the admin always confirms the payout by hand.
# ==============================
CFG_MINI_VIEW_TIERS = "mini_view_tiers"
CFG_MINI_RANKS = "mini_ranks"
# Interruptor del modulo de videos: cuando esta apagado el mini no puede enviar
# videos ni ve la tabla de bonos por vistas en su panel.
CFG_MINI_VIDEOS_ENABLED = "mini_videos_enabled"

DEFAULT_MINI_VIEW_TIERS = [
    {"min": 1000, "max": 3999, "reward": 0.86},
    {"min": 4000, "max": 9999, "reward": 2.84},
    {"min": 10000, "max": 29999, "reward": 4.02},
    {"min": 30000, "max": 49999, "reward": 7.46},
    {"min": 50000, "max": 99999, "reward": 14.65},
    {"min": 100000, "max": 249999, "reward": 36.90},
    {"min": 250000, "max": 499999, "reward": 75.00},
    {"min": 500000, "max": None, "reward": 145.00},
]

DEFAULT_MINI_RANKS = [
    {"name": "Bronce", "uses": 100, "bonus": 5.0},
    {"name": "Plata", "uses": 250, "bonus": 12.0},
    {"name": "Oro", "uses": 500, "bonus": 25.0},
]


def _sanitize_view_tiers(raw) -> list:
    out = []
    for ent in (raw or []):
        try:
            vmin = int(float(ent.get("min") or 0))
            vmax_raw = ent.get("max")
            vmax = None if vmax_raw in (None, "", "null") else int(float(vmax_raw))
            reward = round(float(ent.get("reward") or 0.0), 2)
        except Exception:
            continue
        if vmin < 0 or reward < 0:
            continue
        if vmax is not None and vmax < vmin:
            continue
        out.append({"min": vmin, "max": vmax, "reward": reward})
    out.sort(key=lambda t: t["min"])
    return out


def _sanitize_ranks(raw) -> list:
    out = []
    for ent in (raw or []):
        try:
            name = (ent.get("name") or "").strip()[:40]
            uses = int(float(ent.get("uses") or 0))
            bonus = round(float(ent.get("bonus") or 0.0), 2)
        except Exception:
            continue
        if not name or uses <= 0 or bonus < 0:
            continue
        out.append({"name": name, "uses": uses, "bonus": bonus})
    out.sort(key=lambda r: r["uses"])
    return out


def _mini_view_tiers() -> list:
    try:
        raw = json.loads(get_config_value(CFG_MINI_VIEW_TIERS, "") or "[]")
        tiers = _sanitize_view_tiers(raw)
        if tiers:
            return tiers
    except Exception:
        pass
    return [dict(t) for t in DEFAULT_MINI_VIEW_TIERS]


def _mini_ranks() -> list:
    try:
        raw = json.loads(get_config_value(CFG_MINI_RANKS, "") or "[]")
        ranks = _sanitize_ranks(raw)
        if ranks:
            return ranks
    except Exception:
        pass
    return [dict(r) for r in DEFAULT_MINI_RANKS]


def _mini_videos_enabled() -> bool:
    """Si los minis pueden cargar videos y ver la tabla de bonos por vistas."""
    raw = (get_config_value(CFG_MINI_VIDEOS_ENABLED, "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _tier_for_views(views: int, tiers=None) -> dict:
    """The tier a view count falls into, or None when it is below the first one."""
    v = int(views or 0)
    for t in (tiers if tiers is not None else _mini_view_tiers()):
        if v >= t["min"] and (t["max"] is None or v <= t["max"]):
            return t
    return None


def _suggested_reward_for_views(views: int, tiers=None) -> float:
    t = _tier_for_views(views, tiers)
    return float(t["reward"]) if t else 0.0


def _ranks_paid_list(su) -> list:
    return [p for p in (su.ranks_paid or "").split(",") if p.strip()]


def _mini_rank_state(su, uses: int = None) -> dict:
    """Where this mini stands on the rank ladder and which bonuses are still owed."""
    ranks = _mini_ranks()
    used = _special_code_uses(su) if uses is None else int(uses)
    paid = set(_ranks_paid_list(su))
    reached = [r for r in ranks if used >= r["uses"]]
    upcoming = [r for r in ranks if used < r["uses"]]
    current = reached[-1] if reached else None
    nxt = upcoming[0] if upcoming else None
    progress = 100.0
    if nxt:
        base = current["uses"] if current else 0
        span = max(nxt["uses"] - base, 1)
        progress = round(min(max((used - base) / span * 100.0, 0.0), 100.0), 1)
    return {
        "uses": used,
        "current": current,
        "next": nxt,
        "uses_to_next": max(nxt["uses"] - used, 0) if nxt else 0,
        "progress_percent": progress,
        "paid": sorted(paid),
        # Reached but not paid yet — the admin decides when to hand these over
        "unpaid": [r for r in reached if r["name"] not in paid],
        "ranks": ranks,
    }


def _revendedores_env():
    base_url = (os.environ.get("REVENDEDORES_BASE_URL") or os.environ.get("WEBB_URL") or "").strip().rstrip("/")
    api_key = (os.environ.get("REVENDEDORES_API_KEY") or os.environ.get("WEBB_API_KEY") or "").strip()
    catalog_path = (os.environ.get("REVENDEDORES_CATALOG_PATH") or os.environ.get("WEBB_CATALOG_PATH") or "/api/catalog/active").strip()
    recharge_path = (os.environ.get("REVENDEDORES_RECHARGE_PATH") or os.environ.get("WEBB_RECHARGE_PATH") or "/api/recharge/dynamic").strip()
    return base_url, api_key, catalog_path, recharge_path


def _game_script_env():
    base_url = (os.environ.get("GAME_SCRIPT_BASE_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("GAME_SCRIPT_SECRET") or "").strip()
    raw_timeout = (os.environ.get("GAME_SCRIPT_TIMEOUT") or "60").strip()
    try:
        timeout = max(5, int(raw_timeout))
    except Exception:
        timeout = 60
    return base_url, secret, timeout


def _game_script_headers():
    _, secret, _ = _game_script_env()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if secret:
        headers["X-Game-Script-Secret"] = secret
    return headers


def _game_script_request(method: str, endpoint_path: str, payload=None, timeout=None):
    base_url, _, default_timeout = _game_script_env()
    if not base_url:
        return None, {"success": False, "error": "Falta configurar GAME_SCRIPT_BASE_URL"}
    request_timeout = timeout if timeout is not None else default_timeout
    url = f"{base_url}/{str(endpoint_path or '').lstrip('/')}"
    try:
        response = _requests_lib.request(
            method=str(method or "GET").upper(),
            url=url,
            json=payload,
            headers=_game_script_headers(),
            timeout=request_timeout,
        )
        try:
            data = response.json()
        except Exception:
            data = {
                "success": bool(response.ok),
                "error": (response.text or "").strip() or f"HTTP {response.status_code}",
            }
        return response, data
    except Exception as exc:
        return None, {"success": False, "error": f"Error conectando al Game Script: {str(exc)}"}


def _remote_is_dynamic_game(unit):
    """True si el paquete remoto es un juego dinámico de Revendedores (product_id > 0).
    Los juegos stock usan product_id negativo (-(200 + id)) y Free Fire ID es -1."""
    try:
        return int(unit.get("remote_product_id")) > 0
    except (TypeError, ValueError):
        return False


def _unit_delivery_source(unit):
    if bool(unit.get("direct_to_script")):
        return "game_script_direct"
    if bool(unit.get("direct_to_pin")):
        # Gift cards de juegos dinámicos (ej. Roblox Gift Card): /api/connection/pin-purchase
        # solo conoce los juegos stock, así que van por la API de recargas, que devuelve
        # el código en redeemed_pin (ver _pin_result_from_rev).
        if _remote_is_dynamic_game(unit):
            return "revendedores_api"
        return "connection_api_pin"
    return "revendedores_api"


def _pin_result_from_rev(unit, payload):
    """Para una gift card (direct_to_pin) entregada por la API de Revendedores, saca
    el/los código(s) de redeemed_pin. {} si la unidad no es gift card o no hay código."""
    if not bool(unit.get("direct_to_pin")):
        return {}
    raw = str((payload or {}).get("redeemed_pin") or "").strip()
    if not raw:
        return {}
    codes = [c.strip() for c in re.split(r"[\r\n,]+", raw) if c.strip()]
    if not codes:
        return {}
    return {"pin_code": ", ".join(codes), "pins": codes,
            "player_name": f"PIN: {', '.join(codes)}"}


_REV_PROCESSING_STATUSES = {"processing", "procesando", "pending", "pendiente", "queued", "en_cola", "en cola"}
_REV_FAILED_STATUSES = {"fallida", "fallido", "failed", "rechazado", "rechazada", "rejected"}


def _rev_recharge_outcome(api_resp, api_data):
    """Qué pasó de verdad con una recarga pedida a Revendedores.

    `ok: true` no basta: cuando se repite un pedido (mismo external_order_id)
    Revendedores devuelve la orden guardada con `ok: true` aunque siga
    'procesando' (HTTP 202) o haya terminado 'fallida'. Antes eso se daba por
    entregado y la orden quedaba 'delivered' con una recarga que luego fallaba.

    Returns: (estado, datos) con estado 'completed' | 'processing' | 'failed' | ''
    ('' = Revendedores dijo que no, sin estado reconocible) y datos = la orden
    anidada si vino, o la respuesta misma.
    """
    api_data = api_data if isinstance(api_data, dict) else {}
    nested = api_data.get("order") if isinstance(api_data.get("order"), dict) else {}
    info = {**api_data, **{k: v for k, v in nested.items() if v not in (None, "")}} if nested else api_data
    status = str(
        nested.get("status") or api_data.get("purchase_status") or api_data.get("status") or ""
    ).strip().lower()
    http_status = int(getattr(api_resp, "status_code", 0) or 0)
    if status in _REV_PROCESSING_STATUSES or bool(api_data.get("pending")) or http_status == 202:
        return "processing", info
    if status in _REV_FAILED_STATUSES:
        return "failed", info
    if api_data.get("ok"):
        return "completed", info
    return "", info


def _automation_source_from_units(units):
    sources = {str(_unit_delivery_source(unit)) for unit in (units or [])}
    if not sources:
        return "revendedores_api"
    if len(sources) == 1:
        return next(iter(sources))
    return "mixed_auto"


def _apply_dispatch_result_to_unit(unit, result):
    unit["status"] = str(result.get("status") or unit.get("status") or "pending").strip().lower()
    if unit["status"] not in {"pending", "processing", "completed", "failed", "not_found"}:
        unit["status"] = "failed"
    unit["player_name"] = str(result.get("player_name") or unit.get("player_name") or "")
    unit["reference_no"] = str(result.get("reference_no") or unit.get("reference_no") or "")
    unit["remaining_balance"] = result.get("remaining_balance", unit.get("remaining_balance"))
    unit["error"] = str(result.get("error") or "")
    unit["last_provider"] = str(result.get("provider") or _unit_delivery_source(unit))
    # Store PIN code if present in result
    if result.get("pin_code"):
        unit["pin_code"] = str(result.get("pin_code") or "")
    if result.get("pins"):
        unit["pins"] = [str(p) for p in result.get("pins") or []]
    if result.get("transaction_id"):
        unit["transaction_id"] = str(result.get("transaction_id") or "")
    if result.get("control_number"):
        unit["control_number"] = str(result.get("control_number") or "")
    return unit


def _dispatch_game_script_unit(unit, order_obj, remote_meta):
    package_key = str(remote_meta.get("provider_package_key") or remote_meta.get("script_package_key") or "").strip()
    if not package_key:
        return {
            "status": "failed",
            "error": "El paquete remoto no tiene provider_package_key para envío directo al script",
            "provider": "game_script_direct",
        }

    payload = {
        "roleId": _unit_player(unit, order_obj)[0],
        "packageKey": package_key,
        "requestId": str(unit.get("external_order_id") or "").strip(),
    }
    response, data = _game_script_request("POST", "comprar", payload=payload)
    if response is None:
        return {
            "status": "failed",
            "error": str(data.get("error") or "No se pudo conectar al Game Script"),
            "provider": "game_script_direct",
        }

    raw_status = str(data.get("status") or "").strip().lower()
    if int(response.status_code or 0) == 202 or raw_status in {"queued", "processing"}:
        return {
            "status": "processing",
            "error": str(data.get("message") or data.get("error") or "Solicitud en cola en Game Script"),
            "reference_no": str(data.get("requestId") or payload["requestId"]),
            "provider": "game_script_direct",
        }

    if bool(data.get("success")) and int(response.status_code or 0) < 400:
        return {
            "status": "completed",
            "player_name": str(data.get("jugador") or ""),
            "reference_no": str(data.get("orden") or data.get("requestId") or payload["requestId"]),
            "error": "",
            "provider": "game_script_direct",
        }

    error_text = str(data.get("error") or data.get("message") or "Recarga no completada en Game Script")
    return {
        "status": "failed",
        "error": error_text,
        "reference_no": str(data.get("requestId") or payload["requestId"]),
        "provider": "game_script_direct",
    }


def _verify_game_script_unit(unit):
    request_id = str(unit.get("external_order_id") or "").strip()
    if not request_id:
        return {
            "status": "failed",
            "error": "La recarga directa no tiene requestId para verificar",
            "provider": "game_script_direct",
        }

    response, data = _game_script_request("GET", f"requests/{request_id}", payload=None, timeout=20)
    if response is None:
        return {
            "status": "failed",
            "error": str(data.get("error") or "No se pudo consultar el Game Script"),
            "provider": "game_script_direct",
        }

    if int(response.status_code or 0) == 404:
        return {
            "status": "not_found",
            "error": str(data.get("error") or "requestId no encontrado en Game Script"),
            "provider": "game_script_direct",
        }

    request_status = str(data.get("status") or "").strip().lower()
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    if request_status == "completed" and bool(result.get("success", True)):
        return {
            "status": "completed",
            "player_name": str(result.get("jugador") or unit.get("player_name") or ""),
            "reference_no": str(result.get("orden") or data.get("requestId") or request_id),
            "error": "",
            "provider": "game_script_direct",
        }
    if request_status in {"queued", "processing"}:
        return {
            "status": "processing",
            "error": str((result or {}).get("message") or data.get("message") or "Solicitud aún en proceso en Game Script"),
            "reference_no": str(data.get("requestId") or request_id),
            "provider": "game_script_direct",
        }

    error_text = str((result or {}).get("error") or data.get("error") or data.get("message") or "Recarga falló en Game Script")
    return {
        "status": "failed",
        "error": error_text,
        "reference_no": str(data.get("requestId") or request_id),
        "provider": "game_script_direct",
    }


def _revendedores_catalog_paths():
    configured = (os.environ.get("REVENDEDORES_CATALOG_PATH") or os.environ.get("WEBB_CATALOG_PATH") or "").strip()
    paths = []
    for path in (configured, "/api/catalog/active", "/api/v1/products"):
        path = str(path or "").strip()
        if path and path not in paths:
            paths.append(path)
    return paths


def _revendedores_recharge_paths():
    configured = (os.environ.get("REVENDEDORES_RECHARGE_PATH") or os.environ.get("WEBB_RECHARGE_PATH") or "").strip()
    paths = []
    for path in (configured, "/api/recharge/dynamic", "/api/v1/recharge"):
        path = str(path or "").strip()
        if path and path not in paths:
            paths.append(path)
    return paths


# ── Connection API (Revendedores51 PIN delivery) ──
def _connection_api_env():
    url = (os.environ.get("CONNECTION_API_URL") or "").strip().rstrip("/")
    email = (os.environ.get("CONNECTION_API_EMAIL") or "").strip()
    password = (os.environ.get("CONNECTION_API_PASSWORD") or "").strip()
    return url, email, password

_connection_api_token_cache = {"token": None, "user_id": None, "expires_at": 0}

def _connection_api_login():
    """Authenticate with the Connection API and cache the bearer token and user_id."""
    global _connection_api_token_cache
    now_ts = time.time()
    if _connection_api_token_cache["token"] and _connection_api_token_cache["expires_at"] > now_ts + 60:
        return _connection_api_token_cache["token"], _connection_api_token_cache["user_id"]

    url, email, password = _connection_api_env()
    if not url or not email or not password:
        return None, None

    try:
        resp = _requests_lib.post(
            f"{url}/api/connection/login",
            json={"email": email, "password": password},
            timeout=15,
        )
        data = resp.json() if resp.ok else {}
        token_data = data.get("data") or {}
        token = token_data.get("token") or ""
        user_id = token_data.get("user_id")
        if token and data.get("status") == "success":
            _connection_api_token_cache = {"token": token, "user_id": user_id, "expires_at": now_ts + 82800}
            return token, user_id
        print(f"[ConnectionAPI] Login failed: {data.get('message', 'Unknown error')}")
        return None, None
    except Exception as e:
        print(f"[ConnectionAPI] Login error: {e}")
        return None, None

def _connection_api_purchase_pin(package_id: int, quantity: int = 1):
    """Purchase PIN(s) from the Connection API using X-API-Key auth (same as Revendedores)."""
    url = (os.environ.get("CONNECTION_API_URL") or "").strip().rstrip("/")
    if not url:
        return {"status": "error", "message": "CONNECTION_API_URL not configured"}

    api_key = (os.environ.get("REVENDEDORES_API_KEY") or os.environ.get("WEBB_API_KEY") or "").strip()
    if not api_key:
        return {"status": "error", "message": "API key not configured for Connection API"}

    try:
        resp = _requests_lib.post(
            f"{url}/api/connection/pin-purchase",
            data={"package_id": str(package_id), "quantity": str(quantity)},
            headers={"X-API-Key": api_key},
            timeout=60,
        )
        data = resp.json() if resp.ok else {}
        if data.get("ok"):
            return {
                "status": "success",
                "pin_code": data.get("pin") or "",
                "pins": data.get("pins") or [],
                "package_name": data.get("package_name") or "",
                "transaction_id": data.get("transaction_id") or "",
                "control_number": data.get("reference_no") or "",
                "new_balance": data.get("total_price"),
                "price": data.get("price_per_unit"),
            }
        return {"status": "error", "message": data.get("error") or "PIN purchase failed"}
    except Exception as e:
        return {"status": "error", "message": f"Connection API error: {str(e)}"}


def _connection_api_fetch_packages():
    """Fetch available PIN packages from the Connection API. Returns list of dicts."""
    url, email, password = _connection_api_env()
    if not url:
        return []
    try:
        resp = _requests_lib.get(
            f"{url}/api/connection/packages",
            timeout=15,
        )
        if resp.ok:
            data = resp.json()
            if data.get("status") == "success":
                return data.get("data") or []
    except Exception as e:
        print(f"[ConnectionAPI] Failed to fetch packages: {e}")
    return []


def _revendedores_catalog_meta(remote_product_id, remote_package_id):
    try:
        query = RevendedoresCatalogItem.query.filter_by(remote_package_id=remote_package_id)
        if remote_product_id is None:
            query = query.filter(RevendedoresCatalogItem.remote_product_id.is_(None))
        else:
            query = query.filter_by(remote_product_id=remote_product_id)
        row = query.order_by(RevendedoresCatalogItem.id.desc()).first()
        if not row:
            return {}
        payload = json.loads(row.raw_json or "{}")
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _package_effective_requires_zone(store_package_id) -> bool:
    try:
        package_id = int(store_package_id)
    except (TypeError, ValueError):
        return False
    try:
        pkg = StorePackage.query.get(package_id)
        if pkg and bool(getattr(pkg, "requires_zone_id", False)):
            return True
    except Exception:
        pass
    rev_game = _rev_verify_game_for(package_id)
    if rev_game:
        return REV_VERIFY_GAMES[rev_game]["requires_zone"]
    try:
        ml_package_id = (get_config_value("ml_package_id", "") or "").strip()
        if ml_package_id and str(package_id) == ml_package_id:
            return True
    except Exception:
        pass
    try:
        so_conn = SmileOneConnection.query.filter_by(store_package_id=package_id, active=True).first()
        if so_conn and bool(getattr(so_conn, "requires_zone", False)):
            return True
    except Exception:
        pass
    return False


def _revendedores_catalog_requires_player_id2(remote_meta: dict) -> bool:
    if not isinstance(remote_meta, dict) or not remote_meta:
        return False

    direct_flags = [
        remote_meta.get("dual_id"),
        remote_meta.get("requires_player_id2"),
        remote_meta.get("requires_zone"),
        remote_meta.get("requires_zone_id"),
        remote_meta.get("require_zone"),
    ]
    if any(bool(flag) for flag in direct_flags):
        return True

    campos = remote_meta.get("campos")
    if isinstance(campos, dict) and campos.get("campo_id2"):
        return True

    mode = str(remote_meta.get("mode") or "").strip().lower()
    if mode in {"id_server", "server", "zone", "role_zone", "uid_zone", "user_zone"}:
        return True

    try:
        raw_text = json.dumps(remote_meta, ensure_ascii=False).lower()
    except Exception:
        raw_text = str(remote_meta).lower()

    hints = (
        '"campo_id2"',
        '"player_id2"',
        '"input2"',
        '"zone_id"',
        '"zoneid"',
        'zone id',
        'second id',
    )
    return any(hint in raw_text for hint in hints)


def _revendedores_missing_zone_error(unit_error: str) -> bool:
    txt = str(unit_error or "").strip().lower()
    if not txt:
        return False
    hints = (
        "zone id",
        "zona id",
        "input2",
        "player_id2",
        "insert zone id",
        "please insert zone id",
    )
    return any(hint in txt for hint in hints)


def _revendedores_is_freefire_id_label(value: str) -> bool:
    txt = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    if not txt:
        return False
    compact = re.sub(r"[^a-z0-9]+", "", txt)
    return compact in {"freefireid", "freefire"} or ("free fire" in txt and "id" in txt)


def _revendedores_effective_product_id(remote_product_id, remote_meta: dict | None = None, remote_product_name: str = ""):
    if remote_product_id not in (None, ""):
        try:
            return int(remote_product_id)
        except (TypeError, ValueError):
            pass

    meta = remote_meta if isinstance(remote_meta, dict) else {}
    labels = [
        remote_product_name,
        meta.get("product_name"),
        meta.get("remote_product_name"),
        meta.get("game_name"),
        meta.get("name"),
        meta.get("slug"),
        meta.get("game_type"),
    ]
    for label in labels:
        if _revendedores_is_freefire_id_label(label):
            return -1

    game_type = str(meta.get("game_type") or "").strip().lower()
    if game_type == "freefire_id":
        return -1
    return None


def _synthetic_product_id(label):
    txt = str(label or "").strip().lower()
    if not txt:
        return None
    return 900000000 + (zlib.crc32(txt.encode("utf-8")) % 99999999)


def _normalize_rev_catalog_payload(payload):
    """Normaliza el catálogo remoto en formato legado o moderno.

    Formato legado esperado:
    {
      "ok": true,
      "games": [
        {
          "game_id": 3, "name": "Mobile Legends", "mode": "id",
          "packages": [
            {"package_id": 12, "name": "86 Diamonds", "price": 1.50}
          ]
        }
      ]
    }

    Formato moderno esperado:
    {
      "ok": true,
      "items": [
        {
          "package_id": 17,
          "name": "86 Diamonds",
          "product_id": 3,
          "product_name": "Mobile Legends",
          "provider_package_id": 112,
          "provider_package_key": null
        }
      ]
    }
    """
    if not isinstance(payload, dict):
        return []

    items = payload.get("items")
    if isinstance(items, list):
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue

            local_package_id = item.get("package_id") or item.get("id")
            provider_package_id = item.get("provider_package_id") or item.get("gamepoint_package_id")
            remote_package_id_raw = provider_package_id if provider_package_id not in (None, "", 0, "0") else local_package_id
            try:
                remote_package_id = int(remote_package_id_raw)
            except (ValueError, TypeError):
                continue

            product_id_raw = item.get("product_id")
            remote_product_id = None
            if product_id_raw not in (None, ""):
                try:
                    remote_product_id = int(product_id_raw)
                except (ValueError, TypeError):
                    remote_product_id = None

            product_name = item.get("product_name") or item.get("game_name") or ""
            remote_product_id = _revendedores_effective_product_id(
                remote_product_id,
                item,
                product_name,
            )
            package_name = item.get("name") or item.get("title") or f"Paquete {remote_package_id}"
            raw_obj = dict(item)
            raw_obj["remote_local_package_id"] = local_package_id
            raw_obj["remote_lookup_package_id"] = remote_package_id

            out.append({
                "remote_product_id": remote_product_id,
                "remote_product_name": str(product_name or "").strip(),
                "remote_package_id": remote_package_id,
                "remote_package_name": str(package_name or "").strip(),
                "active": bool(item.get("active", True)),
                "raw_json": json.dumps(raw_obj, ensure_ascii=False),
            })
        return out

    games = payload.get("games")
    if not isinstance(games, list):
        return []

    out = []
    for game in games:
        if not isinstance(game, dict):
            continue
        game_id = game.get("game_id")
        game_name = game.get("name") or game.get("slug") or ""
        game_mode = game.get("mode") or "id"
        packages = game.get("packages")
        if not isinstance(packages, list):
            continue

        try:
            product_id = int(game_id) if game_id is not None else _synthetic_product_id(game_name)
        except (ValueError, TypeError):
            product_id = _synthetic_product_id(game_name)

        for pkg in packages:
            if not isinstance(pkg, dict):
                continue
            pkg_id_raw = pkg.get("package_id") or pkg.get("id")
            try:
                package_id = int(pkg_id_raw)
            except (ValueError, TypeError):
                continue

            package_name = pkg.get("name") or pkg.get("title") or f"Paquete {package_id}"

            raw_obj = {**pkg, "game_id": game_id, "game_name": game_name, "mode": game_mode, "is_id_game": game_mode == "id"}

            out.append({
                "remote_product_id": product_id,
                "remote_product_name": str(game_name or "").strip(),
                "remote_package_id": package_id,
                "remote_package_name": str(package_name or "").strip(),
                "active": True,
                "raw_json": json.dumps(raw_obj, ensure_ascii=False),
            })

    return out




def _get_order_auto_mapping(order_obj):
    units = _build_order_auto_recharge_units(order_obj)
    if not units:
        return None
    try:
        return RevendedoresItemMapping.query.filter(
            RevendedoresItemMapping.store_item_id == int(units[0].get("store_item_id") or 0),
            RevendedoresItemMapping.active == True,
            (
                (RevendedoresItemMapping.auto_enabled == True)
                | (RevendedoresItemMapping.direct_to_script == True)
            ),
        ).first()
    except Exception:
        return None


def _load_order_automation_state(order_obj):
    try:
        payload = json.loads(order_obj.automation_json or "{}")
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _save_order_automation_state(order_obj, state):
    try:
        order_obj.automation_json = json.dumps(state or {}, ensure_ascii=False)
    except Exception:
        order_obj.automation_json = ""


def _payment_verification_provider() -> str:
    provider = (get_config_value("payment_verification_provider", "") or "").strip().lower()
    if provider in ("pabilo", "ubii", "bdv"):
        return provider
    if get_config_value("ubii_auto_verify_enabled", "0") == "1":
        return "ubii"
    if get_config_value("pabilo_auto_verify_enabled", "0") == "1":
        return "pabilo"
    return ""


def _payment_verification_provider_label(provider: str) -> str:
    normalized = (provider or "").strip().lower()
    if normalized == "ubii":
        return "Ubii"
    if normalized == "pabilo":
        return "Pabilo"
    if normalized == "bdv":
        return "BDV"
    return ""


def _pabilo_config():
    enabled = (
        get_config_value("pabilo_auto_verify_enabled", "0") == "1"
        and _payment_verification_provider() == "pabilo"
    )
    method = (get_config_value("pabilo_method", "pm") or "pm").strip().lower()
    if method not in ("pm", "binance"):
        method = "pm"
    api_key = (get_config_value("pabilo_api_key", "") or "").strip()
    user_bank_id = (get_config_value("pabilo_user_bank_id", "") or "").strip()
    pm_user_bank_id = (get_config_value("pabilo_pm_user_bank_id", "") or "").strip()
    binance_user_bank_id = (get_config_value("pabilo_binance_user_bank_id", "") or "").strip()
    base_url = (
        get_config_value("pabilo_base_url", "")
        or os.environ.get("PABILO_BASE_URL", "https://api.pabilo.app")
        or "https://api.pabilo.app"
    ).strip().rstrip("/")
    try:
        timeout = int(get_config_value("pabilo_timeout_seconds", str(int(os.environ.get("PABILO_TIMEOUT", "30")))))
    except Exception:
        timeout = int(os.environ.get("PABILO_TIMEOUT", "30"))
    try:
        timeout = max(timeout, 5)
    except Exception:
        timeout = 30
    enforce_method = get_config_value("pabilo_enforce_method", "1") == "1"
    default_movement_type = (get_config_value("pabilo_default_movement_type", "") or "").strip().upper()
    if default_movement_type not in ("GENERIC", "MOVIL_PAY", "TRANSFER"):
        default_movement_type = ""
    user_bank_ids = {
        "pm": pm_user_bank_id,
        "binance": binance_user_bank_id,
    }
    if user_bank_id and not user_bank_ids.get(method):
        user_bank_ids[method] = user_bank_id
    return {
        "enabled": enabled,
        "method": method,
        "api_key": api_key,
        "user_bank_id": user_bank_id,
        "pm_user_bank_id": pm_user_bank_id,
        "binance_user_bank_id": binance_user_bank_id,
        "user_bank_ids": user_bank_ids,
        "base_url": base_url,
        "timeout": timeout,
        "enforce_method": enforce_method,
        "default_movement_type": default_movement_type,
    }


def _ubii_config():
    method = (get_config_value("ubii_method", "pm") or "pm").strip().lower()
    if method not in ("pm", "binance"):
        method = "pm"
    text_field = (get_config_value("ubii_text_field", "texto") or "texto").strip()
    if not text_field:
        text_field = "texto"
    amount_regex = (
        get_config_value("ubii_amount_regex", r"Bs\.\s*([\d\.,]+)")
        or r"Bs\.\s*([\d\.,]+)"
    ).strip()
    reference_regex = _ubii_normalize_reference_regex(get_config_value("ubii_reference_regex", r"referencia\D*(\d+)"))
    webhook_secret = (get_config_value("ubii_webhook_secret", "") or "").strip()
    return {
        "enabled": _payment_verification_provider() == "ubii",
        "method": method,
        "text_field": text_field,
        "amount_regex": amount_regex,
        "reference_regex": reference_regex,
        "webhook_secret": webhook_secret,
    }


def _pabilo_normalize_method(raw_method: str) -> str:
    method = (raw_method or "pm").strip().lower()
    return method if method in ("pm", "binance") else "pm"


# ==============================
# Banco de Venezuela — API Conciliación (Pago Móvil P2C)
# ==============================
# Documentación: "API Conciliación (Producción)" v1.01 del BDV (APIMarket).
# 1) POST {base}/am/oauth2/token  Authorization: Basic <API KEY>  -> access_token (3600 s)
# 2) POST {base}/gw/conciliate/1.0.0/getMovement  Authorization: Bearer <token>
#    code 1000 = pago conciliado; code 1010 = no conciliado (motivo en message/data).
# Cada pago se concilia UNA sola vez: una segunda consulta responde "ya fue
# conciliado anteriormente". Solo valida pagos de hoy y hasta 3 días atrás.
# La API key vive solo en el entorno (BDV_API_KEY), nunca en la base ni en git.

_BDV_DEFAULT_BASE_URL = "https://apimarketbdv.banvenez.com"
_BDV_TOKEN_LOCK = threading.Lock()
_BDV_TOKEN_CACHE = {}  # huella de la clave -> {"token", "expires_at"}
_BDV_MAX_PAYMENT_AGE_DAYS = 3
_BDV_MIN_REFERENCE_DIGITS = 6
_BDV_AUTO_RETRY_MAX_ATTEMPTS = 4  # cada intento puede probar varios bancos

# Códigos de banco (SUDEBAN) para "bancoOrigen".
BDV_BANKS = [
    ("0102", "Banco de Venezuela"),
    ("0104", "Venezolano de Crédito"),
    ("0105", "Mercantil"),
    ("0108", "Provincial (BBVA)"),
    ("0114", "Bancaribe"),
    ("0115", "Exterior"),
    ("0128", "Banco Caroní"),
    ("0134", "Banesco"),
    ("0137", "Sofitasa"),
    ("0138", "Banco Plaza"),
    ("0146", "Bangente"),
    ("0151", "BFC Banco Fondo Común"),
    ("0156", "100% Banco"),
    ("0157", "DelSur"),
    ("0163", "Banco del Tesoro"),
    ("0166", "Banco Agrícola de Venezuela"),
    ("0168", "Bancrecer"),
    ("0169", "R4 Banco Microfinanciero"),
    ("0171", "Banco Activo"),
    ("0172", "Bancamiga"),
    ("0173", "Banco Internacional de Desarrollo"),
    ("0174", "Banplus"),
    ("0175", "Banco Digital de los Trabajadores"),
    ("0177", "BANFANB"),
    ("0178", "N58 Banco Digital"),
    ("0191", "BNC Banco Nacional de Crédito"),
]
_BDV_BANK_CODES = {code for code, _ in BDV_BANKS}


def _bdv_normalize_phone(raw) -> str:
    """Devuelve el teléfono en formato 04XXXXXXXXX (11 dígitos) o ''."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("580") and len(digits) == 13:  # "+58 0412..."
        digits = digits[2:]
    elif digits.startswith("58") and len(digits) == 12:
        digits = "0" + digits[2:]
    elif len(digits) == 10 and digits.startswith("4"):
        digits = "0" + digits
    return digits if (len(digits) == 11 and digits.startswith("04")) else ""


def _bdv_normalize_reference(raw) -> str:
    """La API acepta de 4 a 8 dígitos: se envían los últimos 8."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) < 4:
        return ""
    return digits[-8:]


def _bdv_config() -> dict:
    base_url = (os.environ.get("BDV_BASE_URL") or _BDV_DEFAULT_BASE_URL).strip().rstrip("/")
    try:
        timeout = max(int(os.environ.get("BDV_TIMEOUT", "30") or 30), 5)
    except Exception:
        timeout = 30
    phone_raw = get_config_value("bdv_phone_destino", "") or get_config_value("pm_phone", "")
    return {
        "enabled": _payment_verification_provider() == "bdv",
        "api_key": (os.environ.get("BDV_API_KEY") or "").strip(),
        "base_url": base_url,
        "token_url": base_url + (os.environ.get("BDV_TOKEN_PATH") or "/am/oauth2/token"),
        "movement_url": base_url + (os.environ.get("BDV_MOVEMENT_PATH") or "/gw/conciliate/1.0.0/getMovement"),
        "timeout": timeout,
        "phone_destino": _bdv_normalize_phone(phone_raw),
        "phone_destino_raw": str(phone_raw or ""),
        # API Consulta de Movimientos (estado de cuenta)
        "movements_api_key": (os.environ.get("BDV_MOVIMIENTOS_API_KEY") or os.environ.get("BDV_API_KEY") or "").strip(),
        "account": re.sub(r"\D", "", os.environ.get("BDV_CUENTA") or ""),
        "movements_url": base_url + (os.environ.get("BDV_MOVEMENTS_PATH") or "/gw/transactions/1.0.0/apis/bdv/consulta/movimientos"),
        # API Notificación de Pago (webhook): clave que la tienda le da al BDV
        "webhook_key": (os.environ.get("BDV_WEBHOOK_KEY") or "").strip(),
    }


def _bdv_get_token(cfg: dict, *, force: bool = False, api_key: str = ""):
    """Devuelve (token, error). Reutiliza el token hasta 60 s antes de vencer.
    Cada clave (Conciliación, Movimientos) tiene su propio token."""
    api_key = str(api_key or cfg.get("api_key") or "")
    if not api_key:
        return "", "Falta la clave del BDV en el servidor"
    key_fp = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    shared_key = f"bdv_token_{key_fp}"
    with _BDV_TOKEN_LOCK:
        entry = _BDV_TOKEN_CACHE.get(key_fp) or {}
        if not force and entry.get("token") and float(entry.get("expires_at") or 0) - 60 > time.time():
            return entry["token"], ""
        # Token que ya pidió otro proceso de la tienda: si el BDV anula el anterior
        # al dar uno nuevo, cada proceso con su propio token se anularía entre sí.
        if not force:
            try:
                shared = json.loads(get_config_value(shared_key, "") or "{}")
                if shared.get("token") and float(shared.get("expires_at") or 0) - 60 > time.time():
                    _BDV_TOKEN_CACHE[key_fp] = shared
                    return shared["token"], ""
            except Exception:
                db.session.rollback()
        try:
            resp = _requests_lib.post(
                cfg["token_url"],
                headers={"Authorization": "Basic " + api_key, "Content-Type": "application/json"},
                json={"grant_type": "client_credentials"},
                timeout=cfg.get("timeout") or 30,
            )
        except Exception as exc:
            return "", f"No se pudo conectar con el BDV ({type(exc).__name__})"
        try:
            data = resp.json()
        except Exception:
            data = {}
        token = str((data or {}).get("access_token") or "")
        if resp.status_code != 200 or not token:
            detail = str((data or {}).get("error_description") or (data or {}).get("error") or f"HTTP {resp.status_code}")
            _BDV_TOKEN_CACHE.pop(key_fp, None)
            return "", f"El BDV rechazó la clave: {detail}"
        try:
            expires_in = int(data.get("expires_in") or 3600)
        except Exception:
            expires_in = 3600
        _BDV_TOKEN_CACHE[key_fp] = {"token": token, "expires_at": time.time() + expires_in}
        try:
            set_config_values({shared_key: json.dumps(_BDV_TOKEN_CACHE[key_fp])})
        except Exception:
            db.session.rollback()
        return token, ""


def _bdv_invalidate_token() -> None:
    with _BDV_TOKEN_LOCK:
        _BDV_TOKEN_CACHE.clear()


def _bdv_order_amount_text(order_obj) -> str:
    if not _order_is_bs(order_obj):
        return ""
    try:
        amount = Decimal(str(order_obj.amount or 0))
    except (InvalidOperation, ValueError, TypeError):
        return ""
    if amount <= 0:
        return ""
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _bdv_order_payment_date(order_obj) -> str:
    raw = str(order_obj.payer_payment_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return raw
    created = order_obj.created_at or datetime.utcnow()
    try:
        return created.replace(tzinfo=timezone.utc).astimezone(VE_TIMEZONE).strftime("%Y-%m-%d")
    except Exception:
        return now_ve().strftime("%Y-%m-%d")


def _bdv_build_payload(order_obj, reference_value: str, cfg: dict, payment_date: str = "", bank: str = "",
                       amount_text: str = "") -> dict:
    bank = re.sub(r"\D", "", str(bank or order_obj.payer_bank_origin or ""))[:4]
    dni_number = re.sub(r"\D", "", str(order_obj.payer_dni_number or ""))
    dni_type = str(order_obj.payer_dni_type or "V").strip().upper() or "V"
    cedula = f"{dni_type}{dni_number}" if dni_number else ""
    return {
        "cedulaPagador": cedula,
        "telefonoPagador": _bdv_normalize_phone(order_obj.payer_phone or order_obj.phone),
        "telefonoDestino": cfg.get("phone_destino") or "",
        "referencia": _bdv_normalize_reference(reference_value),
        "fechaPago": payment_date or _bdv_order_payment_date(order_obj),
        "importe": amount_text or _bdv_order_amount_text(order_obj),
        "bancoOrigen": bank,
        # La cédula solo se puede validar en pagos BDV -> BDV.
        "reqCed": bool(cedula and bank == "0102"),
    }


def _bdv_request_info_with_reference(order_obj, reference_value: str) -> dict:
    cfg = _bdv_config()
    order_method = _pabilo_normalize_method(order_obj.method or "")
    reasons = []
    base = {
        "enabled": bool(cfg.get("enabled")),
        "expected_method": "pm",
        "order_method": order_method,
        "has_api_key": bool(cfg.get("api_key")),
        "user_bank_id": "",
        "provider": "bdv",
    }
    if _order_paid_with_credit(order_obj):
        return {**base, "requestable": False, "reason": "Orden pagada con credito de mini influencer",
                "reasons": ["Orden pagada con credito de mini influencer"]}
    if not cfg.get("enabled"):
        reasons.append("La verificación BDV está desactivada")
    if order_method != "pm":
        reasons.append(f"Metodo incompatible: la orden usa {order_method.upper() or 'N/A'} y el BDV solo verifica Pago Móvil")
    if not cfg.get("api_key"):
        reasons.append("Falta BDV_API_KEY en el servidor")
    if not cfg.get("phone_destino"):
        reasons.append("Falta el teléfono de Pago Móvil de la tienda (formato 04XXXXXXXXX)")
    if not _bdv_normalize_reference(reference_value):
        reasons.append("La referencia debe tener al menos 4 dígitos")
    if not _bdv_order_amount_text(order_obj):
        reasons.append("La orden no tiene un monto en Bs válido")
    if not _bdv_normalize_phone(order_obj.payer_phone or order_obj.phone) and not _bdv_reference_only_available(cfg):
        reasons.append("Falta el teléfono desde el que se hizo el pago")
    return {**base, "requestable": len(reasons) == 0, "reason": "; ".join(reasons), "reasons": reasons}


def _bdv_classify_1010(message: str, detail) -> str:
    text = str(message or "").lower()
    detail_text = str(detail or "").lower() if isinstance(detail, str) else ""
    if "conciliado anteriormente" in text:
        return "already_conciliated"
    if detail_text.startswith("campo") or "invalido" in detail_text or "inválido" in detail_text:
        return "invalid_field"
    if "importe no coincide" in text or ("monto" in text and "transacc" in text):
        return "amount_mismatch"
    if "no existe" in text:
        return "not_found"
    return "other"


# Orden en que se prueban los bancos cuando no se conoce el de origen.
_BDV_BANK_PRIORITY = [
    "0102", "0134", "0105", "0108", "0172", "0191", "0114", "0175", "0163", "0169",
    "0171", "0174", "0138", "0151", "0115", "0104", "0128", "0137", "0156", "0157",
    "0166", "0168", "0173", "0177", "0178", "0146",
]


def _bdv_user_saved_bank(order_obj) -> str:
    try:
        if order_obj.user_id:
            user_obj = User.query.get(int(order_obj.user_id))
            return str(getattr(user_obj, "pm_bank", "") or "") if user_obj else ""
    except Exception:
        pass
    return ""


def _bdv_capture_bank(order_obj) -> str:
    """Banco de origen leído del comprobante (se guarda en el estado de pago)."""
    state = _pabilo_get_payment_state(order_obj)
    if "capture_bank" in state:
        return str(state.get("capture_bank") or "")
    code = ""
    if str(order_obj.payment_capture or "").strip():
        try:
            code = _extract_capture_bank(order_obj.payment_capture)
        except Exception as exc:
            print(f"[BDV] No se pudo leer el banco del comprobante de la orden #{order_obj.id}: {exc}")
            code = ""
    _pabilo_set_payment_state(order_obj, {**_pabilo_get_payment_state(order_obj), "capture_bank": code})
    return code


def _bdv_payment_dates(order_obj) -> list:
    """Fecha del pago y, solo si la orden se hizo entre 00:00 y 01:59 (hora VE)
    sin fecha indicada, también la del día anterior."""
    first = _bdv_order_payment_date(order_obj)
    dates = [first]
    if str(order_obj.payer_payment_date or "").strip():
        return dates
    try:
        created = (order_obj.created_at or datetime.utcnow()).replace(tzinfo=timezone.utc).astimezone(VE_TIMEZONE)
        if created.hour < 2:
            dates.append((datetime.strptime(first, "%Y-%m-%d").date() - timedelta(days=1)).isoformat())
    except Exception:
        pass
    return dates


def _bdv_payment_taken_by_other(order_obj, reference_value: str, amount) -> int | None:
    """¿Ese pago (referencia + monto) ya está aplicado a OTRA orden en los pagos del banco?
    Evita que un pago visto en el estado de cuenta se use de nuevo vía Conciliación."""
    amt = _bdv_amount_of(amount)
    if amt is None or not _bdv_ref_digits(reference_value):
        return None
    rows = BankPayment.query.filter(
        BankPayment.order_id.isnot(None),
        BankPayment.order_id != order_obj.id,
        BankPayment.amount >= float(amt) - 0.005,
        BankPayment.amount <= float(amt) + 0.005,
    ).all()
    for row in rows:
        if _bdv_refs_match(reference_value, row.reference_digits):
            return int(row.order_id)
    return None


def _bdv_verify_payment_once(
    order_obj,
    *,
    reference_override: str = "",
    reference_source: str = "manual",
    max_attempts: int = 2,
    retry_delay_seconds: int = 2,
    expected_amount=None,
):
    result = _bdv_verify_payment_once_inner(
        order_obj, reference_override=reference_override, reference_source=reference_source,
        max_attempts=max_attempts, retry_delay_seconds=retry_delay_seconds, expected_amount=expected_amount,
    )
    confirmed = result.get("verified") or result.get("underpaid")
    from_statement = isinstance(result.get("response"), dict) and "bank_payment_id" in result["response"]
    if order_obj is not None and confirmed and not from_statement:
        paid = (result.get("paid_amount") or ((result.get("validation") or {}).get("matched_amount"))
                or (expected_amount if expected_amount is not None else order_obj.amount))
        ref = str(reference_override or order_obj.reference or "")
        other = _bdv_payment_taken_by_other(order_obj, ref, paid)
        if other:
            return {
                "ok": True, "verified": False, "bdv_result": "already_conciliated",
                "payment_used_by_order": int(other),
                "message": f"Ese pago ya se usó en la orden #{other}",
                "matched_reference": ref, "matched_reference_source": reference_source,
            }
    return result


def _bdv_verify_payment_once_inner(
    order_obj,
    *,
    reference_override: str = "",
    reference_source: str = "manual",
    max_attempts: int = 2,
    retry_delay_seconds: int = 2,
    expected_amount=None,
):
    """Busca el pago probando bancos de origen (el BDV exige el banco exacto).

    Orden: banco indicado en la orden -> último banco con el que pagó el
    cliente -> banco leído del comprobante -> resto por popularidad.
    Una consulta que responde "no existe" no consume el pago, así que probar
    varios bancos es seguro; se detiene en la primera respuesta que no sea
    "no existe" (pago encontrado, ya conciliado, monto distinto o error)."""
    if order_obj is None:
        return {"ok": False, "verified": False, "message": "Orden inválida"}
    candidate_reference = str(reference_override or order_obj.reference or "").strip()
    # 1) Pago avisado por el banco (webhook) o visto en el estado de cuenta:
    #    basta la referencia y el monto.
    expected_dec = _bdv_amount_of(expected_amount) if expected_amount is not None else _bdv_amount_of(order_obj.amount)
    amount_text = f"{expected_dec:.2f}" if (expected_amount is not None and expected_dec is not None) else ""
    by_reference = _bdv_verify_by_bank_payments(order_obj, candidate_reference, reference_source, expected_dec)
    if by_reference is not None:
        return by_reference
    # 2) Conciliación: necesita el teléfono desde el que se pagó.
    if not _bdv_normalize_phone(order_obj.payer_phone or order_obj.phone):
        return {
            "ok": True, "verified": False, "bdv_result": "not_found", "payment_not_found": True,
            "message": "El pago aún no aparece en el BDV con esa referencia y ese monto.",
            "matched_reference": candidate_reference, "matched_reference_source": reference_source,
        }
    tried = []

    def _banks():
        seen = set()
        def _valid(code):
            code = re.sub(r"\D", "", str(code or ""))[:4]
            return code if code in _BDV_BANK_CODES and code not in seen else ""
        for getter in (lambda: order_obj.payer_bank_origin, lambda: _bdv_user_saved_bank(order_obj),
                       lambda: _bdv_capture_bank(order_obj)):
            code = _valid(getter())
            if code:
                seen.add(code)
                yield code
        for code in _BDV_BANK_PRIORITY:
            if _valid(code):
                seen.add(code)
                yield code

    last_result = None
    first_call = True
    dates = _bdv_payment_dates(order_obj)
    for bank in _banks():
        for pay_date in dates:
            result = _bdv_verify_payment_single(
                order_obj,
                reference_override=reference_override,
                reference_source=reference_source,
                max_attempts=max_attempts if first_call else 1,
                retry_delay_seconds=retry_delay_seconds if first_call else 0,
                payment_date=pay_date,
                bank=bank,
                amount_text=amount_text,
            )
            first_call = False
            tried.append(bank)
            last_result = result
            # Pagó menos: se confirma ese pago por su monto real (queda conciliado
            # y no se puede reutilizar) y la orden pasa a "pago incompleto".
            paid = result.get("paid_amount")
            if (result.get("bdv_result") == "amount_mismatch" and paid is not None and expected_dec is not None
                    and _bdv_overpay_allowed(expected_dec, paid)):
                over = _bdv_verify_payment_single(
                    order_obj, reference_override=reference_override, reference_source=reference_source,
                    max_attempts=1, retry_delay_seconds=0, payment_date=pay_date, bank=bank,
                    amount_text=f"{Decimal(str(paid)):.2f}",
                )
                if over.get("verified"):
                    order_obj.payer_bank_origin = bank
                    excess = Decimal(str(paid)) - expected_dec
                    over["message"] = f"Pago verificado en BDV (Bs {Decimal(str(paid)):.2f}) · PAGÓ Bs {excess:.2f} DE MÁS"
                    over["overpaid_amount"] = float(excess)
                    return over
            if (result.get("bdv_result") == "amount_mismatch" and paid is not None and expected_dec is not None
                    and 0 < Decimal(str(paid)) < expected_dec):
                partial = _bdv_verify_payment_single(
                    order_obj, reference_override=reference_override, reference_source=reference_source,
                    max_attempts=1, retry_delay_seconds=0, payment_date=pay_date, bank=bank,
                    amount_text=f"{Decimal(str(paid)):.2f}",
                )
                if partial.get("verified"):
                    order_obj.payer_bank_origin = bank
                    return {
                        "ok": True, "verified": False, "underpaid": True, "bdv_result": "underpaid",
                        "paid_amount": float(paid), "partial_reference": candidate_reference, "partial_source": "conciliacion",
                        "message": f"Pago incompleto: el BDV confirmó Bs {Decimal(str(paid)):.2f}",
                        "response": partial.get("response"), "request_meta": partial.get("request_meta"),
                        "matched_reference": candidate_reference, "matched_reference_source": reference_source,
                    }
            if not result.get("payment_not_found"):
                if result.get("ok") and result.get("bdv_result") in ("conciliated", "already_conciliated", "amount_mismatch"):
                    # Banco correcto: queda en la orden y en el perfil del cliente.
                    order_obj.payer_bank_origin = bank
                    if result.get("verified") and order_obj.user_id:
                        try:
                            user_obj = User.query.get(int(order_obj.user_id))
                            if user_obj is not None:
                                user_obj.pm_bank = bank
                        except Exception:
                            pass
                result["banks_tried"] = len(tried)
                return result
            time.sleep(0.3)
    if last_result is not None:
        last_result["banks_tried"] = len(tried)
        if last_result.get("payment_not_found"):
            last_result["message"] = (
                f"El pago aún no aparece en el BDV (se probaron {len(set(tried))} bancos). "
                "Revisa la referencia, el monto y el teléfono desde el que se pagó."
            )
        return last_result
    return {"ok": False, "verified": False, "message": "No se pudo consultar el BDV"}


def _bdv_verify_payment_single(
    order_obj,
    *,
    reference_override: str = "",
    reference_source: str = "manual",
    max_attempts: int = 2,
    retry_delay_seconds: int = 2,
    payment_date: str = "",
    bank: str = "",
    amount_text: str = "",
):
    """Una consulta a la API Conciliación del BDV. Mismo formato de resultado
    que _pabilo_verify_payment_once para reutilizar todo el flujo."""
    if not order_obj:
        return {"ok": False, "verified": False, "message": "Orden inválida"}
    candidate_reference = str(reference_override or order_obj.reference or "").strip()
    request_info = _bdv_request_info_with_reference(order_obj, candidate_reference)
    if not request_info.get("requestable"):
        return {
            "ok": False,
            "verified": False,
            "message": request_info.get("reason") or "La orden no se puede consultar en el BDV",
            "request": request_info,
        }
    cfg = _bdv_config()
    payload = _bdv_build_payload(order_obj, candidate_reference, cfg, payment_date=payment_date, bank=bank,
                                 amount_text=amount_text)
    expected_amount = payload["importe"]
    request_meta = {"url": cfg["movement_url"], "payload": payload, "status_code": 0, "attempt": 0, "max_attempts": max_attempts}
    validation = {"expected_amount": expected_amount, "matched_amount": "", "amount_candidates": []}
    last_result = None
    force_token = False
    retried_401 = False
    attempt = 0
    while attempt < max(int(max_attempts or 1), 1):
        attempt += 1
        request_meta = {**request_meta, "attempt": attempt}
        token, token_error = _bdv_get_token(cfg, force=force_token)
        if not token:
            last_result = {"ok": False, "verified": False, "message": token_error, "request_meta": request_meta}
            break  # sin credenciales válidas no sirve reintentar
        try:
            resp = _requests_lib.post(
                cfg["movement_url"],
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                json=payload,
                timeout=cfg.get("timeout") or 30,
            )
        except Exception as exc:
            last_result = {"ok": False, "verified": False,
                           "message": f"No se pudo conectar con el BDV ({type(exc).__name__})",
                           "request_meta": request_meta}
            if attempt < max_attempts and retry_delay_seconds:
                time.sleep(retry_delay_seconds)
            continue
        try:
            data = resp.json()
        except Exception:
            data = {}
        request_meta = {**request_meta, "status_code": resp.status_code}
        body_status = str((data or {}).get("status") or "") if isinstance(data, dict) else ""
        if resp.status_code == 401 or body_status == "401":
            _bdv_invalidate_token()
            force_token = True
            if not retried_401:
                # token anulado por otro proceso: uno nuevo y se repite esta misma consulta
                retried_401 = True
                max_attempts = max(int(max_attempts or 1), attempt + 1)
            last_result = {"ok": False, "verified": False,
                           "message": f"El BDV no autorizó la consulta: {str((data or {}).get('message') or 'credenciales inválidas')}",
                           "response": data, "request_meta": request_meta}
            continue
        if resp.status_code >= 500 or not isinstance(data, dict) or "code" not in data:
            detail = str((data or {}).get("message") or (data or {}).get("error") or f"HTTP {resp.status_code}") if isinstance(data, dict) else f"HTTP {resp.status_code}"
            last_result = {"ok": False, "verified": False, "message": f"El BDV no respondió correctamente: {detail}",
                           "response": data if isinstance(data, dict) else {}, "request_meta": request_meta}
            if attempt < max_attempts and retry_delay_seconds:
                time.sleep(retry_delay_seconds)
            continue

        code = str(data.get("code") or "")
        message = str(data.get("message") or "")
        detail = data.get("data")
        if code == "1000":
            detail_dict = detail if isinstance(detail, dict) else {}
            paid_amount = str(detail_dict.get("amount") or "")
            validation = {**validation, "matched_amount": paid_amount, "amount_candidates": [paid_amount] if paid_amount else []}
            try:
                amount_ok = (not paid_amount) or Decimal(paid_amount) == Decimal(expected_amount)
            except Exception:
                amount_ok = True
            if not amount_ok:
                # El banco lo concilió con otro monto: no se aprueba solo.
                return {"ok": True, "verified": False, "bdv_result": "amount_mismatch",
                        "message": f"BDV concilió el pago pero con monto Bs {paid_amount} (la orden es Bs {expected_amount}). Revisar a mano.",
                        "response": data, "request_meta": request_meta, "validation": validation,
                        "matched_reference": candidate_reference, "matched_reference_source": reference_source}
            bank_ref = str(detail_dict.get("referencia") or payload["referencia"])
            return {
                "ok": True,
                "verified": True,
                "bdv_result": "conciliated",
                "verification_id": f"bdv:{payload['fechaPago']}:{bank_ref}",
                "message": f"Pago verificado en BDV (Bs {paid_amount or expected_amount})",
                "response": data,
                "request_meta": request_meta,
                "validation": validation,
                "matched_reference": candidate_reference,
                "matched_reference_source": reference_source,
            }

        kind = _bdv_classify_1010(message, detail)
        detail_text = detail if isinstance(detail, str) else ""
        paid_amount = _bdv_amount_in_message(message) if kind == "amount_mismatch" else None
        human = {
            "already_conciliated": "El BDV indica que este pago YA fue conciliado antes (posible referencia reutilizada). Revisar a mano.",
            "invalid_field": f"El BDV rechazó un dato del pago: {detail_text or message}",
            "amount_mismatch": f"El monto no coincide con el pago en el BDV: {message}",
            "not_found": "El pago aún no aparece en el BDV con esos datos (revisa referencia, fecha, banco y teléfono)",
        }.get(kind, f"BDV: {message or 'pago no conciliado'}")
        return {
            "ok": True,
            "verified": False,
            "bdv_result": kind,
            "payment_not_found": kind == "not_found",
            "paid_amount": float(paid_amount) if paid_amount is not None else None,
            "message": human,
            "response": data,
            "request_meta": request_meta,
            "validation": validation,
            "matched_reference": candidate_reference,
            "matched_reference_source": reference_source,
        }

    return last_result or {"ok": False, "verified": False, "message": "No se pudo completar la verificación en el BDV",
                           "request_meta": request_meta}


_BDV_REFERENCE_MIN_MATCH = 6
_BDV_REFERENCE_MAX_MATCH = 8  # el BDV valida con 4 a 8 dígitos; el prefijo cambia entre bancos
# Pago de más: se acepta siempre que sea mayor al total (el excedente queda anotado
# para el admin). Poner un número aquí (ej. Decimal("50")) limitaría el % aceptado.
_BDV_OVERPAY_MAX_PERCENT = None


def _bdv_overpay_allowed(expected, paid) -> bool:
    """¿Se acepta este pago mayor al esperado?"""
    try:
        expected, paid = Decimal(str(expected)), Decimal(str(paid))
    except Exception:
        return False
    if paid <= expected:
        return False
    if _BDV_OVERPAY_MAX_PERCENT is None:
        return True
    return paid <= expected * (Decimal("1") + _BDV_OVERPAY_MAX_PERCENT / Decimal("100"))


def _bdv_refs_match(a, b) -> bool:
    """Misma operación si coinciden los últimos 6-8 dígitos (ej. 730852614585 y 0050952614585)."""
    a, b = _bdv_ref_digits(a), _bdv_ref_digits(b)
    n = min(len(a), len(b), _BDV_REFERENCE_MAX_MATCH)
    return n >= _BDV_REFERENCE_MIN_MATCH and a[-n:] == b[-n:]
_BDV_MOVEMENTS_SYNC_LOCK = threading.Lock()
_BDV_MOVEMENTS_LAST_SYNC = {}  # (desde, hasta) -> time.time()
_BDV_MOVEMENTS_MIN_INTERVAL = 20  # segundos entre consultas iguales al estado de cuenta


def _bdv_reference_only_available(cfg: dict | None = None) -> bool:
    cfg = cfg or _bdv_config()
    return bool(cfg.get("webhook_key") or (cfg.get("account") and cfg.get("movements_api_key")))


def _bdv_ref_digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _bdv_amount_of(value):
    """Monto en Bs. Acepta "2000.0", "1500.00" y el formato venezolano del
    estado de cuenta real: "2.358,00" (punto de miles, coma decimal)."""
    if value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value)).quantize(Decimal("0.01"))
        except Exception:
            return None
    raw = str(value).strip().replace(" ", "").replace("Bs", "").replace("bs", "")
    if not raw:
        return None
    negative = raw.startswith("-")
    raw = raw.lstrip("+-")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif raw.count(".") > 1:
        raw = raw.replace(".", "")
    try:
        amount = Decimal(raw).quantize(Decimal("0.01"))
    except Exception:
        return None
    return -amount if negative else amount


def _bdv_store_bank_payment(*, source: str, reference: str, amount, pay_date: str, pay_time: str = "",
                            bank_code: str = "", payer_id: str = "", payer_phone: str = "",
                            description: str = "", raw=None):
    """Guarda un pago recibido. Devuelve (fila, es_nueva)."""
    ref = str(reference or "").strip()
    amt = _bdv_amount_of(amount)
    if not ref or amt is None:
        return None, False
    # Un mismo pago puede llegar por webhook y por movimientos: la clave usa
    # los últimos 8 dígitos para que ambos coincidan aunque el largo varíe.
    dedup = f"{pay_date}:{_bdv_ref_digits(ref)[-8:]}:{amt}"
    row = BankPayment.query.filter_by(dedup_key=dedup).first()
    if row:
        return row, False
    row = BankPayment(
        source=source, dedup_key=dedup, reference=ref[:40], reference_digits=_bdv_ref_digits(ref)[:40],
        bank_code=str(bank_code or "")[:4], payer_id=str(payer_id or "")[:20],
        payer_phone=_bdv_normalize_phone(payer_phone) or str(payer_phone or "")[:20],
        pay_date=pay_date, pay_time=str(pay_time or "")[:8], amount=float(amt),
        description=str(description or "")[:300],
        raw_json=json.dumps(raw, ensure_ascii=False) if raw is not None else "",
    )
    db.session.add(row)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return BankPayment.query.filter_by(dedup_key=dedup).first(), False
    return row, True


def _bdv_amount_in_message(message):
    """Monto real que menciona el BDV cuando el importe no coincide ("monto : 120.00")."""
    m = re.search(r"monto\s*:?\s*([\d.,]+)", str(message or ""), re.IGNORECASE)
    if not m:
        return None
    raw = m.group(1).strip(".,")
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    return _bdv_amount_of(raw)


def _bdv_find_bank_payment(order_obj, reference_value: str, expected=None):
    """Pago del banco aún sin usar con la misma referencia (al menos los últimos
    6 dígitos), de los últimos días. Devuelve (fila, "exacto"|"menor") o (None, None):
    "menor" es un pago incompleto (el cliente pagó menos de lo esperado)."""
    ref = _bdv_ref_digits(reference_value)
    if len(ref) < _BDV_REFERENCE_MIN_MATCH:
        return None, None
    expected = _bdv_amount_of(expected if expected is not None else order_obj.amount)
    if expected is None or not _order_is_bs(order_obj):
        return None, None
    try:
        base_day = datetime.strptime(_bdv_order_payment_date(order_obj), "%Y-%m-%d").date()
    except Exception:
        base_day = now_ve().date()
    since = (base_day - timedelta(days=_BDV_MAX_PAYMENT_AGE_DAYS)).isoformat()
    until = max(base_day + timedelta(days=1), now_ve().date()).isoformat()
    rows_q = BankPayment.query.filter(
        db.or_(BankPayment.order_id.is_(None), BankPayment.order_id == order_obj.id),
        BankPayment.pay_date >= since,
        BankPayment.pay_date <= until,
        BankPayment.amount > 0,
    )
    if _BDV_OVERPAY_MAX_PERCENT is not None:
        max_amount = expected * (Decimal("1") + _BDV_OVERPAY_MAX_PERCENT / Decimal("100"))
        rows_q = rows_q.filter(BankPayment.amount <= float(max_amount) + 0.005)
    rows = rows_q.all()
    exact, less, more = [], [], []
    for row in rows:
        if not _bdv_refs_match(ref, row.reference_digits):
            continue
        diff = row.amount - float(expected)
        (exact if abs(diff) < 0.005 else less if diff < 0 else more).append(row)
    if len(exact) == 1:
        return exact[0], "exacto"
    if not exact and len(less) + len(more) == 1:
        return (less[0], "menor") if less else (more[0], "mayor")
    if exact or less or more:
        print(f"[BDV] Orden #{order_obj.id}: varios pagos coinciden con la referencia; queda para revisión")
    return None, None


def _bdv_sync_movements(date_from, date_to, *, force: bool = False) -> dict:
    """Trae del estado de cuenta (API Consulta de Movimientos) los créditos de
    las fechas indicadas y los guarda como pagos recibidos."""
    cfg = _bdv_config()
    if not (cfg.get("account") and cfg.get("movements_api_key")):
        return {"ok": False, "message": "Consulta de Movimientos no configurada (BDV_CUENTA)"}
    key = (date_from.isoformat(), date_to.isoformat())
    with _BDV_MOVEMENTS_SYNC_LOCK:
        last = _BDV_MOVEMENTS_LAST_SYNC.get(key, 0)
        if not force and time.time() - last < _BDV_MOVEMENTS_MIN_INTERVAL:
            return {"ok": True, "skipped": True}
        _BDV_MOVEMENTS_LAST_SYNC[key] = time.time()
    token, err = _bdv_get_token(cfg, api_key=cfg["movements_api_key"])
    if not token:
        return {"ok": False, "message": err}
    nro = ""
    nuevos = 0
    for _page in range(50):  # tope de seguridad: 5.000 movimientos
        body = {
            "cuenta": cfg["account"],
            "fechaIni": date_from.strftime("%d/%m/%Y"),
            "fechaFin": date_to.strftime("%d/%m/%Y"),
            "tipoMoneda": "VES",
            "nroMovimiento": nro,
        }
        try:
            resp = _requests_lib.post(cfg["movements_url"], json=body, timeout=cfg.get("timeout") or 30,
                                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            data = resp.json()
        except Exception as exc:
            return {"ok": False, "message": f"No se pudo consultar el estado de cuenta ({type(exc).__name__})"}
        if resp.status_code == 401:
            _bdv_invalidate_token()
        if resp.status_code != 200 or str((data or {}).get("code")) != "1000":
            return {"ok": False, "message": f"BDV movimientos: {str((data or {}).get('message') or (data or {}).get('description') or resp.status_code)}"}
        movs = ((data.get("data") or {}).get("movs")) or []
        for m in movs:
            if str(m.get("mov") or "").upper() != "CREDITO":
                continue
            obs = str(m.get("observacion") or "")
            payer = re.search(r"\b([VEJPG])0*(\d{5,10})\b", obs)
            # "PAGOMOVIL OTROS BANCOS 0104 04142698301 J000029709" trae banco y teléfono del pagador
            otro = re.search(r"OTROS\s+BANCOS?\s+(\d{4})\s+(0\d{10})", obs, re.IGNORECASE)
            bank_code = otro.group(1) if otro else ("0102" if "PAGOMOVIL BDV" in obs.upper() else "")
            _row, nuevo = _bdv_store_bank_payment(
                source="movimientos",
                reference=str(m.get("referencia") or "").strip(),
                amount=m.get("importe"),
                pay_date=str(m.get("fecha") or "")[:10],
                pay_time=str(m.get("hora") or ""),
                payer_id=f"{payer.group(1)}{payer.group(2)}" if payer else "",
                bank_code=bank_code,
                payer_phone=otro.group(2) if otro else "",
                description=(str(m.get("descripcion") or "").strip() + " | " + obs.strip())[:300],
                raw=m,
            )
            nuevos += 1 if nuevo else 0
        db.session.commit()
        if len(movs) < 100:
            break
        nro = str(movs[-1].get("nroMov") or "")
        if not nro:
            break
    return {"ok": True, "nuevos": nuevos}


def _bdv_ref_used_by_other(order_obj, reference_value: str):
    """Pago del banco con esta referencia ya aplicado a OTRA orden (de los últimos días)."""
    ref = _bdv_ref_digits(reference_value)
    if len(ref) < _BDV_REFERENCE_MIN_MATCH:
        return None
    since = (now_ve().date() - timedelta(days=_BDV_MAX_PAYMENT_AGE_DAYS + 4)).isoformat()
    for row in BankPayment.query.filter(BankPayment.order_id.isnot(None), BankPayment.order_id != order_obj.id,
                                        BankPayment.pay_date >= since).all():
        if _bdv_refs_match(ref, row.reference_digits):
            return row
    return None


def _bdv_used_result(order_obj, row, reference_value: str, reference_source: str) -> dict:
    return {
        "ok": True, "verified": False, "bdv_result": "already_conciliated",
        "payment_used_by_order": int(row.order_id),
        "message": f"Ese pago (ref {row.reference}, Bs {row.amount:.2f}) ya se usó en la orden #{row.order_id}",
        "matched_reference": reference_value, "matched_reference_source": reference_source,
    }


def _bdv_verify_by_bank_payments(order_obj, reference_value: str, reference_source: str, expected=None):
    """Valida la orden solo con referencia + monto contra los pagos que el
    propio banco reportó. Devuelve el resultado o None si no hubo coincidencia."""
    row, kind = _bdv_find_bank_payment(order_obj, reference_value, expected)
    if row is None:
        used = _bdv_ref_used_by_other(order_obj, reference_value)
        if used is not None:
            return _bdv_used_result(order_obj, used, reference_value, reference_source)
    if row is None:
        cfg = _bdv_config()
        if cfg.get("account") and cfg.get("movements_api_key"):
            try:
                day = datetime.strptime(_bdv_order_payment_date(order_obj), "%Y-%m-%d").date()
            except Exception:
                day = now_ve().date()
            today = now_ve().date()
            sync = _bdv_sync_movements(min(day - timedelta(days=1), today), today)
            if not sync.get("ok"):
                print(f"[BDV] Movimientos: {sync.get('message')}")
            row, kind = _bdv_find_bank_payment(order_obj, reference_value, expected)
    if row is None:
        return None
    row.order_id = order_obj.id
    row.matched_at = datetime.utcnow()
    if row.bank_code and not order_obj.payer_bank_origin:
        order_obj.payer_bank_origin = row.bank_code
    origen = "notificación del BDV" if row.source == "notificacion" else "estado de cuenta del BDV"
    expected_amt = _bdv_amount_of(expected if expected is not None else order_obj.amount) or Decimal("0")
    overpaid = Decimal(str(row.amount)) - expected_amt if kind == "mayor" else Decimal("0")
    if kind == "menor":
        return {
            "ok": True, "verified": False, "underpaid": True, "bdv_result": "underpaid",
            "paid_amount": float(row.amount), "partial_reference": row.reference, "partial_source": row.source,
            "message": f"Pago incompleto según {origen}: se recibieron Bs {row.amount:.2f}",
            "matched_reference": reference_value, "matched_reference_source": reference_source,
        }
    return {
        "ok": True,
        "verified": True,
        "bdv_result": "conciliated",
        "verification_id": f"bdv-{row.source}:{row.pay_date}:{row.reference}",
        "message": (f"Pago verificado por {origen} (Bs {row.amount:.2f}, ref {row.reference})"
                    + (f" · PAGÓ Bs {overpaid:.2f} DE MÁS" if overpaid > 0 else "")),
        "overpaid_amount": float(overpaid) if overpaid > 0 else 0.0,
        "response": {"bank_payment_id": row.id, "source": row.source, "reference": row.reference,
                     "amount": row.amount, "date": row.pay_date, "time": row.pay_time, "bank": row.bank_code,
                     "payer_id": row.payer_id, "payer_phone": row.payer_phone},
        "request_meta": {"url": "bank_payments", "payload": {}, "status_code": 200},
        "validation": {"expected_amount": f"{float(order_obj.amount or 0):.2f}", "matched_amount": f"{row.amount:.2f}",
                       "amount_candidates": [f"{row.amount:.2f}"]},
        "matched_reference": reference_value,
        "matched_reference_source": reference_source,
    }


def _order_partial_summary(order_obj, state: dict | None = None) -> dict:
    state = state if isinstance(state, dict) else _pabilo_get_payment_state(order_obj)
    parts = [p for p in (state.get("partial_payments") or []) if isinstance(p, dict)]
    paid = sum((_bdv_amount_of(p.get("amount")) or Decimal("0")) for p in parts)
    total = _bdv_amount_of(order_obj.amount) or Decimal("0")
    remaining = total - paid if total > paid else Decimal("0")
    return {"parts": parts, "paid": paid, "total": total, "remaining": remaining}


def _bdv_apply_partial_result(order_obj, state: dict, result: dict, previous: dict, now_iso: str) -> None:
    """Si el resultado es un pago incompleto, lo suma a los pagos parciales de la orden."""
    if result.get("overpaid_amount") and result.get("verified"):
        state["overpaid_amount"] = float(result["overpaid_amount"])
    elif not previous.get("verified"):
        state.pop("overpaid_amount", None)
    if previous.get("underpaid") and not result.get("verified") and not result.get("underpaid"):
        # Una nueva consulta del pago principal no borra el estado de pago incompleto.
        for key in ("underpaid", "partial_payments", "paid_total", "remaining", "message", "bdv_result"):
            if key in previous:
                state[key] = previous[key]
        return
    if not result.get("underpaid"):
        return
    parts = [p for p in (previous.get("partial_payments") or []) if isinstance(p, dict)]
    ref = str(result.get("partial_reference") or "")
    if not any(_bdv_ref_digits(p.get("reference"))[-8:] == _bdv_ref_digits(ref)[-8:] for p in parts):
        parts.append({"reference": ref, "amount": float(result.get("paid_amount") or 0),
                      "source": str(result.get("partial_source") or ""), "at": now_iso})
    state["partial_payments"] = parts
    summary = _order_partial_summary(order_obj, state)
    state["underpaid"] = True
    state["verified"] = False
    state["bdv_result"] = "underpaid"
    state["paid_total"] = float(summary["paid"])
    state["remaining"] = float(summary["remaining"])
    state["message"] = (f"Pago incompleto: recibido Bs {summary['paid']:.2f} de Bs {summary['total']:.2f}. "
                        f"Falta Bs {summary['remaining']:.2f} (el cliente puede completarlo desde su página de pedido)")
    if not state.get("underpaid_email_sent") and str(order_obj.email or "").strip():
        state["underpaid_email_sent"] = now_iso
        _send_underpaid_email(order_obj, summary)


def _order_public_url(order_obj) -> str:
    base = PUBLIC_BASE_URL
    if not base:
        try:
            from flask import has_request_context
            base = _public_base_url() if has_request_context() else ""
        except Exception:
            base = ""
    return f"{base or 'https://inefablestor.com'}/gracias/{order_obj.id}"


def _send_underpaid_email(order_obj, summary: dict) -> None:
    """Avisa al cliente que su pago quedó incompleto, con el enlace para completarlo."""
    to = str(order_obj.email or "").strip()
    if not to:
        return
    brand = _email_brand()
    link = _order_public_url(order_obj)
    st = _email_style()
    falta = f"Bs {summary['remaining']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    recibido = f"Bs {summary['paid']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    total = f"Bs {summary['total']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    subject = f"[{brand}] Te faltan {falta} para completar tu pedido #{order_obj.id}"
    html = f"""<div style="background:{st['bg']};padding:24px;font-family:{st['font']};color:{st['text']}">
<div style="max-width:520px;margin:0 auto;background:{st['card_bg']};border:1px solid {st['border']};border-radius:14px;padding:22px">
<h2 style="margin:0 0 8px;color:{st['warning']};font-size:19px">Tu pago quedó incompleto</h2>
<p style="margin:0 0 14px;color:{st['muted']};font-size:14px;line-height:1.5">Recibimos un pago menor al total de tu pedido #{order_obj.id}. Paga solo lo que falta y escribe la referencia de ese pago nuevo en tu página de pedido.</p>
<table style="width:100%;border-collapse:collapse;font-size:14px;margin-bottom:16px">
<tr><td style="padding:6px 0;color:{st['muted']}">Total del pedido</td><td style="text-align:right">{total}</td></tr>
<tr><td style="padding:6px 0;color:{st['muted']}">Recibido</td><td style="text-align:right">{recibido}</td></tr>
<tr><td style="padding:6px 0;color:{st['muted']};font-weight:700">Falta por pagar</td><td style="text-align:right;font-weight:800;color:{st['success']};font-size:17px">{falta}</td></tr>
</table>
<a href="{link}" style="display:block;text-align:center;background:{st['success']};color:#06130b;text-decoration:none;font-weight:800;padding:12px;border-radius:10px">Completar mi pago</a>
<p style="margin:14px 0 0;color:{st['muted']};font-size:12px">También lo encuentras en la tienda: al iniciar sesión verás el aviso "Completa tu pago".</p>
</div></div>"""
    text = (f"Tu pago del pedido #{order_obj.id} quedó incompleto.\nTotal: {total}\nRecibido: {recibido}\n"
            f"Falta por pagar: {falta}\n\nCompleta tu pago aquí: {link}\n")

    def _runner():
        try:
            if not send_email_html(to, subject, html, text):
                send_email(to, subject, text)
        except Exception as exc:
            print(f"[BDV] No se pudo enviar el correo de pago incompleto de la orden #{order_obj.id}: {exc}")
    threading.Thread(target=_runner, daemon=True, name=f"pago-incompleto-{order_obj.id}").start()


def _underpaid_orders_for_viewer() -> list:
    """Órdenes con pago incompleto del usuario logueado (o creadas en este navegador)."""
    user = session.get("user") or {}
    ids = set()
    try:
        ids.update(int(x) for x in (session.get(THANKS_SESSION_ORDERS_KEY) or []) if str(x).isdigit())
    except Exception:
        pass
    since = datetime.utcnow() - timedelta(days=_BDV_MAX_PAYMENT_AGE_DAYS + 4)
    q = Order.query.filter(Order.status == "pending", Order.method == "pm", Order.created_at >= since)
    conds = []
    if user.get("role") == "user" and user.get("user_id"):
        conds.append(Order.user_id == int(user["user_id"]))
    elif user.get("role") == "admin" and ADMIN_EMAIL:
        # El admin no tiene user_id: ve los pedidos hechos con su correo (p. ej. pruebas).
        conds.append(db.func.lower(Order.email) == ADMIN_EMAIL.strip().lower())
    if ids:
        conds.append(Order.id.in_(list(ids)))
    if not conds:
        return []
    out = []
    for o in q.filter(db.or_(*conds)).order_by(Order.id.desc()).limit(10).all():
        st = _pabilo_get_payment_state(o)
        if st.get("underpaid"):
            summary = _order_partial_summary(o, st)
            try:
                meta = _thanks_order_display_meta(o) or {}
            except Exception:
                meta = {}
            out.append({"order_id": o.id, "remaining": float(summary["remaining"]), "url": f"/gracias/{o.id}",
                        "total": float(summary["total"]), "paid": float(summary["paid"]),
                        "package": str(meta.get("package_display") or ""),
                        "player": str(meta.get("player_display") or ""),
                        "created_at": o.created_at.isoformat() if o.created_at else ""})
    return out


def _bdv_complete_partial_payment(order_obj, reference: str) -> dict:
    """El cliente pagó lo que faltaba: verifica ese segundo pago por el monto pendiente."""
    state = _pabilo_get_payment_state(order_obj)
    if (order_obj.status or "").lower() != "pending" or not state.get("underpaid"):
        return {"ok": False, "error": "Esta orden no tiene un pago pendiente por completar"}
    ref = _bdv_ref_digits(reference)
    if len(ref) < _BDV_REFERENCE_MIN_MATCH:
        return {"ok": False, "error": f"Escribe al menos los últimos {_BDV_REFERENCE_MIN_MATCH} dígitos de la referencia"}
    summary = _order_partial_summary(order_obj, state)
    used = [_bdv_ref_digits(p.get("reference")) for p in summary["parts"]] + [_bdv_ref_digits(order_obj.reference)]
    for u in used:
        if u and _bdv_refs_match(u, ref):
            return {"ok": False, "error": "Esa referencia ya se usó en esta orden. Escribe la del pago nuevo."}
    tries = int(state.get("complement_attempts") or 0)
    if tries >= 15:
        return {"ok": False, "error": "Demasiados intentos. Escríbele al soporte para revisar tu pago."}
    state["complement_attempts"] = tries + 1
    _pabilo_set_payment_state(order_obj, state)
    db.session.commit()

    remaining = summary["remaining"]
    result = _bdv_verify_payment_once(order_obj, reference_override=ref, reference_source="complemento",
                                      expected_amount=remaining)
    now_iso = datetime.utcnow().isoformat()
    state = _pabilo_get_payment_state(order_obj)
    parts = [p for p in (state.get("partial_payments") or []) if isinstance(p, dict)]
    if result.get("verified"):
        parts.append({"reference": ref, "amount": float(remaining), "source": "complemento", "at": now_iso})
    elif result.get("underpaid"):
        parts.append({"reference": ref, "amount": float(result.get("paid_amount") or 0), "source": "complemento", "at": now_iso})
    else:
        db.session.commit()
        print(f"[BDV] Complemento de la orden #{order_obj.id} sin confirmar: {result.get('message')}")
        if result.get("ok") and result.get("bdv_result") == "amount_mismatch":
            error = (f"Encontramos ese pago, pero el monto no coincide. Debe ser exactamente Bs {remaining:.2f}. "
                     "Si pagaste otro monto, escríbele al soporte.")
        else:
            error = ("Todavía no encontramos ese pago. Si acabas de pagar, espera un minuto e intenta de nuevo, "
                     "y revisa que la referencia sea la del pago nuevo.")
        return {"ok": False, "error": error}
    state["partial_payments"] = parts
    summary = _order_partial_summary(order_obj, state)
    state["paid_total"] = float(summary["paid"])
    state["remaining"] = float(summary["remaining"])
    if summary["remaining"] <= Decimal("0.005"):
        state.update({
            "underpaid": False, "verified": True, "bdv_result": "conciliated",
            "verification_id": f"bdv-partes:{'+'.join(_bdv_ref_digits(p.get('reference'))[-6:] for p in parts)}",
            "message": f"Pago completado en {len(parts)} pagos (Bs {summary['paid']:.2f})",
        })
        order_obj.payment_verified_at = datetime.utcnow()
        order_obj.payment_verification_id = state["verification_id"][:120]
        _pabilo_set_payment_state(order_obj, state)
        db.session.commit()
        if bool(_pabilo_eligibility_info(order_obj).get("eligible")) and (order_obj.status or "").lower() == "pending":
            _auto_approve_order(order_obj, source_label="BDVComplemento", binance_auto=False)
        return {"ok": True, "completed": True, "message": "¡Listo! Tu pago quedó completo y tu orden sigue su curso."}
    state["message"] = (f"Pago incompleto: recibido Bs {summary['paid']:.2f} de Bs {summary['total']:.2f}. "
                        f"Falta Bs {summary['remaining']:.2f}")
    _pabilo_set_payment_state(order_obj, state)
    db.session.commit()
    return {"ok": True, "completed": False, "remaining": float(summary["remaining"]),
            "message": f"Recibimos ese pago, pero todavía faltan Bs {summary['remaining']:.2f}."}


def _bdv_try_orders_for_payment(payment_id: int) -> None:
    """Llegó un pago nuevo: busca la orden pendiente con esa referencia y monto
    y la verifica (y aprueba si es recarga automática)."""
    row = BankPayment.query.get(payment_id)
    if not row or row.order_id:
        return
    since = datetime.utcnow() - timedelta(days=_BDV_MAX_PAYMENT_AGE_DAYS)
    candidates_q = Order.query.filter(
        Order.status == "pending",
        Order.method == "pm",
        Order.created_at >= since,
    )
    # el monto se valida al verificar (exacto, incompleto o de más)
    if _BDV_OVERPAY_MAX_PERCENT is not None:
        candidates_q = candidates_q.filter(
            Order.amount * (1 + float(_BDV_OVERPAY_MAX_PERCENT) / 100) >= float(row.amount) - 0.005)
    candidates = candidates_q.all()
    bank_ref = str(row.reference_digits or "")
    for order_obj in candidates:
        for ref in (order_obj.reference, order_obj.capture_reference):
            if _bdv_refs_match(ref, bank_ref):
                try:
                    _pabilo_verify_and_update_order(
                        order_obj,
                        auto_approve_on_verified=bool(_pabilo_eligibility_info(order_obj).get("eligible")),
                        source="bdv_notificacion",
                    )
                except Exception as exc:
                    print(f"[BDV] Error verificando la orden #{order_obj.id} por notificación: {exc}")
                return


def _bdv_connection_test() -> dict:
    """Pide un token (sin consultar pagos). Sirve para el botón 'Probar conexión'."""
    cfg = _bdv_config()
    token, error = _bdv_get_token(cfg, force=True)
    return {
        "ok": bool(token),
        "message": "Conexión con el BDV correcta (token generado)" if token else error,
        "base_url": cfg.get("base_url"),
        "has_api_key": bool(cfg.get("api_key")),
        "phone_destino": cfg.get("phone_destino") or "",
        "phone_destino_ok": bool(cfg.get("phone_destino")),
    }


def _pabilo_user_bank_id_for_method(method: str) -> str:
    cfg = _pabilo_config()
    normalized = _pabilo_normalize_method(method)
    configured = str((cfg.get("user_bank_ids") or {}).get(normalized) or "").strip()
    if configured:
        return configured
    legacy = str(cfg.get("user_bank_id") or "").strip()
    if legacy and normalized == _pabilo_normalize_method(cfg.get("method") or "pm"):
        return legacy
    return ""


def _pabilo_verify_endpoint(user_bank_id: str, base_url: str = "") -> str:
    raw_base_url = str(base_url or "").strip()
    if not raw_base_url:
        raw_base_url = "https://api.pabilo.app"
    if raw_base_url.startswith("http://"):
        raw_base_url = "https://" + raw_base_url[len("http://"):]
    elif not raw_base_url.startswith("https://"):
        raw_base_url = "https://" + raw_base_url.lstrip("/")

    lowered = raw_base_url.lower()
    if "pabilo.app/docs" in lowered or lowered.endswith("pabilo.app"):
        raw_base_url = "https://api.pabilo.app"
        lowered = raw_base_url.lower()
    raw_base_url = raw_base_url.rstrip("/")

    if "/userbankpayment/" in lowered:
        if not lowered.endswith("/betaserio"):
            raw_base_url = raw_base_url + "/betaserio"
        return raw_base_url

    return f"{raw_base_url}/userbankpayment/{str(user_bank_id or '').strip()}/betaserio"


def _pabilo_datetime_to_iso(value) -> str:
    if isinstance(value, datetime):
        try:
            return value.isoformat()
        except Exception:
            return ""
    return str(value or "")


def _pabilo_get_payment_state(order_obj):
    state = _load_order_automation_state(order_obj)
    raw = state.get("payment_verify")
    raw_state = raw if isinstance(raw, dict) else {}
    attempts = 0
    try:
        attempts = int(order_obj.payment_verification_attempts or raw_state.get("attempts") or 0)
    except Exception:
        attempts = 0
    verified = bool(order_obj.payment_verified_at or raw_state.get("verified"))
    verification_id = str(order_obj.payment_verification_id or raw_state.get("verification_id") or "")
    last_checked_at = _pabilo_datetime_to_iso(order_obj.payment_last_verification_at) or str(raw_state.get("last_checked_at") or "")
    provider = str(raw_state.get("provider") or ("pabilo" if (attempts or verified or verification_id) else ""))
    return {
        **raw_state,
        "provider": provider,
        "attempts": attempts,
        "verified": verified,
        "verification_id": verification_id,
        "last_checked_at": last_checked_at,
    }


def _pabilo_set_payment_state(order_obj, payment_state: dict):
    state = _load_order_automation_state(order_obj)
    # La copia en memoria puede ser de antes de que otro proceso empezara la
    # recarga automática: si se guarda tal cual, borra la lista de recargas
    # («units») y las que faltan nunca se envían (orden #4687, 25-dic-2026:
    # 4 pases, solo salió el primero). Lo que falte aquí se toma de la base.
    try:
        with db.session.no_autoflush:
            raw = db.session.execute(
                db.text("SELECT automation_json FROM orders WHERE id = :oid"), {"oid": order_obj.id}
            ).scalar()
        latest = json.loads(raw or "{}")
        if isinstance(latest, dict):
            for key, value in latest.items():
                state.setdefault(key, value)
    except Exception:
        pass
    state["payment_verify"] = payment_state or {}
    _save_order_automation_state(order_obj, state)


def _ubii_parse_amount(raw_value):
    cleaned = str(raw_value or "").strip()
    if not cleaned:
        return None
    cleaned = cleaned.replace(" ", "")
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        return Decimal(cleaned).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return None


def _ubii_normalize_reference_regex(raw_value) -> str:
    regex = str(raw_value or "").strip()
    if not regex or regex in (r"referencia\s+(\d+)", r"referencia\s*(\d+)"):
        return r"referencia\D*(\d+)"
    return regex


def _ubii_collect_payload_text(payload: dict, cfg: dict | None = None) -> str:
    if not isinstance(payload, dict):
        return ""

    config = cfg or _ubii_config()
    text_field = str(config.get("text_field") or "texto").strip() or "texto"
    preferred_keys = [
        text_field,
        "texto",
        "text",
        "message",
        "body",
        "cuerpo",
        "notification_text",
        "notification_body",
        "title",
        "titulo",
        "notification_title",
        "subject",
    ]
    for key in preferred_keys:
        raw_value = payload.get(key)
        if raw_value is None or isinstance(raw_value, (dict, list, tuple, set)):
            continue
        text = str(raw_value).strip()
        if not text:
            continue
        return text
    return ""


def _ubii_extract_notification_data(payload: dict, cfg: dict | None = None):
    config = cfg or _ubii_config()
    source_text = _ubii_collect_payload_text(payload, config)

    amount_raw = ""
    reference_raw = ""

    amount_match = None
    reference_match = None
    amount_pattern = str(config.get("amount_regex") or "").strip()
    reference_pattern = str(config.get("reference_regex") or "").strip()
    try:
        if amount_pattern and source_text:
            amount_match = re.search(amount_pattern, source_text, re.IGNORECASE)
    except re.error:
        amount_match = None
    try:
        if reference_pattern and source_text:
            reference_match = re.search(reference_pattern, source_text, re.IGNORECASE)
    except re.error:
        reference_match = None

    if not amount_raw:
        amount_raw = (amount_match.group(1) if amount_match else "") or ""
    if not reference_raw:
        reference_raw = (reference_match.group(1) if reference_match else "") or ""
    return {
        "text": source_text,
        "amount_raw": amount_raw.strip(),
        "amount": _ubii_parse_amount(amount_raw),
        "reference": _pabilo_normalize_reference_value(reference_raw),
    }


_ACTIVE_REFERENCE_ORDER_STATUSES = ("pending", "approved", "delivered")


def _normalize_numeric_reference_value(raw_value: str) -> str:
    digits = re.sub(r"\D", "", str(raw_value or ""))
    if not digits:
        return ""
    # Take last 6 digits to prevent variations
    last_six = digits[-6:]
    return last_six


def _normalize_order_reference_for_match(raw_value: str) -> str:
    raw = str(raw_value or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        return _normalize_numeric_reference_value(raw)
    return re.sub(r"[^a-z0-9]", "", raw.lower())


def _validate_reference_input(method_value: str, reference: str):
    ref = str(reference or "").strip()
    if not ref:
        return False, "Referencia requerida"

    method = (method_value or "").strip().lower()
    is_binance_auto = (
        method == "binance"
        and get_config_value("binance_auto_enabled", "0") == "1"
        and len(ref) == 6
        and ref.isalnum()
    )
    if is_binance_auto:
        if not ref.isalnum() or len(ref) != 6:
            return False, "Código de verificación inválido"
        return True, ref.upper()

    if not (ref.isdigit() and 1 <= len(ref) <= 21):
        return False, "La referencia debe ser numérica (máximo 21 dígitos)"
    return True, ref


def _find_existing_order_by_reference(reference: str, *, exclude_order_id: int | None = None, statuses=None):
    normalized_reference = _normalize_order_reference_for_match(reference)
    if not normalized_reference:
        return None

    query = Order.query
    if statuses:
        query = query.filter(Order.status.in_(tuple(statuses)))
    if exclude_order_id:
        query = query.filter(Order.id != int(exclude_order_id))

    for existing_order in query.order_by(Order.created_at.desc()).all():
        if _normalize_order_reference_for_match(existing_order.reference) == normalized_reference:
            return existing_order
    return None


def _find_existing_order_by_capture_reference(reference: str, *, exclude_order_id: int | None = None, statuses=None):
    normalized_reference = _normalize_order_reference_for_match(reference)
    if not normalized_reference:
        return None

    query = Order.query
    if statuses:
        query = query.filter(Order.status.in_(tuple(statuses)))
    if exclude_order_id:
        query = query.filter(Order.id != int(exclude_order_id))

    for existing_order in query.order_by(Order.created_at.desc()).all():
        if _normalize_order_reference_for_match(existing_order.capture_reference or "") == normalized_reference:
            return existing_order
    return None


def _find_existing_order_by_capture_fingerprint(relative_path: str, *, exclude_order_id: int | None = None, statuses=None):
    capture_path = _capture_absolute_path(relative_path)
    if not capture_path or not os.path.exists(capture_path):
        return None

    try:
        target_fingerprint = _capture_reference_file_fingerprint(capture_path)
    except Exception:
        return None
    if not target_fingerprint:
        return None

    query = Order.query
    if statuses:
        query = query.filter(Order.status.in_(tuple(statuses)))
    if exclude_order_id:
        query = query.filter(Order.id != int(exclude_order_id))

    for existing_order in query.order_by(Order.created_at.desc()).all():
        other_relative_path = str(existing_order.payment_capture or "").strip()
        if not other_relative_path:
            continue
        other_capture_path = _capture_absolute_path(other_relative_path)
        if not other_capture_path or not os.path.exists(other_capture_path):
            continue
        try:
            if _capture_reference_file_fingerprint(other_capture_path) == target_fingerprint:
                return existing_order
        except Exception:
            continue
    return None


def _is_reference_already_used(reference: str, exclude_order_id: int | None = None) -> bool:
    """Check if the reference has already been used in an approved order."""
    if not reference:
        return False
    normalized = _normalize_order_reference_for_match(reference)
    if not normalized:
        return False
    existing = _find_existing_order_by_reference(
        reference,
        exclude_order_id=exclude_order_id,
        statuses=("approved", "delivered")
    )
    if existing is not None:
        return True
    # Pagos registrados como recarga manual desde la app de vendedores (no tienen orden)
    try:
        return bool(_staff_app["manual_ref_used"](reference))
    except Exception:
        return False


def _reference_conflict_error_message(existing_order) -> str:
    status = str(getattr(existing_order, "status", "") or "").strip().lower()
    if status == "pending":
        return "Su referencia ya fue subida y su recarga está siendo procesada"
    return "Esa referencia ya fue utilizada en otra orden"


def _ubii_order_amount_matches(order_obj, expected_amount: Decimal | None) -> bool:
    if expected_amount is None:
        return False
    try:
        order_amount = Decimal(str(order_obj.amount or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return False
    return expected_amount >= order_amount


def _ubii_normalize_reference_value(value) -> str:
    return _normalize_order_reference_for_match(value)


def _ubii_reference_match_key(value) -> str:
    normalized = _pabilo_normalize_reference_value(value)
    if not normalized:
        return ""
    if normalized.isdigit():
        return normalized[-4:]
    return normalized


def _ubii_find_matching_order(reference: str, amount: Decimal | None, method: str):
    normalized_reference = _ubii_normalize_reference_value(reference)
    reference_match_key = _ubii_reference_match_key(reference)
    if not normalized_reference or not reference_match_key:
        return None, "Referencia no encontrada en la notificación", False

    normalized_method = _pabilo_normalize_method(method or "pm")
    pending_rows = Order.query.filter(Order.status == "pending").order_by(Order.created_at.desc()).all()
    candidates = [
        row for row in pending_rows
        if _ubii_reference_match_key(row.reference or "") == reference_match_key
        and _pabilo_normalize_method(row.method or "") == normalized_method
    ]

    if amount is not None:
        amount_candidates = [row for row in candidates if _ubii_order_amount_matches(row, amount)]
        if amount_candidates:
            candidates = amount_candidates
        elif candidates:
            return None, "La referencia existe pero el monto no coincide con ninguna orden pendiente", False

    if len(candidates) > 1:
        return None, "Hay varias órdenes pendientes con esa referencia; incluye el monto exacto para decidir", False
    if len(candidates) == 1:
        return candidates[0], "", False

    processed_rows = Order.query.filter(Order.status.in_(["approved", "delivered"]))\
        .order_by(Order.created_at.desc()).all()
    processed = [
        row for row in processed_rows
        if _ubii_reference_match_key(row.reference or "") == reference_match_key
        and _pabilo_normalize_method(row.method or "") == normalized_method
        and _ubii_order_amount_matches(row, amount)
    ]
    if processed:
        return processed[0], "La orden ya estaba procesada anteriormente", True

    return None, "No existe una orden pendiente que coincida con la referencia recibida", False


def _ubii_verify_and_update_order(order_obj, extracted: dict, *, payload: dict | None = None, source: str = "ubii_webhook"):
    current = _pabilo_get_payment_state(order_obj)
    attempts = 0
    try:
        attempts = int(order_obj.payment_verification_attempts or current.get("attempts") or 0)
    except Exception:
        attempts = 0

    checked_at = datetime.utcnow()
    now_iso = checked_at.isoformat()
    verification_id = str(extracted.get("reference") or order_obj.reference or order_obj.payment_verification_id or "")
    message = "Pago verificado desde webhook Ubii"
    request_url = "/webhook-ubii"
    if source == "admin_manual_ubii":
        message = "Coincidencia manual basada en texto de notificacion Ubii; no se consulto una API externa"
        request_url = f"/admin/orders/{order_obj.id}/verify-ubii"

    order_obj.payment_verification_attempts = attempts + 1
    order_obj.payment_last_verification_at = checked_at
    order_obj.payment_verified_at = checked_at
    order_obj.payment_verification_id = verification_id

    state = {
        "provider": "ubii",
        "enabled": bool(_ubii_config().get("enabled")),
        "method": _pabilo_normalize_method(order_obj.method or ""),
        "attempts": attempts + 1,
        "last_checked_at": now_iso,
        "verified": True,
        "verification_id": verification_id,
        "message": message,
        "source": source,
        "last_request_url": request_url,
        "last_request_payload": {
            "text": str(extracted.get("text") or ""),
            "amount": str(extracted.get("amount") or ""),
            "amount_raw": str(extracted.get("amount_raw") or ""),
            "reference": verification_id,
            "payload": payload or {},
        },
        "last_response_status": 200,
    }
    _pabilo_set_payment_state(order_obj, state)
    db.session.commit()

    if (order_obj.status or "").lower() == "pending":
        if _is_reference_already_used(order_obj.reference, exclude_order_id=order_obj.id):
            print(f"[UbiiAuto] Reference '{order_obj.reference}' already used in another approved order. Skipping auto-approve for order #{order_obj.id}.")
        else:
            _auto_approve_order(order_obj, source_label="UbiiAuto", binance_auto=False)

    return {
        "ok": True,
        "verified": True,
        "verification_id": verification_id,
        "message": message,
        "order_status": order_obj.status,
        "request_meta": {
            "url": request_url,
            "payload": state.get("last_request_payload") or {},
            "status_code": 200,
        },
    }


def _validate_order_reference_value(order_obj, reference: str, *, exclude_order_id: int | None = None):
    ok, ref_or_error = _validate_reference_input(order_obj.method, reference)
    if not ok:
        return False, ref_or_error

    existing_order = _find_existing_order_by_reference(
        ref_or_error,
        exclude_order_id=exclude_order_id,
        statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
    )
    if existing_order:
        return False, _reference_conflict_error_message(existing_order)

    return True, ref_or_error


def _normalize_order_idempotency_key(raw_value) -> str:
    return str(raw_value or "").strip()[:120]


def _find_order_by_idempotency_key(key: str):
    safe_key = _normalize_order_idempotency_key(key)
    if not safe_key:
        return None
    return Order.query.filter(Order.idempotency_key == safe_key).order_by(Order.id.desc()).first()


def _reset_order_payment_verification_state(order_obj, *, message: str, source: str = "admin_reference_edit"):
    order_obj.payment_verification_id = ""
    order_obj.payment_verified_at = None
    order_obj.payment_verification_attempts = 0
    order_obj.payment_last_verification_at = None
    active_provider = _payment_verification_provider() or "pabilo"
    _pabilo_set_payment_state(order_obj, {
        "provider": active_provider,
        "enabled": (
            bool(_pabilo_config().get("enabled")) if active_provider == "pabilo"
            else bool(_bdv_config().get("enabled")) if active_provider == "bdv"
            else bool(_ubii_config().get("enabled"))
        ),
        "method": _pabilo_normalize_method(order_obj.method or ""),
        "attempts": 0,
        "verified": False,
        "verification_id": "",
        "last_checked_at": "",
        "message": str(message or ""),
        "source": str(source or "admin_reference_edit"),
        "last_request_url": "",
        "last_request_payload": {},
        "last_response_status": 0,
    })


def _pabilo_exact_amount_value(order_obj):
    if not order_obj:
        return None
    try:
        amount_decimal = Decimal(str(order_obj.amount or 0)).normalize()
    except (InvalidOperation, ValueError, TypeError):
        return None
    if amount_decimal <= 0:
        return None
    if amount_decimal != amount_decimal.to_integral_value():
        return None
    return int(amount_decimal.to_integral_value())


def _pabilo_normalize_reference_value(value) -> str:
    return _normalize_order_reference_for_match(value)


def _pabilo_integral_amount_value(value):
    if value in (None, ""):
        return None
    try:
        amount_decimal = Decimal(str(value)).normalize()
    except (InvalidOperation, ValueError, TypeError):
        return None
    if amount_decimal <= 0:
        return None
    if amount_decimal != amount_decimal.to_integral_value():
        return None
    return int(amount_decimal.to_integral_value())


def _pabilo_extract_response_values(payload: dict, candidate_keys) -> list:
    normalized_keys = {re.sub(r"[^a-z0-9]", "", str(key).lower()) for key in candidate_keys}
    collected = []

    def _walk(node):
        if len(collected) >= 30:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
                if normalized_key in normalized_keys and not isinstance(value, (dict, list, tuple, set)):
                    collected.append(value)
                if isinstance(value, (dict, list, tuple)):
                    _walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(payload or {})
    return collected


def _pabilo_response_match_info(response_data: dict, order_obj) -> dict:
    return _pabilo_response_match_info_for_reference(
        response_data,
        order_obj,
        str(order_obj.reference or "").strip(),
    )


def _pabilo_payment_date_verdict(response_data: dict) -> str:
    """Piso de fecha (PAYMENT_MIN_DATE, día de Venezuela) para los pagos de Pabilo.

    La tienda reabrió con la base vacía y se perdió el registro de referencias ya usadas:
    sin este piso un cliente podría reclamar otra vez un pago móvil viejo. Pabilo informa
    `movement_date` (día del movimiento en el banco) y `created_at` (cuándo registró el
    pago por primera vez). Devuelve 'ok', 'old' o 'unknown'.
    """
    from datetime import datetime as _dt, timezone as _tz

    day = (os.environ.get("PAYMENT_MIN_DATE") or "").strip()
    if not day:
        return "ok"
    try:
        # Medianoche de Venezuela (UTC-4) del día configurado.
        floor = _dt.fromisoformat(f"{day}T04:00:00+00:00")
    except ValueError:
        return "ok"

    def _parse(value):
        if not value:
            return None
        try:
            parsed = _dt.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_tz.utc)
        # Pabilo manda '0001-01-01T00:00:00Z' cuando no conoce una fecha.
        return parsed if parsed.year >= 2000 else None

    data = response_data.get("data") if isinstance(response_data, dict) else None
    data = data if isinstance(data, dict) else {}
    payment = data.get("user_bank_payment") if isinstance(data.get("user_bank_payment"), dict) else {}
    is_new = bool(data.get("is_new"))
    movement = _parse(payment.get("movement_date"))
    created = _parse(payment.get("created_at"))

    if movement is not None and movement < floor:
        return "old"
    # Ya estaba registrado en Pabilo antes del piso: lo cobró la tienda anterior.
    if not is_new and created is not None and created < floor:
        return "old"
    if movement is None and created is None:
        return "unknown"
    return "ok"


def _pabilo_response_match_info_for_reference(response_data: dict, order_obj, reference_value: str) -> dict:
    expected_amount = _ubii_parse_amount(getattr(order_obj, "amount", None))
    expected_reference = _pabilo_normalize_reference_value(reference_value)

    amount_candidates_raw = _pabilo_extract_response_values(
        response_data,
        (
            "amount",
            "monto",
            "payment_amount",
            "amount_payment",
            "amount_paid",
            "paid_amount",
            "transaction_amount",
            "transfer_amount",
        ),
    )
    reference_candidates_raw = _pabilo_extract_response_values(
        response_data,
        (
            "bank_reference",
            "bankreference",
            "reference",
            "payment_reference",
            "reference_payment",
            "operation_reference",
            "transfer_reference",
            "transaction_reference",
            "nro_referencia",
            "numero_referencia",
        ),
    )

    amount_candidates = []
    for candidate in amount_candidates_raw:
        normalized_amount = _ubii_parse_amount(candidate)
        if normalized_amount is not None and normalized_amount not in amount_candidates:
            amount_candidates.append(normalized_amount)

    reference_candidates = []
    for candidate in reference_candidates_raw:
        normalized_reference = _pabilo_normalize_reference_value(candidate)
        if normalized_reference and normalized_reference not in reference_candidates:
            reference_candidates.append(normalized_reference)

    amount_present = len(amount_candidates) > 0
    reference_present = len(reference_candidates) > 0
    amount_matches = expected_amount is not None and expected_amount in amount_candidates
    amount_equal_or_greater = bool(
        expected_amount is not None
        and any(candidate >= expected_amount for candidate in amount_candidates)
    )
    reference_matches = bool(expected_reference) and expected_reference in reference_candidates
    amount_valid = amount_present and amount_equal_or_greater
    reference_valid = (not reference_present) or reference_matches
    # Un pago viejo (o sin fecha) nunca se da por válido aunque monto y referencia coincidan.
    payment_date_verdict = _pabilo_payment_date_verdict(response_data)
    matched_amount = None
    if expected_amount is not None:
        eligible_amounts = [candidate for candidate in amount_candidates if candidate >= expected_amount]
        if eligible_amounts:
            matched_amount = min(eligible_amounts)

    return {
        "expected_amount": expected_amount,
        "expected_reference": expected_reference,
        "amount_present": amount_present,
        "reference_present": reference_present,
        "amount_matches": amount_matches,
        "amount_equal_or_greater": amount_equal_or_greater,
        "reference_matches": reference_matches,
        "amount_valid": amount_valid,
        "reference_valid": reference_valid,
        "amount_candidates": amount_candidates,
        "matched_amount": matched_amount,
        "reference_candidates": reference_candidates,
        "payment_date_verdict": payment_date_verdict,
        "matched": amount_valid and reference_valid and payment_date_verdict == "ok",
    }


def _pabilo_payload_movement_type(order_obj) -> str:
    movement_type = str(order_obj.payer_movement_type or _pabilo_config().get("default_movement_type") or "").strip().upper()
    if movement_type in ("GENERIC", "MOVIL_PAY", "TRANSFER"):
        return movement_type
    return ""


def _is_pabilo_payment_method_enforced_for_order(order_obj) -> bool:
    # Los canjes de credito no pasan por Pabilo: el "pago" es el saldo, ya cobrado.
    if _order_paid_with_credit(order_obj):
        return False
    cfg = _pabilo_config()
    if not cfg.get("enabled") or not cfg.get("enforce_method"):
        return False
    return _order_has_auto_recharges(order_obj)


def _pabilo_request_info(order_obj) -> dict:
    return _pabilo_request_info_with_reference(order_obj, str(order_obj.reference or "").strip())


def _pabilo_request_info_with_reference(order_obj, reference_value: str) -> dict:
    if _payment_verification_provider() == "bdv":
        return _bdv_request_info_with_reference(order_obj, reference_value)
    cfg = _pabilo_config()
    order_method = _pabilo_normalize_method(order_obj.method or "")
    expected_method = _pabilo_normalize_method(cfg.get("method") or "pm")
    enabled = bool(cfg.get("enabled"))
    api_key = str(cfg.get("api_key") or "").strip()
    user_bank_id = _pabilo_user_bank_id_for_method(order_method)
    safe_reference = str(reference_value or "").strip()
    reasons = []

    if _order_paid_with_credit(order_obj):
        # Pagada con saldo: no hay transferencia bancaria que validar
        return {
            "requestable": False,
            "reason": "Orden pagada con credito de mini influencer",
            "reasons": ["Orden pagada con credito de mini influencer"],
            "enabled": enabled,
            "expected_method": expected_method,
            "order_method": order_method,
            "has_api_key": bool(api_key),
            "user_bank_id": user_bank_id,
        }

    if not enabled:
        reasons.append("Pabilo esta desactivado")
    if order_method != expected_method:
        reasons.append(
            f"Metodo incompatible: la orden usa {order_method.upper() or 'N/A'} y Pabilo exige {expected_method.upper()}"
        )
    if not api_key:
        reasons.append("Falta API key de Pabilo")
    if not user_bank_id:
        reasons.append(f"Falta UserBankId de Pabilo para {order_method.upper() or expected_method.upper()}")
    if not safe_reference:
        reasons.append("La orden no tiene referencia")
    if _ubii_parse_amount(getattr(order_obj, "amount", None)) is None:
        reasons.append("La orden no tiene un monto valido para validar en Pabilo")

    return {
        "requestable": len(reasons) == 0,
        "reason": "; ".join(reasons),
        "reasons": reasons,
        "enabled": enabled,
        "expected_method": expected_method,
        "order_method": order_method,
        "has_api_key": bool(api_key),
        "user_bank_id": user_bank_id,
    }


def _pabilo_build_payload(order_obj) -> dict:
    return _pabilo_build_payload_with_reference(order_obj, str(order_obj.reference or "").strip())


def _pabilo_build_payload_with_reference(order_obj, reference_value: str) -> dict:
    payload = {
        "bank_reference": str(reference_value or "").strip(),
    }

    if str(order_obj.payer_dni_number or "").strip():
        payload["dni_pagador"] = {
            "dniType": str(order_obj.payer_dni_type or "V").strip().upper(),
            "dniNumber": str(order_obj.payer_dni_number or "").strip(),
        }
    if str(order_obj.payer_phone or "").strip():
        payload["phone_pagador"] = str(order_obj.payer_phone or "").strip()
    if str(order_obj.payer_bank_origin or "").strip():
        payload["bank_origin"] = str(order_obj.payer_bank_origin or "").strip()
    # Pabilo exige fecha_pago: la del cliente o, si no la dio, el día de la orden (hora VE).
    payload["fecha_pago"] = _bdv_order_payment_date(order_obj)

    movement_type = _pabilo_payload_movement_type(order_obj)
    if movement_type:
        payload["movement_type"] = movement_type

    return payload


def _pabilo_eligibility_info(order_obj) -> dict:
    request_info = _pabilo_request_info(order_obj)
    auto_mapped = bool(_order_has_auto_recharges(order_obj))
    reasons = list(request_info.get("reasons") or [])
    if not auto_mapped:
        reasons.append("La orden no tiene recargas mapeadas para automatizacion")

    return {
        "eligible": len(reasons) == 0,
        "reason": "; ".join(reasons),
        "reasons": reasons,
        "enabled": bool(request_info.get("enabled")),
        "expected_method": request_info.get("expected_method"),
        "order_method": request_info.get("order_method"),
        "auto_mapped": auto_mapped,
        "has_api_key": bool(request_info.get("has_api_key")),
        "user_bank_id": request_info.get("user_bank_id"),
        "requestable": bool(request_info.get("requestable")),
    }


def _order_is_pabilo_eligible(order_obj) -> bool:
    return bool(_pabilo_eligibility_info(order_obj).get("eligible"))


def _pabilo_verify_payment_once(
    order_obj,
    *,
    reference_override: str = "",
    reference_source: str = "manual",
    max_attempts: int = 3,
    retry_delay_seconds: int = 2,
):
    if _payment_verification_provider() == "bdv":
        return _bdv_verify_payment_once(
            order_obj,
            reference_override=reference_override,
            reference_source=reference_source,
            max_attempts=min(int(max_attempts or 1), 2),
            retry_delay_seconds=retry_delay_seconds,
        )
    if not order_obj:
        return {"ok": False, "verified": False, "message": "Orden inválida"}
    candidate_reference = str(reference_override or order_obj.reference or "").strip()
    request_info = _pabilo_request_info_with_reference(order_obj, candidate_reference)
    if not request_info.get("requestable"):
        return {
            "ok": False,
            "verified": False,
            "message": request_info.get("reason") or "La orden no se puede consultar en Pabilo",
            "eligibility": _pabilo_eligibility_info(order_obj),
            "request": request_info,
        }
    cfg = _pabilo_config()
    if not candidate_reference:
        return {"ok": False, "verified": False, "message": "La orden no tiene referencia"}

    order_method = _pabilo_normalize_method(order_obj.method or "")
    user_bank_id = _pabilo_user_bank_id_for_method(order_method)
    if not user_bank_id:
        return {"ok": False, "verified": False, "message": f"Falta UserBankId de Pabilo para {order_method.upper()}", "request": request_info}

    configured_url = _pabilo_verify_endpoint(user_bank_id, str(cfg.get('base_url') or '').strip())
    official_url = _pabilo_verify_endpoint(user_bank_id, "https://api.pabilo.app")
    url = configured_url
    payload = _pabilo_build_payload_with_reference(order_obj, candidate_reference)
    headers = {
        "Content-Type": "application/json",
        "appKey": cfg.get("api_key"),
    }
    max_attempts = max(int(max_attempts or 1), 1)
    retry_delay_seconds = max(int(retry_delay_seconds or 0), 0)

    def _decode_response_json(resp_obj):
        try:
            return resp_obj.json()
        except Exception:
            return {}

    def _post_verify(current_url, current_payload):
        try:
            current_resp = _requests_lib.post(
                current_url,
                json=current_payload,
                headers=headers,
                timeout=cfg.get("timeout", 30),
            )
        except _requests_lib.exceptions.Timeout:
            return None, current_url, current_payload, {
                "ok": False,
                "verified": False,
                "message": "Pabilo no respondió a tiempo",
                "request_meta": {"url": current_url, "payload": current_payload, "status_code": 0},
            }
        except _requests_lib.exceptions.ConnectionError:
            return None, current_url, current_payload, {
                "ok": False,
                "verified": False,
                "message": "No se pudo conectar con Pabilo",
                "request_meta": {"url": current_url, "payload": current_payload, "status_code": 0},
            }
        except Exception as exc:
            return None, current_url, current_payload, {
                "ok": False,
                "verified": False,
                "message": f"Error consultando Pabilo: {exc}",
                "request_meta": {"url": current_url, "payload": current_payload, "status_code": 0},
            }

        response_text = ""
        try:
            response_text = current_resp.text or ""
        except Exception:
            response_text = ""

        if "movement_type" in current_payload and int(current_resp.status_code or 0) >= 400:
            lowered_response = response_text.lower()
            if "movement_type is not available for this bank" in lowered_response:
                retry_payload = dict(current_payload)
                retry_payload.pop("movement_type", None)
                try:
                    current_resp = _requests_lib.post(
                        current_url,
                        json=retry_payload,
                        headers=headers,
                        timeout=cfg.get("timeout", 30),
                    )
                    current_payload = retry_payload
                except Exception:
                    pass

        if int(current_resp.status_code or 0) == 405 and official_url != configured_url:
            try:
                current_resp = _requests_lib.post(
                    official_url,
                    json=current_payload,
                    headers=headers,
                    timeout=cfg.get("timeout", 30),
                )
                current_url = official_url
            except Exception:
                pass

        return current_resp, current_url, current_payload, None

    last_result = None
    for attempt in range(1, max_attempts + 1):
        resp, url, payload, request_error = _post_verify(url, payload)
        if request_error is not None:
            request_meta = dict(request_error.get("request_meta") or {})
            request_meta["attempt"] = attempt
            request_meta["max_attempts"] = max_attempts
            request_error["request_meta"] = request_meta
            last_result = request_error
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds)
                continue
            return request_error

        data = _decode_response_json(resp)
        payload_data = data.get("data") if isinstance(data.get("data"), dict) else data
        if not isinstance(payload_data, dict):
            payload_data = {}
        ub_payment = payload_data.get("user_bank_payment") if isinstance(payload_data.get("user_bank_payment"), dict) else {}

        accepted_statuses = {
            "verified", "approve", "approved", "aprobado",
            "success", "successful", "completed", "completada",
            "paid", "pagado",
        }
        payment_status = str(
            ub_payment.get("status")
            or payload_data.get("status_payment")
            or payload_data.get("status")
            or ""
        ).strip().lower()
        root_status = str(data.get("status") or "").strip().lower()
        root_message = str(data.get("message") or "").strip().lower()
        verified_flag = bool(payload_data.get("verified") or data.get("verified"))
        verified = (
            (payment_status in accepted_statuses)
            or (root_status in accepted_statuses)
            or ("payment confirmed" in root_message)
            or verified_flag
        )

        verification_id = (
            ub_payment.get("id")
            or ub_payment.get("bank_reference_id")
            or payload_data.get("id")
            or payload_data.get("verification_id")
            or payload_data.get("payment_id")
            or data.get("id")
            or data.get("verification_id")
        )
        request_meta = {
            "url": url,
            "payload": payload,
            "status_code": int(resp.status_code or 0),
            "attempt": attempt,
            "max_attempts": max_attempts,
        }

        if resp.status_code in (401, 403):
            return {
                "ok": False,
                "verified": False,
                "message": "La API key de Pabilo es inválida o no tiene permisos",
                "response": data,
                "request_meta": request_meta,
            }
        if resp.status_code == 402:
            return {
                "ok": False,
                "verified": False,
                "message": "La cuenta de Pabilo no tiene créditos suficientes",
                "response": data,
                "request_meta": request_meta,
            }
        if resp.status_code == 404:
            last_result = {
                "ok": True,
                "verified": False,
                "message": "El pago todavía no aparece en Pabilo",
                "response": data,
                "request_meta": request_meta,
            }
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds)
                continue
            return last_result
        if resp.status_code == 429:
            return {
                "ok": False,
                "verified": False,
                "message": "Pabilo está limitando demasiadas consultas seguidas. Intenta de nuevo en unos segundos.",
                "response": data,
                "request_meta": request_meta,
            }
        if resp.status_code >= 500:
            last_result = {
                "ok": False,
                "verified": False,
                "message": str(data.get("message") or data.get("error") or f"Error HTTP {resp.status_code} en Pabilo"),
                "response": data,
                "request_meta": request_meta,
            }
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds)
                continue
            return last_result
        if resp.status_code >= 400:
            error_msg = str(data.get("message") or data.get("error") or f"Error HTTP {resp.status_code} en Pabilo").lower()
            bank_failure_keywords = [
                "banco", "bank", "timeout", "tiempo", "temporalmente",
                "temporarily", "unavailable", "no disponible", "intente",
                "try again", "reintentar", "service", "servicio",
                "fallo", "failed", "error de conexión", "connection",
            ]
            is_bank_failure = any(kw in error_msg for kw in bank_failure_keywords)
            if is_bank_failure and attempt < max_attempts:
                last_result = {
                    "ok": False,
                    "verified": False,
                    "message": str(data.get("message") or data.get("error") or f"Error HTTP {resp.status_code} en Pabilo"),
                    "response": data,
                    "request_meta": request_meta,
                }
                time.sleep(retry_delay_seconds)
                continue
            return {
                "ok": False,
                "verified": False,
                "message": str(data.get("message") or data.get("error") or f"Error HTTP {resp.status_code} en Pabilo"),
                "response": data,
                "request_meta": request_meta,
            }

        if not verified:
            last_result = {
                "ok": True,
                "verified": False,
                "message": str(data.get("message") or payload_data.get("message") or "La transacción aún no está verificada en Pabilo"),
                "response": data,
                "request_meta": request_meta,
            }
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds)
                continue
            return last_result

        match_info = _pabilo_response_match_info_for_reference(data, order_obj, candidate_reference)
        if not match_info.get("matched"):
            mismatch_reasons = []
            if match_info.get("reference_present") and not match_info.get("reference_matches"):
                mismatch_reasons.append("la referencia devuelta por Pabilo no coincide con la orden")
            if not match_info.get("amount_present"):
                mismatch_reasons.append("Pabilo no devolvió el monto pagado")
            elif not match_info.get("amount_equal_or_greater"):
                def _bs(value):
                    try:
                        numero = f"{float(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                        return f"Bs. {numero}"
                    except (TypeError, ValueError):
                        return f"Bs. {value}"
                pagado = " / ".join(_bs(v) for v in (match_info.get("amount_candidates") or []))
                esperado = _bs(match_info.get("expected_amount"))
                mismatch_reasons.append(
                    f"el monto devuelto por Pabilo ({pagado}) es menor al de la orden ({esperado})")

            return {
                "ok": True,
                "verified": False,
                "message": "; ".join(mismatch_reasons) or "La respuesta de Pabilo no coincide con la orden",
                "response": data,
                "request_meta": request_meta,
                "validation": match_info,
                "matched_reference": candidate_reference,
                "matched_reference_source": reference_source,
            }

        if not verification_id:
            verification_id = f"fallback:{order_method}:{candidate_reference}"

        return {
            "ok": True,
            "verified": True,
            "verification_id": str(verification_id),
            "message": "Pago verificado en Pabilo",
            "response": data,
            "request_meta": request_meta,
            "validation": match_info,
            "matched_reference": candidate_reference,
            "matched_reference_source": reference_source,
        }

    return last_result or {
        "ok": False,
        "verified": False,
        "message": "No se pudo completar la verificación en Pabilo",
        "request_meta": {"url": url, "payload": payload, "status_code": 0, "attempt": max_attempts, "max_attempts": max_attempts},
    }


_PABILO_NOT_FOUND_HINTS = (
    "todavía no aparece",
    "todavia no aparece",
    "no aparece en pabilo",
    "no se encontró",
    "no se encontro",
    "not found",
    "payment not found",
)

# Minutos de gracia antes de rechazar una orden cuyo pago no existe en el banco.
# Debe quedar por debajo del presupuesto de reintentos del loop de verificación
# (~6 min con 8 intentos cada 45s) para que el rechazo alcance a ejecutarse.
_PABILO_NOT_FOUND_REJECT_MINUTES = 4


def _pabilo_should_try_capture_reference_fallback(result: dict) -> bool:
    if result.get("payment_not_found"):
        # BDV: probar con la referencia leída del comprobante. (No cuenta como
        # "no encontrado" para el auto-rechazo: con el BDV un dato mal escrito
        # —banco, teléfono, fecha— también da "no existe", así que la orden
        # queda pendiente para revisión en lugar de rechazarse sola.)
        return True
    validation = result.get("validation") or {}
    if isinstance(validation, dict) and bool(
        validation.get("reference_present")
        and not validation.get("reference_matches")
        and validation.get("amount_valid")
    ):
        return True

    request_meta = result.get("request_meta") or {}
    status_code = int((request_meta.get("status_code") or 0)) if isinstance(request_meta, dict) else 0
    message = str(result.get("message") or "").strip().lower()
    return bool(
        status_code == 404
        or any(hint in message for hint in _PABILO_NOT_FOUND_HINTS)
    )


def _pabilo_result_is_payment_not_found(result: dict) -> bool:
    """True cuando Pabilo respondió de forma definitiva que el pago no existe.

    Un error de conexión, timeout, banco caído o HTTP 5xx viene con ok=False y
    NO cuenta como "no encontrado": en esos casos la orden debe seguir pendiente."""
    if not isinstance(result, dict) or result.get("verified"):
        return False
    if not result.get("ok"):
        return False
    request_meta = result.get("request_meta") or {}
    status_code = int((request_meta.get("status_code") or 0)) if isinstance(request_meta, dict) else 0
    message = str(result.get("message") or "").strip().lower()
    return bool(
        status_code == 404
        or any(hint in message for hint in _PABILO_NOT_FOUND_HINTS)
    )


_PABILO_BANK_ERROR_HINTS = (
    "http 502",
    "http 503",
    "http 504",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "no se pudo conectar",
)


def _pabilo_result_bank_error(result: dict) -> str:
    """Devuelve un código corto si la consulta falló por transporte (banco
    caído, HTTP 5xx o timeout) y '' en cualquier otro caso.

    Un error de transporte viene con ok=False. Un 401 (clave rechazada) o un
    "no existe" (ok=True) NO cuentan como banco caído."""
    if not isinstance(result, dict) or result.get("ok"):
        return ""
    request_meta = result.get("request_meta") or {}
    status_code = int((request_meta.get("status_code") or 0)) if isinstance(request_meta, dict) else 0
    if 500 <= status_code <= 599:
        return f"http_{status_code}"
    message = str(result.get("message") or "").strip().lower()
    if any(hint in message for hint in _PABILO_BANK_ERROR_HINTS):
        return "transport"
    return ""


def _pabilo_result_confirms_payment_missing(order_obj, result: dict) -> bool:
    """True cuando el pago no existe en el banco habiendo consultado tanto la
    referencia manual como la extraída del comprobante (OCR).

    Si el OCR no pudo leer una referencia del comprobante, no se puede confirmar
    por ambas vías y la orden queda para revisión del admin."""
    if not isinstance(result, dict):
        return False
    if not _pabilo_result_is_payment_not_found(result):
        return False
    manual_reference = str(order_obj.reference or "").strip()
    capture_reference = str(getattr(order_obj, "capture_reference", "") or "").strip()
    if result.get("fallback_used"):
        # Se consultó también la referencia del comprobante y tampoco apareció.
        # El intento manual previo debe haber sido "no encontrado" (no un error).
        manual_message = str((result.get("manual_result") or {}).get("message") or "").strip().lower()
        return any(hint in manual_message for hint in _PABILO_NOT_FOUND_HINTS)
    # Sin fallback: solo es concluyente si la referencia del comprobante existe
    # y es la misma que la manual (una sola consulta cubrió ambas).
    if capture_reference and _pabilo_normalize_reference_value(capture_reference) == _pabilo_normalize_reference_value(manual_reference):
        return True
    return False


def _pabilo_verify_payment(order_obj):
    manual_reference = str(order_obj.reference or "").strip()
    capture_reference = str(getattr(order_obj, "capture_reference", "") or "").strip()

    primary_result = _pabilo_verify_payment_once(
        order_obj,
        reference_override=manual_reference,
        reference_source="manual",
    )
    if primary_result.get("verified"):
        primary_result.setdefault("matched_reference", manual_reference)
        primary_result.setdefault("matched_reference_source", "manual")
        return primary_result
    if not _pabilo_should_try_capture_reference_fallback(primary_result):
        return primary_result

    capture_lookup = None
    if not capture_reference:
        capture_lookup = _ensure_order_capture_reference(order_obj)
        capture_reference = str(capture_lookup.get("reference") or "")
        primary_result["capture_reference_status"] = str(capture_lookup.get("status") or "")
        primary_result["capture_reference_source"] = str(capture_lookup.get("source") or "")
    if not capture_reference:
        return primary_result
    if _pabilo_normalize_reference_value(capture_reference) == _pabilo_normalize_reference_value(manual_reference):
        return primary_result

    fallback_result = _pabilo_verify_payment_once(
        order_obj,
        reference_override=capture_reference,
        reference_source="capture",
        max_attempts=1,
        retry_delay_seconds=0,
    )
    fallback_result["fallback_used"] = True
    fallback_result["manual_result"] = {
        "verified": bool(primary_result.get("verified")),
        "message": str(primary_result.get("message") or ""),
        "validation": primary_result.get("validation") or {},
    }
    fallback_result["capture_reference_status"] = str(
        fallback_result.get("capture_reference_status")
        or primary_result.get("capture_reference_status")
        or ((capture_lookup or {}).get("status") if capture_lookup else "")
        or ""
    )
    fallback_result["capture_reference_source"] = str(
        fallback_result.get("capture_reference_source")
        or primary_result.get("capture_reference_source")
        or ((capture_lookup or {}).get("source") if capture_lookup else "stored")
        or "stored"
    )
    if fallback_result.get("verified"):
        fallback_result["matched_reference"] = capture_reference
        fallback_result["matched_reference_source"] = "capture"
    if not fallback_result.get("verified") and not fallback_result.get("message"):
        fallback_result["message"] = str(primary_result.get("message") or "")
    return fallback_result


def _order_conflict_blocks(conflicting_order) -> bool:
    """Una orden con la misma referencia/comprobante solo bloquea si ya está
    aprobada/entregada o si su pago ya fue verificado. Si es otra orden pendiente
    sin pago verificado (el cliente repitió el pedido), no bloquea."""
    if str(conflicting_order.status or "").lower() in ("approved", "delivered"):
        return True
    try:
        return bool(_pabilo_get_payment_state(conflicting_order).get("verified"))
    except Exception:
        return True


def _pabilo_verify_and_update_order(order_obj, *, auto_approve_on_verified: bool = False, source: str = "manual"):
    current = _pabilo_get_payment_state(order_obj)
    attempts = 0
    try:
        attempts = int(order_obj.payment_verification_attempts or current.get("attempts") or 0)
    except Exception:
        attempts = 0

    original_manual_reference = str(order_obj.reference or "").strip()
    result = _pabilo_verify_payment(order_obj)
    checked_at = datetime.utcnow()
    now_iso = checked_at.isoformat()
    order_obj.payment_verification_attempts = attempts + 1
    order_obj.payment_last_verification_at = checked_at
    corrected_reference = ""
    corrected_reference_applied = False
    corrected_reference_error = ""
    duplicate_capture_error = ""
    duplicate_capture_order_id = None
    # True cuando la orden en conflicto ya fue aprobada/entregada: referencia usada de verdad
    duplicate_conflict_confirmed = False
    matched_reference = str(result.get("matched_reference") or "").strip()
    matched_reference_source = str(result.get("matched_reference_source") or "").strip()
    validation = result.get("validation") or {}
    reported_amount = str(validation.get("matched_amount") or "")
    reported_amount_candidates = [str(value) for value in (validation.get("amount_candidates") or []) if value is not None]
    expected_amount = str(validation.get("expected_amount") or "")
    if result.get("verified") and matched_reference_source == "capture" and matched_reference:
        if _pabilo_normalize_reference_value(matched_reference) != _pabilo_normalize_reference_value(original_manual_reference):
            conflicting_order = _find_existing_order_by_reference(
                matched_reference,
                exclude_order_id=order_obj.id,
                statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
            )
            if conflicting_order:
                corrected_reference_error = _reference_conflict_error_message(conflicting_order)
            else:
                order_obj.reference = matched_reference
                corrected_reference = matched_reference
                corrected_reference_applied = True
    if result.get("verified") and matched_reference_source == "capture":
        conflicting_order = _find_existing_order_by_reference(
            matched_reference,
            exclude_order_id=order_obj.id,
            statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
        )
        if not conflicting_order:
            conflicting_order = _find_existing_order_by_capture_reference(
                matched_reference,
                exclude_order_id=order_obj.id,
                statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
            )
        if conflicting_order is not None and not _order_conflict_blocks(conflicting_order):
            # La otra orden (duplicada del mismo cliente) no tiene su pago verificado:
            # gana la primera que se verifica con el banco.
            conflicting_order = None
        if conflicting_order:
            duplicate_capture_error = "La referencia extraída del comprobante ya fue utilizada en otra orden"
            duplicate_capture_order_id = conflicting_order.id
            duplicate_conflict_confirmed = (str(conflicting_order.status or "").lower() in ("approved", "delivered"))
        else:
            conflicting_order = _find_existing_order_by_capture_fingerprint(
                str(order_obj.payment_capture or "").strip(),
                exclude_order_id=order_obj.id,
                statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
            )
            if conflicting_order is not None and not _order_conflict_blocks(conflicting_order):
                conflicting_order = None
            if conflicting_order:
                duplicate_capture_error = "Este comprobante ya fue utilizado en otra orden"
                duplicate_capture_order_id = conflicting_order.id
                duplicate_conflict_confirmed = (str(conflicting_order.status or "").lower() in ("approved", "delivered"))

        if duplicate_capture_error:
            result = {
                **result,
                "verified": False,
                "message": duplicate_capture_error,
            }
    if result.get("verified"):
        order_obj.payment_verified_at = checked_at
        order_obj.payment_verification_id = str(result.get("verification_id") or order_obj.payment_verification_id or "")

    latest_payment_state = _pabilo_get_payment_state(order_obj)
    active_provider = _payment_verification_provider() or "pabilo"
    bank_error_code = _pabilo_result_bank_error(result)
    state = {
        **latest_payment_state,
        "provider": active_provider,
        "enabled": bool(_bdv_config().get("enabled")) if active_provider == "bdv" else bool(_pabilo_config().get("enabled")),
        "bdv_result": str(result.get("bdv_result") or ""),
        "last_response": result.get("response") if active_provider == "bdv" else latest_payment_state.get("last_response"),
        "method": _pabilo_normalize_method(order_obj.method or ""),
        "attempts": attempts + 1,
        "last_checked_at": now_iso,
        "verified": bool(result.get("verified")),
        "verification_id": str(result.get("verification_id") or order_obj.payment_verification_id or ""),
        "message": str(result.get("message") or ""),
        "source": source,
        "manual_reference": original_manual_reference,
        "reference_corrected_to": corrected_reference,
        "reference_corrected_applied": corrected_reference_applied,
        "reference_corrected_error": corrected_reference_error,
        "duplicate_capture_error": duplicate_capture_error,
        "duplicate_capture_order_id": duplicate_capture_order_id,
        "capture_reference": str(getattr(order_obj, "capture_reference", "") or ""),
        "capture_reference_status": str(result.get("capture_reference_status") or latest_payment_state.get("capture_reference_status") or ""),
        "capture_reference_source": str(result.get("capture_reference_source") or latest_payment_state.get("capture_reference_source") or ""),
        "matched_reference": str(result.get("matched_reference") or ""),
        "matched_reference_source": str(result.get("matched_reference_source") or ""),
        "expected_amount": expected_amount,
        "reported_amount": reported_amount,
        "reported_amount_candidates": reported_amount_candidates,
        "fallback_used": bool(result.get("fallback_used")),
        "payment_missing_confirmed": _pabilo_result_confirms_payment_missing(order_obj, result),
        "last_request_url": str(((result.get("request_meta") or {}).get("url") or "")),
        "last_request_payload": (result.get("request_meta") or {}).get("payload") or {},
        "last_response_status": int(((result.get("request_meta") or {}).get("status_code") or 0)),
        "bank_error": bank_error_code,
        "bank_error_at": now_iso if bank_error_code else str(latest_payment_state.get("bank_error_at") or ""),
        "bank_unavailable": bool(bank_error_code),
    }
    _bdv_apply_partial_result(order_obj, state, result, latest_payment_state, now_iso)
    _pabilo_set_payment_state(order_obj, state)
    db.session.commit()

    # El pago del banco ya se usó en otra orden aprobada/entregada: esta es una
    # orden repetida del cliente (o una referencia ajena) y se rechaza sola.
    used_by = result.get("payment_used_by_order")
    if used_by and (order_obj.status or "").lower() == "pending":
        other_order = Order.query.get(int(used_by))
        if other_order is not None and (other_order.status or "").lower() in ("approved", "delivered"):
            _auto_reject_order(order_obj, reason=f"Ese pago ya se usó en la orden #{used_by}",
                               source_label=f"AutoReject:{source}")
            return {"ok": True, "verified": False, "message": f"Ese pago ya se usó en la orden #{used_by}",
                    "order_status": order_obj.status}

    # Referencia/comprobante ya usados en una orden aprobada: rebotar de una vez
    # en lugar de dejar la orden pendiente en el admin.
    if duplicate_capture_error and duplicate_conflict_confirmed and (order_obj.status or "").lower() == "pending":
        _auto_reject_order(order_obj, reason=duplicate_capture_error, source_label=f"AutoReject:{source}")

    # Pago inexistente en el banco (consultadas la referencia manual y la del
    # comprobante): rebotar tras el periodo de gracia. Solo en flujos automáticos;
    # los errores de banco caído/timeout llegan con ok=False y nunca entran aquí.
    if (
        state.get("payment_missing_confirmed")
        and source in ("checkout", "pabilo_auto_retry")
        and (order_obj.status or "").lower() == "pending"
    ):
        order_age_minutes = None
        try:
            if order_obj.created_at:
                order_age_minutes = (datetime.utcnow() - order_obj.created_at).total_seconds() / 60.0
        except Exception:
            order_age_minutes = None
        if order_age_minutes is not None and order_age_minutes >= _PABILO_NOT_FOUND_REJECT_MINUTES:
            _auto_reject_order(
                order_obj,
                reason="Tu pago no se encontró en el banco. Verifica que la referencia y el comprobante sean correctos o escribe al soporte.",
                source_label=f"AutoReject:{source}",
            )

    if result.get("verified") and auto_approve_on_verified and (order_obj.status or "").lower() == "pending":
        approval_reference = str(matched_reference or order_obj.reference or "").strip()
        if _is_reference_already_used(approval_reference, exclude_order_id=order_obj.id):
            print(f"[PabiloAuto] Reference '{approval_reference}' already used in another approved order. Rejecting order #{order_obj.id}.")
            _auto_reject_order(order_obj, reason="Esa referencia ya fue utilizada en otra orden", source_label="PabiloAuto")
        else:
            _auto_approve_order(order_obj, source_label="PabiloAuto", binance_auto=False)

    return {
        "ok": bool(result.get("ok")),
        "verified": bool(result.get("verified")),
        "verification_id": state.get("verification_id") or "",
        "message": state.get("message") or "",
        "corrected_reference": corrected_reference,
        "corrected_reference_applied": corrected_reference_applied,
        "corrected_reference_error": corrected_reference_error,
        "duplicate_capture_error": duplicate_capture_error,
        "duplicate_capture_order_id": duplicate_capture_order_id,
        "expected_amount": expected_amount,
        "reported_amount": reported_amount,
        "reported_amount_candidates": reported_amount_candidates,
        "order_status": order_obj.status,
        "request_meta": result.get("request_meta") or {},
    }


def _send_order_completed_email_if_needed(order_obj, state: dict | None = None) -> bool:
    if not order_obj or not (order_obj.email or "").strip():
        return False

    auto_state = state if isinstance(state, dict) else _load_order_automation_state(order_obj)
    if auto_state.get("completion_email_sent"):
        return False

    pkg = StorePackage.query.get(order_obj.store_package_id)
    it = GamePackageItem.query.get(order_obj.item_id) if order_obj.item_id else None
    brand = _email_brand()
    html, text = build_order_approved_email(order_obj, pkg, it)
    subject = _email_subject_for_order(order_obj, pkg, brand)
    try:
        send_email_html(order_obj.email, subject, html, text)
    except Exception:
        send_email_async(order_obj.email, subject, text)

    auto_state["completion_email_sent"] = True
    auto_state["completion_email_sent_at"] = datetime.utcnow().isoformat()
    _save_order_automation_state(order_obj, auto_state)
    db.session.commit()
    return True


def _looks_like_email(value: str) -> bool:
    text = str(value or "").strip()
    return bool(text and "@" in text)


def _store_package_supports_player_verification(store_package_id) -> bool:
    try:
        package_id = int(store_package_id or 0)
    except (TypeError, ValueError):
        return False
    if package_id <= 0:
        return False

    configured_ids = [
        get_config_value("active_login_game_id", ""),
        get_config_value("bs_package_id", ""),
        get_config_value("ml_package_id", ""),
    ]
    for configured_id in configured_ids:
        if str(configured_id or "").strip() == str(package_id):
            return True

    try:
        return bool(SmileOneConnection.query.filter_by(store_package_id=package_id, active=True).first())
    except Exception:
        return False


def _thanks_order_display_meta(order_obj):
    player_display = ""
    package_display = ""
    if not order_obj:
        return {
            "player_display": player_display,
            "package_display": package_display,
        }

    customer_id = str(order_obj.customer_id or "").strip()
    customer_name = str(order_obj.customer_name or "").strip()
    can_show_verified_name = (
        _store_package_supports_player_verification(order_obj.store_package_id)
        and customer_name
        and not _looks_like_email(customer_name)
    )
    player_display = customer_name if can_show_verified_name else customer_id
    if not player_display and customer_name and not _looks_like_email(customer_name):
        player_display = customer_name

    entries = _get_order_item_entries(order_obj)
    if entries:
        first_entry = entries[0]
        first_title = str(first_entry.get("title") or "").strip() or "Paquete"
        first_qty = max(int(first_entry.get("qty") or 1), 1)
        total_entries = len(entries)
        if total_entries == 1:
            package_display = f"{first_title} x{first_qty}" if first_qty > 1 else first_title
        else:
            extra_entries = total_entries - 1
            package_display = f"{first_title} + {extra_entries} paquete(s)"
    elif order_obj.store_package_id:
        try:
            pkg = StorePackage.query.get(order_obj.store_package_id)
            package_display = str(pkg.name or "").strip() if pkg else ""
        except Exception:
            package_display = ""

    return {
        "player_display": player_display,
        "package_display": package_display,
    }


def _auto_recharge_error_is_invalid_player_id(error_text) -> bool:
    """Heurística sobre el error del proveedor (Revendedores / Game Script):
    True cuando la recarga falló porque el ID de jugador no existe o es inválido.
    Errores de configuración, mapeo, saldo o conexión NO cuentan: esos no son
    culpa del cliente."""
    text = str(error_text or "").strip().lower()
    if not text:
        return False
    # requestId / referencias internas no son el ID del jugador
    if re.search(r"request\s*_?\s*id", text):
        return False
    excluded_tokens = (
        "zone", "zona", "input2", "mapeo", "paquete", "package", "api",
        "saldo", "balance", "conectar", "conexión", "conexion", "timeout",
        "respondió", "respondio", "cola", "queued", "provider_package_key",
    )
    if any(tok in text for tok in excluded_tokens):
        return False
    has_id_token = bool(re.search(r"\b(id|uid|jugador|player|usuario|user|role)\b", text))
    fail_tokens = (
        "incorrecto", "incorrect", "inválido", "invalido", "invalid",
        "no existe", "não existe", "nao existe", "not found", "no encontrado",
        "not exist", "wrong", "no válido", "no valido",
    )
    has_fail_token = any(tok in text for tok in fail_tokens)
    return has_id_token and has_fail_token


INVALID_PLAYER_ID_USER_MESSAGE = (
    "Tu ID de jugador es incorrecto. Por favor verifícalo o escribe al soporte."
)


def _order_invalid_player_id_message(auto_state) -> str:
    """Mensaje para el cliente cuando alguna recarga automática falló por ID inválido."""
    for unit in (auto_state or {}).get("units") or []:
        if not isinstance(unit, dict):
            continue
        if (unit.get("status") or "") not in ("failed", "not_found"):
            continue
        if _auto_recharge_error_is_invalid_player_id(unit.get("error")):
            return INVALID_PLAYER_ID_USER_MESSAGE
    return ""


RECHARGE_FAILED_USER_MESSAGE = (
    "Tu pago fue confirmado, pero la recarga no se pudo completar todavía. "
    "Soporte la completará en breve; si tarda, escríbenos por WhatsApp."
)


def _order_recharge_failure(order_obj, auto_state=None) -> dict:
    """Orden aprobada cuya recarga automática falló (p.ej. «Saldo insuficiente» en
    Revendedores) y ya no está en curso. La orden sigue 'approved' (pago bueno),
    pero no se debe mostrar como aprobada/procesando: el admin tiene que
    reenviarla. Devuelve {} si no aplica, o {"recharge_failed": True,
    "recharge_error": <error del proveedor>} (el error es solo para el admin)."""
    try:
        if (order_obj.status or "").lower() != "approved":
            return {}
        state = auto_state if isinstance(auto_state, dict) else _load_order_automation_state(order_obj)
        units = _build_order_auto_recharge_units(order_obj, state)
        summary = _summarize_order_auto_recharges(units)
        total = int(summary.get("total_units") or 0)
        if (total <= 0 or int(summary.get("processing_units") or 0) > 0
                or int(summary.get("completed_units") or 0) >= total
                or int(summary.get("failed_units") or 0) <= 0):
            return {}
        error = next(
            (str(u.get("error") or "") for u in units
             if (u.get("status") or "") in ("failed", "not_found") and u.get("error")),
            "",
        ) or str((state or {}).get("error") or "") or "Recarga no completada"
        return {"recharge_failed": True, "recharge_error": error}
    except Exception:
        return {}


THANKS_SESSION_ORDERS_KEY = "thanks_orders"


def _remember_thanks_order(order_id) -> None:
    """Marca en la sesión que este navegador creó la orden, para poder
    mostrarle sus códigos/PINs en la página de gracias."""
    try:
        oid = int(order_id)
        remembered = [int(x) for x in (session.get(THANKS_SESSION_ORDERS_KEY) or []) if str(x).isdigit()]
        if oid in remembered:
            return
        session[THANKS_SESSION_ORDERS_KEY] = (remembered + [oid])[-30:]
    except Exception:
        pass


def _thanks_viewer_owns_order(order_obj) -> bool:
    """Los códigos entregados solo se exponen a quien compró: el navegador que
    creó la orden, el usuario logueado dueño de ella o el admin. /gracias/<id>
    es público y los IDs son secuenciales, así que sin esto se podrían
    recorrer órdenes ajenas y robar códigos."""
    if not order_obj:
        return False
    try:
        user = session.get("user") or {}
        if user.get("role") == "admin":
            return True
        uid = user.get("user_id")
        if uid and order_obj.user_id and int(uid) == int(order_obj.user_id):
            return True
        remembered = session.get(THANKS_SESSION_ORDERS_KEY) or []
        return int(order_obj.id) in {int(x) for x in remembered if str(x).isdigit()}
    except Exception:
        return False


def _thanks_progress_payload(order_obj):
    """Build dynamic progress state for the thank-you page.

    Returns tracker visibility for orders mapped to auto-recharge + active
    payment verification provider flow.
    """
    auto_mapped = _order_has_auto_recharges(order_obj)
    pay_state = _pabilo_get_payment_state(order_obj)
    bank_unavailable = bool(pay_state.get("bank_unavailable"))
    last_bank_error = str(pay_state.get("bank_error") or "")
    active_provider = _payment_verification_provider()
    provider = str(pay_state.get("provider") or active_provider or "").strip().lower()
    pabilo_cfg = _pabilo_config()
    ubii_cfg = _ubii_config()
    method = (order_obj.method or "").strip().lower()
    pabilo_like = bool(
        _order_is_pabilo_eligible(order_obj)
        or pay_state.get("provider") == "pabilo"
        or int(pay_state.get("attempts") or 0) > 0
    )
    ubii_like = bool(
        auto_mapped
        and active_provider == "ubii"
        and _pabilo_normalize_method(order_obj.method or "") == _pabilo_normalize_method(ubii_cfg.get("method") or "pm")
    )
    is_provider_auto = bool(auto_mapped and (ubii_like or pabilo_like))
    order_meta = _thanks_order_display_meta(order_obj)
    order_status = (order_obj.status or "").lower()

    # Gather delivered PINs from automation state
    auto_state = _load_order_automation_state(order_obj)
    delivered_pins = []
    for unit in auto_state.get("units") or []:
        if not isinstance(unit, dict):
            continue
        if (unit.get("status") or "") != "completed":
            continue
        pin_code = str(unit.get("pin_code") or "").strip()
        # "pins" trae cada PIN por separado; pin_code puede venir unido con comas
        unit_codes = [str(p).strip() for p in (unit.get("pins") or []) if str(p).strip()]
        if not unit_codes and pin_code:
            unit_codes = [pin_code]
        for code in unit_codes:
            delivered_pins.append({
                "title": str(unit.get("title") or "PIN"),
                "pin_code": code,
                "transaction_id": str(unit.get("transaction_id") or ""),
                "control_number": str(unit.get("control_number") or ""),
            })

    # Códigos que el admin carga a mano al aprobar (gift cards / pines manuales)
    manual_codes_delivered = False
    if order_status in ("approved", "delivered"):
        seen_codes = {p["pin_code"] for p in delivered_pins}
        manual_title = order_meta.get("package_display") or "Código"
        for code in _email_delivery_codes(order_obj):
            if code in seen_codes:
                continue
            seen_codes.add(code)
            delivered_pins.append({
                "title": manual_title,
                "pin_code": code,
                "transaction_id": "",
                "control_number": "",
            })
            manual_codes_delivered = True

    # Recarga rechazada por el proveedor por ID de jugador inválido → avisar al cliente
    invalid_id_message = _order_invalid_player_id_message(auto_state)
    # Motivo de un rechazo automático (referencia usada, pago inexistente, etc.)
    rejected_message = ""
    if order_status == "rejected":
        rejected_message = str(pay_state.get("auto_reject_reason") or "").strip() \
            or "Tu pago no se encuentra en nuestro sistema porfavor contacta al soporte para validar tu compra"

    if not is_provider_auto:
        payment_checked = bool((order_obj.reference or "").strip() or (order_obj.payment_capture or "").strip())
        payment_verified = bool(order_obj.payment_verified_at) or order_status in ("approved", "delivered")
        order_validated = order_status in ("approved", "delivered")
        if order_status == "rejected":
            manual_message = rejected_message
        elif manual_codes_delivered:
            manual_message = "Tu código ya fue entregado"
        elif order_validated:
            manual_message = "Su orden está siendo procesada manualmente. Puede tardar de 5 a 10 minutos."
        else:
            manual_message = "Estamos procesando tu orden te llegara una confirmacion por correo"
        return {
            "ok": True,
            "visible": True,
            "order_id": order_obj.id,
            "status": order_status,
            "method": method,
            "provider": provider,
            "bank_unavailable": bank_unavailable,
            "last_bank_error": last_bank_error,
            "configured_method": "",
            "steps": [
                {
                    "id": "search",
                    "label": "Buscando pago en el sistema",
                    "done": payment_checked,
                },
                {
                    "id": "payment",
                    "label": "Pago confirmado",
                    "done": payment_verified,
                },
                {
                    "id": "validate",
                    "label": "Validando la orden",
                    "done": order_validated,
                },
            ],
            "summary": {
                "total_units": 0,
                "completed_units": 0,
                "processing_units": 0,
                "failed_units": 0,
                "pending_units": 0,
                "retryable_units": 0,
            },
            "payment": {
                "checked": payment_checked,
                "verified": payment_verified,
                "attempts": 0,
                "message": "",
                "verification_id": str(order_obj.payment_verification_id or ""),
            },
            "pins": delivered_pins,
            "completed": manual_codes_delivered,
            "current_message": (rejected_message or ("" if manual_codes_delivered else invalid_id_message) or manual_message),
            "error_message": (rejected_message or ("" if manual_codes_delivered else invalid_id_message)),
            "player_display": order_meta.get("player_display") or "",
            "package_display": order_meta.get("package_display") or "",
        }

    summary = _summarize_order_auto_recharges(_build_order_auto_recharge_units(order_obj))
    attempts = 0
    try:
        attempts = int(pay_state.get("attempts") or 0)
    except Exception:
        attempts = 0

    payment_checked = attempts > 0
    payment_verified = bool(pay_state.get("verified"))
    order_validated = (order_obj.status or "").lower() in ("approved", "delivered")
    recharge_connected = bool(
        summary.get("total_units", 0) > 0
        and (
            summary.get("processing_units", 0) > 0
            or summary.get("completed_units", 0) > 0
            or summary.get("failed_units", 0) > 0
        )
    )
    recharge_done = bool(
        summary.get("total_units", 0) > 0
        and summary.get("completed_units", 0) >= summary.get("total_units", 0)
    )

    is_ubii_flow = provider == "ubii" or ubii_like
    search_label = "Esperando notificación de Ubii" if is_ubii_flow else "Buscando pago en el sistema"
    payment_label = "Pago confirmado en Ubii" if is_ubii_flow else "Pago confirmado"

    steps = [
        {
            "id": "search",
            "label": search_label,
            "done": payment_checked if not is_ubii_flow else payment_verified,
        },
        {
            "id": "payment",
            "label": payment_label,
            "done": payment_verified,
        },
        {
            "id": "validate",
            "label": "Validando la orden",
            "done": order_validated,
        },
        {
            "id": "dispatch",
            "label": "Conectando con servidor",
            "done": recharge_connected,
        },
        {
            "id": "completed",
            "label": "Recarga procesada correctamente",
            "done": recharge_done,
        },
    ]

    current_message = "Procesando tu recarga..."
    if rejected_message:
        current_message = rejected_message
    elif manual_codes_delivered:
        current_message = "Tu código ya fue entregado"
    elif invalid_id_message and not recharge_done:
        current_message = invalid_id_message
    elif recharge_done:
        current_message = "Recarga completada"
    elif recharge_connected:
        current_message = "Conectando y procesando recarga"
    elif order_validated:
        current_message = "Orden validada, enviando recarga"
    elif payment_verified:
        current_message = "Pago confirmado en Ubii, validando orden" if is_ubii_flow else "Pago confirmado, validando orden"
    elif payment_checked:
        current_message = "Pago en revisión"
    elif is_ubii_flow:
        current_message = "Esperando confirmación de pago por Ubii"

    # Recarga fallida (p.ej. sin saldo en el proveedor): no decir «procesando».
    recharge_failed_message = ""
    if not (rejected_message or recharge_done or manual_codes_delivered or invalid_id_message):
        if _order_recharge_failure(order_obj, auto_state).get("recharge_failed"):
            recharge_failed_message = RECHARGE_FAILED_USER_MESSAGE
            current_message = recharge_failed_message

    return {
        "ok": True,
        "visible": True,
        "order_id": order_obj.id,
        "status": order_status,
        "method": method,
        "provider": provider,
        "bank_unavailable": bank_unavailable,
        "last_bank_error": last_bank_error,
        "configured_method": ubii_cfg.get("method") if is_ubii_flow else pabilo_cfg.get("method"),
        "steps": steps,
        "summary": summary,
        "payment": {
            "checked": payment_checked,
            "verified": payment_verified,
            "attempts": attempts,
            "message": str(pay_state.get("message") or ""),
            "verification_id": str(pay_state.get("verification_id") or ""),
        },
        "pins": delivered_pins,
        "completed": bool(recharge_done or manual_codes_delivered),
        "current_message": current_message,
        "error_message": (rejected_message or ("" if (recharge_done or manual_codes_delivered) else (invalid_id_message or recharge_failed_message))),
        "recharge_failed": bool(recharge_failed_message),
        "player_display": order_meta.get("player_display") or "",
        "package_display": order_meta.get("package_display") or "",
    }


def _unit_player(unit, order_obj):
    """(ID, zona) del jugador de una unidad; sin dato propio usa el de la orden."""
    if isinstance(unit, dict) and str(unit.get("player_id") or "").strip():
        return (str(unit.get("player_id") or "").strip(),
                str(unit.get("player_zone") or "").strip())
    return (str(getattr(order_obj, "customer_id", "") or "").strip(),
            str(getattr(order_obj, "customer_zone", "") or "").strip())


def _order_player_groups(order_obj):
    """[(ID, zona, [entradas])] en orden de aparición; las entradas sin ID propio
    van con el ID de la orden. Con un solo ID devuelve un único grupo."""
    groups = []
    index = {}
    for entry in _get_order_item_entries(order_obj):
        if entry.get("customer_id"):
            pid, zone = entry["customer_id"], entry.get("customer_zone") or ""
        else:
            pid = str(getattr(order_obj, "customer_id", "") or "").strip()
            zone = str(getattr(order_obj, "customer_zone", "") or "").strip()
        key = (pid, zone)
        if key not in index:
            index[key] = len(groups)
            groups.append((pid, zone, []))
        groups[index[key]][2].append(entry)
    return groups


def _order_players_text(order_obj):
    """Texto 'ID 123: 2× 100 · ID 456: 1× 520' si la orden lleva varios IDs; si no, ''."""
    groups = _order_player_groups(order_obj)
    if len(groups) < 2:
        return ""
    parts = []
    for pid, zone, ents in groups:
        label = f"ID {pid}" + (f"/{zone}" if zone else "")
        items = ", ".join(
            f"{max(int(e.get('qty') or 1), 1)}× {e.get('title') or ('#' + str(e.get('item_id')))}"
            for e in ents
        )
        parts.append(f"{label}: {items}")
    return " · ".join(parts)


def _get_order_item_entries(order_obj):
    entries = []
    try:
        parsed = json.loads(order_obj.items_json or "[]") if (order_obj.items_json or "").strip() else []
        if isinstance(parsed, list):
            for entry_index, ent in enumerate(parsed, start=1):
                try:
                    item_id = int(ent.get("item_id") or 0)
                except Exception:
                    item_id = 0
                if item_id <= 0:
                    continue
                try:
                    qty = max(int(ent.get("qty") or 1), 1)
                except Exception:
                    qty = 1
                entry = {
                    "entry_index": entry_index,
                    "item_id": item_id,
                    "qty": qty,
                    "title": str(ent.get("title") or "").strip(),
                }
                # Multi-ID: una orden puede llevar recargas para varios jugadores.
                entry_cid = str(ent.get("customer_id") or "").strip()
                if entry_cid:
                    entry["customer_id"] = entry_cid
                    entry["customer_zone"] = str(ent.get("customer_zone") or "").strip()
                    entry["player_nick"] = str(ent.get("player_nick") or "").strip()
                entries.append(entry)
    except Exception:
        entries = []
    if entries:
        return entries
    try:
        if order_obj and order_obj.item_id:
            item = GamePackageItem.query.get(order_obj.item_id)
            entries.append({
                "entry_index": 1,
                "item_id": int(order_obj.item_id),
                "qty": 1,
                "title": str(item.title or "").strip() if item else "",
            })
    except Exception:
        pass
    return entries


def _get_auto_mappings_for_item_ids(item_ids):
    ids = sorted({int(x) for x in (item_ids or []) if int(x or 0) > 0})
    if not ids:
        return {}
    try:
        # El checkbox "recarga automática" (auto_enabled) manda: direct_to_pin es
        # solo el modo de entrega y ya no incluye mapeos con el automático apagado.
        rows = RevendedoresItemMapping.query.filter(
            RevendedoresItemMapping.store_item_id.in_(ids),
            RevendedoresItemMapping.active == True,
            (
                (RevendedoresItemMapping.auto_enabled == True)
                | (RevendedoresItemMapping.direct_to_script == True)
            ),
        ).all()
        return {int(row.store_item_id): row for row in rows}
    except Exception:
        return {}


def _legacy_auto_unit_seed(state):
    if not isinstance(state, dict) or not state:
        return None
    if state.get("success"):
        status = "completed"
    elif state.get("pending_verification"):
        status = "processing"
    elif state.get("verified_failed") or state.get("error"):
        status = "failed"
    else:
        status = "pending"
    seed = {
        "status": status,
        "external_order_id": state.get("external_order_id") or "",
        "player_name": state.get("player_name") or "",
        "reference_no": state.get("reference_no") or "",
        "error": state.get("error") or "",
    }
    return seed if any(seed.values()) else None


def _build_order_auto_recharge_units(order_obj, automation_state=None):
    state = automation_state if isinstance(automation_state, dict) else _load_order_automation_state(order_obj)
    entries = _get_order_item_entries(order_obj)
    mappings_by_item = _get_auto_mappings_for_item_ids([entry.get("item_id") for entry in entries])
    # Preload package direct_to_pin flags (fallback when mapping doesn't have it)
    store_item_ids = [int(entry.get("item_id") or 0) for entry in entries if int(entry.get("item_id") or 0) > 0]
    pkg_direct_pin_by_item = {}
    if store_item_ids:
        try:
            items_with_pkg = db.session.query(
                GamePackageItem.id, StorePackage.direct_to_pin
            ).join(StorePackage, GamePackageItem.store_package_id == StorePackage.id).filter(
                GamePackageItem.id.in_(store_item_ids)
            ).all()
            for item_id, pkg_direct_pin in items_with_pkg:
                pkg_direct_pin_by_item[int(item_id)] = bool(pkg_direct_pin)
        except Exception:
            pass
    # Nota: ya no se re-incluyen mapeos con el automático apagado solo porque el
    # paquete sea direct_to_pin — el checkbox "recarga automática" manda.
    # pkg_direct_pin_by_item se conserva para decidir el MODO de entrega (abajo).
    planned_units = []
    for entry in entries:
        mapping = mappings_by_item.get(int(entry.get("item_id") or 0))
        if not mapping:
            continue
        store_item_id = int(entry.get("item_id") or 0)
        # Package-level direct_to_pin is a fallback when mapping doesn't have it
        is_direct_pin = bool(getattr(mapping, "direct_to_pin", False)) or pkg_direct_pin_by_item.get(store_item_id, False)
        qty = max(int(entry.get("qty") or 1), 1)
        # El ID de la entrada manda sobre lo guardado y sobre el de la orden.
        if entry.get("customer_id"):
            unit_pid, unit_zone = entry["customer_id"], entry.get("customer_zone") or ""
        else:
            unit_pid = str(order_obj.customer_id or "").strip()
            unit_zone = str(order_obj.customer_zone or "").strip()
        for repeat_index in range(1, qty + 1):
            planned_units.append({
                "player_id": unit_pid,
                "player_zone": unit_zone,
                "unit_key": f"{entry.get('entry_index')}:{entry.get('item_id')}:{repeat_index}",
                "entry_index": int(entry.get("entry_index") or 0),
                "repeat_index": repeat_index,
                "store_item_id": store_item_id,
                "title": (entry.get("title") or mapping.remote_label or "").strip(),
                "remote_product_id": mapping.remote_product_id,
                "remote_package_id": mapping.remote_package_id,
                "remote_label": (mapping.remote_label or "").strip(),
                "direct_to_script": bool(getattr(mapping, "direct_to_script", False)),
                "direct_to_pin": is_direct_pin,
            })
    existing_units = {}
    for raw_unit in state.get("units") or []:
        if not isinstance(raw_unit, dict):
            continue
        unit_key = str(raw_unit.get("unit_key") or "").strip()
        if unit_key:
            existing_units[unit_key] = raw_unit
    legacy_seed = _legacy_auto_unit_seed(state)
    total_units = len(planned_units)
    units = []
    for index, planned in enumerate(planned_units, start=1):
        previous = existing_units.get(planned["unit_key"])
        if previous is None and legacy_seed and total_units == 1:
            previous = legacy_seed
        status = str((previous or {}).get("status") or "pending").strip().lower()
        if status not in {"pending", "processing", "completed", "failed", "not_found"}:
            status = "pending"
        default_external_order_id = f"INE-{order_obj.id}" if total_units == 1 else f"INE-{order_obj.id}-{index}"
        unit = {
            "unit_key": planned["unit_key"],
            "sequence": index,
            "entry_index": planned["entry_index"],
            "repeat_index": planned["repeat_index"],
            "store_item_id": planned["store_item_id"],
            "player_id": planned.get("player_id") or "",
            "player_zone": planned.get("player_zone") or "",
            "title": planned["title"],
            "remote_product_id": planned["remote_product_id"],
            "remote_package_id": planned["remote_package_id"],
            "remote_label": planned["remote_label"],
            "direct_to_script": bool(planned.get("direct_to_script")),
            "direct_to_pin": bool(planned.get("direct_to_pin")),
            "external_order_id": str((previous or {}).get("external_order_id") or default_external_order_id),
            "status": status,
            "player_name": str((previous or {}).get("player_name") or ""),
            "reference_no": str((previous or {}).get("reference_no") or ""),
            "remaining_balance": (previous or {}).get("remaining_balance"),
            "error": str((previous or {}).get("error") or ""),
            "attempt_count": int((previous or {}).get("attempt_count") or 0),
            "last_attempt_at": str((previous or {}).get("last_attempt_at") or ""),
            "last_checked_at": str((previous or {}).get("last_checked_at") or ""),
            "last_provider": str((previous or {}).get("last_provider") or _unit_delivery_source(planned)),
        }
        # Conservar los PINs ya entregados: si no, cualquier re-guardado del
        # estado (verificación, reintento de otra unidad) los borraba.
        for pin_field in ("pin_code", "pins", "transaction_id", "control_number"):
            if (previous or {}).get(pin_field):
                unit[pin_field] = previous[pin_field]
        units.append(unit)
    return units


def _summarize_order_auto_recharges(units):
    total_units = len(units or [])
    completed_units = sum(1 for unit in (units or []) if (unit.get("status") or "") == "completed")
    processing_units = sum(1 for unit in (units or []) if (unit.get("status") or "") == "processing")
    failed_units = sum(1 for unit in (units or []) if (unit.get("status") or "") in ("failed", "not_found"))
    pending_units = sum(1 for unit in (units or []) if (unit.get("status") or "") == "pending")
    retryable_units = failed_units + pending_units
    return {
        "total_units": total_units,
        "completed_units": completed_units,
        "processing_units": processing_units,
        "failed_units": failed_units,
        "pending_units": pending_units,
        "retryable_units": retryable_units,
    }


def _order_has_auto_recharges(order_obj):
    return _summarize_order_auto_recharges(_build_order_auto_recharge_units(order_obj)).get("total_units", 0) > 0


def _order_status_from_auto_summary(summary, fallback_status="approved"):
    total_units = int(summary.get("total_units") or 0)
    if total_units <= 0:
        return fallback_status
    if int(summary.get("completed_units") or 0) >= total_units:
        return "delivered"
    # La orden ya está aprobada: solo falta que la recarga termine en segundo
    # plano. Mantenerla "approved" (Procesando) en vez de "pending", que el
    # historial y la página de gracias muestran como "no aprobada todavía".
    return "approved"


def _minigame_normalize_state(raw_state):
    state = raw_state if isinstance(raw_state, dict) else {}
    normalized = {
        "eligible": bool(state.get("eligible")),
        "assigned": bool(state.get("assigned")),
        "ready": bool(state.get("ready")),
        "winner": bool(state.get("winner")),
        "played": bool(state.get("played")),
        "result": str(state.get("result") or "pending"),
        "message": str(state.get("message") or ""),
        "assigned_at": str(state.get("assigned_at") or ""),
        "played_at": str(state.get("played_at") or ""),
        "reward_title": str(state.get("reward_title") or ""),
        "reward_status": str(state.get("reward_status") or ""),
        "reward_reference": str(state.get("reward_reference") or ""),
        "reward_player_name": str(state.get("reward_player_name") or ""),
        "reward_error": str(state.get("reward_error") or ""),
        "dev_preview_mode": bool(state.get("dev_preview_mode")),
        "dev_preview_result": str(state.get("dev_preview_result") or ""),
        "dev_preview_reward_title": str(state.get("dev_preview_reward_title") or ""),
    }
    for int_key in ("tier", "cycle_order_no", "global_order_no", "reward_item_id", "play_count", "play_limit"):
        raw_value = state.get(int_key)
        try:
            normalized[int_key] = int(raw_value) if raw_value not in (None, "") else 0
        except Exception:
            normalized[int_key] = 0
    if not normalized["tier"]:
        normalized["tier"] = None
    return normalized


def _minigame_get_state(order_obj):
    state = _load_order_automation_state(order_obj)
    return _minigame_normalize_state(state.get(MINIGAME_STATE_KEY))


def _minigame_set_state(order_obj, minigame_state):
    state = _load_order_automation_state(order_obj)
    state[MINIGAME_STATE_KEY] = _minigame_normalize_state(minigame_state)
    _save_order_automation_state(order_obj, state)


def _minigame_tier_for_cycle_position(cycle_order_no: int):
    for tier, threshold in MINIGAME_TIER_THRESHOLDS:
        if cycle_order_no == threshold:
            return tier
    return None


def _minigame_pending_tiers() -> list[int]:
    raw_value = str(get_config_value(MINIGAME_PENDING_TIERS_KEY, "") or "").strip()
    if not raw_value:
        return []
    try:
        payload = json.loads(raw_value)
    except Exception:
        payload = [part.strip() for part in raw_value.split(",") if str(part or "").strip()]
    if not isinstance(payload, list):
        return []
    valid_tiers = {int(tier) for tier, _threshold in MINIGAME_TIER_THRESHOLDS}
    pending = []
    for value in payload:
        try:
            tier = int(value)
        except Exception:
            continue
        if tier in valid_tiers:
            pending.append(tier)
    return pending


def _minigame_save_pending_tiers(pending_tiers, *, commit: bool = True) -> None:
    serialized = json.dumps([int(tier) for tier in (pending_tiers or [])], ensure_ascii=True)
    set_config_value(MINIGAME_PENDING_TIERS_KEY, serialized, commit=commit)


def _minigame_config_int(key: str, default: int = 0) -> int:
    try:
        return int((get_config_value(key, str(default)) or str(default)).strip())
    except Exception:
        return default


def _minigame_dev_tools_enabled() -> bool:
    env_name = (os.environ.get("FLASK_ENV") or os.environ.get("APP_ENV") or "").strip().lower()
    if env_name in {"development", "dev", "local"}:
        return True
    if bool(getattr(app, "debug", False)):
        return True
    if str(app.config.get("SECRET_KEY") or "") == "dev-secret-key" and not DB_URL:
        return True
    return False


def _minigame_mapping_meta(mapping_obj):
    if not mapping_obj:
        return {}
    try:
        return _revendedores_catalog_meta(mapping_obj.remote_product_id, mapping_obj.remote_package_id)
    except Exception:
        return {}


def _minigame_mapping_is_id_game(mapping_obj):
    remote_meta = _minigame_mapping_meta(mapping_obj)
    mode = str(remote_meta.get("mode") or "").strip().lower()
    if bool(remote_meta.get("is_id_game")):
        return True
    if mode in {"id", "user", "uid", "role", "id_server", "server", "zone", "uid_zone", "role_zone", "user_zone"}:
        return True
    if remote_meta:
        try:
            raw_text = json.dumps(remote_meta, ensure_ascii=False).lower()
        except Exception:
            raw_text = str(remote_meta).lower()
        if any(token in raw_text for token in ('"is_id_game": true', '"mode": "id"', 'player_id', 'roleid', 'userid', 'zone id')):
            return True
    try:
        pkg = StorePackage.query.get(int(getattr(mapping_obj, "store_package_id", 0) or 0))
        if pkg and str(pkg.category or "").strip().lower() == "mobile":
            return True
    except Exception:
        pass
    return False


def _minigame_order_is_eligible(order_obj):
    if not order_obj or not _order_has_auto_recharges(order_obj):
        return False
    # La ruleta premia compras, no regalos: un canje de código no gasta nada,
    # así que no debe consumir hitos del ciclo ni optar a premio.
    if str(getattr(order_obj, "method", "") or "").strip().lower() == "gift":
        return False
    if not str(order_obj.customer_id or "").strip():
        return False
    mapping = _get_order_auto_mapping(order_obj)
    if not mapping:
        return False
    return _minigame_mapping_is_id_game(mapping)


def _minigame_order_is_ready(order_obj):
    if not _minigame_order_is_eligible(order_obj):
        return False
    summary = _summarize_order_auto_recharges(_build_order_auto_recharge_units(order_obj))
    return summary.get("total_units", 0) > 0 and summary.get("completed_units", 0) >= summary.get("total_units", 0)


def _ensure_minigame_assignment(order_obj):
    current = _minigame_get_state(order_obj)
    if current.get("dev_preview_mode") and _minigame_dev_tools_enabled():
        current["eligible"] = True
        current["ready"] = True
        current["assigned"] = True
        if not current.get("message"):
            current["message"] = "Vista previa de desarrollo lista"
        if current.get("dev_preview_reward_title") and not current.get("reward_title"):
            current["reward_title"] = current.get("dev_preview_reward_title") or ""
        _minigame_set_state(order_obj, current)
        return current
    eligible = _minigame_order_is_eligible(order_obj)
    ready = _minigame_order_is_ready(order_obj)

    if current.get("assigned"):
        current["eligible"] = eligible
        current["ready"] = ready
        if ready and not current.get("message"):
            current["message"] = "Tu jugada está lista"
        _minigame_set_state(order_obj, current)
        return current

    if not eligible:
        current.update({
            "eligible": False,
            "ready": False,
            "message": "Este pedido no participa en el minijuego",
        })
        _minigame_set_state(order_obj, current)
        return current

    if not ready:
        current.update({
            "eligible": True,
            "ready": False,
            "message": "Tu orden debe completarse antes de poder jugar",
        })
        _minigame_set_state(order_obj, current)
        return current

    global_count = _minigame_config_int(MINIGAME_GLOBAL_COUNT_KEY, 0)
    cycle_progress = _minigame_config_int(MINIGAME_CYCLE_PROGRESS_KEY, 0)
    next_global = global_count + 1
    cycle_order_no = (cycle_progress % MINIGAME_CYCLE_SIZE) + 1
    next_cycle_progress = 0 if cycle_order_no >= MINIGAME_CYCLE_SIZE else cycle_order_no
    threshold_tier = _minigame_tier_for_cycle_position(cycle_order_no)
    pending_tiers = _minigame_pending_tiers()
    if threshold_tier:
        pending_tiers.append(threshold_tier)

    current.update({
        "eligible": True,
        "assigned": True,
        "ready": True,
        "winner": False,
        "played": False,
        "tier": None,
        "cycle_order_no": cycle_order_no,
        "global_order_no": next_global,
        "result": "pending",
        "message": "Tu jugada está lista",
        "assigned_at": datetime.utcnow().isoformat(),
    })
    _minigame_set_state(order_obj, current)
    set_config_values({
        MINIGAME_GLOBAL_COUNT_KEY: str(next_global),
        MINIGAME_CYCLE_PROGRESS_KEY: str(next_cycle_progress),
        MINIGAME_PENDING_TIERS_KEY: json.dumps(pending_tiers, ensure_ascii=True),
    })
    db.session.commit()
    return current


def _minigame_prize_map_for_game(store_package_id: int):
    try:
        rows = MinigamePrizeConfig.query.filter_by(store_package_id=int(store_package_id)).all()
    except Exception:
        rows = []
    return {int(row.tier): row for row in rows if row}


def _minigame_record_winner(order_obj, minigame_state):
    tier = int(minigame_state.get("tier") or 0)
    prize_item_id = int(minigame_state.get("reward_item_id") or 0)
    if tier <= 0 or prize_item_id <= 0:
        return None
    row = MinigameWinner.query.filter_by(order_id=order_obj.id).first()
    if not row:
        row = MinigameWinner(order_id=order_obj.id)
        db.session.add(row)
    row.store_package_id = int(order_obj.store_package_id or 0)
    row.tier = tier
    row.consumed_orders = int(minigame_state.get("cycle_order_no") or 0)
    row.global_order_no = int(minigame_state.get("global_order_no") or 0)
    row.customer_id = str(order_obj.customer_id or "")
    row.customer_zone = str(order_obj.customer_zone or "")
    row.prize_item_id = prize_item_id
    row.prize_title = str(minigame_state.get("reward_title") or "")
    row.reward_status = str(minigame_state.get("reward_status") or "pending")
    row.reward_reference = str(minigame_state.get("reward_reference") or "")
    row.reward_player_name = str(minigame_state.get("reward_player_name") or "")
    row.reward_error = str(minigame_state.get("reward_error") or "")
    try:
        row.raw_result_json = json.dumps({
            "reward_status": row.reward_status,
            "reward_reference": row.reward_reference,
            "reward_player_name": row.reward_player_name,
            "reward_error": row.reward_error,
        }, ensure_ascii=False)
    except Exception:
        row.raw_result_json = ""
    if minigame_state.get("played_at"):
        try:
            row.played_at = datetime.fromisoformat(str(minigame_state.get("played_at")))
        except Exception:
            row.played_at = row.played_at or datetime.utcnow()
    if row.reward_status == "completed":
        row.delivered_at = datetime.utcnow()
    return row


def _dispatch_minigame_reward(order_obj, prize_item_id: int, tier: int):
    prize_item = GamePackageItem.query.get(int(prize_item_id or 0))
    if not prize_item or not prize_item.active:
        return {"ok": False, "error": "El premio configurado no existe o está inactivo"}

    mapping = _get_auto_mappings_for_item_ids([prize_item.id]).get(prize_item.id)
    if not mapping:
        return {"ok": False, "error": "El premio no tiene una recarga automática mapeada"}
    if not _minigame_mapping_is_id_game(mapping):
        return {"ok": False, "error": "El premio configurado no pertenece a un juego compatible por ID"}

    player_id = str(order_obj.customer_id or "").strip()
    order_zone = str(order_obj.customer_zone or "").strip()
    if not player_id:
        return {"ok": False, "error": "La orden ganadora no tiene ID de jugador"}

    needs_revendedores = not bool(getattr(mapping, "direct_to_script", False))
    webb_url, webb_api_key, _, _ = _revendedores_env()
    if needs_revendedores and (not webb_url or not webb_api_key):
        return {"ok": False, "error": "Revendedores API no configurada para entregar el premio"}

    unit = {
        "unit_key": f"minigame:{order_obj.id}:{tier}:{prize_item.id}",
        "sequence": 1,
        "entry_index": 1,
        "repeat_index": 1,
        "store_item_id": prize_item.id,
        "title": str(prize_item.title or "").strip(),
        "remote_product_id": mapping.remote_product_id,
        "remote_package_id": mapping.remote_package_id,
        "remote_label": str(mapping.remote_label or prize_item.title or "").strip(),
        "direct_to_script": bool(getattr(mapping, "direct_to_script", False)),
        "external_order_id": f"MG-{order_obj.id}-{tier}-{prize_item.id}",
        "status": "pending",
        "player_name": "",
        "reference_no": "",
        "remaining_balance": None,
        "error": "",
        "attempt_count": 0,
        "last_attempt_at": "",
        "last_checked_at": "",
        "last_provider": "game_script_direct" if bool(getattr(mapping, "direct_to_script", False)) else "revendedores_api",
    }

    legacy_payload = {
        "product_id": unit.get("remote_product_id"),
        "package_id": unit.get("remote_package_id"),
        "player_id": player_id,
        "external_order_id": unit.get("external_order_id"),
    }
    if order_zone:
        legacy_payload["player_id2"] = order_zone

    remote_meta = _revendedores_catalog_meta(unit.get("remote_product_id"), unit.get("remote_package_id"))
    effective_remote_product_id = _revendedores_effective_product_id(
        unit.get("remote_product_id"),
        remote_meta,
        unit.get("remote_label") or remote_meta.get("product_name") or remote_meta.get("game_name") or "",
    )
    if effective_remote_product_id is not None:
        legacy_payload["product_id"] = effective_remote_product_id

    modern_payload = {
        "api_key": webb_api_key,
        "package_id": str(remote_meta.get("package_id") or remote_meta.get("remote_local_package_id") or unit.get("remote_package_id") or ""),
        "player_id": player_id,
        "request_id": str(unit.get("external_order_id") or ""),
        "external_order_id": str(unit.get("external_order_id") or ""),
    }
    if effective_remote_product_id is not None:
        modern_payload["product_id"] = str(effective_remote_product_id)
    provider_package_id = remote_meta.get("provider_package_id") or remote_meta.get("gamepoint_package_id")
    if provider_package_id not in (None, "", 0, "0"):
        modern_payload["provider_package_id"] = str(provider_package_id)
    provider_package_key = (remote_meta.get("provider_package_key") or remote_meta.get("script_package_key") or "").strip()
    if provider_package_key:
        modern_payload["provider_package_key"] = provider_package_key
    if order_zone:
        modern_payload["player_id2"] = order_zone

    if _revendedores_catalog_requires_player_id2(remote_meta) and not order_zone:
        return {"ok": False, "error": "El premio configurado requiere Zone ID y esta orden no lo tiene"}

    last_error = ""
    for attempt in range(1, 4):
        unit["last_attempt_at"] = datetime.utcnow().isoformat()
        unit["attempt_count"] = int(unit.get("attempt_count") or 0) + 1
        try:
            if _unit_delivery_source(unit) == "game_script_direct":
                script_result = _dispatch_game_script_unit(unit, order_obj, remote_meta)
                _apply_dispatch_result_to_unit(unit, script_result)
            else:
                api_data = None
                response_error = ""
                api_resp = None
                for path in _revendedores_recharge_paths():
                    use_legacy_api = path.strip().startswith("/api/v1/")
                    headers = {
                        "X-API-Key": webb_api_key,
                        "X-Request-ID": str(unit.get("external_order_id") or ""),
                    }
                    req_kwargs = {"headers": headers, "timeout": 60}
                    if use_legacy_api:
                        headers["Content-Type"] = "application/json"
                        req_kwargs["json"] = legacy_payload
                    else:
                        req_kwargs["data"] = modern_payload
                    api_resp = _requests_lib.post(f"{webb_url}{path}", **req_kwargs)
                    try:
                        api_data = api_resp.json()
                    except Exception:
                        api_data = None
                    if api_resp.status_code in (404, 405) and not use_legacy_api:
                        response_error = f"HTTP {api_resp.status_code} en {path}"
                        api_data = None
                        continue
                    if api_data is None:
                        response_error = f"Respuesta inválida HTTP {api_resp.status_code} en {path}"
                        if not use_legacy_api:
                            continue
                        api_data = {"ok": False, "error": response_error}
                    break
                if api_data is None:
                    api_data = {"ok": False, "error": response_error or "No se pudo conectar con Revendedores"}
                rev_outcome, rev_info = _rev_recharge_outcome(api_resp, api_data)
                if rev_outcome == "completed":
                    _apply_dispatch_result_to_unit(unit, {
                        "status": "completed",
                        "player_name": rev_info.get("player_name"),
                        "reference_no": rev_info.get("reference_no"),
                        "remaining_balance": api_data.get("remaining_balance"),
                        "provider": "revendedores_api",
                    })
                else:
                    unit_error = str(rev_info.get("error") or api_data.get("message") or "Recarga no completada en Revendedores")
                    _apply_dispatch_result_to_unit(unit, {
                        "status": "processing" if rev_outcome == "processing" else "failed",
                        "error": unit_error,
                        "reference_no": rev_info.get("reference_no"),
                        "provider": "revendedores_api",
                    })
                    if rev_outcome == "processing" and use_legacy_api:
                        # Revendedores ya la tiene en curso: no se vuelve a pedir.
                        last_error = str(unit.get("error") or last_error)
                        break
            if unit.get("status") == "completed":
                break
            last_error = str(unit.get("error") or last_error)
        except _requests_lib.exceptions.Timeout:
            providers = {"game_script_direct": "Game Script", "revendedores_api": "Revendedores", "connection_api_pin": "Connection API"}
            provider_name = providers.get(_unit_delivery_source(unit), "Revendedores")
            unit["status"] = "processing"
            unit["error"] = f"{provider_name} no respondió en 60 segundos"
            last_error = unit["error"]
        except Exception as exc:
            unit["status"] = "processing"
            unit["error"] = str(exc)
            last_error = unit["error"]
        if unit.get("status") == "completed":
            break
        if attempt < 3:
            time.sleep(2)

    return {
        "ok": unit.get("status") == "completed",
        "unit": unit,
        "prize_item": prize_item,
        "error": str(unit.get("error") or last_error),
    }


_ORDER_DISPATCH_LOCK_BASE = 5_000_000_000


def _order_dispatch_lock_acquire(order_id: int):
    """Try to become the exclusive dispatcher/verifier for one order's recargas.

    Checkout auto-verify (Pabilo/Binance), an admin's manual approve/verify click,
    and the background retry loops can all race to dispatch or verify the SAME
    order's auto-recharge units from different gunicorn workers at once, which
    would double-send the recharge to Revendedores or stomp each other's
    automation_json. This takes a short-lived Postgres advisory lock keyed by the
    order id on a dedicated connection so at most one such call proceeds at a
    time; callers must release it via _order_dispatch_lock_release when done.
    Returns a falsy value (None) if another process already holds it.
    """
    try:
        if db.engine.dialect.name != "postgresql":
            return True  # SQLite: single-process, nothing to arbitrate
        from sqlalchemy import text
        # AUTOCOMMIT: mismo motivo que _acquire_singleton_lock — el lock es de
        # sesión; sin esto la conexión queda "idle in transaction" mientras se
        # despacha la orden, reteniendo el horizonte xmin del autovacuum.
        conn = db.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        got = conn.execute(
            text("SELECT pg_try_advisory_lock(:k)"),
            {"k": _ORDER_DISPATCH_LOCK_BASE + int(order_id)},
        ).scalar()
        if got:
            return conn
        conn.close()
        return None
    except Exception as exc:
        print(f"[OrderDispatchLock] Error orden #{order_id}: {exc}")
        return True  # fail open — better a rare duplicate run than a stuck order


def _order_dispatch_lock_release(lock_handle, order_id: int):
    if lock_handle in (True, None):
        return
    try:
        from sqlalchemy import text
        lock_handle.execute(
            text("SELECT pg_advisory_unlock(:k)"),
            {"k": _ORDER_DISPATCH_LOCK_BASE + int(order_id)},
        )
    except Exception:
        pass
    try:
        lock_handle.close()
    except Exception:
        pass


def _dispatch_order_auto_recharges(order_obj, *, binance_auto=False):
    lock_handle = _order_dispatch_lock_acquire(order_obj.id)
    if not lock_handle:
        return {
            "ok": False,
            "error": "Esta orden ya se está procesando en otro proceso, intenta de nuevo en unos segundos",
            "pending_verification": True,
            "order_id": order_obj.id,
            "summary": _summarize_order_auto_recharges(_build_order_auto_recharge_units(order_obj)),
        }
    try:
        return _dispatch_order_auto_recharges_locked(order_obj, binance_auto=binance_auto)
    finally:
        _order_dispatch_lock_release(lock_handle, order_obj.id)


def _dispatch_order_auto_recharges_locked(order_obj, *, binance_auto=False):
    max_attempts = 3
    retry_delay_seconds = 2
    state = _load_order_automation_state(order_obj)
    units = _build_order_auto_recharge_units(order_obj, state)
    summary = _summarize_order_auto_recharges(units)
    state.update({
        "source": _automation_source_from_units(units),
        "binance_auto": bool(binance_auto or state.get("binance_auto")),
        "units": units,
        "summary": summary,
    })
    if summary["total_units"] <= 0:
        _save_order_automation_state(order_obj, state)
        return {"ok": True, "summary": summary, "units": units}

    needs_revendedores = any(_unit_delivery_source(unit) == "revendedores_api" for unit in units)
    needs_connection_api = any(_unit_delivery_source(unit) == "connection_api_pin" for unit in units)
    has_non_pin_units = any(not bool(unit.get("direct_to_pin")) for unit in units)
    webb_url, webb_api_key, _, _ = _revendedores_env()
    if needs_revendedores and (not webb_url or not webb_api_key):
        state["error"] = "Falta configurar REVENDEDORES_BASE_URL y REVENDEDORES_API_KEY"
        state["pending_verification"] = False
        order_obj.status = "approved"
        _save_order_automation_state(order_obj, state)
        db.session.commit()
        return {
            "ok": False,
            "error": state["error"],
            "summary": summary,
            "units": units,
            "pending_verification": False,
            "order_id": order_obj.id,
        }
    if needs_connection_api and not webb_api_key:
        state["error"] = "Falta configurar REVENDEDORES_API_KEY (necesaria para Connection API)"
        state["pending_verification"] = False
        order_obj.status = "approved"
        _save_order_automation_state(order_obj, state)
        db.session.commit()
        return {
            "ok": False,
            "error": state["error"],
            "summary": summary,
            "units": units,
            "pending_verification": False,
            "order_id": order_obj.id,
        }
    if has_non_pin_units and any(
        (not bool(unit.get("direct_to_pin"))) and not _unit_player(unit, order_obj)[0]
        for unit in units
    ):
        state["error"] = "No se encontró ID de jugador para recarga automática"
        state["pending_verification"] = False
        order_obj.status = "approved"
        _save_order_automation_state(order_obj, state)
        db.session.commit()
        return {
            "ok": False,
            "error": state["error"],
            "summary": summary,
            "units": units,
            "pending_verification": False,
            "order_id": order_obj.id,
        }

    processing_units = [unit for unit in units if (unit.get("status") or "") == "processing"]
    if processing_units:
        summary = _summarize_order_auto_recharges(units)
        state["summary"] = summary
        state["pending_verification"] = True
        state["success"] = summary["total_units"] > 0 and summary["completed_units"] == summary["total_units"]
        order_obj.status = _order_status_from_auto_summary(summary)
        _save_order_automation_state(order_obj, state)
        db.session.commit()
        return {
            "ok": state["success"],
            "summary": summary,
            "units": units,
            "pending_verification": state["pending_verification"],
            "order_id": order_obj.id,
        }

    retryable_statuses = {"pending", "failed", "not_found"}
    last_error = ""
    while True:
        units_to_send = [unit for unit in units if (unit.get("status") or "") in retryable_statuses]
        if not units_to_send:
            break
        unit = units_to_send[0]
        unit["last_provider"] = _unit_delivery_source(unit)
        # For direct_to_pin units without a real player_id, use a placeholder so
        # Revendedores API accepts the request (it requires player_id as a string).
        unit_player_id, unit_player_zone = _unit_player(unit, order_obj)
        effective_player_id = unit_player_id
        if bool(unit.get("direct_to_pin")) and not effective_player_id:
            effective_player_id = f"PINGIFT-{order_obj.id}"
        legacy_payload = {
            "product_id": unit.get("remote_product_id"),
            "package_id": unit.get("remote_package_id"),
            "player_id": effective_player_id,
            "external_order_id": unit.get("external_order_id"),
        }
        order_zone = unit_player_zone
        if order_zone:
            legacy_payload["player_id2"] = order_zone

        remote_meta = _revendedores_catalog_meta(unit.get("remote_product_id"), unit.get("remote_package_id"))
        effective_remote_product_id = _revendedores_effective_product_id(
            unit.get("remote_product_id"),
            remote_meta,
            unit.get("remote_label") or remote_meta.get("product_name") or remote_meta.get("game_name") or "",
        )
        if effective_remote_product_id is not None:
            legacy_payload["product_id"] = effective_remote_product_id
        package_requires_zone = _package_effective_requires_zone(order_obj.store_package_id)
        remote_requires_zone = _revendedores_catalog_requires_player_id2(remote_meta)
        if remote_requires_zone and not order_zone:
            unit["status"] = "failed"
            unit["error"] = (
                "El paquete remoto mapeado requiere Zone ID / segundo ID. Revisa el mapeo de Revendedores para este item."
                if not package_requires_zone else
                "La recarga automática requiere Zone ID para este mapeo y la orden no lo tiene."
            )
            last_error = unit["error"]
            break

        modern_payload = {
            "api_key": webb_api_key,
            "package_id": str(remote_meta.get("package_id") or remote_meta.get("remote_local_package_id") or unit.get("remote_package_id") or ""),
            "player_id": effective_player_id,
            "request_id": str(unit.get("external_order_id") or ""),
            "external_order_id": str(unit.get("external_order_id") or ""),
        }
        if effective_remote_product_id is not None:
            modern_payload["product_id"] = str(effective_remote_product_id)
        provider_package_id = remote_meta.get("provider_package_id") or remote_meta.get("gamepoint_package_id")
        if provider_package_id not in (None, "", 0, "0"):
            modern_payload["provider_package_id"] = str(provider_package_id)
        provider_package_key = (remote_meta.get("provider_package_key") or remote_meta.get("script_package_key") or "").strip()
        if provider_package_key:
            modern_payload["provider_package_key"] = provider_package_key
        if order_zone:
            modern_payload["player_id2"] = order_zone

        for attempt in range(1, max_attempts + 1):
            unit["last_attempt_at"] = datetime.utcnow().isoformat()
            unit["attempt_count"] = int(unit.get("attempt_count") or 0) + 1
            rev_in_progress = False
            try:
                delivery_source = _unit_delivery_source(unit)
                if delivery_source == "game_script_direct":
                    script_result = _dispatch_game_script_unit(unit, order_obj, remote_meta)
                    _apply_dispatch_result_to_unit(unit, script_result)
                elif delivery_source == "connection_api_pin":
                    connection_url = (os.environ.get("CONNECTION_API_URL") or "").strip().rstrip("/")
                    if not connection_url:
                        _apply_dispatch_result_to_unit(unit, {
                            "status": "failed",
                            "error": "CONNECTION_API_URL no configurada para entrega de PIN",
                            "provider": "connection_api_pin",
                        })
                    else:
                        pin_payload = {
                            "package_id": str(unit.get("remote_package_id") or ""),
                            "quantity": "1",
                            "external_order_id": str(unit.get("external_order_id") or ""),
                        }
                        api_resp = _requests_lib.post(
                            f"{connection_url}/api/connection/pin-purchase",
                            data=pin_payload,
                            headers={
                                "X-API-Key": webb_api_key,
                                "X-Request-ID": str(unit.get("external_order_id") or ""),
                            },
                            timeout=60,
                        )
                        try:
                            api_data = api_resp.json()
                        except Exception:
                            api_data = None
                        if api_data and api_data.get("ok"):
                            pin_value = api_data.get("pin") or ""
                            pins_list = api_data.get("pins") or []
                            if not pin_value and pins_list:
                                pin_value = ", ".join(pins_list)
                            _apply_dispatch_result_to_unit(unit, {
                                "status": "completed",
                                "player_name": f"PIN: {pin_value}" if pin_value else "PIN entregado",
                                "reference_no": api_data.get("reference_no") or api_data.get("transaction_id") or "",
                                "remaining_balance": None,
                                "provider": "connection_api_pin",
                                "pin_code": pin_value,
                                "pins": pins_list if pins_list else ([pin_value] if pin_value else []),
                            })
                        else:
                            pin_error = (api_data or {}).get("error") or "PIN purchase failed"
                            _apply_dispatch_result_to_unit(unit, {
                                "status": "failed",
                                "error": pin_error,
                                "provider": "connection_api_pin",
                            })
                else:
                    api_data = None
                    response_error = ""
                    api_resp = None
                    for path in _revendedores_recharge_paths():
                        use_legacy_api = path.strip().startswith("/api/v1/")
                        headers = {
                            "X-API-Key": webb_api_key,
                            "X-Request-ID": str(unit.get("external_order_id") or ""),
                        }
                        req_kwargs = {"headers": headers, "timeout": 60}
                        if use_legacy_api:
                            headers["Content-Type"] = "application/json"
                            req_kwargs["json"] = legacy_payload
                        else:
                            req_kwargs["data"] = modern_payload

                        api_resp = _requests_lib.post(f"{webb_url}{path}", **req_kwargs)
                        try:
                            api_data = api_resp.json()
                        except Exception:
                            api_data = None

                        if api_resp.status_code in (404, 405) and not use_legacy_api:
                            response_error = f"HTTP {api_resp.status_code} en {path}"
                            api_data = None
                            continue

                        if api_data is None:
                            response_error = f"Respuesta inválida HTTP {api_resp.status_code} en {path}"
                            if not use_legacy_api:
                                continue
                            api_data = {"ok": False, "error": response_error}

                        break

                    if api_data is None:
                        api_data = {"ok": False, "error": response_error or "No se pudo conectar con Revendedores"}
                    rev_outcome, rev_info = _rev_recharge_outcome(api_resp, api_data)
                    if rev_outcome == "processing":
                        # Revendedores la tiene en curso (también cuando repite la
                        # respuesta de un pedido ya enviado): no se da por entregada
                        # ni se vuelve a pedir; la auto-verificación la cierra.
                        _apply_dispatch_result_to_unit(unit, {
                            "status": "processing",
                            "error": str(rev_info.get("error") or api_data.get("message") or ""),
                            "reference_no": rev_info.get("reference_no"),
                            "provider": "revendedores_api",
                        })
                        # Solo la API de órdenes (/api/v1/) se puede consultar después
                        # con order-status; en la otra ruta se sigue reintentando.
                        rev_in_progress = bool(use_legacy_api)
                    elif rev_outcome == "completed":
                        pin_result = _pin_result_from_rev(unit, rev_info)
                        if bool(unit.get("direct_to_pin")) and not pin_result:
                            # Gift card cobrada sin código en la respuesta: no se da por
                            # entregada; la auto-verificación lo recoge de order-status.
                            _apply_dispatch_result_to_unit(unit, {
                                "status": "processing",
                                "reference_no": rev_info.get("reference_no"),
                                "remaining_balance": api_data.get("remaining_balance"),
                                "provider": "revendedores_api",
                            })
                        else:
                            _apply_dispatch_result_to_unit(unit, {
                                "status": "completed",
                                "player_name": rev_info.get("player_name"),
                                "reference_no": rev_info.get("reference_no"),
                                "remaining_balance": api_data.get("remaining_balance"),
                                "provider": "revendedores_api",
                                **pin_result,
                            })
                    else:
                        unit_status = str(api_data.get("purchase_status") or api_data.get("status") or "").strip().lower()
                        unit_error = str(rev_info.get("error") or api_data.get("message") or "Recarga no completada en Revendedores")
                        if _revendedores_missing_zone_error(unit_error) and not order_zone:
                            unit_error = (
                                "El mapeo automático apunta a un paquete remoto que requiere Zone ID / input2. Revisa el mapeo de Revendedores de este item."
                                if not package_requires_zone else
                                "El proveedor pidió Zone ID / input2 y la orden no lo tiene."
                            )
                        if unit_status in {"processing", "procesando", "pending", "pendiente", "queued", "en_cola", "en cola"}:
                            mapped_status = "processing"
                        elif unit_status in {"not_found", "no_encontrada", "no encontrada"}:
                            mapped_status = "not_found"
                        elif api_resp is not None and api_resp.status_code == 404:
                            mapped_status = "not_found"
                        else:
                            mapped_status = "failed"
                        _apply_dispatch_result_to_unit(unit, {
                            "status": mapped_status,
                            "error": unit_error,
                            "provider": "revendedores_api",
                        })

                if unit.get("status") == "completed":
                    last_error = ""
                    break
                last_error = str(unit.get("error") or last_error)
            except _requests_lib.exceptions.Timeout:
                providers = {"game_script_direct": "Game Script", "revendedores_api": "Revendedores", "connection_api_pin": "Connection API"}
                provider_name = providers.get(_unit_delivery_source(unit), "Revendedores")
                unit["status"] = "processing"
                unit["error"] = f"{provider_name} no respondió en 60 segundos"
                last_error = unit["error"]
            except Exception as exc:
                unit["status"] = "processing"
                unit["error"] = str(exc)
                last_error = unit["error"]

            if unit.get("status") == "completed" or rev_in_progress:
                break
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds)

        if unit.get("status") == "completed":
            continue
        break

    summary = _summarize_order_auto_recharges(units)
    state["units"] = units
    state["summary"] = summary
    state["pending_verification"] = summary["processing_units"] > 0
    state["success"] = summary["total_units"] > 0 and summary["completed_units"] == summary["total_units"]
    state["last_attempt_at"] = datetime.utcnow().isoformat()
    if last_error:
        state["error"] = last_error
    elif summary["processing_units"] <= 0 and summary["retryable_units"] <= 0 and state.get("error"):
        state.pop("error", None)
    order_obj.status = _order_status_from_auto_summary(summary)
    _save_order_automation_state(order_obj, state)
    _level_pass["consume_units"](order_obj, units)
    db.session.commit()
    if state["success"]:
        _ensure_minigame_assignment(order_obj)
    return {
        "ok": state["success"],
        "summary": summary,
        "units": units,
        "error": state.get("error") or "",
        "pending_verification": state["pending_verification"],
        "order_id": order_obj.id,
    }

class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), default="")
    email = db.Column(db.String(200), unique=True, nullable=False)
    phone = db.Column(db.String(80), default="")
    password_hash = db.Column(db.String(300), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Puntos acumulados por compras entregadas (se gastan en la ruleta de la tienda)
    points = db.Column(db.Integer, default=0)
    # Banco con el que pagó por Pago Móvil la última vez (lo aprende la verificación BDV)
    pm_bank = db.Column(db.String(4), default="")
    # Cuenta creada con Google (id "sub" de Google)
    google_sub = db.Column(db.String(64), default="")


# Tope de cuentas CREADAS por IP (clientes y solicitudes de afiliado). Solo cuentan
# las altas que llegan a crear la fila. Frena los registros masivos por script
# (ataque del 17-18 nov 2026). Va en la base para que valga entre los workers.
REGISTER_ACCOUNTS_PER_IP = max(int(os.environ.get("REGISTER_ACCOUNTS_PER_IP", "1") or 1), 1)
REGISTER_ACCOUNTS_WINDOW_SECONDS = max(int(os.environ.get("REGISTER_ACCOUNTS_WINDOW_SECONDS", "86400") or 86400), 1)
REGISTER_ACCOUNTS_LIMIT_MESSAGE = (
    "Ya se creó una cuenta desde esta conexión. Si necesitas otra, intenta mañana o escríbenos."
)


class AccountCreation(db.Model):
    __tablename__ = "account_creations"
    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(64), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


def _account_creation_limit_reached(ip: str) -> bool:
    """True si esta IP ya creó el máximo de cuentas en la ventana."""
    if not ip:
        return False
    since = datetime.utcnow() - timedelta(seconds=REGISTER_ACCOUNTS_WINDOW_SECONDS)
    count = AccountCreation.query.filter(
        AccountCreation.ip == ip, AccountCreation.created_at >= since
    ).count()
    return count >= REGISTER_ACCOUNTS_PER_IP


def _account_creation_record(ip: str) -> None:
    """Anota el alta en la sesión de BD (el commit lo hace quien crea la cuenta)."""
    if ip:
        db.session.add(AccountCreation(ip=ip[:64]))


class RouletteSpin(db.Model):
    """Historial de giros de la ruleta de puntos."""
    __tablename__ = "roulette_spins"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    points_spent = db.Column(db.Integer, default=0)
    won = db.Column(db.Boolean, default=False)
    prize_item_id = db.Column(db.Integer, nullable=True)
    prize_title = db.Column(db.String(250), default="")
    customer_id = db.Column(db.String(120), default="")
    customer_zone = db.Column(db.String(120), default="")
    order_id = db.Column(db.Integer, nullable=True)


class PasswordResetCode(db.Model):
    __tablename__ = "password_reset_codes"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(200), nullable=False, index=True)
    code_hash = db.Column(db.String(300), nullable=False)
    attempts = db.Column(db.Integer, default=0)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

# Customer ID blocks
class BlockedCustomer(db.Model):
    __tablename__ = "blocked_customers"
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.String(200), nullable=False)
    reason = db.Column(db.String(300), default="")
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class MinigamePrizeConfig(db.Model):
    __tablename__ = "minigame_prize_configs"
    id = db.Column(db.Integer, primary_key=True)
    store_package_id = db.Column(db.Integer, nullable=False)
    tier = db.Column(db.Integer, nullable=False)
    prize_item_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("store_package_id", "tier", name="uq_minigame_prize_game_tier"),
    )


class MinigameWinner(db.Model):
    __tablename__ = "minigame_winners"
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, nullable=False, unique=True)
    store_package_id = db.Column(db.Integer, nullable=False)
    tier = db.Column(db.Integer, nullable=False)
    consumed_orders = db.Column(db.Integer, nullable=False)
    global_order_no = db.Column(db.Integer, nullable=False, default=0)
    customer_id = db.Column(db.String(120), default="")
    customer_zone = db.Column(db.String(120), default="")
    prize_item_id = db.Column(db.Integer, nullable=False)
    prize_title = db.Column(db.String(200), default="")
    reward_status = db.Column(db.String(30), default="pending")
    reward_reference = db.Column(db.String(120), default="")
    reward_player_name = db.Column(db.String(200), default="")
    reward_error = db.Column(db.String(500), default="")
    raw_result_json = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    played_at = db.Column(db.DateTime, nullable=True)
    delivered_at = db.Column(db.DateTime, nullable=True)


# ==============================
# CÓDIGOS DE REGALO
# ==============================
# Códigos que se reparten en el canal y en TikTok y se canjean desde el botón
# flotante de la portada. La entrega no se reinventa: pasa por el MISMO camino
# que cualquier compra (orden + _dispatch_order_auto_recharges), así el canje
# queda en Órdenes para auditoría y, si el ítem no tiene recarga automática o
# el proveedor falla, la orden se queda para que el admin la resuelva a mano
# en vez de perderse.
#
# Es una puerta pública que entrega saldo real, así que el canje se apoya en
# tres cosas: códigos largos y aleatorios, un límite de intentos por IP y un
# UPDATE condicional que garantiza que un código no se use dos veces aunque
# lleguen dos peticiones a la vez.

class GiftCode(db.Model):
    __tablename__ = "gift_codes"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    store_package_id = db.Column(db.Integer, nullable=False)
    item_id = db.Column(db.Integer, nullable=False)
    # Snapshot del premio: las órdenes viejas se borran a los 7 días
    # (_aggregate_and_cleanup_orders), así que el historial no puede depender
    # de la orden para saber qué entregó el código.
    prize_title = db.Column(db.String(300), default="")
    batch = db.Column(db.String(60), default="")
    source = db.Column(db.String(30), default="")  # canal | tiktok | otro
    active = db.Column(db.Boolean, default=True)
    is_used = db.Column(db.Boolean, default=False, index=True)
    used_at = db.Column(db.DateTime, nullable=True)
    used_player_id = db.Column(db.String(120), default="", index=True)
    used_zone_id = db.Column(db.String(120), default="")
    used_nickname = db.Column(db.String(200), default="")
    order_id = db.Column(db.Integer, nullable=True)
    delivered = db.Column(db.Boolean, default=False)
    expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# Sin 0/O/1/I/L para que nadie se equivoque al copiar un código de un video.
GIFT_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
GIFT_CODE_BLOCK = 4
GIFT_CODE_BLOCKS = 3  # 3 bloques de 4 = 12 caracteres útiles
GIFT_MAX_BATCH_SIZE = 500
GIFT_ATTEMPT_LIMIT = 12
GIFT_ATTEMPT_WINDOW_MINUTES = 15
# Un mismo ID (en el mismo juego) no puede canjear dos códigos seguidos: tiene
# que esperar este rato. Así no ganan siempre las mismas personas.
GIFT_PLAYER_COOLDOWN_MINUTES = 30
GIFT_ENABLED_KEY = "gift_redeem_enabled"
GIFT_RATE_LIMIT_MESSAGE = "Demasiados intentos seguidos. Espera unos minutos antes de volver a probar."

# Contador de intentos en memoria del proceso. No hace falta que sea perfecto
# ni compartido entre workers: sirve para frenar a quien esté probando códigos
# en serie, y el uso legítimo no llega ni cerca del tope.
_gift_attempts = {}
_gift_attempts_lock = threading.Lock()


def _gift_client_ip() -> str:
    """IP real del cliente detrás de nginx.

    X-Real-IP la pone el proxy con $remote_addr y no es falsificable si nginx
    la sobrescribe. De X-Forwarded-For se toma el ÚLTIMO valor, que es el que
    añade el propio nginx ($proxy_add_x_forwarded_for): quedarse con el
    primero dejaría que cualquiera mandara una IP inventada en cada petición y
    el límite de intentos no serviría de nada.
    """
    real_ip = (request.headers.get("X-Real-IP") or "").strip()
    if real_ip:
        return real_ip
    forwarded = [p.strip() for p in (request.headers.get("X-Forwarded-For") or "").split(",") if p.strip()]
    if forwarded:
        return forwarded[-1]
    return (request.remote_addr or "").strip()


def _gift_normalize_code(raw) -> str:
    """Deja el código como se guarda: mayúsculas, sin guiones ni espacios."""
    return re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()


def _gift_format_code(code: str) -> str:
    """Presenta el código en bloques de 4: ABCD-EFGH-JKMN."""
    code = _gift_normalize_code(code)
    return "-".join(code[i:i + GIFT_CODE_BLOCK] for i in range(0, len(code), GIFT_CODE_BLOCK))


def _gift_mask_code(code: str) -> str:
    """Código enmascarado para vistas públicas: ••••-••••-JKMN (solo el último bloque)."""
    blocks = [b for b in _gift_format_code(code).split("-") if b]
    if len(blocks) <= 1:
        return "••••"
    return "-".join(["••••"] * (len(blocks) - 1) + [blocks[-1]])


def _gift_generate_code() -> str:
    return "".join(secrets.choice(GIFT_CODE_ALPHABET) for _ in range(GIFT_CODE_BLOCK * GIFT_CODE_BLOCKS))


def _gift_fmt_ve(value) -> str:
    """Fecha en hora de Venezuela. Las columnas se guardan en UTC naive."""
    if not value:
        return ""
    try:
        return value.replace(tzinfo=timezone.utc).astimezone(VE_TIMEZONE).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return ""


def _gift_prune_attempts(now) -> None:
    corte = now - timedelta(minutes=GIFT_ATTEMPT_WINDOW_MINUTES)
    for key in [k for k, v in _gift_attempts.items() if v["first"] < corte]:
        _gift_attempts.pop(key, None)


def _gift_register_failed_attempt(ip: str) -> int:
    """Suma un intento fallido y devuelve cuántos van en la ventana."""
    if not ip:
        return 0
    now = datetime.utcnow()
    with _gift_attempts_lock:
        _gift_prune_attempts(now)
        entry = _gift_attempts.get(ip)
        if not entry or entry["first"] < now - timedelta(minutes=GIFT_ATTEMPT_WINDOW_MINUTES):
            entry = {"count": 0, "first": now}
        entry["count"] += 1
        _gift_attempts[ip] = entry
        return entry["count"]


def _gift_clear_attempts(ip: str) -> None:
    if not ip:
        return
    with _gift_attempts_lock:
        _gift_attempts.pop(ip, None)


def _gift_is_rate_limited(ip: str) -> bool:
    if not ip:
        return False
    now = datetime.utcnow()
    with _gift_attempts_lock:
        _gift_prune_attempts(now)
        entry = _gift_attempts.get(ip)
        return bool(entry and entry["count"] >= GIFT_ATTEMPT_LIMIT)


def _gift_redeem_enabled() -> bool:
    return (get_config_value(GIFT_ENABLED_KEY, "true") or "true").strip().lower() not in ("false", "0", "no", "off")


def _gift_expiry_from_date(raw_date: str):
    """'YYYY-MM-DD' → fin de ese día en Venezuela, guardado como UTC naive.

    Comparar contra utcnow() una fecha armada en hora local mataría el código
    cuatro horas antes de lo que el admin cree.
    """
    raw_date = (raw_date or "").strip()
    if not raw_date:
        return None
    parsed = datetime.strptime(raw_date, "%Y-%m-%d")
    end_ve = parsed.replace(hour=23, minute=59, second=59, tzinfo=VE_TIMEZONE)
    return end_ve.astimezone(timezone.utc).replace(tzinfo=None)


def _gift_is_expired(gift) -> bool:
    return bool(gift and gift.expires_at and gift.expires_at < datetime.utcnow())


def _gift_eligible_item_query():
    """Ítems que un código puede entregar: recargas por ID de jugador.

    Las gift cards (direct_to_pin) quedan fuera a propósito: el canje pide un
    ID de jugador y un PIN no se entrega contra un ID.
    """
    return (
        db.session.query(GamePackageItem, StorePackage)
        .join(StorePackage, GamePackageItem.store_package_id == StorePackage.id)
        .filter(
            GamePackageItem.active == True,
            StorePackage.active == True,
            db.func.coalesce(StorePackage.category, "mobile") == "mobile",
            db.func.coalesce(StorePackage.direct_to_pin, 0) == 0,
        )
    )


def _gift_item_is_eligible(item_id) -> bool:
    try:
        return _gift_eligible_item_query().filter(GamePackageItem.id == int(item_id)).first() is not None
    except Exception:
        return False


def _gift_create_batch(item_id, quantity, batch="", source="", expires_at=None):
    """Genera `quantity` códigos para un ítem. Devuelve la lista creada."""
    item = GamePackageItem.query.get(int(item_id or 0))
    if not item:
        raise ValueError("El paquete no existe.")
    if not _gift_item_is_eligible(item.id):
        raise ValueError("Ese paquete no sirve para códigos de regalo: elige una recarga por ID de jugador.")

    quantity = int(quantity or 0)
    if quantity < 1:
        raise ValueError("La cantidad debe ser al menos 1.")
    if quantity > GIFT_MAX_BATCH_SIZE:
        raise ValueError(f"Máximo {GIFT_MAX_BATCH_SIZE} códigos por lote.")

    pkg = StorePackage.query.get(int(item.store_package_id))
    prize_title = f"{pkg.name} - {item.title}" if pkg else str(item.title or "")

    creados = []
    for _ in range(quantity):
        # Reintenta si el azar repite un código ya existente.
        for _ in range(8):
            code = _gift_generate_code()
            if not GiftCode.query.filter_by(code=code).first():
                break
        else:
            db.session.rollback()
            raise RuntimeError("No se pudieron generar códigos únicos, intenta de nuevo.")

        gift = GiftCode(
            code=code,
            store_package_id=int(item.store_package_id),
            item_id=int(item.id),
            prize_title=prize_title[:300],
            batch=(batch or "").strip()[:60],
            source=(source or "").strip()[:30],
            expires_at=expires_at,
        )
        db.session.add(gift)
        creados.append(gift)

    db.session.commit()
    return creados


def _gift_find_code(raw_code):
    code = _gift_normalize_code(raw_code)
    if not code:
        return None
    return GiftCode.query.filter_by(code=code).first()


def _gift_describe_problem(gift) -> str:
    """Motivo por el que un código no sirve, o '' si sí sirve."""
    if not gift:
        return "Ese código no existe. Revísalo y vuelve a intentar."
    if not gift.active:
        return "Ese código fue desactivado."
    if gift.is_used:
        return "Ese código ya fue canjeado."
    if _gift_is_expired(gift):
        return "Ese código ya venció."
    item = GamePackageItem.query.get(int(gift.item_id or 0))
    if not item or not item.active:
        return "El premio de ese código ya no está disponible. Escríbenos por soporte."
    pkg = StorePackage.query.get(int(gift.store_package_id or 0))
    if not pkg or not pkg.active:
        return "El premio de ese código ya no está disponible. Escríbenos por soporte."
    return ""


def _gift_prize_payload(gift) -> dict:
    item = GamePackageItem.query.get(int(gift.item_id or 0))
    pkg = StorePackage.query.get(int(gift.store_package_id or 0))
    return {
        "game": pkg.name if pkg else "",
        "package": item.title if item else "",
        "subtitle": (item.subtitle or "") if item else "",
        "image": (pkg.image_path or "") if pkg else "",
        "store_package_id": int(gift.store_package_id or 0),
        "requires_zone": _package_effective_requires_zone(gift.store_package_id),
    }


def _gift_player_cooldown_seconds(store_package_id, player_id) -> int:
    """Segundos que le faltan a ese ID para poder canjear otro código en ese juego.

    0 = puede canjear. Cuenta solo canjes usados de verdad: si el código se
    liberó porque la orden no llegó a crearse, no cuenta. El mismo número en
    otro juego es otro ID.
    """
    ident = str(player_id or "").strip().lower()
    if not ident:
        return 0
    now = datetime.utcnow()
    cutoff = now - timedelta(minutes=GIFT_PLAYER_COOLDOWN_MINUTES)
    last = (
        db.session.query(GiftCode.used_at)
        .filter(
            GiftCode.is_used == True,
            GiftCode.used_at != None,
            GiftCode.used_at >= cutoff,
            GiftCode.store_package_id == int(store_package_id or 0),
            db.func.lower(GiftCode.used_player_id) == ident,
        )
        .order_by(GiftCode.used_at.desc())
        .first()
    )
    if not last or not last[0]:
        return 0
    falta = (last[0] + timedelta(minutes=GIFT_PLAYER_COOLDOWN_MINUTES) - now).total_seconds()
    return max(1, int(falta))


def _gift_claim(gift_id, player_id, zone_id="", nickname="", store_package_id=None):
    """Marca el código como usado de forma atómica.

    El UPDATE condicional (is_used = False) es lo que impide que dos peticiones
    simultáneas con el mismo código entreguen dos recargas: solo una ve filas
    afectadas.

    Antes comprueba la espera entre canjes del mismo ID. Esa comprobación y el
    UPDATE van en la misma transacción y detrás de un candado por jugador
    (pg_advisory_xact_lock, se suelta solo al terminar la transacción): sin él,
    dos canjes simultáneos del mismo ID con códigos distintos pasarían los dos
    la comprobación antes de que el otro marcara el suyo.

    Devuelve (GiftCode reservado, "") o (None, motivo).
    """
    ahora = datetime.utcnow()
    try:
        ident = str(player_id or "").strip().lower()
        if ident and store_package_id:
            if db.engine.dialect.name == "postgresql":
                from sqlalchemy import text
                db.session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                    {"k": f"gift_player:{int(store_package_id)}:{ident}"},
                )
            espera = _gift_player_cooldown_seconds(store_package_id, player_id)
            if espera:
                db.session.rollback()
                minutos = max(1, (espera + 59) // 60)
                return None, (
                    f"Este ID ya canjeó un código. Puedes volver a canjear otro "
                    f"código en {minutos} minuto(s)."
                )
        tomado = db.session.query(GiftCode).filter(
            GiftCode.id == gift_id,
            GiftCode.is_used == False,
            GiftCode.active == True,
        ).update(
            {
                "is_used": True,
                "used_at": ahora,
                "used_player_id": str(player_id or "").strip()[:120],
                "used_zone_id": str(zone_id or "").strip()[:120],
                "used_nickname": str(nickname or "").strip()[:200],
            },
            synchronize_session=False,
        )
        if not tomado:
            db.session.rollback()
            return None, "Ese código acaba de ser canjeado."
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        print(f"[GiftCode] Error reservando código #{gift_id}: {exc}")
        return None, "No se pudo procesar el canje, intenta de nuevo en un momento."
    return GiftCode.query.get(gift_id), ""


def _gift_release(gift) -> None:
    """Devuelve el código al estado sin usar si la entrega no se pudo crear."""
    if not gift:
        return
    try:
        gift.is_used = False
        gift.used_at = None
        gift.used_player_id = ""
        gift.used_zone_id = ""
        gift.used_nickname = ""
        gift.order_id = None
        gift.delivered = False
        db.session.commit()
    except Exception:
        db.session.rollback()


def _gift_redeem(gift, player_id, zone_id="", nickname=""):
    """Canjea un código ya validado y entrega la recarga.

    Devuelve (ok, mensaje, order).
    """
    item = GamePackageItem.query.get(int(gift.item_id or 0))
    if not item:
        return False, "El premio de ese código ya no está disponible.", None

    reservado, motivo = _gift_claim(
        gift.id, player_id, zone_id=zone_id, nickname=nickname,
        store_package_id=item.store_package_id,
    )
    if not reservado:
        return False, motivo or "Ese código acaba de ser canjeado.", None

    try:
        order = Order(
            status="pending",
            store_package_id=int(item.store_package_id),
            item_id=int(item.id),
            customer_name=(nickname or "").strip()[:200],
            customer_id=str(player_id or "").strip(),
            customer_zone=str(zone_id or "").strip(),
            name=f"Canje {_gift_format_code(gift.code)}",
            method="gift",
            currency="USD",
            amount=0.0,
            price=0.0,
            reference=f"CANJE-{uuid.uuid4().hex[:10].upper()}",
            active=True,
        )
        db.session.add(order)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        print(f"[GiftCode] No se pudo crear la orden del canje {gift.code}: {exc}")
        # No llegó ni a crearse la orden: el código vuelve a estar libre para
        # que el cliente no se quede sin su premio.
        _gift_release(reservado)
        return False, "No se pudo procesar el canje, intenta de nuevo en un momento.", None

    reservado.order_id = order.id
    db.session.commit()

    # Misma vía que cualquier compra aprobada: si el ítem tiene recarga
    # automática mapeada sale sola; si no, la orden queda aprobada para que el
    # admin la entregue a mano.
    entregado = False
    try:
        _try_transition_order_to_approved(order)
        result = _dispatch_order_auto_recharges(order)
        summary = (result or {}).get("summary") or {}
        total_units = int(summary.get("total_units") or 0)
        entregado = total_units > 0 and int(summary.get("completed_units") or 0) >= total_units
    except Exception as exc:
        print(f"[GiftCode] Error entregando el canje {gift.code}: {exc}")

    if entregado:
        reservado.delivered = True
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
        return True, "Listo, tu recarga ya fue enviada.", order

    # La orden quedó registrada pero sin entregar (sin mapeo automático, sin
    # stock o el proveedor no respondió). El código NO se libera: ya tiene su
    # orden asociada y el admin la completa igual que cualquier compra.
    return True, (
        "Tu canje quedó registrado y lo estamos procesando. Si no llega en unos "
        "minutos, escríbenos por soporte con tu número de orden."
    ), order


def _gift_serialize_redemption(gift) -> dict:
    """Lo que ve el cliente en su historial: sin datos internos."""
    return {
        # El historial se consulta solo con el ID del jugador, sin sesión: se
        # muestra solo el último bloque para que nadie saque códigos completos
        # poniendo el ID de otro.
        "code": _gift_mask_code(gift.code),
        "prize": gift.prize_title or "",
        "date": _gift_fmt_ve(gift.used_at),
        "order_id": int(gift.order_id or 0),
        "delivered": bool(gift.delivered),
    }


# --- Rutas públicas del canje ---

@app.route("/store/gift/config")
def store_gift_config():
    """Le dice a la portada si debe pintar el botón flotante."""
    return jsonify({"ok": True, "enabled": _gift_redeem_enabled()})


@app.route("/store/gift/validate", methods=["POST"])
def store_gift_validate():
    """Paso 1: comprueba el código y devuelve qué premio trae.

    No entrega nada todavía ni marca el código: solo habilita el paso 2.
    """
    if not _gift_redeem_enabled():
        return jsonify({"ok": False, "error": "El canje de códigos está desactivado."}), 403

    ip = _gift_client_ip()
    if _gift_is_rate_limited(ip):
        return jsonify({"ok": False, "error": GIFT_RATE_LIMIT_MESSAGE}), 429

    data = request.get_json(silent=True) or request.form
    code = _gift_normalize_code(data.get("code"))
    if not code:
        return jsonify({"ok": False, "error": "Escribe tu código."}), 400

    gift = _gift_find_code(code)
    problema = _gift_describe_problem(gift)
    if problema:
        _gift_register_failed_attempt(ip)
        return jsonify({"ok": False, "error": problema}), 404

    # Código bueno: se limpia el contador para no castigar a quien se equivocó
    # un par de veces antes de dar con el correcto.
    _gift_clear_attempts(ip)

    return jsonify({
        "ok": True,
        "code": _gift_format_code(gift.code),
        "prize": _gift_prize_payload(gift),
    })


@app.route("/store/gift/redeem", methods=["POST"])
def store_gift_redeem():
    """Paso 2: con el ID del jugador, canjea y entrega."""
    if not _gift_redeem_enabled():
        return jsonify({"ok": False, "error": "El canje de códigos está desactivado."}), 403

    ip = _gift_client_ip()
    if _gift_is_rate_limited(ip):
        return jsonify({"ok": False, "error": GIFT_RATE_LIMIT_MESSAGE}), 429

    data = request.get_json(silent=True) or request.form
    code = _gift_normalize_code(data.get("code"))
    player_id = (data.get("player_id") or "").strip()
    zone_id = (data.get("zone_id") or "").strip()
    nickname = (data.get("nickname") or "").strip()

    if not code:
        return jsonify({"ok": False, "error": "Falta el código."}), 400
    if not player_id:
        return jsonify({"ok": False, "error": "Escribe tu ID de jugador."}), 400
    if len(player_id) > 120:
        return jsonify({"ok": False, "error": "Ese ID no es válido."}), 400
    if zone_id and not zone_id.isdigit():
        return jsonify({"ok": False, "error": "La Zona ID debe ser numérica."}), 400

    gift = _gift_find_code(code)
    problema = _gift_describe_problem(gift)
    if problema:
        _gift_register_failed_attempt(ip)
        return jsonify({"ok": False, "error": problema}), 404

    if _package_effective_requires_zone(gift.store_package_id) and not zone_id:
        return jsonify({"ok": False, "error": "La Zona ID es requerida para este juego."}), 400
    # El premio también es una recarga: exige el mismo ID verificado que el checkout.
    _ver_estado, _ver_nick = _server_verify_player(gift.store_package_id, player_id, zone_id)
    _ver_error = _verified_player_error(_ver_estado)
    if _ver_error:
        return _ver_error
    if _ver_estado == "ok":
        nickname = _ver_nick


    # Misma lista negra que el checkout público.
    try:
        blk = BlockedCustomer.query.filter(
            db.func.lower(BlockedCustomer.customer_id) == player_id.lower(),
            BlockedCustomer.active == True,
        ).first()
        if blk:
            return jsonify({"ok": False, "error": "Este ID de jugador está bloqueado. Contacta soporte"}), 403
    except Exception:
        pass

    ok, mensaje, order = _gift_redeem(gift, player_id, zone_id=zone_id, nickname=nickname)
    if not ok:
        return jsonify({"ok": False, "error": mensaje}), 409

    _gift_clear_attempts(ip)
    return jsonify({
        "ok": True,
        "message": mensaje,
        "order_id": int(order.id) if order else 0,
        "delivered": bool(gift.delivered),
        "prize": _gift_prize_payload(gift),
    })


@app.route("/store/gift/history", methods=["POST"])
def store_gift_history():
    """Canjes hechos con un ID de jugador, del más nuevo al más viejo."""
    ip = _gift_client_ip()
    if _gift_is_rate_limited(ip):
        return jsonify({"ok": False, "error": GIFT_RATE_LIMIT_MESSAGE}), 429

    data = request.get_json(silent=True) or request.form
    player_id = (data.get("player_id") or "").strip()
    if not player_id:
        return jsonify({"ok": False, "error": "Escribe tu ID para buscar."}), 400
    if len(player_id) > 120:
        return jsonify({"ok": False, "error": "Ese ID no es válido."}), 400

    rows = (
        GiftCode.query
        .filter(GiftCode.is_used == True, db.func.lower(GiftCode.used_player_id) == player_id.lower())
        .order_by(GiftCode.used_at.desc())
        .limit(20)
        .all()
    )
    if not rows:
        # Buscar a ciegas IDs ajenos también cuenta como intento fallido.
        _gift_register_failed_attempt(ip)
    return jsonify({
        "ok": True,
        "player_id": player_id,
        "items": [_gift_serialize_redemption(g) for g in rows],
    })


# ==============================
# Puntos por compra + Ruleta de puntos
# ==============================

def _parse_id_list(raw: str) -> list:
    ids = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) > 0 and int(part) not in ids:
            ids.append(int(part))
    return ids


def _ruleta_legacy_config() -> dict:
    """Config global vieja (antes de la ruleta por juego)."""
    try:
        cost = int(float(get_config_value("ruleta_cost_points", "0") or 0))
    except Exception:
        cost = 0
    try:
        spins_to_win = int(float(get_config_value("ruleta_spins_to_win", "35") or 0))
    except Exception:
        spins_to_win = 35
    ids = _parse_id_list(get_config_value("ruleta_prize_item_ids", ""))
    if not ids:
        try:
            legacy = int(get_config_value("ruleta_prize_item_id", "0") or 0)
            if legacy > 0:
                ids = [legacy]
        except Exception:
            pass
    return {
        "enabled": get_config_value("ruleta_enabled", "0") == "1",
        "cost_points": max(cost, 0),
        "spins_to_win": max(spins_to_win, 1),
        "prize_item_ids": ids,
    }


def _ruleta_config_for_game(gid) -> dict:
    """Config de la ruleta del juego `gid`: cada juego tiene su propia ruleta."""
    try:
        gid = int(gid or 0)
    except Exception:
        gid = 0
    if gid <= 0:
        return {"gid": 0, "enabled": False, "cost_points": 0, "spins_to_win": 35, "prize_item_ids": []}

    enabled_raw = get_config_value(f"ruleta_g{gid}_enabled", "")
    if enabled_raw == "":
        # Compatibilidad: la config global vieja aplica al juego de su primer premio
        legacy = _ruleta_legacy_config()
        if legacy["enabled"] and legacy["prize_item_ids"]:
            first = GamePackageItem.query.get(int(legacy["prize_item_ids"][0]))
            if first and int(first.store_package_id) == gid:
                legacy["gid"] = gid
                return legacy
        return {"gid": gid, "enabled": False, "cost_points": 0, "spins_to_win": 35, "prize_item_ids": []}

    try:
        cost = int(float(get_config_value(f"ruleta_g{gid}_cost_points", "0") or 0))
    except Exception:
        cost = 0
    try:
        spins_to_win = int(float(get_config_value(f"ruleta_g{gid}_spins_to_win", "35") or 0))
    except Exception:
        spins_to_win = 35
    return {
        "gid": gid,
        "enabled": enabled_raw == "1",
        "cost_points": max(cost, 0),
        "spins_to_win": max(spins_to_win, 1),
        "prize_item_ids": _parse_id_list(get_config_value(f"ruleta_g{gid}_prize_item_ids", "")),
    }


def _current_points_user_row():
    """Usuario de la sesión para puntos: por user_id o, si no hay (ej. sesión
    de admin/afiliado), por el correo de la sesión."""
    u = session.get("user") or {}
    uid = u.get("user_id")
    if uid:
        row = db.session.get(User, int(uid))
        if row:
            return row
    email = (u.get("email") or "").strip().lower()
    if email:
        return User.query.filter(db.func.lower(User.email) == email).first()
    return None


def _ruleta_prize_item_payload(item) -> dict:
    if not item or not item.active:
        return {}
    pkg = StorePackage.query.get(item.store_package_id)
    title = (item.title or "").strip()
    if (item.subtitle or "").strip():
        title = f"{title} {item.subtitle.strip()}".strip()
    return {
        "item_id": item.id,
        "store_package_id": item.store_package_id,
        "title": title,
        "game": (pkg.name if pkg else ""),
        "image": (item.icon_path or (pkg.image_path if pkg else "")),
        "requires_zone": bool(_package_effective_requires_zone(item.store_package_id)),
    }


def _ruleta_prizes_payload(cfg=None) -> list:
    cfg = cfg or _ruleta_config_raw()
    out = []
    for iid in cfg.get("prize_item_ids") or []:
        p = _ruleta_prize_item_payload(GamePackageItem.query.get(int(iid)))
        if p:
            out.append(p)
    return out


def _order_points_total(order_obj) -> int:
    """Puntos que otorga una orden según sus items (points_reward × cantidad)."""
    total = 0
    try:
        for ent in _get_order_item_entries(order_obj):
            item = GamePackageItem.query.get(int(ent.get("item_id") or 0))
            if item:
                total += int(item.points_reward or 0) * max(int(ent.get("qty") or 1), 1)
    except Exception:
        return 0
    return max(total, 0)


def _sync_user_points(user_row) -> int:
    """Acredita puntos pendientes de órdenes entregadas/aprobadas del usuario.

    Se acredita al consultar (perfil / ruleta / admin): una sola vía sin importar
    cómo llegó la orden a aprobada (admin, webhook o recarga automática).
    """
    if not user_row:
        return 0
    try:
        from sqlalchemy import or_
        pending = Order.query.filter(
            Order.user_id == user_row.id,
            Order.status.in_(("approved", "delivered")),
            or_(Order.points_awarded == None, Order.points_awarded == 0),
        ).all()
        earned = 0
        for o in pending:
            pts = _order_points_total(o)
            o.points_awarded = pts if pts > 0 else -1
            earned += pts
        if pending:
            if earned > 0:
                user_row.points = int(user_row.points or 0) + earned
            db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
    return int(user_row.points or 0)


@app.route("/store/points/me")
def store_points_me():
    """Saldo de puntos del usuario con sesión (acredita pendientes al consultar).

    Si la sesión no trae user_id (ej. admin o afiliado), se resuelve por correo.
    """
    user_row = _current_points_user_row()
    if not user_row:
        return jsonify({"ok": True, "logged_in": False, "points": 0})
    pts = _sync_user_points(user_row)
    return jsonify({"ok": True, "logged_in": True, "points": pts})


@app.route("/store/ruleta/config")
def store_ruleta_config():
    """Config pública de la ruleta del juego indicado (?gid=)."""
    cfg = _ruleta_config_for_game(request.args.get("gid"))
    prizes = _ruleta_prizes_payload(cfg) if cfg["enabled"] else []
    game = StorePackage.query.get(cfg["gid"]) if cfg["gid"] else None
    return jsonify({
        "ok": True,
        "gid": cfg["gid"],
        "game": (game.name if game else ""),
        "enabled": bool(cfg["enabled"] and prizes),
        "cost_points": cfg["cost_points"],
        "prizes": prizes,
        "requires_zone": any(p.get("requires_zone") for p in prizes),
    })


@app.route("/store/ruleta/spin", methods=["POST"])
def store_ruleta_spin():
    """Gira la ruleta: descuenta puntos y, si gana, entrega el premio como una orden."""
    import random as _random
    data = request.get_json(silent=True) or {}
    cfg = _ruleta_config_for_game(data.get("gid"))
    prizes = _ruleta_prizes_payload(cfg)
    if not cfg["enabled"] or not prizes:
        return jsonify({"ok": False, "error": "La ruleta está desactivada para este juego"}), 403

    player_id = (data.get("player_id") or "").strip()
    zone_id = (data.get("zone_id") or "").strip()
    if not player_id:
        return jsonify({"ok": False, "error": "Escribe tu ID de jugador"}), 400
    if len(player_id) > 120:
        return jsonify({"ok": False, "error": "Ese ID no es válido"}), 400
    if zone_id and not zone_id.isdigit():
        return jsonify({"ok": False, "error": "La Zona ID debe ser numérica"}), 400
    if any(p.get("requires_zone") for p in prizes) and not zone_id:
        return jsonify({"ok": False, "error": "La Zona ID es requerida para participar"}), 400
    # Verificar antes de cobrar los puntos: el premio se entrega a este ID.
    _ver_estado, _ver_nick = _server_verify_player(cfg.get("gid"), player_id, zone_id)
    _ver_error = _verified_player_error(_ver_estado)
    if _ver_error:
        return _ver_error


    # Misma lista negra que el checkout público
    try:
        blk = BlockedCustomer.query.filter(
            db.func.lower(BlockedCustomer.customer_id) == player_id.lower(),
            BlockedCustomer.active == True,
        ).first()
        if blk:
            return jsonify({"ok": False, "error": "Este ID de jugador está bloqueado. Contacta soporte"}), 403
    except Exception:
        pass

    user_row = _current_points_user_row()
    if not user_row:
        return jsonify({"ok": False, "error": "Inicia sesión para usar la ruleta"}), 401
    _sync_user_points(user_row)

    cost = int(cfg["cost_points"] or 0)
    if cost > 0:
        # Descuento atómico: solo si el saldo alcanza (evita doble gasto en dos pestañas)
        updated = User.query.filter(User.id == user_row.id, User.points >= cost).update(
            {User.points: User.points - cost}, synchronize_session=False
        )
        if not updated:
            db.session.rollback()
            faltan = max(cost - int(user_row.points or 0), 0)
            return jsonify({"ok": False, "error": f"Te faltan {faltan} puntos para girar"}), 400
        db.session.commit()
        db.session.refresh(user_row)

    # Gana 1 de cada N giros (contador por juego, editable en el admin)
    n_spins = int(cfg["spins_to_win"] or 1)
    counter_key = f"ruleta_g{cfg['gid']}_spin_counter"
    try:
        spin_count = int(get_config_value(counter_key, "0") or 0) + 1
    except Exception:
        spin_count = 1
    won = spin_count >= n_spins
    try:
        set_config_values({counter_key: "0" if won else str(spin_count)})
    except Exception:
        pass

    # Si gana, el premio sale al azar entre los configurados
    prize = _random.choice(prizes) if won else None
    spin = RouletteSpin(
        user_id=user_row.id,
        points_spent=cost,
        won=won,
        prize_item_id=(prize.get("item_id") if prize else None),
        prize_title=(prize.get("title") if prize else "") or "",
        customer_id=player_id,
        customer_zone=zone_id,
    )
    db.session.add(spin)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()

    order = None
    message = "Esta vez no hubo premio. ¡Sigue acumulando puntos!"
    if won:
        item = GamePackageItem.query.get(int(prize["item_id"]))
        try:
            order = Order(
                status="pending",
                store_package_id=int(item.store_package_id),
                item_id=int(item.id),
                customer_name=(user_row.name or "").strip()[:200],
                customer_id=player_id,
                customer_zone=zone_id,
                name="Premio de la ruleta",
                email=(user_row.email or ""),
                method="ruleta",
                currency="USD",
                amount=0.0,
                price=0.0,
                reference=f"RULETA-{uuid.uuid4().hex[:10].upper()}",
                active=True,
                user_id=user_row.id,
                points_awarded=-1,  # premio gratis: no acumula puntos
            )
            db.session.add(order)
            db.session.commit()
            spin.order_id = order.id
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            print(f"[Ruleta] No se pudo crear la orden del premio: {exc}")
            order = None

        # Misma vía que el canje de regalos: si el ítem tiene recarga automática
        # mapeada sale sola; si no, la orden queda para que el admin la entregue.
        entregado = False
        if order is not None:
            try:
                _try_transition_order_to_approved(order)
                result = _dispatch_order_auto_recharges(order)
                summary = (result or {}).get("summary") or {}
                total_units = int(summary.get("total_units") or 0)
                entregado = total_units > 0 and int(summary.get("completed_units") or 0) >= total_units
            except Exception as exc:
                print(f"[Ruleta] Error entregando el premio: {exc}")
        if entregado:
            message = f"¡Ganaste {prize['title']}! Tu recarga ya fue enviada."
        else:
            message = f"¡Ganaste {prize['title']}! Estamos procesando tu premio."

    return jsonify({
        "ok": True,
        "won": bool(won),
        "message": message,
        "order_id": int(order.id) if order else 0,
        "points": int(user_row.points or 0),
        "prize": prize if won else None,
    })


# ==============================
# Sorteo diario
# ==============================
# Registro gratis con el ID de jugador (verificado en el servidor, 1 registro
# por ID en cada sorteo). A la hora fija (VET) un hilo en segundo plano elige
# los ganadores al azar y entrega el premio como una orden: recarga automática
# si el ítem está mapeado, manual desde el admin si no (igual que la ruleta).
# Los registros hechos después de la hora del sorteo entran al del día siguiente.

SORTEO_DEFAULT_HOUR = 20
SORTEO_MAX_WINNERS = 10
SORTEO_MAX_REGS_PER_IP = 5
_SORTEO_MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


class SorteoEntry(db.Model):
    """Un ID registrado en el sorteo de un día (draw_key = 'YYYY-MM-DD' en VET)."""
    __tablename__ = "sorteo_entries"
    id = db.Column(db.Integer, primary_key=True)
    draw_key = db.Column(db.String(10), nullable=False, index=True)
    player_id = db.Column(db.String(120), nullable=False)
    zone_id = db.Column(db.String(120), default="")
    nickname = db.Column(db.String(200), default="")
    ip = db.Column(db.String(64), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("draw_key", "player_id", name="uq_sorteo_entry_draw_player"),
    )


class SorteoDraw(db.Model):
    """Resultado de un sorteo. draw_key único: dos workers no pueden sortear el mismo día."""
    __tablename__ = "sorteo_draws"
    id = db.Column(db.Integer, primary_key=True)
    draw_key = db.Column(db.String(10), nullable=False, unique=True)
    status = db.Column(db.String(20), default="running")  # running | done | empty
    store_package_id = db.Column(db.Integer, nullable=True)
    prize_item_id = db.Column(db.Integer, nullable=True)
    prize_title = db.Column(db.String(250), default="")
    participants = db.Column(db.Integer, default=0)
    # [{"pos", "player_id", "zone_id", "nickname", "order_id", "delivered"}]
    winners_json = db.Column(db.Text, default="")
    drawn_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def _sorteo_config() -> dict:
    def _int(key, default):
        try:
            return int(float(get_config_value(key, str(default)) or default))
        except Exception:
            return default
    return {
        "enabled": get_config_value("sorteo_enabled", "0") == "1",
        "gid": max(_int("sorteo_gid", 0), 0),
        "prize_item_id": max(_int("sorteo_prize_item_id", 0), 0),
        "winners": min(max(_int("sorteo_winners", 3), 1), SORTEO_MAX_WINNERS),
        "hour": min(max(_int("sorteo_hour", SORTEO_DEFAULT_HOUR), 0), 23),
    }


def _sorteo_prize(cfg) -> dict:
    """Premio configurado (payload de la ruleta) o {} si no hay o ya no está activo."""
    if not cfg.get("prize_item_id"):
        return {}
    item = GamePackageItem.query.get(int(cfg["prize_item_id"]))
    if not item or int(item.store_package_id or 0) != int(cfg.get("gid") or 0):
        return {}
    return _ruleta_prize_item_payload(item)


def _sorteo_key_date(key: str):
    return datetime.strptime(key, "%Y-%m-%d").date()


def _sorteo_due_at(key: str, hour: int) -> datetime:
    d = _sorteo_key_date(key)
    return datetime(d.year, d.month, d.day, hour, tzinfo=VE_TIMEZONE)


def _sorteo_current_key(hour: int) -> str:
    """Sorteo al que entra un registro hecho ahora: hoy, o mañana si ya pasó la hora."""
    now_ve = datetime.now(VE_TIMEZONE)
    day = now_ve.date()
    if now_ve.hour >= hour:
        day += timedelta(days=1)
    return day.isoformat()


def _sorteo_key_label(key: str, with_year: bool = False) -> str:
    d = _sorteo_key_date(key)
    label = f"{d.day} {_SORTEO_MESES[d.month - 1]}"
    return f"{label} {d.year}" if with_year else label


def _sorteo_hour_label(hour: int) -> str:
    return f"{hour % 12 or 12}:00 {'AM' if hour < 12 else 'PM'}"


def _sorteo_mask_id(player_id: str) -> str:
    pid = str(player_id or "")
    if len(pid) <= 4:
        return pid[:1] + "•" * max(len(pid) - 1, 0)
    return pid[:3] + "•" * (len(pid) - 5) + pid[-2:]


def _sorteo_public_name(entry_nick: str, player_id: str) -> str:
    return (entry_nick or "").strip() or f"Jugador {_sorteo_mask_id(player_id)}"


def _sorteo_draw_winners(draw) -> list:
    try:
        rows = json.loads(draw.winners_json or "[]")
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def _sorteo_deliver(entry, item, draw_key: str):
    """Crea la orden del premio para un ganador y la despacha. Devuelve (order_id, entregado)."""
    try:
        order = Order(
            status="pending",
            store_package_id=int(item.store_package_id),
            item_id=int(item.id),
            customer_name=(entry.nickname or "").strip()[:200],
            customer_id=entry.player_id,
            customer_zone=entry.zone_id or "",
            name=f"Sorteo diario {draw_key}",
            method="sorteo",
            currency="USD",
            amount=0.0,
            price=0.0,
            reference=f"SORTEO-{uuid.uuid4().hex[:10].upper()}",
            active=True,
            points_awarded=-1,  # premio gratis: no acumula puntos
        )
        db.session.add(order)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        print(f"[Sorteo] No se pudo crear la orden de {entry.player_id}: {exc}")
        return 0, False

    entregado = False
    try:
        _try_transition_order_to_approved(order)
        result = _dispatch_order_auto_recharges(order)
        summary = (result or {}).get("summary") or {}
        total_units = int(summary.get("total_units") or 0)
        entregado = total_units > 0 and int(summary.get("completed_units") or 0) >= total_units
    except Exception as exc:
        print(f"[Sorteo] Error entregando el premio de la orden #{order.id}: {exc}")
    return int(order.id), entregado


def _sorteo_run_draw(draw_key: str, *, force: bool = False) -> bool:
    """Sortea `draw_key` una sola vez. force=True lo corre antes de la hora (admin)."""
    cfg = _sorteo_config()
    prize = _sorteo_prize(cfg)
    if not prize:
        return False
    if not force:
        if not cfg["enabled"]:
            return False
        if datetime.now(VE_TIMEZONE) < _sorteo_due_at(draw_key, cfg["hour"]) + timedelta(seconds=5):
            return False
    if SorteoDraw.query.filter_by(draw_key=draw_key).first():
        return False

    # La fila se reserva primero: si otro worker ya la creó, el UNIQUE lo frena aquí.
    draw = SorteoDraw(
        draw_key=draw_key,
        status="running",
        store_package_id=cfg["gid"],
        prize_item_id=int(prize["item_id"]),
        prize_title=(prize.get("title") or "")[:250],
    )
    db.session.add(draw)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False

    entries = SorteoEntry.query.filter_by(draw_key=draw_key).all()
    try:
        blocked = {
            (b.customer_id or "").strip().lower()
            for b in BlockedCustomer.query.filter(BlockedCustomer.active == True).all()
        }
    except Exception:
        blocked = set()
    pool = [e for e in entries if (e.player_id or "").strip().lower() not in blocked]
    elegidos = secrets.SystemRandom().sample(pool, min(cfg["winners"], len(pool)))

    item = GamePackageItem.query.get(int(prize["item_id"]))
    winners = []
    for pos, entry in enumerate(elegidos, start=1):
        order_id, entregado = _sorteo_deliver(entry, item, draw_key)
        winners.append({
            "pos": pos,
            "player_id": entry.player_id,
            "zone_id": entry.zone_id or "",
            "nickname": entry.nickname or "",
            "order_id": order_id,
            "delivered": bool(entregado),
        })
        # Guardar al avanzar: si el proceso muere a mitad, lo ya entregado queda anotado.
        draw.winners_json = json.dumps(winners, ensure_ascii=False)
        db.session.commit()

    draw.participants = len(entries)
    draw.winners_json = json.dumps(winners, ensure_ascii=False)
    draw.status = "done" if winners else "empty"
    draw.drawn_at = datetime.utcnow()
    db.session.commit()
    print(f"[Sorteo] {draw_key}: {len(winners)} ganadores de {len(entries)} participantes")
    return True


def _sorteo_run_due_draws() -> None:
    cfg = _sorteo_config()
    if not cfg["enabled"]:
        return
    # Solo días recientes: si el sorteo estuvo apagado, no se sortean días viejos al reactivarlo.
    since = (datetime.now(VE_TIMEZONE).date() - timedelta(days=2)).isoformat()
    done = {k for (k,) in db.session.query(SorteoDraw.draw_key).filter(SorteoDraw.draw_key >= since).all()}
    keys = {k for (k,) in db.session.query(SorteoEntry.draw_key).filter(SorteoEntry.draw_key >= since).distinct().all()}
    for key in sorted(keys - done):
        if datetime.now(VE_TIMEZONE) >= _sorteo_due_at(key, cfg["hour"]):
            _sorteo_run_draw(key)


_LOCK_SORTEO_DRAW = 911006


def _sorteo_draw_loop():
    """Background thread: corre el sorteo del día apenas llega la hora."""
    import time as _t
    _t.sleep(45)  # Wait for app startup
    while not _acquire_singleton_lock(_LOCK_SORTEO_DRAW):
        _t.sleep(30)
    while True:
        try:
            with app.app_context():
                _sorteo_run_due_draws()
        except Exception as exc:
            print(f"[Sorteo] Thread error: {exc}")
        _t.sleep(15)


_sorteo_thread = threading.Thread(target=_sorteo_draw_loop, daemon=True)
_sorteo_thread.start()


def _sorteo_public_draw(draw, *, with_pool: bool = False) -> dict:
    out = {
        "key": draw.draw_key,
        "label": _sorteo_key_label(draw.draw_key, with_year=True),
        "status": draw.status,
        "participants": int(draw.participants or 0),
        "prize": draw.prize_title or "",
        "drawn_ms": int(draw.drawn_at.replace(tzinfo=timezone.utc).timestamp() * 1000) if draw.drawn_at else 0,
        "winners": [
            {
                "pos": int(w.get("pos") or 0),
                "nickname": _sorteo_public_name(w.get("nickname"), w.get("player_id")),
                "id_mask": _sorteo_mask_id(w.get("player_id")),
                "delivered": bool(w.get("delivered")),
            }
            for w in _sorteo_draw_winners(draw)
        ],
    }
    if with_pool:
        rows = (
            SorteoEntry.query.filter_by(draw_key=draw.draw_key)
            .order_by(SorteoEntry.id.desc()).limit(60).all()
        )
        out["pool"] = [_sorteo_public_name(e.nickname, e.player_id) for e in rows]
    return out


@app.route("/store/sorteo/state")
def store_sorteo_state():
    """Estado público del sorteo: premio, cuenta regresiva, participantes y últimos resultados."""
    cfg = _sorteo_config()
    prize = _sorteo_prize(cfg)
    if not cfg["enabled"] or not prize:
        return jsonify({"ok": True, "enabled": False})

    key = _sorteo_current_key(cfg["hour"])
    rows = (
        SorteoEntry.query.filter_by(draw_key=key)
        .order_by(SorteoEntry.id.desc()).limit(60).all()
    )
    draws = (
        SorteoDraw.query.filter(SorteoDraw.status.in_(("done", "empty")))
        .order_by(SorteoDraw.draw_key.desc()).limit(7).all()
    )
    game = StorePackage.query.get(cfg["gid"])
    return jsonify({
        "ok": True,
        "enabled": True,
        "game": game.name if game else "",
        "prize": prize,
        "requires_zone": bool(_package_effective_requires_zone(cfg["gid"])),
        "winners_count": cfg["winners"],
        "hour_label": _sorteo_hour_label(cfg["hour"]),
        "draw_key": key,
        "draw_label": _sorteo_key_label(key),
        "target_ms": int(_sorteo_due_at(key, cfg["hour"]).timestamp() * 1000),
        "server_ms": int(time.time() * 1000),
        "participants": SorteoEntry.query.filter_by(draw_key=key).count(),
        "names": [_sorteo_public_name(e.nickname, e.player_id) for e in rows],
        "drawing": SorteoDraw.query.filter_by(status="running").count() > 0,
        "draws": [_sorteo_public_draw(d, with_pool=(i == 0)) for i, d in enumerate(draws)],
    })


@app.route("/store/sorteo/register", methods=["POST"])
def store_sorteo_register():
    """Registra un ID verificado en el sorteo en curso (uno por ID y por sorteo)."""
    cfg = _sorteo_config()
    if not cfg["enabled"] or not _sorteo_prize(cfg):
        return jsonify({"ok": False, "error": "El sorteo no está disponible por ahora."}), 403

    ip = _gift_client_ip()
    if _gift_is_rate_limited(ip):
        return jsonify({"ok": False, "error": GIFT_RATE_LIMIT_MESSAGE}), 429

    data = request.get_json(silent=True) or request.form
    player_id = (data.get("player_id") or "").strip()
    zone_id = (data.get("zone_id") or "").strip()
    if not player_id:
        return jsonify({"ok": False, "error": "Escribe tu ID para participar."}), 400
    if len(player_id) > 120 or not player_id.isdigit():
        return jsonify({"ok": False, "error": "Ese ID no es válido."}), 400
    if zone_id and not zone_id.isdigit():
        return jsonify({"ok": False, "error": "La Zona ID debe ser numérica."}), 400
    if _package_effective_requires_zone(cfg["gid"]) and not zone_id:
        return jsonify({"ok": False, "error": "La Zona ID es requerida para participar."}), 400

    key = _sorteo_current_key(cfg["hour"])
    label = _sorteo_key_label(key)
    if SorteoDraw.query.filter_by(draw_key=key).first():
        return jsonify({"ok": False, "error": "El sorteo de hoy ya se realizó. Vuelve a registrarte después de las " + _sorteo_hour_label(cfg["hour"]) + "."}), 409
    if SorteoEntry.query.filter_by(draw_key=key, player_id=player_id).first():
        return jsonify({"ok": False, "error": f"Este ID ya está registrado en el sorteo del {label}. Solo se permite 1 registro por sorteo."}), 409
    # Un ID que sigue dentro de un sorteo sin resultado (ej. son las 8:00 PM y aún se
    # está sorteando) espera a que termine antes de entrar al del día siguiente.
    pendientes = (
        SorteoEntry.query.filter(SorteoEntry.player_id == player_id, SorteoEntry.draw_key < key)
        .order_by(SorteoEntry.draw_key.desc()).limit(3).all()
    )
    for prev in pendientes:
        prev_draw = SorteoDraw.query.filter_by(draw_key=prev.draw_key).first()
        # Si nunca se sorteó (sorteo apagado), deja de bloquear 2 h después de su hora.
        stale = datetime.now(VE_TIMEZONE) > _sorteo_due_at(prev.draw_key, cfg["hour"]) + timedelta(hours=2)
        if (not prev_draw or prev_draw.status == "running") and not stale:
            return jsonify({"ok": False, "error": f"Este ID ya está en el sorteo del {_sorteo_key_label(prev.draw_key)}. Podrás registrarte para el siguiente cuando ese sorteo finalice."}), 409
    if SorteoEntry.query.filter_by(draw_key=key, ip=ip).count() >= SORTEO_MAX_REGS_PER_IP:
        return jsonify({"ok": False, "error": "Ya se registraron varios IDs desde esta conexión para este sorteo."}), 429

    try:
        blk = BlockedCustomer.query.filter(
            db.func.lower(BlockedCustomer.customer_id) == player_id.lower(),
            BlockedCustomer.active == True,
        ).first()
        if blk:
            return jsonify({"ok": False, "error": "Este ID de jugador está bloqueado. Contacta soporte"}), 403
    except Exception:
        pass

    # El premio se recarga a este ID: se verifica igual que en el checkout.
    estado, nick = _server_verify_player(cfg["gid"], player_id, zone_id)
    ver_error = _verified_player_error(estado)
    if ver_error:
        if estado == "not_found":
            _gift_register_failed_attempt(ip)
        return ver_error

    entry = SorteoEntry(
        draw_key=key,
        player_id=player_id,
        zone_id=zone_id,
        nickname=(nick or "").strip()[:200],
        ip=ip[:64],
    )
    db.session.add(entry)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": f"Este ID ya está registrado en el sorteo del {label}."}), 409

    nombre = _sorteo_public_name(entry.nickname, player_id)
    return jsonify({
        "ok": True,
        "draw_key": key,
        "nickname": nombre,
        "participants": SorteoEntry.query.filter_by(draw_key=key).count(),
        "message": f"ID verificado: {nombre}. Ya estás dentro del sorteo del {label} a las {_sorteo_hour_label(cfg['hour'])}. ¡Suerte!",
    })


@app.route("/admin/config/sorteo", methods=["GET"])
def admin_config_sorteo_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    cfg = _sorteo_config()
    key = _sorteo_current_key(cfg["hour"])
    return jsonify({
        "ok": True,
        **cfg,
        "prize": _sorteo_prize(cfg),
        "draw_key": key,
        "draw_label": _sorteo_key_label(key, with_year=True) + ", " + _sorteo_hour_label(cfg["hour"]) + " VET",
        "participants": SorteoEntry.query.filter_by(draw_key=key).count(),
    })


@app.route("/admin/config/sorteo", methods=["POST"])
def admin_config_sorteo_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}

    def _int(v, default=0):
        try:
            return int(float(v))
        except Exception:
            return default

    gid = _int(data.get("gid"))
    item_id = _int(data.get("prize_item_id"))
    winners = min(max(_int(data.get("winners"), 3), 1), SORTEO_MAX_WINNERS)
    hour = min(max(_int(data.get("hour"), SORTEO_DEFAULT_HOUR), 0), 23)
    enabled = bool(data.get("enabled"))

    if gid and not StorePackage.query.get(gid):
        return jsonify({"ok": False, "error": "Ese juego no existe"}), 400
    if item_id:
        item = GamePackageItem.query.get(item_id)
        if not item or int(item.store_package_id or 0) != gid:
            return jsonify({"ok": False, "error": "El premio tiene que ser un paquete del mismo juego del sorteo"}), 400
    if enabled and not (gid and item_id):
        return jsonify({"ok": False, "error": "Elige el juego y el premio antes de activar el sorteo"}), 400

    try:
        set_config_values({
            "sorteo_enabled": "1" if enabled else "0",
            "sorteo_gid": str(gid),
            "sorteo_prize_item_id": str(item_id),
            "sorteo_winners": str(winners),
            "sorteo_hour": str(hour),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar el sorteo: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/sorteo/data", methods=["GET"])
def admin_sorteo_data():
    """Participantes del sorteo en curso y últimos resultados (con IDs completos y órdenes)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    cfg = _sorteo_config()
    key = _sorteo_current_key(cfg["hour"])
    entries = (
        SorteoEntry.query.filter_by(draw_key=key)
        .order_by(SorteoEntry.id.desc()).limit(300).all()
    )
    draws = SorteoDraw.query.order_by(SorteoDraw.draw_key.desc()).limit(30).all()
    return jsonify({
        "ok": True,
        "draw_key": key,
        "entries": [
            {
                "player_id": e.player_id,
                "zone_id": e.zone_id or "",
                "nickname": e.nickname or "",
                "date": _gift_fmt_ve(e.created_at),
            }
            for e in entries
        ],
        "draws": [
            {
                "key": d.draw_key,
                "label": _sorteo_key_label(d.draw_key, with_year=True),
                "status": d.status,
                "participants": int(d.participants or 0),
                "prize": d.prize_title or "",
                "drawn_at": _gift_fmt_ve(d.drawn_at) if d.drawn_at else "",
                "winners": _sorteo_draw_winners(d),
            }
            for d in draws
        ],
    })


@app.route("/admin/sorteo/draw-now", methods=["POST"])
def admin_sorteo_draw_now():
    """Sortea ya el sorteo en curso (cierra el registro de ese día)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    cfg = _sorteo_config()
    if not _sorteo_prize(cfg):
        return jsonify({"ok": False, "error": "Configura el juego y el premio primero"}), 400
    key = _sorteo_current_key(cfg["hour"])
    if SorteoDraw.query.filter_by(draw_key=key).first():
        return jsonify({"ok": False, "error": "Ese sorteo ya se realizó"}), 409
    if not SorteoEntry.query.filter_by(draw_key=key).count():
        return jsonify({"ok": False, "error": "Todavía no hay participantes"}), 400

    # Entregar las recargas puede tardar: se corre aparte y el admin refresca la lista.
    def _runner():
        try:
            with app.app_context():
                _sorteo_run_draw(key, force=True)
        except Exception as exc:
            print(f"[Sorteo] Error en sorteo manual {key}: {exc}")

    threading.Thread(target=_runner, daemon=True, name=f"sorteo-{key}").start()
    return jsonify({"ok": True, "draw_key": key})


# --- Rutas de administración ---

@app.route("/admin/gift-codes", methods=["GET"])
def admin_gift_codes_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    batch_filter = (request.args.get("batch") or "").strip()
    status_filter = (request.args.get("status") or "").strip()
    package_id = (request.args.get("store_package_id") or "").strip()

    query = GiftCode.query
    if batch_filter:
        query = query.filter(GiftCode.batch == batch_filter)
    if status_filter == "used":
        query = query.filter(GiftCode.is_used == True)
    elif status_filter == "available":
        query = query.filter(GiftCode.is_used == False, GiftCode.active == True)
    elif status_filter == "disabled":
        query = query.filter(GiftCode.active == False)
    if package_id.isdigit():
        query = query.filter(GiftCode.store_package_id == int(package_id))

    codes = query.order_by(GiftCode.created_at.desc(), GiftCode.id.desc()).limit(500).all()

    total = GiftCode.query.count()
    usados = GiftCode.query.filter(GiftCode.is_used == True).count()
    disponibles = GiftCode.query.filter(GiftCode.is_used == False, GiftCode.active == True).count()

    lotes = sorted({
        (row[0] or "").strip()
        for row in db.session.query(GiftCode.batch).distinct().all()
        if (row[0] or "").strip()
    })

    # Cada juego con sus ítems: el ítem ES la recarga que va a entregar el
    # código, así que se elige juego y después monto.
    games = {}
    for item, pkg in _gift_eligible_item_query().order_by(
        StorePackage.sort_order.asc(), StorePackage.name.asc(), GamePackageItem.price.asc()
    ).all():
        entry = games.setdefault(pkg.id, {"id": pkg.id, "name": pkg.name, "items": []})
        entry["items"].append({"id": item.id, "title": item.title, "price": float(item.price or 0.0)})

    ahora = datetime.utcnow()
    return jsonify({
        "ok": True,
        "enabled": _gift_redeem_enabled(),
        "stats": {"total": total, "used": usados, "available": disponibles},
        "batches": lotes,
        "games": list(games.values()),
        "codes": [
            {
                "id": g.id,
                "code": _gift_format_code(g.code),
                "prize": g.prize_title or "",
                "batch": g.batch or "",
                "source": g.source or "",
                "active": bool(g.active),
                "is_used": bool(g.is_used),
                "delivered": bool(g.delivered),
                "expired": bool(g.expires_at and g.expires_at < ahora),
                "expires_at": _gift_fmt_ve(g.expires_at),
                "used_at": _gift_fmt_ve(g.used_at),
                "used_player_id": g.used_player_id or "",
                "used_zone_id": g.used_zone_id or "",
                "used_nickname": g.used_nickname or "",
                "order_id": int(g.order_id or 0),
                "created_at": _gift_fmt_ve(g.created_at),
            }
            for g in codes
        ],
    })


@app.route("/admin/gift-codes/generate", methods=["POST"])
def admin_gift_codes_generate():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    data = request.get_json(silent=True) or {}
    try:
        expires_at = _gift_expiry_from_date(data.get("expires_at"))
    except ValueError:
        return jsonify({"ok": False, "error": "La fecha de vencimiento no es válida."}), 400

    try:
        creados = _gift_create_batch(
            data.get("item_id"),
            data.get("quantity"),
            batch=data.get("batch") or "",
            source=data.get("source") or "",
            expires_at=expires_at,
        )
    except (ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        db.session.rollback()
        return jsonify({"ok": False, "error": f"No se pudieron generar los códigos: {exc}"}), 500

    return jsonify({
        "ok": True,
        "created": len(creados),
        "prize": creados[0].prize_title if creados else "",
        "codes": [_gift_format_code(g.code) for g in creados],
    })


@app.route("/admin/gift-codes/export", methods=["GET"])
def admin_gift_codes_export():
    """Descarga los códigos sin usar como texto plano, listos para repartir."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    batch_filter = (request.args.get("batch") or "").strip()
    query = GiftCode.query.filter(GiftCode.is_used == False, GiftCode.active == True)
    if batch_filter:
        query = query.filter(GiftCode.batch == batch_filter)
    codes = query.order_by(GiftCode.created_at.asc()).all()

    cuerpo = "\n".join(_gift_format_code(g.code) for g in codes)
    nombre = "codigos-{}.txt".format((batch_filter or "todos").replace(" ", "-"))
    return Response(
        cuerpo,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="{}"'.format(nombre)},
    )


@app.route("/admin/gift-codes/<int:code_id>/toggle", methods=["POST"])
def admin_gift_codes_toggle(code_id: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    gift = GiftCode.query.get(code_id)
    if not gift:
        return jsonify({"ok": False, "error": "Ese código no existe"}), 404
    if gift.is_used:
        return jsonify({"ok": False, "error": "Ese código ya fue canjeado, no se puede activar ni desactivar"}), 409

    gift.active = not bool(gift.active)
    db.session.commit()
    return jsonify({"ok": True, "id": gift.id, "active": bool(gift.active)})


@app.route("/admin/gift-codes/<int:code_id>/verify-nick", methods=["POST"])
def admin_gift_codes_verify_nick(code_id: int):
    """Busca el nombre del jugador que canjeó este código.

    Se hace aquí y no en el canje a propósito: el scraper puede tardar varios
    segundos y no tiene por qué frenar al usuario, que ya escribió su ID. El
    juego sale del propio código (store_package_id), así que cada uno se
    consulta con el scraper que le toca — Free Fire, Blood Strike, Mobile
    Legends o la conexión Smile.One que esté configurada.
    """
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    gift = GiftCode.query.get(code_id)
    if not gift:
        return jsonify({"ok": False, "error": "Ese código no existe"}), 404
    if not gift.is_used or not (gift.used_player_id or "").strip():
        return jsonify({"ok": False, "error": "Ese código todavía no se canjeó"}), 409

    payload, status = _resolve_player_nick(
        gift.store_package_id, gift.used_player_id, gift.used_zone_id or ""
    )
    if not payload.get("ok"):
        return jsonify({
            "ok": False,
            "id": gift.id,
            "error": payload.get("error") or "No se pudo verificar el ID",
        }), status if status in (403, 404, 422, 502) else 502

    nick = str(payload.get("nick") or "").strip()[:200]
    if nick and nick != (gift.used_nickname or ""):
        gift.used_nickname = nick
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
    return jsonify({"ok": True, "id": gift.id, "nick": nick})


@app.route("/admin/gift-codes/batch-disable", methods=["POST"])
def admin_gift_codes_batch_disable():
    """Apaga un lote completo, para cuando un video se filtra o se cancela una
    campaña. Solo toca los que nadie canjeó todavía."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    data = request.get_json(silent=True) or {}
    batch = (data.get("batch") or "").strip()
    if not batch:
        return jsonify({"ok": False, "error": "Elige un lote"}), 400

    afectados = GiftCode.query.filter(
        GiftCode.batch == batch,
        GiftCode.is_used == False,
    ).update({"active": False}, synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True, "disabled": int(afectados or 0), "batch": batch})


@app.route("/admin/gift-codes/toggle-enabled", methods=["POST"])
def admin_gift_codes_toggle_enabled():
    """Enciende o apaga el botón flotante de canje en la portada."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    set_config_value(GIFT_ENABLED_KEY, "true" if enabled else "false")
    return jsonify({"ok": True, "enabled": enabled})


def _ensure_gift_codes_table_ready():
    try:
        from sqlalchemy import text

        db.session.execute(text("SELECT 1 FROM gift_codes LIMIT 1"))
    except Exception:
        try:
            db.session.rollback()
            db.create_all()
        except Exception:
            pass


def _ensure_minigame_tables_ready():
    try:
        from sqlalchemy import text

        db.session.execute(text("SELECT 1 FROM minigame_prize_configs LIMIT 1"))
        db.session.execute(text("SELECT 1 FROM minigame_winners LIMIT 1"))
    except Exception:
        try:
            db.create_all()
        except Exception:
            pass

# Initialize
with app.app_context():
    # Varios workers de gunicorn arrancan a la vez: si dos intentan crear la misma
    # tabla nueva, el perdedor recibe UniqueViolation. No debe tumbar el worker —
    # la tabla ya existe, creada por el otro.
    try:
        db.create_all()
    except Exception as _exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"[init] create_all: {_exc}")
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    # Ensure legacy DB gets the new 'category' column (SQLite runtime migration)
    try:
        from sqlalchemy import text
        _is_pg = db.engine.dialect.name == "postgresql"

        def _get_table_cols(table):
            """Return set of column names for *table*, works on both SQLite and PostgreSQL."""
            if _is_pg:
                rows = db.session.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
                    {"t": table},
                ).fetchall()
                return {row[0] for row in rows}
            else:
                rows = db.session.execute(text(f"PRAGMA table_info({table})")).fetchall()
                return {row[1] for row in rows}

        cols = _get_table_cols("store_packages")
        if "category" not in cols:
            db.session.execute(text("ALTER TABLE store_packages ADD COLUMN category TEXT DEFAULT 'mobile'"))
            db.session.commit()
        if "description" not in cols:
            db.session.execute(text("ALTER TABLE store_packages ADD COLUMN description TEXT DEFAULT ''"))
            db.session.commit()
        # new: independent special_description used by 'Leer' for special items
        if "special_description" not in cols:
            db.session.execute(text("ALTER TABLE store_packages ADD COLUMN special_description TEXT DEFAULT ''"))
            db.session.commit()
        if "requires_zone_id" not in cols:
            db.session.execute(text("ALTER TABLE store_packages ADD COLUMN requires_zone_id INTEGER DEFAULT 0"))
            db.session.commit()
        if "sort_order" not in cols:
            db.session.execute(text("ALTER TABLE store_packages ADD COLUMN sort_order INTEGER DEFAULT 0"))
            db.session.commit()
        # Orders table migration: add missing columns if an older schema exists
        order_cols = _get_table_cols("orders")
        def add_order_col(name, ddl):
            if name not in order_cols:
                db.session.execute(text(f"ALTER TABLE orders ADD COLUMN {ddl}"))
        if order_cols:  # table exists
            add_order_col('customer_name', "customer_name TEXT DEFAULT ''")
            add_order_col('created_at', "created_at TEXT")
            add_order_col('status', "status TEXT DEFAULT 'pending'")
            add_order_col('store_package_id', "store_package_id INTEGER")
            add_order_col('item_id', "item_id INTEGER")
            add_order_col('customer_id', "customer_id TEXT DEFAULT ''")
            add_order_col('customer_zone', "customer_zone TEXT DEFAULT ''")
            add_order_col('name', "name TEXT DEFAULT ''")
            add_order_col('email', "email TEXT DEFAULT ''")
            add_order_col('phone', "phone TEXT DEFAULT ''")
            add_order_col('method', "method TEXT DEFAULT ''")
            add_order_col('currency', "currency TEXT DEFAULT 'USD'")
            add_order_col('amount', "amount REAL DEFAULT 0")
            add_order_col('reference', "reference TEXT DEFAULT ''")
            add_order_col('capture_reference', "capture_reference TEXT DEFAULT ''")
            # Optional columns used in model defaults
            add_order_col('price', "price REAL DEFAULT 0")
            add_order_col('active', "active INTEGER DEFAULT 1")
            add_order_col('delivery_code', "delivery_code TEXT DEFAULT ''")
            add_order_col('delivery_codes_json', "delivery_codes_json TEXT DEFAULT ''")
            add_order_col('special_code', "special_code TEXT DEFAULT ''")
            add_order_col('idempotency_key', "idempotency_key TEXT")
            add_order_col('special_user_id', "special_user_id INTEGER")
            add_order_col('items_json', "items_json TEXT DEFAULT ''")
            add_order_col('automation_json', "automation_json TEXT DEFAULT ''")
            add_order_col('payment_capture', "payment_capture TEXT DEFAULT ''")
            add_order_col('payer_dni_type', "payer_dni_type TEXT DEFAULT ''")
            add_order_col('payer_dni_number', "payer_dni_number TEXT DEFAULT ''")
            add_order_col('payer_bank_origin', "payer_bank_origin TEXT DEFAULT ''")
            add_order_col('payer_phone', "payer_phone TEXT DEFAULT ''")
            add_order_col('payer_payment_date', "payer_payment_date TEXT DEFAULT ''")
            add_order_col('payer_movement_type', "payer_movement_type TEXT DEFAULT ''")
            add_order_col('user_id', "user_id INTEGER")
            add_order_col('credit_user_id', "credit_user_id INTEGER")
            add_order_col('credit_amount_usd', "credit_amount_usd REAL DEFAULT 0")
            add_order_col('credit_refunded_at', f"credit_refunded_at {'TIMESTAMP' if _is_pg else 'TEXT'}")
            add_order_col('payment_verification_id', "payment_verification_id TEXT DEFAULT ''")
            add_order_col('payment_verified_at', f"payment_verified_at {'TIMESTAMP' if _is_pg else 'TEXT'}")
            add_order_col('payment_verification_attempts', "payment_verification_attempts INTEGER DEFAULT 0")
            add_order_col('payment_last_verification_at', f"payment_last_verification_at {'TIMESTAMP' if _is_pg else 'TEXT'}")
            add_order_col('points_awarded', "points_awarded INTEGER DEFAULT 0")
            add_order_col('rate_bs_per_usd', "rate_bs_per_usd REAL DEFAULT 0")
            add_order_col('amount_bs', "amount_bs REAL DEFAULT 0")
            add_order_col('fee_amount', "fee_amount REAL DEFAULT 0")
            db.session.commit()
            try:
                db.session.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_idempotency_key ON orders (idempotency_key)"))
                db.session.commit()
            except Exception:
                db.session.rollback()
        try:
            rev_map_cols = _get_table_cols("rev_item_mappings")
            if "direct_to_script" not in rev_map_cols:
                if _is_pg:
                    db.session.execute(text("ALTER TABLE rev_item_mappings ADD COLUMN direct_to_script BOOLEAN DEFAULT FALSE"))
                else:
                    db.session.execute(text("ALTER TABLE rev_item_mappings ADD COLUMN direct_to_script INTEGER DEFAULT 0"))
                db.session.commit()
        except Exception:
            db.session.rollback()
        # Special users table migration: ensure new columns
        try:
            aff_cols = _get_table_cols("special_users")
            if "email" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN email TEXT"))
            if "secondary_code" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN secondary_code TEXT"))
            if "password_hash" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN password_hash TEXT"))
            if "discount_percent" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN discount_percent REAL DEFAULT 10.0"))
            if "scope" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN scope TEXT DEFAULT 'all'"))
            if "scope_package_id" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN scope_package_id INTEGER"))
            if "commission_percent" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN commission_percent REAL DEFAULT 10.0"))
            # Mini influencer columns: existing rows stay regular approved affiliates
            if "kind" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN kind TEXT DEFAULT 'affiliate'"))
            if "status" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN status TEXT DEFAULT 'approved'"))
            if "channel_url" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN channel_url TEXT DEFAULT ''"))
            if "bonus_usd" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN bonus_usd REAL DEFAULT 0.0"))
            if "ranks_paid" not in aff_cols:
                db.session.execute(text("ALTER TABLE special_users ADD COLUMN ranks_paid TEXT DEFAULT ''"))
            db.session.commit()
        except Exception:
            pass
        # Ensure gift_codes exists (create_all lo cubre, pero si la tabla
        # falta en una base vieja el canje se cae entero)
        _ensure_gift_codes_table_ready()
        # Ensure mini_videos exists
        try:
            db.session.execute(text("SELECT 1 FROM mini_videos LIMIT 1"))
        except Exception:
            try:
                db.session.rollback()
                db.create_all()
            except Exception:
                pass
        # Ensure affiliate_withdrawals exists (create_all covers it, but keep for safety)
        try:
            db.session.execute(text("SELECT 1 FROM affiliate_withdrawals LIMIT 1"))
        except Exception:
            try:
                db.create_all()
            except Exception:
                pass
        # Add zinli columns if missing
        try:
            wd_cols = _get_table_cols("affiliate_withdrawals")
            if "zinli_email" not in wd_cols:
                db.session.execute(text("ALTER TABLE affiliate_withdrawals ADD COLUMN zinli_email TEXT"))
            if "zinli_tag" not in wd_cols:
                db.session.execute(text("ALTER TABLE affiliate_withdrawals ADD COLUMN zinli_tag TEXT"))
            db.session.commit()
        except Exception:
            pass
    except Exception as e:
        # Safe to ignore if not SQLite or column already exists
        pass

    # Ensure new columns in game_packages (sticker)
    try:
        from sqlalchemy import text
        _is_pg2 = db.engine.dialect.name == "postgresql"
        if _is_pg2:
            _gp_rows = db.session.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'game_packages'")).fetchall()
            gp_cols = {row[0] for row in _gp_rows}
        else:
            gp_cols = {row[1] for row in db.session.execute(text("PRAGMA table_info(game_packages)")).fetchall()}
        if "sticker" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN sticker TEXT DEFAULT ''"))
            db.session.commit()
        if "subtitle" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN subtitle TEXT DEFAULT ''"))
            db.session.commit()
        if "icon_path" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN icon_path TEXT DEFAULT ''"))
            db.session.commit()
        if "profit_net_usd" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN profit_net_usd REAL DEFAULT 0.0"))
            db.session.commit()
        if "no_discount" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN no_discount INTEGER DEFAULT 0"))
            db.session.commit()
        if "points_reward" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN points_reward INTEGER DEFAULT 0"))
            db.session.commit()
        if "sort_order" not in gp_cols:
            db.session.execute(text("ALTER TABLE game_packages ADD COLUMN sort_order INTEGER DEFAULT 0"))
            db.session.commit()
    except Exception:
        pass

    # Puntos por compra: columna de saldo en users
    try:
        from sqlalchemy import text
        if db.engine.dialect.name == "postgresql":
            _u_rows = db.session.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'users'")).fetchall()
            u_cols = {row[0] for row in _u_rows}
        else:
            u_cols = {row[1] for row in db.session.execute(text("PRAGMA table_info(users)")).fetchall()}
        if u_cols and "points" not in u_cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN points INTEGER DEFAULT 0"))
            db.session.commit()
        if db.engine.dialect.name == "postgresql":
            fs_cols = {row[0] for row in db.session.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'fiscal_sales'")).fetchall()}
        else:
            fs_cols = {row[1] for row in db.session.execute(text("PRAGMA table_info(fiscal_sales)")).fetchall()}
        if fs_cols and "fee_bs" not in fs_cols:
            db.session.execute(text("ALTER TABLE fiscal_sales ADD COLUMN fee_bs REAL DEFAULT 0"))
            db.session.commit()
        if u_cols and "pm_bank" not in u_cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN pm_bank TEXT DEFAULT ''"))
            db.session.commit()
        if u_cols and "google_sub" not in u_cols:
            db.session.execute(text("ALTER TABLE users ADD COLUMN google_sub TEXT DEFAULT ''"))
            db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass

# ==============================
# Special Users API
# ==============================

@app.route("/admin/special/users", methods=["GET"])
def admin_special_users_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rows = SpecialUser.query.order_by(SpecialUser.created_at.desc()).all()
    # Pending mini influencer profiles bubble to the top so they get reviewed first
    rows.sort(key=lambda u: 0 if (u.status or "approved") == "pending" else 1)
    out = []
    for u in rows:
        uses = _special_code_uses(u)
        entry = {
            "id": u.id, "name": u.name, "code": u.code, "secondary_code": u.secondary_code or "", "email": u.email or "", "balance": float(u.balance or 0.0), "active": bool(u.active),
            "discount_percent": float(u.discount_percent or 0.0),
            "commission_percent": float(u.commission_percent or 0.0),
            "scope": u.scope or 'all', "scope_package_id": u.scope_package_id,
            "kind": u.kind or "affiliate",
            "status": u.status or "approved",
            "channel_url": u.channel_url or "",
            "bonus_usd": float(u.bonus_usd or 0.0),
            "code_uses": uses,
            "videos_pending": _mini_videos_pending_count(u.id),
        }
        if (u.kind or "affiliate") == "mini":
            rank = _mini_rank_state(u, uses)
            entry.update({
                "rank_current": rank["current"],
                "rank_next": rank["next"],
                "rank_uses_to_next": rank["uses_to_next"],
                "rank_progress": rank["progress_percent"],
                "ranks_unpaid": rank["unpaid"],
                "ranks_paid": rank["paid"],
            })
        out.append(entry)
    return jsonify({"ok": True, "users": out})

@app.route("/admin/special/users", methods=["POST"])
def admin_special_users_create():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    code = (data.get("code") or "").strip()
    secondary_code = (data.get("secondary_code") or "").strip()
    email = (data.get("email") or "").strip()
    password = (data.get("password") or "").strip()
    try:
        discount_percent = float(data.get("discount_percent") or 0)
    except Exception:
        discount_percent = 0.0
    scope = (data.get("scope") or "all").strip().lower()
    scope_package_id = data.get("scope_package_id")
    try:
        scope_package_id = int(scope_package_id) if scope_package_id is not None and f"{scope_package_id}" != "" else None
    except Exception:
        scope_package_id = None
    if not code:
        return jsonify({"ok": False, "error": "Código requerido"}), 400
    if SpecialUser.query.filter(db.func.lower(SpecialUser.code) == code.lower()).first():
        return jsonify({"ok": False, "error": "Código ya existe"}), 400
    if secondary_code:
        if SpecialUser.query.filter(db.func.lower(SpecialUser.code) == secondary_code.lower()).first():
            return jsonify({"ok": False, "error": "El código adicional ya está en uso"}), 400
        if SpecialUser.query.filter(db.func.lower(SpecialUser.secondary_code) == secondary_code.lower()).first():
            return jsonify({"ok": False, "error": "El código adicional ya existe"}), 400
        if secondary_code.lower() == code.lower():
            return jsonify({"ok": False, "error": "El código adicional debe ser diferente al principal"}), 400
    if email:
        if SpecialUser.query.filter(db.func.lower(SpecialUser.email) == email.lower()).first():
            return jsonify({"ok": False, "error": "Email ya existe"}), 400
    # Optional extended fields
    def fget(key, default=0.0):
        try:
            return float(data.get(key) or default)
        except Exception:
            return default
    kind = (data.get("kind") or "affiliate").strip().lower()
    su = SpecialUser(name=name, code=code, secondary_code=secondary_code or None, email=email or None, active=bool(data.get("active", True)), balance=float(data.get("balance") or 0.0),
                     discount_percent=discount_percent,
                     commission_percent=fget("commission_percent", 10.0),
                     scope=scope if scope in ("all","package") else "all", scope_package_id=scope_package_id,
                     kind=kind if kind in ("affiliate", "mini") else "affiliate",
                     status="approved",
                     channel_url=(data.get("channel_url") or "").strip(),
                     bonus_usd=fget("bonus_usd", 0.0))
    if password:
        su.password_hash = generate_password_hash(password)
    db.session.add(su)
    db.session.commit()
    return jsonify({"ok": True, "user": {"id": su.id, "name": su.name, "code": su.code, "secondary_code": su.secondary_code or "", "email": su.email or "", "balance": su.balance, "active": su.active,
            "discount_percent": su.discount_percent,
            "commission_percent": su.commission_percent,
            "scope": su.scope, "scope_package_id": su.scope_package_id,
            "kind": su.kind, "status": su.status, "channel_url": su.channel_url or "", "bonus_usd": su.bonus_usd }})

@app.route("/admin/special/users/<int:uid>", methods=["PATCH", "PUT"])
def admin_special_users_update(uid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    su = SpecialUser.query.get(uid)
    if not su:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    if "name" in data:
        su.name = (data.get("name") or '').strip()
    if "code" in data:
        new_code = (data.get("code") or '').strip()
        if new_code and new_code.lower() != (su.code or '').lower():
            if SpecialUser.query.filter(db.func.lower(SpecialUser.code) == new_code.lower()).first():
                return jsonify({"ok": False, "error": "Código ya existe"}), 400
            if SpecialUser.query.filter(db.func.lower(SpecialUser.secondary_code) == new_code.lower()).first():
                return jsonify({"ok": False, "error": "El código ya está en uso como código adicional"}), 400
            su.code = new_code
    if "secondary_code" in data:
        new_secondary = (data.get("secondary_code") or '').strip()
        if not new_secondary:
            su.secondary_code = None
        else:
            if new_secondary.lower() == (su.code or '').lower():
                return jsonify({"ok": False, "error": "El código adicional debe ser diferente al principal"}), 400
            current_secondary = (su.secondary_code or '').lower()
            if new_secondary.lower() != current_secondary:
                if SpecialUser.query.filter(db.func.lower(SpecialUser.code) == new_secondary.lower()).first():
                    return jsonify({"ok": False, "error": "El código adicional ya está en uso"}), 400
                if SpecialUser.query.filter(db.func.lower(SpecialUser.secondary_code) == new_secondary.lower()).first():
                    return jsonify({"ok": False, "error": "El código adicional ya existe"}), 400
            su.secondary_code = new_secondary
    if "email" in data:
        new_email = (data.get("email") or '').strip()
        if new_email and new_email.lower() != ((su.email or '').lower()):
            if SpecialUser.query.filter(db.func.lower(SpecialUser.email) == new_email.lower()).first():
                return jsonify({"ok": False, "error": "Email ya existe"}), 400
            su.email = new_email
    if "password" in data:
        pwd = (data.get("password") or '').strip()
        if pwd:
            su.password_hash = generate_password_hash(pwd)
    if "active" in data:
        su.active = bool(data.get("active"))
    if "balance" in data:
        try:
            su.balance = float(data.get("balance") or 0.0)
        except Exception:
            pass
    if "discount_percent" in data:
        try:
            su.discount_percent = float(data.get("discount_percent") or 0.0)
        except Exception:
            pass
    # Commission percent
    if "commission_percent" in data:
        try:
            su.commission_percent = float(data.get("commission_percent") or 0.0)
        except Exception:
            pass
    if "scope" in data:
        sc = (data.get("scope") or "all").strip().lower()
        if sc in ("all","package"):
            su.scope = sc
    if "scope_package_id" in data:
        val = data.get("scope_package_id")
        try:
            su.scope_package_id = int(val) if val is not None and f"{val}" != "" else None
        except Exception:
            su.scope_package_id = None
    if "kind" in data:
        k = (data.get("kind") or "").strip().lower()
        if k in ("affiliate", "mini"):
            su.kind = k
    if "channel_url" in data:
        su.channel_url = (data.get("channel_url") or "").strip()
    if "bonus_usd" in data:
        # Absolute value of the bonus tally (use /bonus to add on top instead)
        try:
            su.bonus_usd = float(data.get("bonus_usd") or 0.0)
        except Exception:
            pass
    db.session.commit()
    return jsonify({"ok": True})


# ==============================
# Admin: mini influencer moderation
# ==============================
@app.route("/admin/special/users/<int:uid>/status", methods=["POST"])
def admin_special_users_set_status(uid: int):
    """Accept or reject a self-registered profile (mini influencer)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    su = SpecialUser.query.get(uid)
    if not su:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    status = (data.get("status") or "").strip().lower()
    if status not in ("approved", "rejected", "pending"):
        return jsonify({"ok": False, "error": "Estado inválido"}), 400

    def fnum(key):
        try:
            val = data.get(key)
            return float(val) if val is not None and f"{val}" != "" else None
        except Exception:
            return None

    if status == "approved":
        # The admin can set the terms of the deal at the moment of approving
        disc = fnum("discount_percent")
        comm = fnum("commission_percent")
        bonus = fnum("bonus_usd")
        if disc is not None:
            su.discount_percent = disc
        if comm is not None:
            su.commission_percent = comm
        if bonus is not None and bonus > 0:
            _credit_special_user_bonus(su, bonus)
        su.status = "approved"
        su.active = True
    elif status == "rejected":
        su.status = "rejected"
        su.active = False
    else:
        su.status = "pending"
        su.active = False
    db.session.commit()

    # Let the mini influencer know the outcome
    try:
        if su.email:
            if su.status == "approved":
                body = "\n".join([
                    f"Hola {su.name or ''},",
                    "",
                    "Tu perfil de mini influencer fue aprobado.",
                    f"Tu código activo es: {su.code}",
                    f"Descuento para tus seguidores: {float(su.discount_percent or 0.0):g}%",
                    f"Tu comisión por venta: {float(su.commission_percent or 0.0):g}%",
                    "",
                    "Ya puedes entrar a tu panel y empezar a cargar tus videos.",
                ])
                send_email(su.email, "Tu perfil de mini influencer fue aprobado", body)
            elif su.status == "rejected":
                body = "\n".join([
                    f"Hola {su.name or ''},",
                    "",
                    "Tu solicitud de mini influencer no fue aprobada por ahora.",
                    "Si crees que es un error puedes responder a este correo.",
                ])
                send_email(su.email, "Sobre tu solicitud de mini influencer", body)
    except Exception:
        pass
    return jsonify({"ok": True, "status": su.status})


@app.route("/admin/special/users/<int:uid>/bonus", methods=["POST"])
def admin_special_users_add_bonus(uid: int):
    """Add a bonus in USD on top of the affiliate's current balance."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    su = SpecialUser.query.get(uid)
    if not su:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    try:
        amount = float(data.get("amount_usd") or 0)
    except Exception:
        amount = 0.0
    if amount <= 0:
        return jsonify({"ok": False, "error": "Monto inválido"}), 400
    inc = _credit_special_user_bonus(su, amount)
    db.session.commit()
    try:
        if su.email:
            send_email(
                su.email,
                "Recibiste un bono",
                f"Se acreditó un bono de ${inc:.2f} USD a tu cuenta.\nSaldo actual: ${float(su.balance or 0.0):.2f} USD.",
            )
    except Exception:
        pass
    return jsonify({"ok": True, "balance_usd": float(su.balance or 0.0), "bonus_usd": float(su.bonus_usd or 0.0)})


@app.route("/mini/tiers")
def mini_tiers_public():
    """The two reward ladders. Public so the panel and the sign-up can show them."""
    return jsonify({
        "ok": True,
        "view_tiers": _mini_view_tiers(),
        "ranks": _mini_ranks(),
        "videos_enabled": _mini_videos_enabled(),
    })


@app.route("/admin/mini/tiers", methods=["GET"])
def admin_mini_tiers_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({
        "ok": True,
        "view_tiers": _mini_view_tiers(),
        "ranks": _mini_ranks(),
        "videos_enabled": _mini_videos_enabled(),
        "defaults": {"view_tiers": DEFAULT_MINI_VIEW_TIERS, "ranks": DEFAULT_MINI_RANKS},
    })


@app.route("/admin/mini/tiers", methods=["POST"])
def admin_mini_tiers_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    updates = {}
    if "view_tiers" in data:
        tiers = _sanitize_view_tiers(data.get("view_tiers"))
        if not tiers:
            return jsonify({"ok": False, "error": "Los tramos de vistas son inválidos"}), 400
        # Overlapping ranges would make the suggested reward ambiguous
        for prev, nxt in zip(tiers, tiers[1:]):
            if prev["max"] is None or nxt["min"] <= prev["max"]:
                return jsonify({"ok": False, "error": "Los tramos de vistas se solapan o quedan abiertos en medio"}), 400
        updates[CFG_MINI_VIEW_TIERS] = json.dumps(tiers)
    if "ranks" in data:
        ranks = _sanitize_ranks(data.get("ranks"))
        if not ranks:
            return jsonify({"ok": False, "error": "Los rangos son inválidos"}), 400
        names = [r["name"].lower() for r in ranks]
        if len(names) != len(set(names)):
            return jsonify({"ok": False, "error": "Hay rangos con el mismo nombre"}), 400
        uses = [r["uses"] for r in ranks]
        if len(uses) != len(set(uses)):
            return jsonify({"ok": False, "error": "Hay rangos con la misma cantidad de usos"}), 400
        updates[CFG_MINI_RANKS] = json.dumps(ranks)
    if not updates:
        return jsonify({"ok": False, "error": "Nada que guardar"}), 400
    try:
        set_config_values(updates)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar: {exc}"}), 500
    return jsonify({"ok": True, "view_tiers": _mini_view_tiers(), "ranks": _mini_ranks()})


@app.route("/admin/special/users/<int:uid>/rank-award", methods=["POST"])
def admin_special_users_rank_award(uid: int):
    """Pay the bonus of a rank the mini already unlocked (amount editable by the admin)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    su = SpecialUser.query.get(uid)
    if not su:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    rank_name = (data.get("rank") or "").strip()
    if not rank_name:
        return jsonify({"ok": False, "error": "Rango requerido"}), 400
    state = _mini_rank_state(su)
    match = next((r for r in state["unpaid"] if r["name"].lower() == rank_name.lower()), None)
    if not match:
        return jsonify({"ok": False, "error": "Ese rango no está pendiente de pago"}), 400
    try:
        amount = float(data.get("amount_usd")) if f"{data.get('amount_usd')}" not in ("", "None") else float(match["bonus"])
    except Exception:
        amount = float(match["bonus"])
    inc = _credit_special_user_bonus(su, amount)
    su.ranks_paid = ",".join(_ranks_paid_list(su) + [match["name"]])
    db.session.commit()
    try:
        if su.email:
            send_email(
                su.email,
                f"Desbloqueaste el rango {match['name']}",
                "\n".join([
                    f"Llegaste al rango {match['name']} con {state['uses']} usos de tu código.",
                    f"Bono acreditado: ${inc:.2f} USD",
                    f"Saldo actual: ${float(su.balance or 0.0):.2f} USD",
                ]),
            )
    except Exception:
        pass
    return jsonify({"ok": True, "balance_usd": float(su.balance or 0.0), "paid": _ranks_paid_list(su)})


@app.route("/admin/mini/videos")
def admin_mini_videos_list():
    """All video submissions, pending first."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    status = (request.args.get("status") or "").strip().lower()
    q = MiniVideo.query
    if status in ("pending", "approved", "rejected"):
        q = q.filter_by(status=status)
    rows = q.order_by(MiniVideo.created_at.desc()).all()
    rows.sort(key=lambda v: 0 if (v.status or "pending") == "pending" else 1)
    tiers = _mini_view_tiers()
    items = []
    for v in rows:
        su = SpecialUser.query.get(v.special_user_id)
        payload = _mini_video_payload(v, tiers)
        payload.update({
            "affiliate_id": v.special_user_id,
            "affiliate_name": (su.name if su else "") or "Mini influencer",
            "affiliate_code": (su.code if su else "") or "",
            "channel_url": (su.channel_url if su else "") or "",
        })
        items.append(payload)
    return jsonify({"ok": True, "items": items, "view_tiers": tiers})


@app.route("/admin/mini/videos/toggle-enabled", methods=["POST"])
def admin_mini_videos_toggle_enabled():
    """Enciende o apaga el modulo de videos en el panel de los minis."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    try:
        set_config_value(CFG_MINI_VIDEOS_ENABLED, "1" if enabled else "0")
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar: {exc}"}), 500
    return jsonify({"ok": True, "videos_enabled": enabled})


@app.route("/admin/mini/videos/<int:v_id>/review", methods=["POST"])
def admin_mini_videos_review(v_id: int):
    """Approve a video (optionally paying a reward) or reject it."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    v = MiniVideo.query.get(v_id)
    if not v:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    status = (data.get("status") or "").strip().lower()
    if status not in ("approved", "rejected"):
        return jsonify({"ok": False, "error": "Estado inválido"}), 400
    if (v.status or "pending") == "approved" and status == "approved":
        return jsonify({"ok": False, "error": "Este video ya fue aprobado"}), 400

    su = SpecialUser.query.get(v.special_user_id)
    try:
        reward = float(data.get("reward_usd") or 0)
    except Exception:
        reward = 0.0
    try:
        views = int(float(data.get("views") or v.views_declared or 0))
    except Exception:
        views = int(v.views_declared or 0)

    v.note = (data.get("note") or v.note or "").strip()[:300]
    v.views_declared = max(views, 0)
    v.reviewed_at = datetime.utcnow()
    if status == "approved":
        v.status = "approved"
        v.reward_usd = round(max(reward, 0.0), 2)
        if su and v.reward_usd > 0:
            _credit_special_user_bonus(su, v.reward_usd)
    else:
        v.status = "rejected"
        v.reward_usd = 0.0
    db.session.commit()

    try:
        if su and su.email:
            if v.status == "approved":
                extra = f"\nRecompensa acreditada: ${float(v.reward_usd or 0.0):.2f} USD" if float(v.reward_usd or 0.0) > 0 else ""
                send_email(su.email, "Tu video fue aprobado", f"Video: {v.url}{extra}")
            else:
                reason = f"\nMotivo: {v.note}" if v.note else ""
                send_email(su.email, "Tu video no fue aprobado", f"Video: {v.url}{reason}")
    except Exception:
        pass
    return jsonify({"ok": True, "video": _mini_video_payload(v)})


# ==============================
# Affiliate summary API
# ==============================
@app.route("/affiliate/summary")
def affiliate_summary():
    user = session.get("user")
    if not user or user.get("role") != "affiliate":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    aff_id = user.get("affiliate_id")
    su = SpecialUser.query.get(aff_id) if aff_id else None
    if not su:
        return jsonify({"ok": False, "error": "Afiliado no encontrado"}), 404
    approved_count = _special_code_uses(su)
    bonus = float(su.bonus_usd or 0.0)
    balance = float(su.balance or 0.0)
    return jsonify({
        "ok": True,
        "code": su.code or "",
        "approved_orders": int(approved_count),
        "balance_usd": balance,
        "bonus_usd": bonus,
        "commission_usd": round(max(balance - bonus, 0.0), 2),
        "commission_percent": float(su.commission_percent or 0.0),
        "discount_percent": float(su.discount_percent or 0.0),
        "kind": su.kind or "affiliate",
        "status": su.status or "approved",
        "channel_url": su.channel_url or "",
        "name": su.name or "",
    })


# ==============================
# Mini influencers: public registration + self-service panel
# ==============================
@app.route("/mini/register", methods=["POST"])
def mini_register():
    """Public sign-up for a mini influencer. Stays pending until an admin accepts it."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    channel_url = (data.get("channel_url") or "").strip()
    code = (data.get("code") or "").strip()

    if not name:
        return jsonify({"ok": False, "error": "El nombre es requerido"}), 400
    if not email or "@" not in email:
        return jsonify({"ok": False, "error": "Email inválido"}), 400
    if len(password) < 6:
        return jsonify({"ok": False, "error": "La contraseña debe tener al menos 6 caracteres"}), 400
    if not channel_url:
        return jsonify({"ok": False, "error": "El link de tu canal es requerido"}), 400
    if not (channel_url.startswith("http://") or channel_url.startswith("https://")):
        channel_url = "https://" + channel_url
    if not code:
        return jsonify({"ok": False, "error": "El código es requerido"}), 400
    if len(code) < 3 or len(code) > 20:
        return jsonify({"ok": False, "error": "El código debe tener entre 3 y 20 caracteres"}), 400
    if not re.fullmatch(r"[A-Za-z0-9_-]+", code):
        return jsonify({"ok": False, "error": "El código solo puede tener letras, números, guion y guion bajo"}), 400

    # The code must be free across both code columns
    if SpecialUser.query.filter(db.func.lower(SpecialUser.code) == code.lower()).first():
        return jsonify({"ok": False, "error": "Ese código ya está en uso, elige otro"}), 400
    if SpecialUser.query.filter(db.func.lower(SpecialUser.secondary_code) == code.lower()).first():
        return jsonify({"ok": False, "error": "Ese código ya está en uso, elige otro"}), 400
    # The email must be free as an affiliate and as a customer
    if SpecialUser.query.filter(db.func.lower(SpecialUser.email) == email.lower()).first():
        return jsonify({"ok": False, "error": "Ya existe una cuenta con ese email"}), 400
    if email.lower() == (ADMIN_EMAIL or "").lower():
        return jsonify({"ok": False, "error": "Ya existe una cuenta con ese email"}), 400
    # El link del canal es el identificador de la solicitud: si ya mandaron una
    # con ese mismo link no se puede volver a enviar, sin importar si quedo
    # pendiente, ya fue aprobada o incluso si fue rechazada.
    solicitud_previa = SpecialUser.query.filter(
        SpecialUser.kind == "mini",
        db.func.lower(SpecialUser.channel_url) == channel_url.lower(),
    ).first()
    if solicitud_previa:
        estado = solicitud_previa.status or "pending"
        detalle = {
            "approved": "ya fue aprobada",
            "rejected": "fue rechazada",
        }.get(estado, "esta pendiente de revision")
        return jsonify({
            "ok": False,
            "error": f"Ese link de canal ya tiene una solicitud que {detalle}. No se puede enviar otra con el mismo link.",
        }), 400

    _signup_ip = _gift_client_ip()
    if _account_creation_limit_reached(_signup_ip):
        return jsonify({"ok": False, "error": REGISTER_ACCOUNTS_LIMIT_MESSAGE}), 429
    _account_creation_record(_signup_ip)

    su = SpecialUser(
        name=name,
        code=code,
        email=email,
        password_hash=generate_password_hash(password),
        channel_url=channel_url,
        kind="mini",
        status="pending",
        active=False,          # the code stays dead until the profile is accepted
        balance=0.0,
        bonus_usd=0.0,
        discount_percent=0.0,
        commission_percent=5.0,
        scope="all",
    )
    db.session.add(su)
    db.session.commit()

    session["user"] = {
        "email": su.email,
        "role": "affiliate",
        "affiliate_id": su.id,
        "name": su.name,
        "kind": "mini",
        "status": su.status,
    }

    # Notify admin there is a profile to review
    try:
        to_addr = get_config_value("admin_notify_email", ADMIN_NOTIFY_EMAIL or ADMIN_EMAIL)
        send_email(to_addr, f"Nuevo mini influencer pendiente: {su.name}", "\n".join([
            "Se registró un mini influencer y está esperando aprobación.",
            f"Nombre: {su.name}",
            f"Email: {su.email}",
            f"Código solicitado: {su.code}",
            f"Canal: {su.channel_url}",
            "",
            "Acéptalo o recházalo desde Admin > Afiliados.",
        ]))
    except Exception:
        pass
    return jsonify({"ok": True, "user": session["user"], "status": su.status})


def _current_mini():
    """The SpecialUser behind the session, or None."""
    user = session.get("user")
    if not user or user.get("role") != "affiliate":
        return None
    aff_id = user.get("affiliate_id")
    return SpecialUser.query.get(aff_id) if aff_id else None


@app.route("/mini/summary")
def mini_summary():
    su = _current_mini()
    if not su:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    balance = float(su.balance or 0.0)
    bonus = float(su.bonus_usd or 0.0)
    videos = MiniVideo.query.filter_by(special_user_id=su.id).all()
    uses = _special_code_uses(su)
    rank = _mini_rank_state(su, uses)
    return jsonify({
        "ok": True,
        "name": su.name or "",
        "code": su.code or "",
        "status": su.status or "approved",
        "kind": su.kind or "affiliate",
        "channel_url": su.channel_url or "",
        "code_uses": uses,
        "view_tiers": _mini_view_tiers(),
        "ranks": rank["ranks"],
        "rank_current": rank["current"],
        "rank_next": rank["next"],
        "rank_uses_to_next": rank["uses_to_next"],
        "rank_progress": rank["progress_percent"],
        "ranks_unlocked": [r["name"] for r in rank["ranks"] if uses >= r["uses"]],
        "balance_usd": balance,
        "bonus_usd": bonus,
        "commission_usd": round(max(balance - bonus, 0.0), 2),
        "commission_percent": float(su.commission_percent or 0.0),
        "discount_percent": float(su.discount_percent or 0.0),
        "videos_total": len(videos),
        "videos_approved": sum(1 for v in videos if (v.status or "") == "approved"),
        "videos_pending": sum(1 for v in videos if (v.status or "pending") == "pending"),
        "views_total": sum(int(v.views_declared or 0) for v in videos if (v.status or "") == "approved"),
        "videos_enabled": _mini_videos_enabled(),
    })


@app.route("/mini/redeem", methods=["POST"])
def mini_redeem_credit():
    """Canjear credito por una recarga real.

    Es el flujo de compra normal con una sola diferencia: en vez de esperar que
    Pabilo confirme una transferencia, se descuenta el saldo del mini. El debito
    y la orden se guardan en la misma transaccion, y si el despacho automatico
    falla se reintegra el credito.
    """
    su = _current_mini()
    if not su:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    if (su.kind or "affiliate") != "mini":
        return jsonify({"ok": False, "error": "Solo disponible para mini influencers"}), 403
    if (su.status or "approved") != "approved":
        return jsonify({"ok": False, "error": "Tu perfil todavía no fue aprobado"}), 403

    data = request.get_json(silent=True) or {}

    idempotency_key = _normalize_order_idempotency_key(
        request.headers.get("X-Idempotency-Key") or data.get("idempotency_key")
    )
    if idempotency_key:
        existing = _find_order_by_idempotency_key(idempotency_key)
        if existing:
            return jsonify({"ok": True, "order_id": existing.id, "idempotent": True})

    try:
        gid = int(data.get("store_package_id") or 0)
    except Exception:
        gid = 0
    try:
        item_id = int(data.get("item_id") or 0)
    except Exception:
        item_id = 0
    if gid <= 0 or item_id <= 0:
        return jsonify({"ok": False, "error": "Elige el juego y el paquete"}), 400

    pkg = StorePackage.query.get(gid)
    if not pkg or not pkg.active:
        return jsonify({"ok": False, "error": "Ese juego no está disponible"}), 400
    item = GamePackageItem.query.get(item_id)
    if not item or not item.active or int(item.store_package_id or 0) != gid:
        return jsonify({"ok": False, "error": "Ese paquete no está disponible"}), 400

    is_pin = bool(pkg.direct_to_pin)
    customer_id = (data.get("customer_id") or "").strip()
    customer_zone = (data.get("customer_zone") or "").strip()
    email = (data.get("email") or su.email or "").strip()

    if is_pin:
        # Tarjetas/pines: se entregan por correo, no llevan ID de jugador
        if not email or "@" not in email:
            return jsonify({"ok": False, "error": "Necesitamos un correo para enviarte el código"}), 400
        customer_id = ""
        customer_zone = ""
    else:
        if not customer_id:
            return jsonify({"ok": False, "error": "Ingresa tu ID de jugador"}), 400
        if not customer_id.isdigit():
            return jsonify({"ok": False, "error": "El ID de jugador debe ser numérico"}), 400
        if customer_zone and not customer_zone.isdigit():
            return jsonify({"ok": False, "error": "La Zona ID debe ser numérica"}), 400
        if _package_effective_requires_zone(gid) and not customer_zone:
            return jsonify({"ok": False, "error": "La Zona ID es requerida para este juego"}), 400
        if not email or "@" not in email:
            return jsonify({"ok": False, "error": "Correo inválido"}), 400
        _ver_estado, _ver_nick = _server_verify_player(gid, customer_id, customer_zone)
        _ver_error = _verified_player_error(_ver_estado)
        if _ver_error:
            return _ver_error
        # Misma lista negra que el checkout publico
        try:
            blk = BlockedCustomer.query.filter(
                db.func.lower(BlockedCustomer.customer_id) == customer_id.lower(),
                BlockedCustomer.active == True,
            ).first()
            if blk:
                return jsonify({"ok": False, "error": "Este ID de jugador está bloqueado. Contacta soporte"}), 403
        except Exception:
            pass

    # Precio publico en USD, sin el descuento del propio mini
    price_usd = round(float(item.price or 0.0), 2)
    if price_usd <= 0:
        return jsonify({"ok": False, "error": "Ese paquete no tiene un precio válido"}), 400
    balance = round(float(su.balance or 0.0), 2)
    if balance < price_usd:
        return jsonify({
            "ok": False,
            "error": f"Tu crédito (${balance:.2f}) no alcanza para este paquete (${price_usd:.2f})",
        }), 400

    reference = f"CREDITO-{uuid.uuid4().hex[:16].upper()}"
    order = Order(
        store_package_id=gid,
        item_id=item.id,
        method="credito",
        currency="USD",
        amount=price_usd,
        price=price_usd,
        reference=reference,
        capture_reference="",
        name=su.name or "",
        email=email,
        phone="",
        customer_id=customer_id,
        customer_zone=customer_zone,
        customer_name=su.name or su.code or email,
        status="pending",
        special_code="",          # sin codigo: no debe generar comision
        special_user_id=None,
        credit_user_id=su.id,
        credit_amount_usd=price_usd,
        idempotency_key=idempotency_key or None,
        items_json=json.dumps([{
            "item_id": item.id,
            "qty": 1,
            "title": item.title,
            "price": price_usd,
            "cost_unit_usd": float(item.profit_net_usd or 0.0),
        }]),
    )

    # Debito y orden en la misma transaccion: si algo falla, no se cobra nada
    try:
        if not _try_debit_special_user_credit(su.id, price_usd):
            db.session.rollback()
            return jsonify({"ok": False, "error": "Tu crédito no alcanza o cambió mientras confirmabas"}), 400
        db.session.add(order)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if idempotency_key:
            existing = _find_order_by_idempotency_key(idempotency_key)
            if existing:
                return jsonify({"ok": True, "order_id": existing.id, "idempotent": True})
        return jsonify({"ok": False, "error": "No se pudo registrar el canje, intenta de nuevo"}), 500
    except Exception as exc:
        db.session.rollback()
        return jsonify({"ok": False, "error": f"No se pudo registrar el canje: {exc}"}), 500

    # A partir de aca el saldo ya se cobro: cualquier fallo debe reintegrarlo
    try:
        _auto_approve_order(order, source_label="CanjeCredito")
        db.session.refresh(order)
    except Exception as exc:
        _refund_order_credit(order, reason=f"Error al procesar la orden: {exc}")
        return jsonify({"ok": False, "error": "No se pudo procesar la recarga, te devolvimos el crédito"}), 500

    if (order.status or "").lower() not in ("approved", "delivered"):
        _refund_order_credit(order, reason="La orden no pudo aprobarse")
        return jsonify({"ok": False, "error": "No se pudo procesar la recarga, te devolvimos el crédito"}), 500

    # Si el juego tiene recarga automatica y ninguna unidad se completo, se reintegra
    refunded = 0.0
    try:
        summary = _summarize_order_auto_recharges(_build_order_auto_recharge_units(order))
        total_units = int(summary.get("total_units") or 0)
        completed = int(summary.get("completed_units") or 0)
        failed = int(summary.get("failed_units") or 0)
        if total_units > 0 and completed == 0 and failed >= total_units:
            refunded = _refund_order_credit(order, reason="La recarga automática no se completó")
            if refunded > 0:
                try:
                    db.session.query(Order).filter(Order.id == order.id).update(
                        {"status": "rejected"}, synchronize_session=False
                    )
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                return jsonify({
                    "ok": False,
                    "error": "La recarga automática falló, te devolvimos el crédito",
                }), 502
    except Exception:
        pass

    su_fresh = SpecialUser.query.get(su.id)
    return jsonify({
        "ok": True,
        "order_id": order.id,
        "reference": order.reference,
        "charged_usd": price_usd,
        "balance_usd": float(su_fresh.balance or 0.0) if su_fresh else 0.0,
        "status": order.status,
    })


@app.route("/mini/redemptions")
def mini_redemptions_list():
    """Historial de canjes del mini."""
    su = _current_mini()
    if not su:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rows = (
        Order.query
        .filter(Order.credit_user_id == su.id)
        .order_by(Order.created_at.desc())
        .limit(30)
        .all()
    )
    items = []
    for o in rows:
        pkg = StorePackage.query.get(o.store_package_id) if o.store_package_id else None
        it = GamePackageItem.query.get(o.item_id) if o.item_id else None
        items.append({
            "order_id": o.id,
            "created_at": o.created_at.isoformat() if o.created_at else None,
            "package_name": (pkg.name if pkg else ""),
            "item_title": (it.title if it else ""),
            "amount_usd": float(o.credit_amount_usd or 0.0),
            "status": o.status,
            "customer_id": o.customer_id or "",
            "refunded": bool(o.credit_refunded_at),
            "delivery_code": (o.delivery_code or ""),
        })
    return jsonify({"ok": True, "items": items})


@app.route("/mini/videos", methods=["GET"])
def mini_videos_list():
    su = _current_mini()
    if not su:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rows = MiniVideo.query.filter_by(special_user_id=su.id).order_by(MiniVideo.created_at.desc()).all()
    return jsonify({"ok": True, "items": [_mini_video_payload(v) for v in rows]})


@app.route("/mini/videos", methods=["POST"])
def mini_videos_create():
    su = _current_mini()
    if not su:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    if not _mini_videos_enabled():
        return jsonify({"ok": False, "error": "La carga de videos está desactivada por ahora"}), 403
    if (su.status or "approved") != "approved":
        return jsonify({"ok": False, "error": "Tu perfil todavía no fue aprobado"}), 403
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "El link del video es requerido"}), 400
    if not (url.startswith("http://") or url.startswith("https://")):
        url = "https://" + url
    if len(url) > 500:
        return jsonify({"ok": False, "error": "El link es demasiado largo"}), 400
    try:
        views = int(float(data.get("views") or 0))
    except Exception:
        views = 0
    exists = MiniVideo.query.filter(
        MiniVideo.special_user_id == su.id,
        db.func.lower(MiniVideo.url) == url.lower(),
    ).first()
    if exists:
        return jsonify({"ok": False, "error": "Ya cargaste ese video"}), 400
    v = MiniVideo(
        special_user_id=su.id,
        url=url,
        platform=_detect_video_platform(url),
        views_declared=max(views, 0),
        status="pending",
    )
    db.session.add(v)
    db.session.commit()
    try:
        to_addr = get_config_value("admin_notify_email", ADMIN_NOTIFY_EMAIL or ADMIN_EMAIL)
        send_email(to_addr, f"Nuevo video de {su.name or su.code}", "\n".join([
            f"Mini influencer: {su.name or ''} ({su.code})",
            f"Video: {v.url}",
            f"Vistas declaradas: {v.views_declared}",
            "",
            "Revísalo desde Admin > Afiliados > Videos de mini influencers.",
        ]))
    except Exception:
        pass
    return jsonify({"ok": True, "video": _mini_video_payload(v)})


@app.route("/mini/videos/<int:v_id>", methods=["DELETE"])
def mini_videos_delete(v_id: int):
    su = _current_mini()
    if not su:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    v = MiniVideo.query.get(v_id)
    if not v or v.special_user_id != su.id:
        return jsonify({"ok": False, "error": "No existe"}), 404
    if (v.status or "pending") != "pending":
        return jsonify({"ok": False, "error": "Solo puedes borrar videos pendientes"}), 400
    db.session.delete(v)
    db.session.commit()
    return jsonify({"ok": True})


# ==============================
# Affiliate withdrawals API (self-service)
# ==============================
@app.route("/affiliate/withdrawals", methods=["GET"])
def affiliate_withdrawals_list():
    user = session.get("user")
    if not user or user.get("role") != "affiliate":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    aff_id = user.get("affiliate_id")
    rows = AffiliateWithdrawal.query.filter_by(affiliate_id=aff_id).order_by(AffiliateWithdrawal.created_at.desc()).all()
    return jsonify({
        "ok": True,
        "items": [
            {
                "id": r.id,
                "amount_usd": float(r.amount_usd or 0.0),
                "method": r.method,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
                "processed_at": (r.processed_at.isoformat() if r.processed_at else None),
                "pm_bank": r.pm_bank,
                "pm_name": r.pm_name,
                "pm_phone": r.pm_phone,
                "pm_id": r.pm_id,
                "binance_email": r.binance_email,
                "binance_phone": r.binance_phone,
                "zinli_email": r.zinli_email,
                "zinli_tag": r.zinli_tag,
            }
            for r in rows
        ]
    })


@app.route("/affiliate/withdrawals", methods=["POST"])
def affiliate_withdrawals_create():
    user = session.get("user")
    if not user or user.get("role") != "affiliate":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    aff_id = user.get("affiliate_id")
    su = SpecialUser.query.get(aff_id)
    if not su or not su.active:
        return jsonify({"ok": False, "error": "Afiliado inválido"}), 400
    data = request.get_json(silent=True) or {}
    try:
        amount = float(data.get("amount_usd") or 0)
    except Exception:
        amount = 0.0
    if amount <= 0:
        return jsonify({"ok": False, "error": "Monto inválido"}), 400
    if amount > float(su.balance or 0.0):
        return jsonify({"ok": False, "error": "Fondos insuficientes"}), 400
    method = (data.get("method") or "pm").strip().lower()
    if method not in ("pm", "binance", "zinli"):
        return jsonify({"ok": False, "error": "Método inválido"}), 400
    r = AffiliateWithdrawal(
        affiliate_id=aff_id,
        amount_usd=amount,
        method=method,
        pm_bank=(data.get("pm_bank") or ""),
        pm_name=(data.get("pm_name") or ""),
        pm_phone=(data.get("pm_phone") or ""),
        pm_id=(data.get("pm_id") or ""),
        binance_email=(data.get("binance_email") or ""),
        binance_phone=(data.get("binance_phone") or ""),
        zinli_email=(data.get("zinli_email") or ""),
        zinli_tag=(data.get("zinli_tag") or ""),
        status="pending",
    )
    db.session.add(r)
    db.session.commit()
    # Notify admin: new affiliate withdrawal request
    try:
        to_addr = get_config_value("admin_notify_email", ADMIN_NOTIFY_EMAIL or ADMIN_EMAIL)
        lines = [
            f"Nuevo retiro de afiliado #{r.id}",
            f"Afiliado: {su.name or '#'} (ID {su.id})",
            f"Monto: ${float(r.amount_usd or 0.0):.2f}",
            f"Método: {r.method.upper()}",
        ]
        if r.method == 'pm':
            lines.append(f"Pago Móvil: {r.pm_bank} · {r.pm_name} · {r.pm_phone} · {r.pm_id}")
        elif r.method == 'binance':
            lines.append(f"Binance: {r.binance_email} · {r.binance_phone}")
        elif r.method == 'zinli':
            lines.append(f"Zinli: {r.zinli_email} · {r.zinli_tag}")
        lines.append(f"Fecha: {r.created_at.isoformat()}")
        send_email(to_addr, f"Retiro afiliado #{r.id} pendiente", "\n".join(lines))
    except Exception:
        pass
    return jsonify({"ok": True, "id": r.id})


# ==============================
# Admin: affiliate withdrawals moderation
# ==============================
@app.route("/admin/affiliate/withdrawals")
def admin_affiliate_withdrawals_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rows = AffiliateWithdrawal.query.order_by(AffiliateWithdrawal.created_at.desc()).all()
    return jsonify({
        "ok": True,
        "items": [
            {
                "id": r.id,
                "affiliate_id": r.affiliate_id,
                "affiliate_name": (SpecialUser.query.get(r.affiliate_id).name if SpecialUser.query.get(r.affiliate_id) else "#"),
                "amount_usd": float(r.amount_usd or 0.0),
                "method": r.method,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
                "processed_at": (r.processed_at.isoformat() if r.processed_at else None),
                "pm_bank": r.pm_bank,
                "pm_name": r.pm_name,
                "pm_phone": r.pm_phone,
                "pm_id": r.pm_id,
                "binance_email": r.binance_email,
                "binance_phone": r.binance_phone,
                "zinli_email": r.zinli_email,
                "zinli_tag": r.zinli_tag,
            }
            for r in rows
        ]
    })


@app.route("/admin/affiliate/withdrawals/<int:w_id>/status", methods=["POST"])
def admin_affiliate_withdrawals_set_status(w_id: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    status = (data.get("status") or "").strip().lower()  # approved | rejected
    r = AffiliateWithdrawal.query.get(w_id)
    if not r:
        return jsonify({"ok": False, "error": "Solicitud no existe"}), 404
    if r.status != "pending":
        return jsonify({"ok": False, "error": "Ya procesada"}), 400
    if status not in ("approved", "rejected"):
        return jsonify({"ok": False, "error": "Estado inválido"}), 400
    if status == "approved":
        su = SpecialUser.query.get(r.affiliate_id)
        if not su:
            return jsonify({"ok": False, "error": "Afiliado no existe"}), 400
        bal = float(su.balance or 0.0)
        if float(r.amount_usd or 0.0) > bal:
            return jsonify({"ok": False, "error": "Fondos insuficientes"}), 400
        su.balance = round(bal - float(r.amount_usd or 0.0), 2)
        r.status = "approved"
        r.processed_at = now_ve()
        db.session.commit()
        # Notify affiliate: withdrawal approved
        try:
            if su and (su.email or ""):
                lines = [
                    "Tu retiro ha sido aprobado",
                    f"Solicitud #{r.id}",
                    f"Monto: ${float(r.amount_usd or 0.0):.2f}",
                    f"Método: {r.method.upper()}",
                ]
                if r.method == 'pm':
                    lines.append(f"Pago Móvil: {r.pm_bank} · {r.pm_name} · {r.pm_phone} · {r.pm_id}")
                elif r.method == 'binance':
                    lines.append(f"Binance: {r.binance_email} · {r.binance_phone}")
                elif r.method == 'zinli':
                    lines.append(f"Zinli: {r.zinli_email} · {r.zinli_tag}")
                send_email(su.email, f"Retiro #{r.id} aprobado", "\n".join(lines))
        except Exception:
            pass
        return jsonify({"ok": True, "balance": su.balance})
    else:
        r.status = "rejected"
        r.processed_at = now_ve()
        db.session.commit()
        # Notify affiliate: withdrawal rejected
        try:
            su = SpecialUser.query.get(r.affiliate_id)
            if su and (su.email or ""):
                lines = [
                    "Tu retiro ha sido rechazado",
                    f"Solicitud #{r.id}",
                    f"Monto: ${float(r.amount_usd or 0.0):.2f}",
                ]
                send_email(su.email, f"Retiro #{r.id} rechazado", "\n".join(lines))
        except Exception:
            pass
        return jsonify({"ok": True})

@app.route("/admin/special/users/<int:uid>", methods=["DELETE"])
def admin_special_users_delete(uid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    su = SpecialUser.query.get(uid)
    if not su:
        return jsonify({"ok": False, "error": "No existe"}), 404
    db.session.delete(su)
    db.session.commit()
    return jsonify({"ok": True})

@app.route("/store/special/validate")
def store_special_validate():
    code = (request.args.get("code") or '').strip()
    customer_id = (request.args.get("customer_id") or request.args.get("cid") or '').strip()
    gid_raw = request.args.get("gid")
    try:
        gid = int(gid_raw) if gid_raw is not None and f"{gid_raw}" != '' else None
    except Exception:
        gid = None
    if not code:
        return jsonify({"ok": False, "error": "Código vacío"}), 400
    su, is_secondary_code = resolve_special_user_for_code(code)
    if not su:
        return jsonify({"ok": False, "error": "Código inválido"}), 404
    # Enforce scope if restricted to a package
    if (su.scope or 'all') == 'package':
        if not gid or (su.scope_package_id and su.scope_package_id != gid):
            return jsonify({"ok": False, "error": "El código no aplica a este juego"}), 400
    if is_secondary_code:
        if not customer_id:
            return jsonify({"ok": False, "error": "Debes ingresar el ID del jugador para usar este código"}), 400
        used = SpecialCodeUsage.query.filter(
            SpecialCodeUsage.code == code.lower(),
            db.func.lower(SpecialCodeUsage.customer_id) == customer_id.lower(),
        ).first()
        if used:
            return jsonify({"ok": False, "error": "Este código adicional ya fue usado por este ID de jugador"}), 400
        return jsonify({"ok": True, "allowed": True, "discount": 0.10, "one_time": True})

    # Simple flat discount for all products
    disc = float(su.discount_percent or 0.0)
    resp = {"ok": True, "allowed": True, "discount": round(disc/100.0, 4)}
    return jsonify(resp)


@app.route("/store/validate-code", methods=["POST"])
def store_validate_code():
    """Validate a discount code from the homepage (POST with JSON body)."""
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or '').strip().upper()
    package_id_raw = data.get("package_id")
    try:
        package_id = int(package_id_raw) if package_id_raw is not None else None
    except (TypeError, ValueError):
        package_id = None
    if not code:
        return jsonify({"ok": False, "error": "Código vacío"}), 400
    su, is_secondary_code = resolve_special_user_for_code(code)
    if not su:
        return jsonify({"ok": False, "error": "Código inválido", "discount_percent": 0})
    # Check scope
    if (su.scope or 'all') == 'package':
        if not package_id or (su.scope_package_id and su.scope_package_id != package_id):
            return jsonify({"ok": False, "error": "El código no aplica a este juego", "discount_percent": 0})
    if is_secondary_code:
        return jsonify({"ok": False, "error": "Este código requiere el ID del jugador en el checkout", "discount_percent": 0})
    disc = float(su.discount_percent or 0.0)
    return jsonify({"ok": True, "discount_percent": disc})


# Routes
def _render_storefront(**extra):
    logo_url = get_config_value("logo_path", "")
    banner_url = get_config_value("mid_banner_path", "")
    site_name = get_config_value("site_name", "InefableStore")
    try:
        _scfg = _sorteo_config()
        # El 🏆 solo se muestra con el juego del sorteo seleccionado
        sorteo_gid = int(_scfg["gid"]) if (_scfg["enabled"] and _sorteo_prize(_scfg)) else 0
    except Exception:
        sorteo_gid = 0
    return render_template("index.html", logo_url=logo_url, banner_url=banner_url, site_name=site_name,
                           sorteo_gid=sorteo_gid, **extra)


@app.route("/")
def index():
    """Public storefront index page with header and configurable logo."""
    return _render_storefront()


@app.route("/mini")
def mini_landing():
    """Enlace privado para el registro de mini influencer: ya no hay boton en
    el home, solo se llega abriendo este link directamente."""
    return _render_storefront(auto_open_mini=True)


@app.route("/sorteo")
def sorteo_page():
    """Página del sorteo diario (se llega con el botón 🏆 de la rueda lateral)."""
    # Los minijuegos viven solo en la app Inefable Juegos (web_minigames_enabled = 1 los devuelve a la web).
    if get_config_value("web_minigames_enabled", "0") != "1":
        return redirect("/")
    return render_template(
        "sorteo.html",
        logo_url=get_config_value("logo_path", ""),
        site_name=get_config_value("site_name", "InefableStore"),
    )

@app.route("/terms")
def terms_page():
    site_name = get_config_value("site_name", "InefableStore")
    return render_template("terms.html", site_name=site_name)

@app.route("/user")
def user_page():
    u = session.get("user") or {}
    role = u.get("role")
    if role == "contador":
        return redirect("/contador")
    is_admin = (role == "admin")
    is_affiliate = (role == "affiliate")
    # Mini influencers are affiliates with their own panel; read the live row so an
    # approval that happened after login is reflected without re-logging in.
    is_mini = False
    mini_status = ""
    if is_affiliate:
        su = SpecialUser.query.get(u.get("affiliate_id")) if u.get("affiliate_id") else None
        if su:
            is_mini = (su.kind or "affiliate") == "mini"
            mini_status = su.status or "approved"
            session["user"] = {**u, "kind": su.kind or "affiliate", "status": mini_status}
    logo_url = get_config_value("logo_path", "")
    site_name = get_config_value("site_name", "InefableStore")
    return render_template("user.html", is_admin=is_admin, is_affiliate=is_affiliate,
                           is_mini=is_mini, mini_status=mini_status,
                           mini_videos_enabled=_mini_videos_enabled(),
                           logo_url=logo_url, site_name=site_name)

def _attach_maintenance_pass(response):
    """Cookie con la que nginx deja ver la tienda cerrada por mantenimiento. Solo para el admin."""
    maintenance_pass = (os.environ.get("MAINTENANCE_PASS") or "").strip()
    if maintenance_pass:
        response.set_cookie(
            "ine_pase", maintenance_pass, max_age=12 * 3600,
            secure=True, httponly=True, samesite="Lax", path="/",
        )
    return response


@app.route("/admin/maintenance", methods=["GET", "POST"])
def admin_maintenance():
    """Estado y botón del modo mantenimiento (ver _maintenance_gate)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        enabled = bool(data.get("enabled"))
        set_config_value(MAINTENANCE_CFG_KEY, "1" if enabled else "0")
        _maintenance_cache.update(value=enabled, at=time.monotonic())
        return jsonify({"ok": True, "enabled": enabled})
    return jsonify({"ok": True, "enabled": _maintenance_enabled(force=True)})


@app.route("/admin")
def admin_page():
    user = session.get("user")
    site_name = get_config_value("site_name", "InefableStore")
    if not user or user.get("role") != "admin":
        # Login propio del panel, separado de la tienda: así el admin entra aunque la
        # portada esté cerrada por mantenimiento.
        notice = "Esa cuenta no es de administrador." if user else ""
        response = make_response(render_template("admin_login.html", site_name=site_name, notice=notice))
        response.headers["Cache-Control"] = "no-store"
        return response
    # Renueva el pase en cada carga del panel: cubre sesiones anteriores al pase y su vencimiento.
    response = make_response(render_template("admin.html", site_name=site_name, body_class="theme-admin-dark"))
    return _attach_maintenance_pass(response)

@app.route("/store/hero")
def store_hero():
    # Banners del carrusel del inicio: imagen + etiqueta + título + subtítulo,
    # todo editable desde el panel de administración (hasta 4 banners).
    banners = []
    for n in range(1, 5):
        banner = {
            "image": get_config_value(f"hero_{n}", ""),
            "tag": get_config_value(f"banner_{n}_tag", ""),
            "title": get_config_value(f"banner_{n}_title", ""),
            "sub": get_config_value(f"banner_{n}_sub", ""),
        }
        if banner["image"] or banner["title"]:
            banners.append(banner)
    return jsonify({
        "images": [
            get_config_value("hero_1", ""),
            get_config_value("hero_2", ""),
            get_config_value("hero_3", ""),
        ],
        "banners": banners,
        "video": get_config_value("bg_video_path", ""),
        "bg_image": get_config_value("bg_image_path", ""),
    })


def _mask_ticker_name(order_obj) -> str:
    """Nombre censurado para el ticker público: nick del jugador si existe,
    si no el ID de jugador; siempre 2 caracteres visibles + ***."""
    raw = (order_obj.customer_name or "").strip()
    cid = (order_obj.customer_id or "").strip()
    # customer_name puede traer un email (fallback al crear la orden) — quedarse con el prefijo
    if "@" in raw:
        raw = raw.split("@")[0].strip()
    # Si no hay nombre real, usar el ID de jugador
    if not raw or raw == cid:
        raw = cid
    if not raw:
        raw = ((order_obj.name or "").strip() or (order_obj.email or "").split("@")[0]).strip()
    if not raw:
        return "an***"
    return f"{raw[:2]}***"


@app.route("/store/recent-recharges")
def store_recent_recharges():
    """Public: últimas recargas de juegos con recarga automática, para el ticker del home.

    Solo se incluyen órdenes entregadas/aprobadas cuyos items tienen mapeo
    automático activo. El nombre/ID se censura en el servidor — nunca sale completo.
    """
    try:
        auto_item_ids = [
            int(m.store_item_id)
            for m in RevendedoresItemMapping.query.filter_by(auto_enabled=True, active=True).all()
        ]
    except Exception:
        auto_item_ids = []

    out = []
    if auto_item_ids:
        try:
            orders = (
                Order.query
                .filter(Order.status.in_(("delivered", "approved")))
                .filter(Order.item_id.in_(auto_item_ids))
                .order_by(Order.id.desc())
                .limit(12)
                .all()
            )
        except Exception:
            orders = []

        item_ids = sorted({int(o.item_id) for o in orders if o.item_id})
        items_by_id = {}
        pkgs_by_id = {}
        if item_ids:
            try:
                items_by_id = {
                    int(it.id): it
                    for it in GamePackageItem.query.filter(GamePackageItem.id.in_(item_ids)).all()
                }
                pkg_ids = sorted({int(it.store_package_id) for it in items_by_id.values()})
                pkgs_by_id = {
                    int(p.id): p
                    for p in StorePackage.query.filter(StorePackage.id.in_(pkg_ids)).all()
                }
            except Exception:
                items_by_id = {}
                pkgs_by_id = {}

        for o in orders:
            try:
                it = items_by_id.get(int(o.item_id or 0))
                pkg = pkgs_by_id.get(int(it.store_package_id or 0)) if it else None
                product = (it.title or "").strip() if it else ""
                # Títulos numéricos (ej. "1166") se complementan con la subcategoría ("Diamantes")
                if it and pkg and re.fullmatch(r"[\d\s\.,\+xX]+", product or " "):
                    label = (pkg.subcat_label_b if it.is_subcat_b else pkg.subcat_label_a) or ""
                    product = f"{product} {label}".strip()
                if not product:
                    product = "Producto"
                out.append({
                    "id": o.id,
                    "user": _mask_ticker_name(o),
                    "product": product,
                    "game": (pkg.name or "").strip() if pkg else "",
                    "created_at": o.created_at.isoformat() if o.created_at else "",
                })
            except Exception:
                continue

    resp = jsonify({"ok": True, "recharges": out})
    resp.headers["Cache-Control"] = "public, max-age=20"
    return resp


@app.route("/store/rate")
def store_rate():
    """Public endpoint: returns the configured exchange rate (BsD per 1 USD)."""
    try:
        rate_str = get_config_value("exchange_rate_bsd_per_usd", "")
        rate = float(rate_str) if rate_str else 0.0
    except Exception:
        rate = 0.0
    resp = jsonify({"rate_bsd_per_usd": rate, "pm_fee_percent": _pm_fee_percent()})
    # Avoid browser/proxy caching so updates from Admin reflect immediately
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@app.route("/store/payments")
def store_payments():
    """Public: payment method configuration used by details page."""
    data = {
        "pm_bank": get_config_value("pm_bank", ""),
        "pm_name": get_config_value("pm_name", ""),
        "pm_phone": get_config_value("pm_phone", ""),
        "pm_id": get_config_value("pm_id", ""),
        "binance_email": get_config_value("binance_email", ""),
        "binance_phone": get_config_value("binance_phone", ""),
        "pm_image_path": get_config_value("pm_image_path", ""),
        "binance_image_path": get_config_value("binance_image_path", ""),
        "pm_qr_path": get_config_value("pm_qr_path", ""),
        "binance_qr_path": get_config_value("binance_qr_path", ""),
        "binance_auto_enabled": get_config_value("binance_auto_enabled", "0"),
        "binance_pay_enabled": "1" if _binance_pay_enabled() else "0",
        "binance_pay_fee_percent": _binance_pay_fee_percent(),
        "pm_fee_percent": _pm_fee_percent(),
        "payment_verification_provider": _payment_verification_provider(),
        "pabilo_auto_verify_enabled": get_config_value("pabilo_auto_verify_enabled", "0"),
        "pabilo_method": get_config_value("pabilo_method", "pm"),
        "pabilo_enforce_method": get_config_value("pabilo_enforce_method", "1"),
        "pabilo_default_movement_type": get_config_value("pabilo_default_movement_type", ""),
        "ubii_method": get_config_value("ubii_method", "pm"),
    }
    if data["payment_verification_provider"] == "bdv":
        data["bdv_banks"] = [{"code": code, "name": name} for code, name in BDV_BANKS]
        data["bdv_max_payment_age_days"] = _BDV_MAX_PAYMENT_AGE_DAYS
    return jsonify({"ok": True, "payments": data})


@app.route("/store/item/<int:item_id>/automation-check", methods=["GET"])
def store_item_automation_check(item_id: int):
    method = _pabilo_normalize_method(request.args.get("method") or "pm")
    mapping = RevendedoresItemMapping.query.filter(
        RevendedoresItemMapping.store_item_id == item_id,
        RevendedoresItemMapping.active == True,
        (
            (RevendedoresItemMapping.auto_enabled == True)
            | (RevendedoresItemMapping.direct_to_script == True)
        ),
    ).first()
    auto_recharge = mapping is not None
    pabilo_cfg = _pabilo_config()
    configured_method = _pabilo_normalize_method(pabilo_cfg.get("method") or "pm")
    collect_payer_data = bool(auto_recharge and pabilo_cfg.get("enabled") and method == configured_method)
    return jsonify({
        "ok": True,
        "auto_recharge": auto_recharge,
        "pabilo_enabled": bool(pabilo_cfg.get("enabled")),
        "pabilo_method": configured_method,
        "collect_payer_data": collect_payer_data,
    })


@app.route("/webhook-ubii", methods=["POST"])
def webhook_ubii():
    cfg = _ubii_config()
    if not cfg.get("enabled"):
        return jsonify({"status": "error", "message": "La verificación Ubii no está activa"}), 503

    raw_body = request.get_data(cache=True, as_text=True) or ""
    debug_enabled = (request.args.get("debug") or request.headers.get("X-Ubii-Debug") or "").strip().lower() in {"1", "true", "yes", "on"}
    request_json = request.get_json(silent=True)
    payload = request_json
    if not isinstance(payload, dict):
        payload = request.form.to_dict(flat=True) if request.form else {}
    if not isinstance(payload, dict):
        payload = {}
    initial_payload = dict(payload)

    configured_secret = str(cfg.get("webhook_secret") or "").strip()
    if configured_secret:
        provided_secret = (request.headers.get("X-Webhook-Secret") or request.args.get("secret") or "").strip()
        if provided_secret != configured_secret:
            return jsonify({"status": "error", "message": "Secret de webhook inválido"}), 401

    extracted = _ubii_extract_notification_data(payload, cfg)
    fallback_payload = {}
    if extracted.get("amount") is None or not extracted.get("reference"):
        stripped_body = str(raw_body or "").strip()
        if stripped_body:
            parsed_form = urllib.parse.parse_qs(stripped_body, keep_blank_values=True)
            for key, values in parsed_form.items():
                if not values:
                    continue
                fallback_payload[str(key)] = str(values[-1])
            if not fallback_payload:
                text_field = str(cfg.get("text_field") or "texto").strip() or "texto"
                fallback_payload[text_field] = stripped_body
                if text_field != "texto":
                    fallback_payload["texto"] = stripped_body

        if fallback_payload:
            fallback_extracted = _ubii_extract_notification_data({**payload, **fallback_payload}, cfg)
            if fallback_extracted.get("text"):
                extracted = fallback_extracted

    if debug_enabled:
        return jsonify({
            "status": "debug",
            "request": {
                "content_type": request.content_type,
                "mimetype": request.mimetype,
                "raw_body": raw_body,
                "json": request_json if isinstance(request_json, dict) else request_json,
                "form": request.form.to_dict(flat=True) if request.form else {},
                "args": request.args.to_dict(flat=True) if request.args else {},
            },
            "config": {
                "enabled": bool(cfg.get("enabled")),
                "method": cfg.get("method"),
                "text_field": cfg.get("text_field"),
                "amount_regex": cfg.get("amount_regex"),
                "reference_regex": cfg.get("reference_regex"),
            },
            "payload": {
                "initial": initial_payload,
                "fallback": fallback_payload,
                "final": {**initial_payload, **fallback_payload} if fallback_payload else initial_payload,
            },
            "extracted": {
                "text": extracted.get("text") or "",
                "amount_raw": extracted.get("amount_raw") or "",
                "amount": str(extracted.get("amount") or ""),
                "reference": extracted.get("reference") or "",
            },
        }), 200

    if not extracted.get("text") and extracted.get("amount") is None and not extracted.get("reference"):
        return jsonify({"status": "error", "message": "No data received"}), 400
    if extracted.get("amount") is None or not extracted.get("reference"):
        return jsonify({"status": "error", "message": "Formato no reconocido"}), 400

    order_obj, match_message, already_processed = _ubii_find_matching_order(
        extracted.get("reference") or "",
        extracted.get("amount"),
        cfg.get("method") or "pm",
    )
    if not order_obj:
        return jsonify({
            "status": "ignored",
            "message": match_message,
            "data": {
                "monto": extracted.get("amount_raw") or "No encontrado",
                "referencia": extracted.get("reference") or "No encontrada",
            },
        }), 200

    if already_processed:
        return jsonify({
            "status": "success",
            "message": match_message,
            "order_id": order_obj.id,
            "data": {
                "monto": extracted.get("amount_raw") or "No encontrado",
                "referencia": extracted.get("reference") or "No encontrada",
            },
        }), 200

    result = _ubii_verify_and_update_order(order_obj, extracted, payload=payload)
    return jsonify({
        "status": "success",
        "message": result.get("message") or "Pago verificado",
        "order_id": order_obj.id,
        "data": {
            "monto": extracted.get("amount_raw") or "No encontrado",
            "referencia": extracted.get("reference") or "No encontrada",
        },
    }), 200


 

# ==============================
# Admin: Config APIs
# ==============================
@app.route("/admin/config/logo", methods=["GET"])
def admin_config_logo_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "logo_path": get_config_value("logo_path", "")})


@app.route("/admin/config/logo", methods=["POST"])
def admin_config_logo_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        set_config_values({"logo_path": (data.get("logo_path") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar logo: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/site_name", methods=["GET"])
def admin_config_site_name_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "site_name": get_config_value("site_name", "InefableStore")})


@app.route("/admin/config/site_name", methods=["POST"])
def admin_config_site_name_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    site_name = (data.get("site_name") or "").strip()
    if not site_name:
        return jsonify({"ok": False, "error": "El nombre del sitio no puede estar vacío"}), 400
    try:
        set_config_values({"site_name": site_name})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar nombre del sitio: {exc}"}), 500
    return jsonify({"ok": True, "site_name": site_name})


@app.route("/admin/config/mid_banner", methods=["GET"])
def admin_config_mid_banner_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "mid_banner_path": get_config_value("mid_banner_path", "")})


@app.route("/admin/config/mid_banner", methods=["POST"])
def admin_config_mid_banner_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        set_config_values({"mid_banner_path": (data.get("mid_banner_path") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar banner: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/thanks_image", methods=["GET"])
def admin_config_thanks_image_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "thanks_image_path": get_config_value("thanks_image_path", "")})


@app.route("/admin/config/thanks_image", methods=["POST"])
def admin_config_thanks_image_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        set_config_values({"thanks_image_path": (data.get("thanks_image_path") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar imagen de gracias: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/bg_video", methods=["GET"])
def admin_config_bg_video_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "bg_video_path": get_config_value("bg_video_path", "")})


@app.route("/admin/config/bg_video", methods=["POST"])
def admin_config_bg_video_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        set_config_values({"bg_video_path": (data.get("bg_video_path") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar video: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/bg_image", methods=["GET"])
def admin_config_bg_image_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "bg_image_path": get_config_value("bg_image_path", "")})


@app.route("/admin/config/bg_image", methods=["POST"])
def admin_config_bg_image_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        set_config_values({"bg_image_path": (data.get("bg_image_path") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar imagen de fondo: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/bg_video/upload", methods=["POST"])
def admin_config_bg_video_upload():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    file = request.files.get("video")
    if not file or file.filename == "":
        return jsonify({"ok": False, "error": "Archivo requerido"}), 400
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in VIDEO_ALLOWED_EXTENSIONS:
        return jsonify({"ok": False, "error": "Formato no permitido (usa MP4 o WebM)"}), 400
    if request.content_length and request.content_length > BG_VIDEO_MAX_BYTES:
        return jsonify({"ok": False, "error": "El video supera el máximo de 50MB. Comprímelo antes de subirlo"}), 400
    fname = secure_filename(file.filename)
    ts = now_ve().strftime("%Y%m%d%H%M%S%f")
    base, fext = os.path.splitext(fname)
    fname = f"{base}_{ts}{fext}"
    try:
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    except Exception:
        pass
    fpath = os.path.join(app.config["UPLOAD_FOLDER"], fname)
    file.save(fpath)
    public_path = f"{app.config['UPLOAD_URL_PREFIX'].rstrip('/')}/{fname}"
    # Borrar el video anterior del disco para no acumular archivos grandes
    old_path = get_config_value("bg_video_path", "")
    try:
        old_name = os.path.basename(old_path or "")
        if old_name and old_name != fname:
            old_fpath = os.path.join(app.config["UPLOAD_FOLDER"], old_name)
            if os.path.isfile(old_fpath):
                os.remove(old_fpath)
    except Exception:
        pass
    try:
        set_config_values({"bg_video_path": public_path})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar video: {exc}"}), 500
    return jsonify({"ok": True, "bg_video_path": public_path})


@app.route("/admin/config/rate", methods=["GET"])
def admin_config_rate_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "rate_bsd_per_usd": get_config_value("exchange_rate_bsd_per_usd", "")})


@app.route("/admin/config/rate", methods=["POST"])
def admin_config_rate_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        set_config_values({"exchange_rate_bsd_per_usd": (data.get("rate_bsd_per_usd") or "").strip()})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar tasa: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/payments", methods=["GET"])
def admin_config_payments_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({
        "ok": True,
        "pm_bank": get_config_value("pm_bank", ""),
        "pm_name": get_config_value("pm_name", ""),
        "pm_phone": get_config_value("pm_phone", ""),
        "pm_id": get_config_value("pm_id", ""),
        "binance_email": get_config_value("binance_email", ""),
        "binance_phone": get_config_value("binance_phone", ""),
        "pm_image_path": get_config_value("pm_image_path", ""),
        "binance_image_path": get_config_value("binance_image_path", ""),
        "pm_qr_path": get_config_value("pm_qr_path", ""),
        "binance_qr_path": get_config_value("binance_qr_path", ""),
        "binance_auto_enabled": get_config_value("binance_auto_enabled", "0"),
        "binance_pay_enabled": get_config_value("binance_pay_enabled", "0"),
        "binance_pay_fee_percent": _binance_pay_fee_percent(),
        "pm_fee_percent": _pm_fee_percent(),
        "binance_pay_configured": _binance_pay_configured(),
        "binance_pay_webhook_path": "/webhook-binance-pay",
        "payment_verification_provider": _payment_verification_provider(),
        "pabilo_auto_verify_enabled": get_config_value("pabilo_auto_verify_enabled", "0"),
        "pabilo_api_key": get_config_value("pabilo_api_key", ""),
        "pabilo_user_bank_id": get_config_value("pabilo_user_bank_id", ""),
        "pabilo_pm_user_bank_id": get_config_value("pabilo_pm_user_bank_id", ""),
        "pabilo_binance_user_bank_id": get_config_value("pabilo_binance_user_bank_id", ""),
        "pabilo_method": get_config_value("pabilo_method", "pm"),
        "pabilo_base_url": get_config_value("pabilo_base_url", os.environ.get("PABILO_BASE_URL", "https://api.pabilo.app")),
        "pabilo_timeout_seconds": get_config_value("pabilo_timeout_seconds", os.environ.get("PABILO_TIMEOUT", "30")),
        "pabilo_enforce_method": get_config_value("pabilo_enforce_method", "1"),
        "pabilo_default_movement_type": get_config_value("pabilo_default_movement_type", ""),
        "ubii_method": get_config_value("ubii_method", "pm"),
        "ubii_text_field": get_config_value("ubii_text_field", "texto"),
        "ubii_amount_regex": get_config_value("ubii_amount_regex", r"Bs\.\s*([\d\.,]+)"),
        "ubii_reference_regex": _ubii_normalize_reference_regex(get_config_value("ubii_reference_regex", r"referencia\D*(\d+)")),
        "ubii_webhook_secret": get_config_value("ubii_webhook_secret", ""),
        "ubii_webhook_path": "/webhook-ubii",
        "bdv_has_api_key": bool(_bdv_config().get("api_key")),
        "bdv_phone_destino": _bdv_config().get("phone_destino") or "",
        "bdv_base_url": _bdv_config().get("base_url") or "",
    })


@app.route("/admin/config/payments", methods=["POST"])
def admin_config_payments_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    values = {
        "pm_bank": (data.get("pm_bank") or "").strip(),
        "pm_name": (data.get("pm_name") or "").strip(),
        "pm_phone": (data.get("pm_phone") or "").strip(),
        "pm_id": (data.get("pm_id") or "").strip(),
        "binance_email": (data.get("binance_email") or "").strip(),
        "binance_phone": (data.get("binance_phone") or "").strip(),
        "pm_image_path": (data.get("pm_image_path") or "").strip(),
        "binance_image_path": (data.get("binance_image_path") or "").strip(),
        "pm_qr_path": (data.get("pm_qr_path") or "").strip(),
        "binance_qr_path": (data.get("binance_qr_path") or "").strip(),
        "binance_auto_enabled": "1" if data.get("binance_auto_enabled") else "0",
        "binance_pay_enabled": "1" if data.get("binance_pay_enabled") else "0",
        "binance_pay_fee_percent": _normalize_fee_percent(data.get("binance_pay_fee_percent")),
        "pm_fee_percent": _normalize_fee_percent(data.get("pm_fee_percent", "0")),
        "pabilo_auto_verify_enabled": "1" if data.get("pabilo_auto_verify_enabled") else "0",
        "pabilo_api_key": (data.get("pabilo_api_key") or "").strip(),
        "pabilo_user_bank_id": (data.get("pabilo_user_bank_id") or "").strip(),
        "pabilo_pm_user_bank_id": (data.get("pabilo_pm_user_bank_id") or "").strip(),
        "pabilo_binance_user_bank_id": (data.get("pabilo_binance_user_bank_id") or "").strip(),
        "ubii_text_field": (data.get("ubii_text_field") or "texto").strip() or "texto",
        "ubii_amount_regex": (data.get("ubii_amount_regex") or r"Bs\.\s*([\d\.,]+)").strip() or r"Bs\.\s*([\d\.,]+)",
        "ubii_reference_regex": _ubii_normalize_reference_regex((data.get("ubii_reference_regex") or r"referencia\D*(\d+)").strip() or r"referencia\D*(\d+)"),
        "ubii_webhook_secret": (data.get("ubii_webhook_secret") or "").strip(),
    }
    provider = (data.get("payment_verification_provider") or "").strip().lower()
    if provider not in ("", "pabilo", "ubii", "bdv"):
        provider = ""
    values["payment_verification_provider"] = provider
    values["ubii_auto_verify_enabled"] = "1" if provider == "ubii" else "0"
    pabilo_method = (data.get("pabilo_method") or "pm").strip().lower()
    if pabilo_method not in ("pm", "binance"):
        pabilo_method = "pm"
    values["pabilo_method"] = pabilo_method
    selected_user_bank_id = values.get("pabilo_pm_user_bank_id", "") if pabilo_method == "pm" else values.get("pabilo_binance_user_bank_id", "")
    values["pabilo_user_bank_id"] = selected_user_bank_id or values.get("pabilo_user_bank_id", "")
    values["pabilo_base_url"] = (data.get("pabilo_base_url") or "").strip()
    timeout_raw = (data.get("pabilo_timeout_seconds") or "").strip()
    try:
        timeout_val = str(max(int(timeout_raw or "30"), 5))
    except Exception:
        timeout_val = "30"
    values["pabilo_timeout_seconds"] = timeout_val
    values["pabilo_enforce_method"] = "1" if data.get("pabilo_enforce_method", True) else "0"
    default_movement_type = (data.get("pabilo_default_movement_type") or "").strip().upper()
    if default_movement_type not in ("", "GENERIC", "MOVIL_PAY", "TRANSFER"):
        default_movement_type = ""
    values["pabilo_default_movement_type"] = default_movement_type
    ubii_method = (data.get("ubii_method") or "pm").strip().lower()
    if ubii_method not in ("pm", "binance"):
        ubii_method = "pm"
    values["ubii_method"] = ubii_method
    try:
        set_config_values(values)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar configuración de pagos: {exc}"}), 500
    return jsonify({
        "ok": True,
        "saved": {
            "pm_bank": values.get("pm_bank", ""),
            "pm_name": values.get("pm_name", ""),
            "pm_phone": values.get("pm_phone", ""),
            "pm_id": values.get("pm_id", ""),
            "binance_email": values.get("binance_email", ""),
            "binance_phone": values.get("binance_phone", ""),
            "pm_image_path": values.get("pm_image_path", ""),
            "binance_image_path": values.get("binance_image_path", ""),
            "pm_qr_path": values.get("pm_qr_path", ""),
            "binance_qr_path": values.get("binance_qr_path", ""),
            "binance_auto_enabled": values.get("binance_auto_enabled", "0"),
            "binance_pay_enabled": values.get("binance_pay_enabled", "0"),
            "binance_pay_fee_percent": float(values.get("binance_pay_fee_percent", "1")),
            "payment_verification_provider": values.get("payment_verification_provider", ""),
            "pabilo_auto_verify_enabled": values.get("pabilo_auto_verify_enabled", "0"),
            "pabilo_api_key": values.get("pabilo_api_key", ""),
            "pabilo_user_bank_id": values.get("pabilo_user_bank_id", ""),
            "pabilo_pm_user_bank_id": values.get("pabilo_pm_user_bank_id", ""),
            "pabilo_binance_user_bank_id": values.get("pabilo_binance_user_bank_id", ""),
            "pabilo_method": values.get("pabilo_method", "pm"),
            "pabilo_base_url": values.get("pabilo_base_url", ""),
            "pabilo_timeout_seconds": values.get("pabilo_timeout_seconds", "30"),
            "pabilo_enforce_method": values.get("pabilo_enforce_method", "1"),
            "pabilo_default_movement_type": values.get("pabilo_default_movement_type", ""),
            "ubii_method": values.get("ubii_method", "pm"),
            "ubii_text_field": values.get("ubii_text_field", "texto"),
            "ubii_amount_regex": values.get("ubii_amount_regex", r"Bs\.\s*([\d\.,]+)"),
            "ubii_reference_regex": _ubii_normalize_reference_regex(values.get("ubii_reference_regex", r"referencia\D*(\d+)")),
            "ubii_webhook_secret": values.get("ubii_webhook_secret", ""),
            "ubii_webhook_path": "/webhook-ubii",
        }
    })


@app.route("/admin/config/mail", methods=["GET"])
def admin_config_mail_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({
        "ok": True,
        "mail_user": MAIL_USER,
        "admin_notify_email": get_config_value("admin_notify_email", ADMIN_NOTIFY_EMAIL or ADMIN_EMAIL)
    })


@app.route("/admin/config/mail", methods=["POST"])
def admin_config_mail_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    email = (data.get("admin_notify_email") or "").strip()
    if not email:
        return jsonify({"ok": False, "error": "Email requerido"}), 400
    try:
        set_config_values({"admin_notify_email": email})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar correo: {exc}"}), 500
    return jsonify({"ok": True, "admin_notify_email": email})


@app.route("/admin/config/mail/test", methods=["POST"])
def admin_config_mail_test():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    to = (data.get("to") or "").strip()
    subject = (data.get("subject") or "").strip() or "Prueba de correo"
    body = (data.get("body") or "").strip() or "Mensaje de prueba"
    if not to:
        return jsonify({"ok": False, "error": "Destino requerido"}), 400
    send_email_async(to, subject, body)
    return jsonify({"ok": True, "to": to})


@app.route("/admin/config/hero", methods=["GET"])
def admin_config_hero_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    out = {"ok": True}
    for n in range(1, 5):
        out[f"hero_{n}"] = get_config_value(f"hero_{n}", "")
        out[f"banner_{n}_tag"] = get_config_value(f"banner_{n}_tag", "")
        out[f"banner_{n}_title"] = get_config_value(f"banner_{n}_title", "")
        out[f"banner_{n}_sub"] = get_config_value(f"banner_{n}_sub", "")
    return jsonify(out)


@app.route("/admin/config/hero", methods=["POST"])
def admin_config_hero_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        values = {}
        for n in range(1, 5):
            values[f"hero_{n}"] = (data.get(f"hero_{n}") or "").strip()
            values[f"banner_{n}_tag"] = (data.get(f"banner_{n}_tag") or "").strip()
            values[f"banner_{n}_title"] = (data.get(f"banner_{n}_title") or "").strip()
            values[f"banner_{n}_sub"] = (data.get(f"banner_{n}_sub") or "").strip()
        set_config_values(values)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar carrusel: {exc}"}), 500
    return jsonify({"ok": True})


@app.route("/admin/config/ruleta", methods=["GET"])
def admin_config_ruleta_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    try:
        gid = int(request.args.get("gid") or 0)
    except Exception:
        gid = 0
    if gid <= 0:
        return jsonify({"ok": False, "error": "Falta el juego (gid)"}), 400
    cfg = _ruleta_config_for_game(gid)
    try:
        spin_counter = int(get_config_value(f"ruleta_g{gid}_spin_counter", "0") or 0)
    except Exception:
        spin_counter = 0
    return jsonify({
        "ok": True,
        **cfg,
        "prizes": _ruleta_prizes_payload(cfg),
        "spin_counter": spin_counter,
    })


@app.route("/admin/config/ruleta/all", methods=["GET"])
def admin_config_ruleta_all():
    """Resumen de todas las ruletas configuradas (una por juego)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    out = []
    for pkg in StorePackage.query.order_by(StorePackage.name.asc()).all():
        explicit = get_config_value(f"ruleta_g{pkg.id}_enabled", "") != ""
        cfg = _ruleta_config_for_game(pkg.id)
        # Mostrar el juego si tiene config propia guardada o hereda la global vieja
        if not explicit and not cfg["enabled"]:
            continue
        try:
            spin_counter = int(get_config_value(f"ruleta_g{pkg.id}_spin_counter", "0") or 0)
        except Exception:
            spin_counter = 0
        prizes = _ruleta_prizes_payload(cfg)
        out.append({
            "gid": pkg.id,
            "game": pkg.name,
            "enabled": bool(cfg["enabled"] and prizes),
            "cost_points": cfg["cost_points"],
            "spins_to_win": cfg["spins_to_win"],
            "spin_counter": spin_counter,
            "prizes": [p["title"] for p in prizes],
        })
    return jsonify({"ok": True, "ruletas": out})


@app.route("/admin/config/ruleta", methods=["POST"])
def admin_config_ruleta_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    try:
        gid = int(data.get("gid") or 0)
    except Exception:
        gid = 0
    if gid <= 0 or not StorePackage.query.get(gid):
        return jsonify({"ok": False, "error": "Elige el juego de la ruleta"}), 400
    try:
        cost = max(int(float(data.get("cost_points") or 0)), 0)
    except Exception:
        cost = 0
    try:
        spins_to_win = max(int(float(data.get("spins_to_win") or 0)), 1)
    except Exception:
        spins_to_win = 35
    ids = []
    raw_ids = data.get("prize_item_ids")
    if isinstance(raw_ids, list):
        for v in raw_ids:
            try:
                iv = int(v)
                if iv > 0 and iv not in ids:
                    ids.append(iv)
            except Exception:
                continue
    values = {
        f"ruleta_g{gid}_enabled": "1" if data.get("enabled") else "0",
        f"ruleta_g{gid}_cost_points": str(cost),
        f"ruleta_g{gid}_spins_to_win": str(spins_to_win),
        f"ruleta_g{gid}_prize_item_ids": ",".join(str(i) for i in ids),
    }
    if data.get("reset_counter"):
        values[f"ruleta_g{gid}_spin_counter"] = "0"
    # Si la config global vieja apuntaba a este juego, apagarla: ya migró a por-juego
    legacy = _ruleta_legacy_config()
    if legacy["enabled"] and legacy["prize_item_ids"]:
        first = GamePackageItem.query.get(int(legacy["prize_item_ids"][0]))
        if first and int(first.store_package_id) == gid:
            values["ruleta_enabled"] = "0"
    try:
        set_config_values(values)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar la ruleta: {exc}"}), 500
    return jsonify({"ok": True})


# ==============================
# Admin: Usuarios registrados (datos + puntos)
# ==============================
@app.route("/admin/users", methods=["GET"])
def admin_users_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    q = (request.args.get("q") or "").strip().lower()
    query = User.query
    if q:
        from sqlalchemy import or_
        like = f"%{q}%"
        query = query.filter(or_(
            db.func.lower(User.email).like(like),
            db.func.lower(User.name).like(like),
            User.phone.like(like),
        ))
    rows = query.order_by(User.id.desc()).limit(200).all()
    # Acreditar puntos pendientes de lo que se liste (mantiene el saldo al día)
    out = []
    for row in rows:
        out.append({
            "id": row.id,
            "name": row.name or "",
            "email": row.email,
            "phone": row.phone or "",
            "points": _sync_user_points(row),
            "created_at": row.created_at.isoformat() if row.created_at else "",
        })
    return jsonify({"ok": True, "users": out})


@app.route("/admin/users/<int:user_id>", methods=["POST"])
def admin_users_update(user_id: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    row = db.session.get(User, user_id)
    if not row:
        return jsonify({"ok": False, "error": "Usuario no existe"}), 404
    data = request.get_json(silent=True) or {}
    if "name" in data:
        row.name = (data.get("name") or "").strip()
    if "phone" in data:
        row.phone = (data.get("phone") or "").strip()
    if "email" in data:
        email = (data.get("email") or "").strip()
        if email and email.lower() != (row.email or "").lower():
            exists = User.query.filter(db.func.lower(User.email) == email.lower(), User.id != row.id).first()
            if exists:
                return jsonify({"ok": False, "error": "Ese email ya está registrado"}), 400
            row.email = email
    if "points" in data:
        try:
            row.points = max(int(float(data.get("points") or 0)), 0)
        except Exception:
            pass
    db.session.commit()
    return jsonify({"ok": True})


# ==============================
# Admin: Images APIs
# ==============================
@app.route("/admin/config/active_login_game", methods=["GET"])
def admin_config_active_login_game_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "active_login_game_id": get_config_value("active_login_game_id", "")})


@app.route("/admin/config/active_login_game", methods=["POST"])
def admin_config_active_login_game_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    val = (data.get("active_login_game_id") or "").strip()
    # allow empty to disable
    try:
        set_config_values({"active_login_game_id": val})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar juego activo: {exc}"}), 500
    return jsonify({"ok": True, "active_login_game_id": val})


@app.route("/admin/config/bs_package_id", methods=["GET"])
def admin_config_bs_package_id_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "bs_package_id": get_config_value("bs_package_id", "")})


@app.route("/admin/config/bs_package_id", methods=["POST"])
def admin_config_bs_package_id_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    val = (data.get("bs_package_id") or "").strip()
    try:
        set_config_values({"bs_package_id": val})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar bs_package_id: {exc}"}), 500
    return jsonify({"ok": True, "bs_package_id": val})


@app.route("/admin/config/bs_server_id", methods=["GET"])
def admin_config_bs_server_id_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "bs_server_id": get_config_value("bs_server_id", "-1")})


@app.route("/admin/config/bs_server_id", methods=["POST"])
def admin_config_bs_server_id_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    val = (data.get("bs_server_id") or "").strip()
    try:
        set_config_values({"bs_server_id": val})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar bs_server_id: {exc}"}), 500
    return jsonify({"ok": True, "bs_server_id": val})


@app.route("/admin/config/ml_package_id", methods=["GET"])
def admin_config_ml_package_id_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "ml_package_id": get_config_value("ml_package_id", "")})


@app.route("/admin/config/ml_package_id", methods=["POST"])
def admin_config_ml_package_id_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    val = (data.get("ml_package_id") or "").strip()
    try:
        set_config_values({"ml_package_id": val})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar ml_package_id: {exc}"}), 500
    return jsonify({"ok": True, "ml_package_id": val})


@app.route("/admin/config/ml_smile_pid", methods=["GET"])
def admin_config_ml_smile_pid_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify({"ok": True, "ml_smile_pid": get_config_value("ml_smile_pid", "")})


@app.route("/admin/config/ml_smile_pid", methods=["POST"])
def admin_config_ml_smile_pid_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    val = (data.get("ml_smile_pid") or "").strip()
    try:
        set_config_values({"ml_smile_pid": val})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"No se pudo guardar ml_smile_pid: {exc}"}), 500
    return jsonify({"ok": True, "ml_smile_pid": val})


# ==============================
# Admin: Verificación de ID por Revendedores
# ==============================
def _rev_verify_admin_payload():
    rev_map = _rev_verify_map()
    nombres = {str(p.id): p.name for p in StorePackage.query.filter(StorePackage.id.in_([int(k) for k in rev_map if k.isdigit()] or [0])).all()}
    return {
        "ok": True,
        "types": [{"key": k, "label": v["label"], "requires_zone": v["requires_zone"]} for k, v in REV_VERIFY_GAMES.items()],
        "games": [
            {
                "store_package_id": int(k),
                "name": nombres.get(k, f"Juego #{k} (borrado)"),
                "game": v,
                "game_label": REV_VERIFY_GAMES[v]["label"],
                "requires_zone": REV_VERIFY_GAMES[v]["requires_zone"],
            }
            for k, v in sorted(rev_map.items(), key=lambda kv: nombres.get(kv[0], "").lower()) if k.isdigit()
        ],
        "configured": bool((os.environ.get("REVENDEDORES_BASE_URL") or os.environ.get("WEBB_URL")) and (os.environ.get("REVENDEDORES_API_KEY") or os.environ.get("WEBB_API_KEY"))),
    }


@app.route("/admin/rev-verify", methods=["GET"])
def admin_rev_verify_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify(_rev_verify_admin_payload())


@app.route("/admin/rev-verify", methods=["POST"])
def admin_rev_verify_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    game = str(data.get("game") or "").strip()
    try:
        gid = int(data.get("store_package_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Elige un juego"}), 400
    if game not in REV_VERIFY_GAMES:
        return jsonify({"ok": False, "error": "Tipo de juego inválido"}), 400
    if not StorePackage.query.get(gid):
        return jsonify({"ok": False, "error": "El juego no existe"}), 404
    rev_map = _rev_verify_map()
    rev_map[str(gid)] = game
    set_config_value("rev_verify_games", json.dumps(rev_map))
    return jsonify(_rev_verify_admin_payload())


@app.route("/admin/rev-verify/<int:gid>", methods=["DELETE"])
def admin_rev_verify_delete(gid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rev_map = _rev_verify_map()
    rev_map.pop(str(gid), None)
    set_config_value("rev_verify_games", json.dumps(rev_map))
    return jsonify(_rev_verify_admin_payload())


@app.route("/admin/rev-verify/test", methods=["POST"])
def admin_rev_verify_test():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    game = str(data.get("game") or "").strip()
    if game not in REV_VERIFY_GAMES:
        return jsonify({"ok": False, "error": "Tipo de juego inválido"}), 400
    payload, status = _rev_verify_lookup(game, str(data.get("uid") or ""), str(data.get("zid") or ""))
    return jsonify(payload), status


# ==============================
# Admin: Smile.One Connections CRUD
# ==============================
@app.route("/admin/smileone/connections", methods=["GET"])
def admin_smileone_connections_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    conns = SmileOneConnection.query.order_by(SmileOneConnection.id.asc()).all()
    return jsonify({"ok": True, "connections": [{
        "id": c.id,
        "name": c.name,
        "page_url": c.page_url,
        "store_package_id": c.store_package_id,
        "smile_pid": c.smile_pid or "",
        "server_id": c.server_id or "-1",
        "product_slug": c.product_slug or "",
        "requires_zone": bool(c.requires_zone),
        "active": bool(c.active),
    } for c in conns]})


@app.route("/admin/smileone/connections", methods=["POST"])
def admin_smileone_connections_create():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    page_url = (data.get("page_url") or "").strip()
    store_pkg = data.get("store_package_id")
    smile_pid = (data.get("smile_pid") or "").strip()
    server_id = (data.get("server_id") or "-1").strip()
    product_slug = (data.get("product_slug") or "").strip()
    requires_zone = bool(data.get("requires_zone", False))
    if not name or not page_url or not store_pkg:
        return jsonify({"ok": False, "error": "Nombre, URL y Paquete son requeridos"}), 400
    try:
        store_pkg = int(store_pkg)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Paquete ID inválido"}), 400
    # Auto-derive product_slug from page_url if not given
    if not product_slug:
        # e.g. https://www.smile.one/br/merchant/game/bloodstrike?... -> bloodstrike
        # Acepta guiones y números: muchos juegos usan slugs como "honkai-star-rail".
        try:
            slug_part = page_url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            if slug_part and re.fullmatch(r"[A-Za-z0-9_-]+", slug_part):
                product_slug = slug_part
        except Exception:
            pass
    conn = SmileOneConnection(
        name=name, page_url=page_url, store_package_id=store_pkg,
        smile_pid=smile_pid, server_id=server_id, product_slug=product_slug,
        requires_zone=requires_zone, active=True,
    )
    db.session.add(conn)
    db.session.commit()
    return jsonify({"ok": True, "id": conn.id})


@app.route("/admin/smileone/connections/<int:cid>", methods=["PUT", "PATCH"])
def admin_smileone_connections_update(cid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    conn = SmileOneConnection.query.get(cid)
    if not conn:
        return jsonify({"ok": False, "error": "Conexión no encontrada"}), 404
    data = request.get_json(silent=True) or {}
    if "name" in data:
        conn.name = (data["name"] or "").strip()
    if "page_url" in data:
        conn.page_url = (data["page_url"] or "").strip()
    if "store_package_id" in data:
        try:
            conn.store_package_id = int(data["store_package_id"])
        except (ValueError, TypeError):
            pass
    if "smile_pid" in data:
        conn.smile_pid = (data["smile_pid"] or "").strip()
    if "server_id" in data:
        conn.server_id = (data["server_id"] or "-1").strip()
    if "product_slug" in data:
        conn.product_slug = (data["product_slug"] or "").strip()
    if "requires_zone" in data:
        conn.requires_zone = bool(data["requires_zone"])
    if "active" in data:
        conn.active = bool(data["active"])
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/admin/smileone/connections/<int:cid>", methods=["DELETE"])
def admin_smileone_connections_delete(cid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    conn = SmileOneConnection.query.get(cid)
    if not conn:
        return jsonify({"ok": False, "error": "Conexión no encontrada"}), 404
    db.session.delete(conn)
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/store/smileone/connections", methods=["GET"])
def store_smileone_connections_public():
    """Public endpoint: returns active SmileOne connection package IDs for the details page."""
    conns = SmileOneConnection.query.filter_by(active=True).all()
    return jsonify({"ok": True, "connections": [{
        "store_package_id": c.store_package_id,
        "requires_zone": bool(c.requires_zone),
    } for c in conns]})


def _allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def _save_capture(file) -> str:
    """Save a payment capture image to captures/ subfolder. Returns relative path."""
    if not file or not file.filename:
        return ""
    if not _allowed_file(file.filename):
        return ""
    fname = secure_filename(file.filename)
    ts = now_ve().strftime("%Y%m%d%H%M%S%f")
    fname = f"{ts}_{fname}"
    folder = os.path.join(app.config["UPLOAD_FOLDER"], "captures")
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception:
        pass
    file.save(os.path.join(folder, fname))
    return "captures/" + fname


def _capture_absolute_path(relative_path: str) -> str:
    safe_path = str(relative_path or "").strip()
    if not safe_path:
        return ""
    return os.path.join(app.config["UPLOAD_FOLDER"], safe_path)


def _receipt_reference_prompt() -> str:
    return (
        "Reglas estrictas:\n\n"
        "Responde UNICAMENTE con los digitos del numero de referencia.\n"
        "No incluyas palabras como Referencia o Confirmacion.\n"
        "El numero buscado puede aparecer con etiquetas como: Referencia, Numero de referencia, Nro. de referencia, Operacion, Numero de operacion, Nro. de operacion, Codigo de operacion, Transaccion, Comprobante o Confirmacion.\n"
        "Prioriza el numero de la operacion bancaria o de la transaccion del comprobante, aunque el banco use un nombre distinto para ese campo.\n"
        "Ignora montos, fechas, telefonos, cedulas, cuentas origen/destino y cualquier otro numero que no identifique la operacion.\n"
        "Si hay varios numeros, prioriza el asociado a la transaccion.\n"
        "Si la imagen no es un comprobante de pago o no tiene una referencia clara, responde exactamente ERROR_NO_DETECTADO.\n"
        "No inventes numeros; si no estas seguro al 100%, responde ERROR_NO_DETECTADO."
    )


def _genai_model():
    global _GENAI_MODEL, _GENAI_MODEL_READY
    if _GENAI_MODEL_READY:
        return _GENAI_MODEL
    if not GENAI_API_KEY:
        raise RuntimeError("GENAI_API_KEY no configurada")
    genai.configure(api_key=GENAI_API_KEY)
    return None


def _genai_candidate_model_names() -> list[str]:
    candidates = []
    for raw_name in (
        GENAI_MODEL_NAME,
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
    ):
        model_name = str(raw_name or "").strip()
        if model_name and model_name not in candidates:
            candidates.append(model_name)
    return candidates


def _is_genai_model_not_found_error(exc: Exception) -> bool:
    detail = str(exc or "").strip().lower()
    return bool(
        "404 models/" in detail
        or "is not found for api version" in detail
        or "not supported for generatecontent" in detail
    )


def _is_genai_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, (google_api_exceptions.TooManyRequests, google_api_exceptions.ResourceExhausted)):
        return True
    detail = str(exc or "").strip().lower()
    return bool(
        "too many requests" in detail
        or "429" in detail
        or "quota" in detail
        or "resource exhausted" in detail
        or "rate limit" in detail
    )


def _genai_extract_reference_with_retries(uploaded_file, prompt: str = ""):
    last_model_error = None
    last_retryable_error = None

    for attempt in range(3):
        should_retry = False
        for model_name in _genai_candidate_model_names():
            model = genai.GenerativeModel(model_name)
            try:
                response = model.generate_content([prompt or _receipt_reference_prompt(), uploaded_file])
            except Exception as exc:
                if _is_genai_model_not_found_error(exc):
                    last_model_error = exc
                    continue
                if _is_genai_retryable_error(exc):
                    last_retryable_error = exc
                    should_retry = True
                    break
                raise

            return model, response

        if should_retry and attempt < 2:
            time.sleep(2 ** attempt)
            continue
        if should_retry and last_retryable_error is not None:
            raise last_retryable_error
        if last_model_error is not None:
            raise RuntimeError(
                "Ningun modelo Gemini compatible estuvo disponible. "
                "Configura GENAI_MODEL con un nombre vigente, por ejemplo gemini-2.5-flash. "
                f"Detalle: {last_model_error}"
            )
        break

    return None, None


def _normalize_extracted_capture_reference(raw_value) -> str:
    text = str(raw_value or "").strip()
    if not text or text.upper() == "ERROR_NO_DETECTADO":
        return ""
    if text.isdigit() and 1 <= len(text) <= 21:
        return text[-6:]  # Take last 6 digits
    digit_groups = re.findall(r"\d+", text)
    if len(digit_groups) == 1 and 1 <= len(digit_groups[0]) <= 21:
        return digit_groups[0][-6:]  # Take last 6 digits
    return ""


def _capture_reference_file_fingerprint(capture_path: str) -> str:
    if not capture_path or not os.path.exists(capture_path):
        return ""
    hasher = hashlib.sha256()
    with open(capture_path, "rb") as capture_handle:
        for chunk in iter(lambda: capture_handle.read(1024 * 1024), b""):
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _capture_reference_cache_get(cache_key: str):
    if not cache_key:
        return None
    now_ts = time.time()
    with _CAPTURE_REFERENCE_CACHE_LOCK:
        entry = _CAPTURE_REFERENCE_CACHE.get(cache_key)
        if not entry:
            return None
        if float(entry.get("exp") or 0) <= now_ts:
            _CAPTURE_REFERENCE_CACHE.pop(cache_key, None)
            return None
        return {
            "reference": str(entry.get("reference") or ""),
            "status": str(entry.get("status") or "not_detected"),
        }


def _capture_reference_cache_set(cache_key: str, reference: str, status: str, ttl_seconds: int | None = None):
    if not cache_key:
        return
    ttl = int(ttl_seconds or _CAPTURE_REFERENCE_CACHE_TTL_SECONDS)
    if ttl <= 0:
        return
    with _CAPTURE_REFERENCE_CACHE_LOCK:
        _CAPTURE_REFERENCE_CACHE[cache_key] = {
            "reference": str(reference or ""),
            "status": str(status or "not_detected"),
            "exp": time.time() + ttl,
        }


def _genai_cooldown_remaining_seconds() -> int:
    remaining = int(round(float(_GENAI_COOLDOWN_UNTIL or 0) - time.time()))
    return remaining if remaining > 0 else 0


def _genai_activate_cooldown(reason: str = "", seconds: int | None = None):
    global _GENAI_COOLDOWN_UNTIL, _GENAI_COOLDOWN_REASON
    cooldown_seconds = max(int(seconds or _GENAI_RETRY_COOLDOWN_SECONDS), 1)
    _GENAI_COOLDOWN_UNTIL = time.time() + cooldown_seconds
    _GENAI_COOLDOWN_REASON = str(reason or "").strip()


def _extract_capture_reference(relative_path: str):
    global _GENAI_MODEL, _GENAI_MODEL_READY
    capture_path = _capture_absolute_path(relative_path)
    if not capture_path or not os.path.exists(capture_path):
        return "", "capture_not_found"
    try:
        cache_key = _capture_reference_file_fingerprint(capture_path)
    except Exception:
        cache_key = ""
    cached_result = _capture_reference_cache_get(cache_key)
    if cached_result is not None:
        return cached_result.get("reference") or "", cached_result.get("status") or "not_detected"
    if DEEPSEEK_API_KEY:
        try:
            with open(capture_path, "rb") as fh:
                ds_bytes = fh.read()
            ds_text = _deepseek_vision_text(
                ds_bytes, mimetypes.guess_type(capture_path)[0] or "image/jpeg", _receipt_reference_prompt()
            )
            ds_reference = _normalize_extracted_capture_reference(ds_text)
            if ds_reference:
                _capture_reference_cache_set(cache_key, ds_reference, "ok")
                return ds_reference, "ok"
            if str(ds_text or "").strip().upper() == "ERROR_NO_DETECTADO":
                _capture_reference_cache_set(cache_key, "", "not_detected")
                return "", "not_detected"
        except Exception as exc:
            print(f"[CaptureAI] DeepSeek falló leyendo la referencia, se usa Gemini: {exc}")
    cooldown_remaining = _genai_cooldown_remaining_seconds()
    if cooldown_remaining > 0:
        status = f"error:cooldown_active:{cooldown_remaining}"
        _capture_reference_cache_set(cache_key, "", status, ttl_seconds=min(cooldown_remaining, 30))
        return "", status
    uploaded_file = None
    try:
        _genai_model()
        # La imagen va dentro de la misma petición (inline). genai.upload_file usa el endpoint
        # de discovery de Google, que rechaza las llaves nuevas "AQ." con API_KEY_INVALID
        # aunque generate_content sí las acepta.
        with open(capture_path, "rb") as fh:
            image_bytes = fh.read()
        mime_type = mimetypes.guess_type(capture_path)[0] or "image/jpeg"
        image_part = {"mime_type": mime_type, "data": image_bytes}
        model, response = _genai_extract_reference_with_retries(image_part)
        if model is not None:
            _GENAI_MODEL = model
            _GENAI_MODEL_READY = True
            extracted_reference = _normalize_extracted_capture_reference(getattr(response, "text", ""))
            if extracted_reference:
                _capture_reference_cache_set(cache_key, extracted_reference, "ok")
                return extracted_reference, "ok"
            _capture_reference_cache_set(cache_key, "", "not_detected")
            return "", "not_detected"
        _capture_reference_cache_set(cache_key, "", "not_detected")
        return "", "not_detected"
    except Exception as exc:
        if _is_genai_retryable_error(exc):
            _genai_activate_cooldown(str(exc), _GENAI_RETRY_COOLDOWN_SECONDS)
            cooldown_remaining = _genai_cooldown_remaining_seconds()
            status = f"error:cooldown_active:{cooldown_remaining}"
            _capture_reference_cache_set(cache_key, "", status, ttl_seconds=min(max(cooldown_remaining, 15), 120))
            return "", status
        return "", f"error:{exc}"
    finally:
        if uploaded_file is not None:
            try:
                genai.delete_file(name=uploaded_file.name)
            except Exception:
                pass


DEEPSEEK_API_KEY = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
DEEPSEEK_VISION_MODEL = (os.environ.get("DEEPSEEK_VISION_MODEL") or "deepseek-flash").strip()
DEEPSEEK_BASE_URL = (os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip().rstrip("/")


def _deepseek_vision_text(image_bytes: bytes, mime_type: str, prompt: str) -> str:
    """Envía una imagen (base64 inline) a DeepSeek y devuelve el texto de la respuesta."""
    import base64
    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    resp = _requests_lib.post(
        DEEPSEEK_BASE_URL + "/chat/completions",
        headers={"Authorization": "Bearer " + DEEPSEEK_API_KEY, "Content-Type": "application/json"},
        json={
            "model": DEEPSEEK_VISION_MODEL,
            "temperature": 0,
            "max_tokens": 300,
            # sin razonamiento: responde directo (probado: 1.8 s y ~12 tokens de salida)
            "thinking": {"type": "disabled"},
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }],
        },
        timeout=60,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    return str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()


def _capture_vision_text(capture_path: str, prompt: str) -> tuple[str, str]:
    """Lee un comprobante con IA. Devuelve (texto, proveedor). DeepSeek primero
    (más barato); si falla o no hay clave, Gemini."""
    with open(capture_path, "rb") as fh:
        image_bytes = fh.read()
    mime_type = mimetypes.guess_type(capture_path)[0] or "image/jpeg"
    if DEEPSEEK_API_KEY:
        try:
            return _deepseek_vision_text(image_bytes, mime_type, prompt), "deepseek"
        except Exception as exc:
            print(f"[CaptureAI] DeepSeek falló, se usa Gemini: {exc}")
    if not GENAI_API_KEY or _genai_cooldown_remaining_seconds() > 0:
        return "", ""
    _genai_model()
    _, response = _genai_extract_reference_with_retries({"mime_type": mime_type, "data": image_bytes}, prompt=prompt)
    return (str(getattr(response, "text", "") or "") if response is not None else ""), "gemini"


def _receipt_bank_prompt() -> str:
    banks = "\n".join(f"{code} = {name}" for code, name in BDV_BANKS)
    return (
        "Esta imagen es un comprobante de Pago Movil de Venezuela.\n"
        "Identifica el banco DESDE el que se hizo el pago (el banco del pagador, normalmente el de la app "
        "o el logo del comprobante). NO respondas el banco destino/receptor.\n"
        "Responde UNICAMENTE con el codigo de 4 digitos de esta lista:\n"
        f"{banks}\n"
        "Si no estas seguro o no es un comprobante, responde exactamente NO."
    )


def _extract_capture_bank(relative_path: str) -> str:
    """Devuelve el código del banco de origen leído del comprobante, o ''."""
    capture_path = _capture_absolute_path(relative_path)
    if not capture_path or not os.path.exists(capture_path):
        return ""
    text, _provider = _capture_vision_text(capture_path, _receipt_bank_prompt())
    match = re.search(r"\b(0\d{3})\b", text)
    code = match.group(1) if match else ""
    return code if code in _BDV_BANK_CODES else ""


def _capture_reference_status_error_message(status: str) -> str:
    raw_status = str(status or "").strip()
    if not raw_status.startswith("error:"):
        return ""
    detail = raw_status.split(":", 1)[1].strip()
    lowered = detail.lower()
    if lowered.startswith("cooldown_active"):
        parts = detail.split(":")
        retry_after = 0
        if len(parts) >= 2:
            try:
                retry_after = max(int(parts[1]), 0)
            except Exception:
                retry_after = 0
        if retry_after > 0:
            return f"La IA de referencias está temporalmente en pausa por límite de uso. Intenta de nuevo en {retry_after}s."
        return "La IA de referencias está temporalmente en pausa por límite de uso. Intenta de nuevo en unos segundos."
    if "genai_api_key no configurada" in lowered:
        return "La IA no está configurada todavía en el servidor. Falta GENAI_API_KEY."
    if "api key" in lowered or "api_key" in lowered:
        return "La clave de Gemini no es válida o no está disponible en este momento."
    if "quota" in lowered or "resource exhausted" in lowered or "too many requests" in lowered or "429" in lowered:
        return "La cuenta de Gemini alcanzó el límite de uso. Intenta de nuevo más tarde."
    return detail or "No se pudo analizar el comprobante con la IA."


def _ensure_order_capture_reference(order_obj) -> dict:
    current_reference = str(getattr(order_obj, "capture_reference", "") or "").strip()
    if current_reference:
        return {
            "reference": current_reference,
            "status": "ok",
            "source": "stored",
        }

    payment_capture = str(getattr(order_obj, "payment_capture", "") or "").strip()
    if not payment_capture:
        return {
            "reference": "",
            "status": "capture_missing",
            "source": "missing_capture",
        }

    extracted_reference, extraction_status = _extract_capture_reference(payment_capture)
    if extracted_reference:
        order_obj.capture_reference = extracted_reference

    current_payment_state = _pabilo_get_payment_state(order_obj)
    _pabilo_set_payment_state(order_obj, {
        **current_payment_state,
        "capture_reference": str(order_obj.capture_reference or ""),
        "capture_reference_status": extraction_status,
        "capture_reference_source": "verification_fallback",
    })
    return {
        "reference": str(order_obj.capture_reference or ""),
        "status": extraction_status,
        "source": "verification_fallback",
    }


def _delete_capture(relative_path: str):
    """Delete a payment capture file from disk if it exists."""
    if not relative_path:
        return
    try:
        fpath = os.path.join(app.config["UPLOAD_FOLDER"], relative_path)
        if os.path.exists(fpath):
            os.remove(fpath)
    except Exception:
        pass


@app.route("/admin/images/list", methods=["GET"])
def admin_images_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    items = ImageAsset.query.order_by(ImageAsset.uploaded_at.desc()).all()
    return jsonify([
        {"id": x.id, "title": x.title, "path": x.path, "alt_text": x.alt_text}
        for x in items
    ])


@app.route("/admin/images/upload", methods=["POST"])
def admin_images_upload():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    file = request.files.get("image")
    if not file or file.filename == "":
        return jsonify({"ok": False, "error": "Archivo requerido"}), 400
    if not _allowed_file(file.filename):
        return jsonify({"ok": False, "error": "Extensión no permitida"}), 400
    fname = secure_filename(file.filename)
    # Avoid collisions
    ts = now_ve().strftime("%Y%m%d%H%M%S%f")
    base, ext = os.path.splitext(fname)
    fname = f"{base}_{ts}{ext}"
    try:
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    except Exception:
        pass
    fpath = os.path.join(app.config["UPLOAD_FOLDER"], fname)
    file.save(fpath)
    public_path = f"{app.config['UPLOAD_URL_PREFIX'].rstrip('/')}/{fname}"
    img = ImageAsset(title=fname, path=public_path, alt_text="")
    db.session.add(img)
    db.session.commit()
    return jsonify({"ok": True, "image": {"id": img.id, "title": img.title, "path": img.path}})


def _delete_image_record_and_file(img: ImageAsset) -> None:
    # Try removing file if it lives under UPLOAD_FOLDER
    try:
        # If path is a URL prefix, map to file path by basename
        name = os.path.basename(img.path or "")
        if name:
            fpath = os.path.join(app.config["UPLOAD_FOLDER"], name)
            if os.path.isfile(fpath):
                os.remove(fpath)
    except Exception:
        pass
    try:
        db.session.delete(img)
        db.session.commit()
    except Exception:
        db.session.rollback()


@app.route("/admin/images/<int:img_id>", methods=["DELETE"])
def admin_images_delete(img_id: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    img = ImageAsset.query.get(img_id)
    if not img:
        return jsonify({"ok": False, "error": "No existe"}), 404
    _delete_image_record_and_file(img)
    return jsonify({"ok": True})


@app.route("/admin/images/<int:img_id>/delete", methods=["POST"])
def admin_images_delete_post(img_id: int):
    # Fallback for environments that block DELETE
    return admin_images_delete(img_id)


@app.route("/admin/images/delete_by_path", methods=["POST"])
def admin_images_delete_by_path():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    p = (data.get("path") or "").strip()
    if not p:
        return jsonify({"ok": False, "error": "Ruta requerida"}), 400
    img = ImageAsset.query.filter_by(path=p).first()
    if not img:
        return jsonify({"ok": False, "error": "No existe"}), 404
    _delete_image_record_and_file(img)
    return jsonify({"ok": True})


@app.route("/store/packages")
def store_packages():
    category = (request.args.get("category") or '').strip().lower()
    sort_mode = (request.args.get("sort") or '').strip().lower()
    q = StorePackage.query.filter_by(active=True)
    # Accept common aliases
    if category:
        cat = category
        mobile_aliases = {"mobile", "movil", "móvil", "juegos", "games", "game"}
        gift_aliases = {"gift", "gif", "gifts", "giftcard", "giftcards", "card", "cards"}
        other_aliases = {"other", "others", "otro", "otros", "service", "services", "servicio", "servicios"}
        if cat in mobile_aliases:
            q = q.filter(StorePackage.category.in_(["mobile", "movil", "juegos"]))
        elif cat in gift_aliases:
            q = q.filter(StorePackage.category.in_(["gift", "gif", "giftcards"]))
        elif cat in other_aliases:
            q = q.filter(StorePackage.category.in_(["other", "others", "otro", "otros", "services", "servicios"]))

    # --- sort=popular: order by total successful sales (most purchased first) ---
    if sort_mode == "popular":
        try:
            successful_statuses = ["approved", "delivered"]
            sales_by_package = {}

            live_counts = (
                db.session.query(Order.store_package_id, db.func.count(Order.id).label("cnt"))
                .filter(Order.status.in_(successful_statuses))
                .group_by(Order.store_package_id)
                .all()
            )
            for package_id, count in live_counts:
                if package_id is None:
                    continue
                sales_by_package[int(package_id)] = sales_by_package.get(int(package_id), 0) + int(count or 0)

            archived_counts = (
                db.session.query(
                    OrderSummary.store_package_id,
                    db.func.coalesce(db.func.sum(OrderSummary.order_count), 0).label("cnt"),
                )
                .filter(OrderSummary.status.in_(successful_statuses))
                .group_by(OrderSummary.store_package_id)
                .all()
            )
            for package_id, count in archived_counts:
                if package_id is None:
                    continue
                sales_by_package[int(package_id)] = sales_by_package.get(int(package_id), 0) + int(count or 0)

            all_items = q.all()
            # Sort: highest sales first, then fall back to sort_order for ties
            all_items.sort(key=lambda p: (-sales_by_package.get(p.id, 0), p.sort_order or 0, p.name or ''))
            items = all_items
        except Exception:
            items = q.order_by(StorePackage.sort_order.asc(), StorePackage.created_at.desc()).all()
    else:
        try:
            items = q.order_by(StorePackage.sort_order.asc(), StorePackage.created_at.desc()).all()
        except Exception:
            items = q.order_by(StorePackage.created_at.desc()).all()

    return jsonify({
        "packages": [
            {"id": p.id, "name": p.name, "image_path": p.image_path, "category": (p.category or 'mobile')}
            for p in items
        ]
    })


@app.route("/store/best_sellers")
def store_best_sellers():
    """Public: Top packages por ventas exitosas.

    Suma órdenes activas y órdenes históricas agregadas en OrderSummary para que
    la sección siga mostrando acumulado aunque la limpieza automática archive
    pedidos viejos fuera de la tabla orders.
    """
    successful_statuses = ["approved", "delivered"]
    sales_by_package = {}

    live_counts = (
        db.session.query(Order.store_package_id, db.func.count(Order.id).label("cnt"))
        .filter(Order.status.in_(successful_statuses))
        .group_by(Order.store_package_id)
        .all()
    )
    for package_id, count in live_counts:
        if package_id is None:
            continue
        sales_by_package[int(package_id)] = sales_by_package.get(int(package_id), 0) + int(count or 0)

    archived_counts = (
        db.session.query(
            OrderSummary.store_package_id,
            db.func.coalesce(db.func.sum(OrderSummary.order_count), 0).label("cnt"),
        )
        .filter(OrderSummary.status.in_(successful_statuses))
        .group_by(OrderSummary.store_package_id)
        .all()
    )
    for package_id, count in archived_counts:
        if package_id is None:
            continue
        sales_by_package[int(package_id)] = sales_by_package.get(int(package_id), 0) + int(count or 0)

    ids = [package_id for package_id, _ in sorted(sales_by_package.items(), key=lambda entry: entry[1], reverse=True)[:12]]
    if not ids:
        # No approved sales yet -> return a stable fallback list so the homepage
        # section doesn't appear to "disappear".
        try:
            items = (
                StorePackage.query
                .filter(StorePackage.active == True)
                .order_by(StorePackage.sort_order.asc(), StorePackage.created_at.desc())
                .limit(12)
                .all()
            )
        except Exception:
            items = (
                StorePackage.query
                .filter(StorePackage.active == True)
                .order_by(StorePackage.created_at.desc())
                .limit(12)
                .all()
            )
        return jsonify({
            "packages": [
                {"id": p.id, "name": p.name, "image_path": p.image_path, "category": (p.category or 'mobile')}
                for p in items
            ]
        })
    # Fetch active package rows preserving ranking by total successful sales.
    rows = StorePackage.query.filter(StorePackage.id.in_(ids), StorePackage.active == True).all()
    by_id = {p.id: p for p in rows}
    ordered = [by_id[i] for i in ids if i in by_id]
    return jsonify({
        "packages": [
            {"id": p.id, "name": p.name, "image_path": p.image_path, "category": (p.category or 'mobile')}
            for p in ordered
        ]
    })

@app.route("/store/package/<int:gid>")
def store_game_detail(gid: int):
    """Detalles de un juego/paquete de la tienda."""
    game = StorePackage.query.get(gid)
    if not game or not game.active:
        return redirect(url_for("index"))
    logo_url = get_config_value("logo_path", "")
    active_login_game_id = get_config_value("active_login_game_id", "")
    bs_package_id = get_config_value("bs_package_id", "")
    ml_package_id = get_config_value("ml_package_id", "")
    player_lookup_region = get_config_value("player_lookup_default_region", "US")
    player_lookup_regions = get_config_value("player_lookup_regions_default", "US,BR,ME,PK,CIS,ID,LATAM,MX")
    scrape_enabled = (os.environ.get("SCRAPE_ENABLED", "true").strip().lower() == "true")
    # SmileOne dynamic connections
    so_connections = []
    so_connections_json = "[]"
    try:
        so_conns = SmileOneConnection.query.filter_by(active=True).all()
        so_connections = [{"store_package_id": c.store_package_id, "requires_zone": bool(c.requires_zone)} for c in so_conns]
        rev_map = _rev_verify_map()
        so_connections = [c for c in so_connections if str(c["store_package_id"]) not in rev_map]
        so_connections += [
            {"store_package_id": int(k), "requires_zone": REV_VERIFY_GAMES[v]["requires_zone"]}
            for k, v in rev_map.items() if str(k).isdigit()
        ]
        so_connections_json = json.dumps(so_connections)
    except Exception:
        pass
    # Related packages by same category
    try:
        rel_q = StorePackage.query.filter(
            StorePackage.active == True,
            StorePackage.category == (game.category or 'mobile'),
            StorePackage.id != game.id,
        )
        try:
            rel_q = rel_q.order_by(StorePackage.sort_order.asc(), StorePackage.created_at.desc())
        except Exception:
            rel_q = rel_q.order_by(StorePackage.created_at.desc())
        related = rel_q.limit(4).all()
    except Exception:
        related = []
    site_name = get_config_value("site_name", "InefableStore")
    return render_template(
        "details.html",
        game=game,
        logo_url=logo_url,
        site_name=site_name,
        active_login_game_id=active_login_game_id,
        bs_package_id=bs_package_id,
        ml_package_id=ml_package_id,
        player_lookup_region=player_lookup_region,
        player_lookup_regions=player_lookup_regions,
        scrape_enabled=scrape_enabled,
        so_connections=so_connections,
        so_connections_json=so_connections_json,
        related_packages=[{"id": p.id, "name": p.name, "image_path": p.image_path, "category": (p.category or 'mobile')} for p in related],
    )


@app.route("/pago/<int:gid>")
def store_pay_method(gid: int):
    """Paso intermedio entre la tienda y el checkout: elegir el método de pago."""
    game = StorePackage.query.get(gid)
    if not game or not game.active:
        return redirect(url_for("index"))
    logo_url = get_config_value("logo_path", "")
    site_name = get_config_value("site_name", "InefableStore")
    return render_template(
        "method.html",
        gid=gid,
        logo_url=logo_url,
        site_name=site_name,
        game_name=game.name,
        game_image=game.image_path,
    )


@app.route("/checkout/<int:gid>")
def store_checkout(gid: int):
    """Standalone checkout page optimized for mobile."""
    game = StorePackage.query.get(gid)
    if not game or not game.active:
        return redirect(url_for("index"))
    session_user = session.get("user") or {}
    if _login_required_to_buy() and not session_user:
        next_path = request.full_path.rstrip("?")
        return redirect("/?login=1&next=" + urllib.parse.quote(next_path, safe=""))
    profile_email = str(session_user.get("email") or "")
    profile_phone = ""
    if session_user.get("role") == "user" and session_user.get("user_id"):
        try:
            u_obj = User.query.get(int(session_user["user_id"]))
            if u_obj:
                profile_email = u_obj.email or profile_email
                profile_phone = u_obj.phone or ""
        except Exception:
            pass
    logo_url = get_config_value("logo_path", "")
    site_name = get_config_value("site_name", "InefableStore")
    whatsapp_url = get_config_value("whatsapp_url", "https://api.whatsapp.com/send?phone=%2B19282189295")
    return render_template(
        "checkout.html",
        profile_email=profile_email,
        profile_phone=profile_phone,
        logged_in=bool(session_user),
        gid=gid,
        logo_url=logo_url,
        site_name=site_name,
        whatsapp_url=whatsapp_url,
        game_name=game.name,
        game_image=game.image_path,
        direct_to_pin=bool(game.direct_to_pin),
    )


@app.route("/gracias/<int:oid>")
def thanks_order(oid: int):
    """Simple thank-you page after placing an order."""
    try:
        logo_url = get_config_value("logo_path", "")
        site_name = get_config_value("site_name", "InefableStore")
    except Exception:
        logo_url = ""
        site_name = "InefableStore"
    order_obj = Order.query.get(oid)
    order_meta = _thanks_order_display_meta(order_obj) if order_obj else {
        "player_display": "",
        "package_display": "",
    }
    # Datos extra para el comprobante de la página de entrega
    game_name = ""
    player_id_display = ""
    reference_display = ""
    order_date_display = ""
    total_display = ""
    retry_url = "/"
    if order_obj:
        try:
            pkg = StorePackage.query.get(order_obj.store_package_id) if order_obj.store_package_id else None
            game_name = (pkg.name or "").strip() if pkg else ""
        except Exception:
            game_name = ""
        cid = str(order_obj.customer_id or "").strip()
        zid = str(order_obj.customer_zone or "").strip()
        player_id_display = f"{cid}/{zid}" if (cid and zid) else cid
        reference_display = str(order_obj.reference or "").strip()
        try:
            if order_obj.created_at:
                ve_dt = order_obj.created_at.replace(tzinfo=timezone.utc).astimezone(VE_TIMEZONE)
                order_date_display = ve_dt.strftime("%d/%m %H:%M")
        except Exception:
            order_date_display = ""
        try:
            amount = float(order_obj.amount or 0)
            if (order_obj.currency or "USD").upper() == "BSD":
                total_display = "Bs. " + f"{amount:,.0f}".replace(",", ".")
            else:
                total_display = f"${amount:,.2f}"
        except Exception:
            total_display = ""
        # Enlace para reintentar el pago con la misma selección (orden fallida)
        try:
            retry_params = {}
            entries = _get_order_item_entries(order_obj)
            if entries:
                retry_params["item"] = str(entries[0].get("item_id") or "")
                retry_params["q"] = str(entries[0].get("qty") or 1)
            method = (order_obj.method or "pm").strip().lower()
            retry_params["method"] = "binance" if method == "binance" else "pm"
            retry_params["cur"] = "USD" if (order_obj.currency or "").upper() == "USD" else "BSD"
            if cid:
                retry_params["cid"] = cid
            if zid:
                retry_params["zid"] = zid
            nick = str(order_obj.customer_name or "").strip()
            if nick and not _looks_like_email(nick) and nick != cid:
                retry_params["nn"] = nick
            from urllib.parse import urlencode
            retry_url = f"/checkout/{order_obj.store_package_id}?{urlencode({k: v for k, v in retry_params.items() if v})}"
        except Exception:
            retry_url = f"/checkout/{order_obj.store_package_id}" if order_obj.store_package_id else "/"
    # Puntos que gana esta compra (solo si se hizo con sesión iniciada)
    points_earned = 0
    if order_obj and order_obj.user_id:
        try:
            points_earned = _order_points_total(order_obj)
        except Exception:
            points_earned = 0
    whatsapp_url = get_config_value("whatsapp_url", "https://api.whatsapp.com/send?phone=%2B19282189295")
    return render_template(
        "thanks.html",
        order_id=oid,
        points_earned=points_earned,
        logo_url=logo_url,
        site_name=site_name,
        player_display=order_meta.get("player_display") or "",
        package_display=order_meta.get("package_display") or "",
        game_name=game_name,
        player_id_display=player_id_display,
        reference_display=reference_display,
        order_date_display=order_date_display,
        total_display=total_display,
        retry_url=retry_url,
        whatsapp_url=whatsapp_url,
    )


@app.route("/gracias/<int:oid>/progress", methods=["GET"])
def thanks_order_progress(oid: int):
    """Public minimal progress endpoint for thank-you page polling."""
    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404
    try:
        _binance_pay_maybe_sync(o)
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
    payload = _thanks_progress_payload(o)
    if payload.get("pins") and not _thanks_viewer_owns_order(o):
        payload["pins"] = []
        payload["pins_hidden"] = True
    return jsonify(payload)


@app.route("/gracias/<int:oid>/pago-pendiente", methods=["GET"])
def thanks_partial_payment_state(oid: int):
    """Pago incompleto: cuánto falta y a dónde pagarlo (solo para el dueño de la orden)."""
    o = Order.query.get(oid)
    if not o or not _thanks_viewer_owns_order(o):
        return jsonify({"ok": True, "underpaid": False})
    state = _pabilo_get_payment_state(o)
    if (o.status or "").lower() != "pending" or not state.get("underpaid"):
        return jsonify({"ok": True, "underpaid": False})
    summary = _order_partial_summary(o, state)
    return jsonify({
        "ok": True,
        "underpaid": True,
        "total": float(summary["total"]),
        "paid": float(summary["paid"]),
        "remaining": float(summary["remaining"]),
        "pago_movil": {
            "banco": get_config_value("pm_bank", ""),
            "telefono": get_config_value("pm_phone", ""),
            "documento": get_config_value("pm_id", ""),
            "titular": get_config_value("pm_name", ""),
        },
    })


@app.route("/auth/me/pagos-pendientes", methods=["GET"])
def auth_me_pending_payments():
    try:
        items = _underpaid_orders_for_viewer()
    except Exception:
        db.session.rollback()
        items = []
    resp = jsonify({"ok": True, "pendientes": items})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/gracias/<int:oid>/completar-pago", methods=["POST"])
def thanks_complete_partial_payment(oid: int):
    o = Order.query.get(oid)
    if not o or not _thanks_viewer_owns_order(o):
        return jsonify({"ok": False, "error": "No autorizado"}), 403
    reference = str((request.get_json(silent=True) or {}).get("reference") or "")
    try:
        result = _bdv_complete_partial_payment(o, reference)
    except Exception as exc:
        db.session.rollback()
        print(f"[BDV] Error completando el pago de la orden #{oid}: {exc}")
        return jsonify({"ok": False, "error": "No se pudo verificar ahora mismo. Intenta en un minuto."}), 500
    return jsonify(result), (200 if result.get("ok") else 400)


@app.route("/gracias/<int:oid>/minijuego", methods=["GET"])
def thanks_order_minigame_state(oid: int):
    order_obj = Order.query.get(oid)
    if not order_obj:
        return jsonify({"ok": False, "error": "No existe"}), 404

    current = _ensure_minigame_assignment(order_obj)
    order_meta = _thanks_order_display_meta(order_obj) if order_obj else {
        "player_display": "",
        "package_display": "",
    }
    pkg = StorePackage.query.get(order_obj.store_package_id) if order_obj.store_package_id else None
    prize_row = None
    if current.get("tier"):
        prize_row = _minigame_prize_map_for_game(int(order_obj.store_package_id or 0)).get(int(current.get("tier") or 0))
    prize_item = GamePackageItem.query.get(int(prize_row.prize_item_id)) if prize_row else None
    if prize_item and not current.get("reward_title"):
        current["reward_title"] = str(prize_item.title or "")
        current["reward_item_id"] = int(prize_item.id)
        _minigame_set_state(order_obj, current)
        db.session.commit()

    play_limit = max(int(current.get("play_limit") or 1), 1)
    play_count = max(int(current.get("play_count") or 0), 0)
    is_dev_preview = bool(current.get("dev_preview_mode") and _minigame_dev_tools_enabled())
    can_play = bool(current.get("ready") and (play_count < play_limit if is_dev_preview else not current.get("played")))
    already_played = bool(play_count > 0 and not can_play) if is_dev_preview else bool(current.get("played"))

    message = current.get("message") or ""
    if current.get("ready") and not current.get("played"):
        message = "Tienes una sola oportunidad para jugar con esta orden"
    elif current.get("played") and current.get("winner"):
        if current.get("reward_status") == "completed":
            message = "Tu premio ya fue enviado automáticamente"
        elif current.get("reward_status"):
            message = "Tu premio ya fue procesado en esta orden"
    elif current.get("played"):
        message = "Esta orden ya usó su jugada"

    return jsonify({
        "ok": True,
        "visible": bool(current.get("eligible")),
        "ready": bool(current.get("ready")),
        "dev_preview_mode": is_dev_preview,
        "can_play": can_play,
        "already_played": already_played,
        "winner": bool(current.get("winner")),
        "result": str(current.get("result") or "pending"),
        "tier": current.get("tier"),
        "play_count": play_count,
        "play_limit": play_limit,
        "attempts_remaining": max(play_limit - play_count, 0),
        "cycle_order_no": int(current.get("cycle_order_no") or 0),
        "global_order_no": int(current.get("global_order_no") or 0),
        "game_name": str((pkg.name if pkg else "") or ""),
        "player_display": str(order_meta.get("player_display") or ""),
        "package_display": str(order_meta.get("package_display") or ""),
        "reward_title": str(current.get("reward_title") or (prize_item.title if prize_item else "")),
        "reward_status": str(current.get("reward_status") or ""),
        "reward_reference": str(current.get("reward_reference") or ""),
        "reward_player_name": str(current.get("reward_player_name") or ""),
        "message": message,
        "thresholds": [{"tier": tier, "orders": threshold} for tier, threshold in MINIGAME_TIER_THRESHOLDS],
    })


@app.route("/gracias/<int:oid>/minijuego/play", methods=["POST"])
def thanks_order_minigame_play(oid: int):
    order_obj = Order.query.get(oid)
    if not order_obj:
        return jsonify({"ok": False, "error": "No existe"}), 404

    current = _ensure_minigame_assignment(order_obj)
    play_limit = max(int(current.get("play_limit") or 1), 1)
    play_count = max(int(current.get("play_count") or 0), 0)
    is_dev_preview = bool(current.get("dev_preview_mode") and _minigame_dev_tools_enabled())
    can_play = bool(current.get("ready") and (play_count < play_limit if is_dev_preview else not current.get("played")))
    if not current.get("eligible"):
        return jsonify({"ok": False, "error": "Esta orden no participa"}), 409
    if not current.get("ready"):
        return jsonify({"ok": False, "error": "La orden todavía no está lista para jugar"}), 409
    if not can_play:
        return jsonify({
            "ok": True,
            "already_played": True,
            "winner": bool(current.get("winner")),
            "result": current.get("result") or "pending",
            "reward_title": str(current.get("reward_title") or ""),
            "reward_status": str(current.get("reward_status") or ""),
            "reward_reference": str(current.get("reward_reference") or ""),
            "play_count": play_count,
            "play_limit": play_limit,
            "attempts_remaining": max(play_limit - play_count, 0),
            "message": "Esta orden ya usó su oportunidad",
        })

    current["played_at"] = datetime.utcnow().isoformat()
    if is_dev_preview:
        current["play_count"] = play_count + 1
        current["played"] = bool(current["play_count"] >= play_limit)
        preview_result = str(current.get("dev_preview_result") or "lose").strip().lower()
        if preview_result.startswith("win"):
            current["winner"] = True
            current["result"] = "win"
            if not current.get("tier"):
                if preview_result.endswith("2"):
                    current["tier"] = 2
                elif preview_result.endswith("3"):
                    current["tier"] = 3
                else:
                    current["tier"] = 1
            if current.get("dev_preview_reward_title"):
                current["reward_title"] = current.get("dev_preview_reward_title") or ""
            current["reward_status"] = "completed"
            current["reward_reference"] = f"DEV-PREVIEW-{order_obj.id}-{current.get('tier') or 1}"
            current["reward_player_name"] = str(order_obj.customer_name or order_obj.customer_id or "Vista previa")
            current["reward_error"] = ""
            current["message"] = "Vista previa de desarrollo: premio simulado"
            _minigame_set_state(order_obj, current)
            _minigame_record_winner(order_obj, current)
            db.session.commit()
            return jsonify({
                "ok": True,
                "winner": True,
                "result": "win",
                "tier": current.get("tier"),
                "reward_title": current.get("reward_title") or "",
                "reward_status": current.get("reward_status") or "",
                "reward_reference": current.get("reward_reference") or "",
                "reward_player_name": current.get("reward_player_name") or "",
                "play_count": int(current.get("play_count") or 0),
                "play_limit": play_limit,
                "attempts_remaining": max(play_limit - int(current.get("play_count") or 0), 0),
                "can_play": bool(int(current.get("play_count") or 0) < play_limit),
                "message": current.get("message") or "",
            })
        current["winner"] = False
        current["result"] = "lose"
        current["reward_status"] = ""
        current["reward_reference"] = ""
        current["reward_player_name"] = ""
        current["reward_error"] = ""
        current["message"] = "Vista previa de desarrollo: sin premio"
        _minigame_set_state(order_obj, current)
        db.session.commit()
        return jsonify({
            "ok": True,
            "winner": False,
            "result": "lose",
            "play_count": int(current.get("play_count") or 0),
            "play_limit": play_limit,
            "attempts_remaining": max(play_limit - int(current.get("play_count") or 0), 0),
            "can_play": bool(int(current.get("play_count") or 0) < play_limit),
            "message": current.get("message") or "",
        })
    current["played"] = True
    pending_tiers = _minigame_pending_tiers()
    awarded_tier = int(pending_tiers[0]) if pending_tiers else 0
    if awarded_tier > 0:
        current["winner"] = True
        current["tier"] = awarded_tier
    else:
        current["winner"] = False
        current["tier"] = None
    if not current.get("winner"):
        current["result"] = "lose"
        current["message"] = "Esta vez no tocó premio"
        _minigame_set_state(order_obj, current)
        db.session.commit()
        return jsonify({
            "ok": True,
            "winner": False,
            "result": "lose",
            "message": current["message"],
        })

    prize_row = _minigame_prize_map_for_game(int(order_obj.store_package_id or 0)).get(int(current.get("tier") or 0))
    if not prize_row:
        current["winner"] = False
        current["tier"] = None
        current["played"] = False
        current["played_at"] = ""
        current["message"] = "Aún no hay premio configurado para este juego"
        _minigame_set_state(order_obj, current)
        db.session.commit()
        return jsonify({"ok": False, "error": current["message"]}), 409

    dispatch = _dispatch_minigame_reward(order_obj, int(prize_row.prize_item_id), int(current.get("tier") or 0))
    if not dispatch.get("ok") and not dispatch.get("unit"):
        current["winner"] = False
        current["tier"] = None
        current["played"] = False
        current["played_at"] = ""
        current["message"] = str(dispatch.get("error") or "No se pudo enviar el premio")
        _minigame_set_state(order_obj, current)
        db.session.commit()
        return jsonify({"ok": False, "error": current["message"]}), 409

    prize_item = dispatch.get("prize_item")
    unit = dispatch.get("unit") or {}
    current["result"] = "win"
    current["reward_item_id"] = int(prize_row.prize_item_id)
    current["reward_title"] = str((prize_item.title if prize_item else current.get("reward_title") or "") or "")
    current["reward_status"] = str(unit.get("status") or ("completed" if dispatch.get("ok") else "failed"))
    current["reward_reference"] = str(unit.get("reference_no") or "")
    current["reward_player_name"] = str(unit.get("player_name") or "")
    current["reward_error"] = str(dispatch.get("error") or unit.get("error") or "")
    current["message"] = (
        "Premio enviado automáticamente"
        if current["reward_status"] == "completed" else
        "Tu premio quedó en proceso automático"
        if current["reward_status"] == "processing" else
        "Tu premio quedó registrado, pero hubo un problema al enviarlo"
    )
    _minigame_set_state(order_obj, current)
    _minigame_save_pending_tiers(pending_tiers[1:], commit=False)
    _minigame_record_winner(order_obj, current)
    db.session.commit()

    return jsonify({
        "ok": True,
        "winner": True,
        "result": "win",
        "tier": current.get("tier"),
        "reward_title": current.get("reward_title") or "",
        "reward_status": current.get("reward_status") or "",
        "reward_reference": current.get("reward_reference") or "",
        "reward_player_name": current.get("reward_player_name") or "",
        "message": current.get("message") or "",
    })


def _start_checkout_automation(order_id: int, app_obj) -> None:
    def _runner():
        try:
            with app_obj.app_context():
                order_obj = Order.query.get(order_id)
                if not order_obj:
                    return

                try:
                    to_addr = get_config_value("admin_notify_email", ADMIN_NOTIFY_EMAIL or ADMIN_EMAIL)
                    if to_addr:
                        pkg = StorePackage.query.get(order_obj.store_package_id)
                        it = GamePackageItem.query.get(order_obj.item_id) if order_obj.item_id else None
                        admin_html, admin_text = build_admin_new_order_email(order_obj, pkg, it)
                        brand = _email_brand()
                        try:
                            send_email_html(to_addr, f"[{brand}] Nueva orden #{order_obj.id}", admin_html, admin_text)
                        except Exception:
                            send_email_async(to_addr, f"Nueva orden #{order_obj.id} pendiente", admin_text)
                except Exception:
                    pass

                if (order_obj.status or "").lower() != "pending":
                    return
                if _is_binance_pay_order(order_obj):
                    return

                request_info = _pabilo_request_info(order_obj)
                eligibility = _pabilo_eligibility_info(order_obj)
                if request_info.get("requestable"):
                    _pabilo_verify_and_update_order(
                        order_obj,
                        auto_approve_on_verified=bool(eligibility.get("eligible")),
                        source="checkout",
                    )
        except Exception:
            try:
                db.session.rollback()
            except Exception:
                pass

    try:
        threading.Thread(target=_runner, daemon=True, name=f"checkout-auto-{order_id}").start()
    except Exception:
        pass


# ===============
# Orders API
# ===============

def _generate_binance_auto_code():
    """Generate a unique 6-character alphanumeric code for Binance auto-verification.

    The code is uppercase letters + digits, e.g. 'A3K7B2'. Retries until unique
    among pending orders.
    """
    import random
    import string
    chars = string.ascii_uppercase + string.digits
    for _ in range(50):
        code = ''.join(random.choices(chars, k=6))
        existing = Order.query.filter(
            Order.reference == code,
            Order.status == "pending",
        ).first()
        if not existing:
            return code
    # Fallback: use secrets for extra entropy
    return secrets.token_hex(3).upper()[:6]


@app.route("/store/item/<int:item_id>/auto-check", methods=["GET"])
def store_item_auto_check(item_id):
    """Public: check if a specific item has auto_enabled in RevendedoresItemMapping."""
    enabled = get_config_value("binance_auto_enabled", "0")
    if enabled != "1":
        return jsonify({"ok": True, "auto": False})
    mapping = RevendedoresItemMapping.query.filter(
        RevendedoresItemMapping.store_item_id == item_id,
        RevendedoresItemMapping.active == True,
        (
            (RevendedoresItemMapping.auto_enabled == True)
            | (RevendedoresItemMapping.direct_to_script == True)
        ),
    ).first()
    return jsonify({"ok": True, "auto": mapping is not None})


@app.route("/orders/generate-binance-code", methods=["GET"])
def generate_binance_code():
    """Public: generate a unique 6-char code for Binance auto-verification checkout."""
    enabled = get_config_value("binance_auto_enabled", "0")
    if enabled != "1":
        return jsonify({"ok": False, "error": "Verificación automática no activa"}), 400
    code = _generate_binance_auto_code()
    return jsonify({"ok": True, "code": code})


@app.route("/orders/check-reference", methods=["GET"])
def check_reference():
    """Check if a reference is already in use by a pending order"""
    reference = request.args.get("reference", "").strip()
    if not reference:
        return jsonify({"ok": False, "error": "Referencia requerida"}), 400

    existing = _find_existing_order_by_reference(
        reference,
        statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
    )
    if not existing:
        existing = _find_existing_order_by_capture_reference(
            reference,
            statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
        )

    if existing:
        return jsonify({
            "ok": True,
            "exists": True,
            "message": _reference_conflict_error_message(existing)
        })

    return jsonify({"ok": True, "exists": False})


@app.route("/orders/extract-capture-reference", methods=["POST"])
def extract_capture_reference_preview():
    capture_file = request.files.get("payment_capture")
    if not capture_file or not capture_file.filename:
        return jsonify({"ok": False, "error": "Comprobante requerido"}), 400
    if not _allowed_file(capture_file.filename):
        return jsonify({"ok": False, "error": "Formato de imagen no permitido"}), 400

    temp_capture_path = ""
    try:
        temp_capture_path = _save_capture(capture_file)
        if not temp_capture_path:
            return jsonify({"ok": False, "error": "No se pudo guardar el comprobante"}), 400

        extracted_reference, extraction_status = _extract_capture_reference(temp_capture_path)
        error_message = _capture_reference_status_error_message(extraction_status)
        if error_message:
            return jsonify({
                "ok": False,
                "error": error_message,
                "status": extraction_status,
            }), 503
        return jsonify({
            "ok": True,
            "reference": str(extracted_reference or ""),
            "status": extraction_status,
            "found": bool(extracted_reference),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    finally:
        if temp_capture_path:
            _delete_capture(temp_capture_path)


@app.route("/admin/orders/<int:oid>/reference", methods=["POST"])
def admin_orders_update_reference(oid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404
    if (o.status or "").lower() != "pending":
        return jsonify({"ok": False, "error": "Solo puedes editar la referencia de órdenes pendientes"}), 409

    data = request.get_json(silent=True) or {}
    new_reference = (data.get("reference") or "").strip()
    ok, ref_or_error = _validate_order_reference_value(o, new_reference, exclude_order_id=o.id)
    if not ok:
        return jsonify({"ok": False, "error": ref_or_error}), 400

    previous_reference = str(o.reference or "").strip()
    if ref_or_error == previous_reference:
        return jsonify({
            "ok": True,
            "reference": previous_reference,
            "payment_verify": _pabilo_get_payment_state(o),
            "changed": False,
        })

    o.reference = ref_or_error
    _reset_order_payment_verification_state(
        o,
        message=f"Referencia actualizada por admin de {previous_reference or 'N/A'} a {ref_or_error}",
        source="admin_reference_edit",
    )
    db.session.commit()
    return jsonify({
        "ok": True,
        "reference": o.reference,
        "payment_verify": _pabilo_get_payment_state(o),
        "changed": True,
    })


_ADMIN_PLAYER_ID_RE = re.compile(r"^[0-9A-Za-z_-]{4,40}$")


@app.route("/admin/orders/<int:oid>/player-id", methods=["POST"])
def admin_orders_update_player_id(oid: int):
    """Corrige el ID de jugador de una orden cuya recarga falló (p. ej. «ID de jugador incorrecto») y la reenvía.

    Solo cambia las recargas que NO se entregaron ni están en curso (failed / not_found / pending) y que iban a ese
    ID. Cada una recibe un external_order_id nuevo (sufijo -ID<n>) para que el proveedor la trate como un pedido
    nuevo y no devuelva la respuesta guardada del intento fallido, y su contador de intentos vuelve a 0.
    Orden aprobada → se reenvía en el acto (mismo camino y mismo lock que el botón «Procesar»)."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    data = request.get_json(silent=True) or {}
    new_id = re.sub(r"\s+", "", str(data.get("player_id") or ""))
    new_zone = re.sub(r"\s+", "", str(data.get("player_zone") or "")) if "player_zone" in data else None
    if not _ADMIN_PLAYER_ID_RE.match(new_id):
        return jsonify({"ok": False, "error": "Escribe un ID válido (solo números o letras, sin espacios)"}), 400
    if new_zone and not _ADMIN_PLAYER_ID_RE.match(new_zone) and not new_zone.isdigit():
        return jsonify({"ok": False, "error": "Zona ID inválida"}), 400

    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404
    if (o.status or "").lower() not in ("pending", "approved"):
        return jsonify({"ok": False, "error": "Solo se puede corregir el ID de órdenes pendientes o con la recarga fallida"}), 409

    old_id = re.sub(r"\s+", "", str(data.get("old_player_id") or o.customer_id or ""))
    if new_id == old_id and new_zone in (None, str(o.customer_zone or "").strip()):
        return jsonify({"ok": True, "changed": False})

    lock_handle = _order_dispatch_lock_acquire(o.id)
    if not lock_handle:
        return jsonify({"ok": False, "error": "La orden se está procesando ahora mismo, intenta en unos segundos"}), 409
    try:
        db.session.refresh(o)
        state = _load_order_automation_state(o)
        units = _build_order_auto_recharge_units(o, state)
        if any((u.get("status") or "") == "processing" for u in units):
            return jsonify({"ok": False, "error": "Hay una recarga en verificación: espera a que termine"}), 409
        afectadas = [u for u in units if str(u.get("player_id") or "") == old_id
                     and (u.get("status") or "pending") in ("failed", "not_found", "pending")]
        if units and not afectadas:
            return jsonify({"ok": False, "error": f"No hay recargas sin entregar con el ID {old_id}"}), 409

        # el ID vive en la orden y, en órdenes con varios IDs, en cada entrada de items_json
        if str(o.customer_id or "").strip() == old_id:
            o.customer_id = new_id
            if new_zone is not None:
                o.customer_zone = new_zone
            o.customer_name = ""  # el nick era del ID equivocado
        try:
            entries = json.loads(o.items_json or "[]") if (o.items_json or "").strip() else []
        except Exception:
            entries = []
        if isinstance(entries, list) and entries:
            tocadas = False
            for ent in entries:
                if isinstance(ent, dict) and str(ent.get("customer_id") or "").strip() == old_id:
                    ent["customer_id"] = new_id
                    if new_zone is not None:
                        ent["customer_zone"] = new_zone
                    ent.pop("player_nick", None)
                    tocadas = True
            if tocadas:
                o.items_json = json.dumps(entries, ensure_ascii=False)

        claves = {u.get("unit_key") for u in afectadas}
        if not state.get("units"):
            state["units"] = units  # orden sin unidades guardadas (formato viejo): se guardan ya
        for raw in state["units"]:
            if isinstance(raw, dict) and raw.get("unit_key") in claves:
                actual = str(raw.get("external_order_id") or f"INE-{o.id}")
                previo = re.search(r"-ID(\d+)$", actual)
                base = actual[:previo.start()] if previo else actual
                n = int(previo.group(1)) + 1 if previo else 1
                raw.update(external_order_id=f"{base}-ID{n}", status="failed", error="", attempt_count=0,
                           player_name="", reference_no="", player_id=new_id)
        historial = state.get("player_id_changes") or []
        historial.append({"old": old_id, "new": new_id, "zone": new_zone, "units": sorted(claves),
                          "by": user.get("email") or user.get("id"), "at": datetime.utcnow().isoformat()})
        state["player_id_changes"] = historial[-10:]
        state["error"] = ""
        _save_order_automation_state(o, state)
        db.session.commit()
    finally:
        _order_dispatch_lock_release(lock_handle, o.id)

    payload = {"ok": True, "changed": True, "player_id": new_id, "units": len(afectadas), "dispatched": False}
    if (o.status or "").lower() == "approved" and afectadas:
        try:
            result = _dispatch_order_auto_recharges(o, binance_auto=bool(state.get("binance_auto")))
            summary = result.get("summary") or {}
            if summary.get("total_units", 0) > 0 and summary.get("completed_units", 0) >= summary.get("total_units", 0):
                _send_order_completed_email_if_needed(o)
            payload.update(dispatched=True, webb_recarga={
                "ok": bool(result.get("ok")), "error": result.get("error") or "",
                "pending_verification": bool(result.get("pending_verification")), "summary": summary})
        except Exception as exc:
            payload.update(dispatched=False, error_envio=str(exc))
    return jsonify(payload)


def _public_base_url() -> str:
    """URL pública del sitio para los enlaces de retorno/webhook de Binance Pay."""
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    base = (request.url_root or "").rstrip("/")
    host = urllib.parse.urlparse(base).hostname or ""
    if base.startswith("http://") and host not in ("localhost", "127.0.0.1"):
        base = "https://" + base[len("http://"):]
    return base


def _order_created_payload(order_obj, *, idempotent: bool = False) -> dict:
    payload = {"ok": True, "order_id": order_obj.id}
    if idempotent:
        payload["idempotent"] = True
    if _is_binance_pay_order(order_obj) and (order_obj.status or "").lower() == "pending":
        checkout_url = str(_pabilo_get_payment_state(order_obj).get("binance_pay_checkout_url") or "")
        if checkout_url:
            payload["binance_pay_url"] = checkout_url
    return payload


@app.route("/webhook-binance-pay", methods=["POST"])
def webhook_binance_pay():
    """Notificación de Binance Pay. No se confía en el cuerpo: solo se usa para saber
    qué orden consultar; el pago se confirma con la API de consulta."""
    ok_resp = jsonify({"returnCode": "SUCCESS", "returnMessage": None})
    try:
        body = request.get_json(silent=True) or {}
        inner = body.get("data")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except Exception:
                inner = {}
        trade_no = str((inner or {}).get("merchantTradeNo") or "").strip()
        if not trade_no or not re.fullmatch(r"[A-Za-z0-9]{1,32}", trade_no):
            return ok_resp
        order_obj = Order.query.filter(
            Order.reference == trade_no,
            Order.method == "binance",
        ).order_by(Order.id.desc()).first()
        if order_obj:
            _binance_pay_sync_order(order_obj, source_label="BinancePayWebhook")
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"[BinancePayWebhook] Error: {exc}")
    return ok_resp


def _parse_raw_order_items(raw_items):
    if isinstance(raw_items, str):
        try:
            raw_items = json.loads(raw_items)
        except Exception:
            return []
    return raw_items if isinstance(raw_items, list) else []


def _entry_player_fields(ent):
    """(ID, zona, error) opcionales de una entrada de `items` (multi-ID).
    Mismo formato que customer_id / customer_zone de la orden: solo dígitos."""
    if not isinstance(ent, dict):
        return "", "", None
    cid = str(ent.get("customer_id") or "").strip()
    zone = str(ent.get("customer_zone") or "").strip()
    if cid and not cid.isdigit():
        return "", "", "El ID de jugador de cada ítem debe ser numérico"
    if zone and not zone.isdigit():
        return "", "", "La Zona ID de cada ítem debe ser numérica"
    if zone and not cid:
        return "", "", "Un ítem trae Zona ID sin ID de jugador"
    if len(cid) > 120 or len(zone) > 120:
        return "", "", "ID de jugador demasiado largo en un ítem"
    return cid, zone, None


@app.route("/orders", methods=["POST"])
def create_order():
    try:
        # Support both JSON (legacy) and multipart/form-data (with file upload)
        content_type = request.content_type or ""
        if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
            data = request.form
            def _get(key, default=""):
                return (data.get(key) or default)
        else:
            data = request.get_json(silent=True) or {}
            def _get(key, default=""):
                return (data.get(key) or default)

        gid_raw = _get("store_package_id")
        if not gid_raw:
            return jsonify({"ok": False, "error": "store_package_id requerido"}), 400
        gid = int(gid_raw)
        # Gift Cards solo se venden a usuarios logueados: así los códigos
        # comprados quedan visibles en "Mis códigos" de su perfil.
        session_user = session.get("user") or {}
        # Flop IA (chat) crea órdenes desde su servidor: entra con su clave interna.
        # Por WhatsApp también vende Gift Cards: el código se lo entrega en el chat.
        flop_token = (os.environ.get("FLOP_IA_ORDER_TOKEN") or "").strip()
        sent_flop_token = str(request.headers.get("X-Flop-Token") or "").strip()
        is_flop_order = bool(flop_token and sent_flop_token
                             and _hmac_module.compare_digest(sent_flop_token.encode(), flop_token.encode()))
        try:
            pkg_for_checks = StorePackage.query.get(gid)
        except Exception:
            pkg_for_checks = None
        if pkg_for_checks and str(pkg_for_checks.category or "").strip().lower() in ("gift", "gif", "giftcards"):
            if not session_user and not is_flop_order:
                return jsonify({
                    "ok": False,
                    "error": "Debes iniciar sesión para comprar Gift Cards",
                    "login_required": True,
                }), 401
        item_id = _get("item_id") or None
        if item_id is not None:
            try:
                item_id = int(item_id)
            except Exception:
                item_id = None
        method = _get("method").strip()
        currency = (_get("currency") or "USD").strip()
        try:
            amount = float(_get("amount") or 0)
        except Exception:
            amount = 0.0
        currency_upper = currency.upper()
        if method == "pm" or currency_upper in ("BSD", "VES", "BS"):
            amount = float(int(round(amount))) if amount > 0 else 0.0
        reference = _get("reference").strip()
        name = _get("name").strip()
        email = _get("email").strip()
        phone = _get("phone").strip()
        customer_id = _get("customer_id").strip()
        customer_zone = _get("customer_zone").strip()
        special_code = _get("special_code").strip()
        verified_nick = _get("nn").strip()
        payer_dni_type = (_get("payer_dni_type") or "").strip().upper()
        payer_dni_number = (_get("payer_dni_number") or "").strip()
        payer_bank_origin = (_get("payer_bank_origin") or "").strip()
        payer_phone = (_get("payer_phone") or "").strip()
        payer_payment_date = (_get("payer_payment_date") or "").strip()
        payer_movement_type = (_get("payer_movement_type") or "").strip().upper()
        idempotency_key = _normalize_order_idempotency_key(
            request.headers.get("X-Idempotency-Key") or _get("idempotency_key")
        )

        if idempotency_key:
            existing_idempotent_order = _find_order_by_idempotency_key(idempotency_key)
            if existing_idempotent_order:
                _remember_thanks_order(existing_idempotent_order.id)
                return jsonify(_order_created_payload(existing_idempotent_order, idempotent=True))

        use_binance_pay = (method == "binance" and _binance_pay_enabled())
        if use_binance_pay:
            if currency_upper != "USD":
                return jsonify({"ok": False, "error": "Binance Pay solo acepta montos en USD"}), 400
            # La referencia la genera el servidor: es el merchantTradeNo de Binance Pay
            reference = _binance_pay_generate_trade_no()

        if payer_dni_type and payer_dni_type not in ("V", "E", "J", "P", "G"):
            payer_dni_type = ""
        if payer_payment_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", payer_payment_date):
            return jsonify({"ok": False, "error": "La fecha de pago es inválida"}), 400
        if payer_movement_type and payer_movement_type not in ("GENERIC", "MOVIL_PAY", "TRANSFER"):
            payer_movement_type = ""

        if _login_required_to_buy() and not session_user and not is_flop_order:
            return jsonify({"ok": False, "error": "Inicia sesión para comprar", "login_required": True}), 401
        profile_user = None
        if session_user.get("role") == "user" and session_user.get("user_id"):
            try:
                profile_user = User.query.get(int(session_user["user_id"]))
            except Exception:
                profile_user = None
        if profile_user is not None:
            if not email:
                email = profile_user.email or ""
            if not phone:
                phone = profile_user.phone or ""
            if not name:
                name = profile_user.name or ""

        # BDV (API Conciliación): para Pago Móvil hacen falta los datos del pagador.
        if method == "pm" and _payment_verification_provider() == "bdv":
            # El banco es opcional: si no viene, la verificación prueba los bancos.
            payer_bank_origin = re.sub(r"\D", "", payer_bank_origin)[:4]
            if payer_bank_origin not in _BDV_BANK_CODES:
                payer_bank_origin = ""
            normalized_payer_phone = _bdv_normalize_phone(payer_phone or phone)
            if not normalized_payer_phone:
                return jsonify({"ok": False, "error": "Escribe el teléfono desde el que hiciste el Pago Móvil (04XX...)"}), 400
            payer_phone = normalized_payer_phone
            # El teléfono de Pago Móvil queda guardado en el perfil para la próxima compra.
            if profile_user is not None and profile_user.phone != normalized_payer_phone:
                profile_user.phone = normalized_payer_phone
            # Con menos dígitos el BDV no encuentra el pago (probado: 5 dígitos fallan).
            if len(re.sub(r"\D", "", reference)) < _BDV_MIN_REFERENCE_DIGITS:
                return jsonify({"ok": False, "error": f"Escribe la referencia completa del comprobante (mínimo {_BDV_MIN_REFERENCE_DIGITS} dígitos)"}), 400
            # Cédula opcional: el BDV no la exige y sin ella la venta va al libro como consumidor final.
            payer_dni_number = re.sub(r"\D", "", payer_dni_number)
            if payer_dni_number and not payer_dni_type:
                payer_dni_type = "V"
            # Fecha opcional: si no viene, se usa la de la orden (y ayer como segundo intento).
            if payer_payment_date:
                today_ve = now_ve().date()
                try:
                    pay_day = datetime.strptime(payer_payment_date, "%Y-%m-%d").date()
                except Exception:
                    return jsonify({"ok": False, "error": "La fecha de pago es inválida"}), 400
                if pay_day > today_ve:
                    return jsonify({"ok": False, "error": "La fecha de pago no puede ser futura"}), 400
                if (today_ve - pay_day).days > _BDV_MAX_PAYMENT_AGE_DAYS:
                    return jsonify({"ok": False, "error": f"Solo se aceptan pagos de los últimos {_BDV_MAX_PAYMENT_AGE_DAYS} días. Escribe al soporte."}), 400

        if not email:
            return jsonify({"ok": False, "error": "Correo requerido"}), 400

        # Multi-ID: cada ítem puede traer su propio customer_id / customer_zone.
        # Se validan aquí (400 claro); si la orden no trae ID propio, toma el del primer ítem.
        _extra_players = {}
        for _pe in _parse_raw_order_items(data.get("items")):
            _pcid, _pzone, _perr = _entry_player_fields(_pe)
            if _perr:
                return jsonify({"ok": False, "error": _perr}), 400
            if _pcid:
                _extra_players[(_pcid, _pzone)] = None
        if _extra_players and not customer_id:
            customer_id, customer_zone = next(iter(_extra_players))

        if customer_id and not customer_id.isdigit():
            return jsonify({"ok": False, "error": "El ID de jugador debe ser numérico"}), 400

        if customer_zone and not customer_zone.isdigit():
            return jsonify({"ok": False, "error": "La Zona ID debe ser numérica"}), 400

        ml_package_id = (get_config_value("ml_package_id", "") or "").strip()
        if ml_package_id and str(gid) == ml_package_id and not customer_zone:
            return jsonify({"ok": False, "error": "La Zona ID es requerida para este juego"}), 400
        try:
            so_conn = SmileOneConnection.query.filter_by(store_package_id=gid, active=True).first()
        except Exception:
            so_conn = None
        if so_conn and bool(getattr(so_conn, "requires_zone", False)) and not customer_zone:
            return jsonify({"ok": False, "error": "La Zona ID es requerida para este juego"}), 400

        # ID obligatorio y verificado en los juegos que tienen verificador: el nick que manda
        # el navegador (nn) no se usa como prueba, se confirma aquí.
        _ver_estado, _ver_nick = _server_verify_player(gid, customer_id, customer_zone)
        if _ver_estado != "skip":
            if not customer_id:
                return jsonify({"ok": False, "error": "Escribe tu ID de jugador"}), 400
            _ver_error = _verified_player_error(_ver_estado)
            if _ver_error:
                return _ver_error
            verified_nick = _ver_nick

        # Blocklist check for player IDs. Las órdenes de Flop IA (WhatsApp, con su clave interna) no la aplican:
        # el dueño atiende por ahí a los IDs bloqueados en la web (2-ene); en la web siguen bloqueados.
        try:
            if customer_id and not is_flop_order:
                blk = BlockedCustomer.query.filter(
                    db.func.lower(BlockedCustomer.customer_id) == customer_id.lower(),
                    BlockedCustomer.active == True
                ).first()
                if blk:
                    return jsonify({"ok": False, "error": "Este ID de jugador está bloqueado. Contacta soporte"}), 403
        except Exception:
            pass

        # Multi-ID: los demás IDs pasan por la misma verificación y lista de bloqueo.
        for (_xcid, _xzone) in list(_extra_players):
            if _xcid == customer_id and _xzone == customer_zone:
                _extra_players[(_xcid, _xzone)] = verified_nick
                continue
            _x_estado, _x_nick = _server_verify_player(gid, _xcid, _xzone)
            if _x_estado != "skip":
                _x_error = _verified_player_error(_x_estado)
                if _x_error:
                    return _x_error
                _extra_players[(_xcid, _xzone)] = _x_nick
            try:
                _xblk = None if is_flop_order else BlockedCustomer.query.filter(
                    db.func.lower(BlockedCustomer.customer_id) == _xcid.lower(),
                    BlockedCustomer.active == True
                ).first()
            except Exception:
                _xblk = None
            if _xblk:
                return jsonify({"ok": False, "error": f"El ID de jugador {_xcid} está bloqueado. Contacta soporte"}), 403

        if not use_binance_pay:
            reference_ok, reference_or_error = _validate_reference_input(method, reference)
            if not reference_ok:
                return jsonify({"ok": False, "error": reference_or_error}), 400
            reference = reference_or_error

        existing_order = None if use_binance_pay else _find_existing_order_by_reference(
            reference,
            statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
        )
        if not existing_order and not use_binance_pay:
            # También contra referencias extraídas de comprobantes de otras órdenes
            existing_order = _find_existing_order_by_capture_reference(
                reference,
                statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
            )
        if existing_order:
            return jsonify({"ok": False, "error": _reference_conflict_error_message(existing_order)}), 400
        if amount <= 0:
            return jsonify({"ok": False, "error": "Monto inválido"}), 400
        if method not in ("pm", "binance"):
            return jsonify({"ok": False, "error": "Método inválido"}), 400
        if not phone:
            return jsonify({"ok": False, "error": "Teléfono requerido"}), 400

        o = Order(
            store_package_id=gid,
            item_id=item_id,
            method=method,
            currency=currency,
            amount=amount,
            reference=reference,
            capture_reference="",
            name=name,
            email=email,
            phone=phone,
            user_id=(session_user.get("user_id") or None),
            customer_id=customer_id,
            customer_zone=customer_zone,
            customer_name=verified_nick or name or email or customer_id,
            status="pending",
            special_code=special_code,
            idempotency_key=idempotency_key or None,
            payer_dni_type=payer_dni_type,
            payer_dni_number=payer_dni_number,
            payer_bank_origin=payer_bank_origin,
            payer_phone=payer_phone or phone,
            payer_payment_date=payer_payment_date,
            payer_movement_type=payer_movement_type,
        )
        # If client sent multiple items, store them in items_json
        # Apply influencer discount if special_code provided
        discount_fraction = 0.0
        used_secondary_code = False
        normalized_secondary_code = ""
        if special_code:
            try:
                su, is_secondary_code = resolve_special_user_for_code(special_code)
                if su:
                    if is_secondary_code:
                        if not customer_id:
                            return jsonify({"ok": False, "error": "El código adicional requiere ID de jugador"}), 400
                        already_used = SpecialCodeUsage.query.filter(
                            SpecialCodeUsage.code == special_code.lower(),
                            db.func.lower(SpecialCodeUsage.customer_id) == customer_id.lower(),
                        ).first()
                        if already_used:
                            return jsonify({"ok": False, "error": "Este código adicional ya fue usado por este ID de jugador"}), 400
                        discount_fraction = 0.10
                        used_secondary_code = True
                        normalized_secondary_code = special_code.lower()
                    else:
                        discount_fraction = float(su.discount_percent or 0.0) / 100.0
            except Exception:
                pass
        
        order_total_usd = amount_to_usd(amount, currency)
        order_total_usd_raw = float(order_total_usd or 0.0)

        def _append_order_item(target_items, game_item, qty_value, *, apply_single_discount=False):
            qty_value = max(int(qty_value or 1), 1)
            base_price = round(float(game_item.price or 0.0), 2)
            discounted_price = round(base_price * (1.0 - discount_fraction), 2)
            base_price_raw = float(game_item.price or 0.0)
            discounted_price_raw = base_price_raw * (1.0 - discount_fraction)

            if apply_single_discount and discount_fraction > 0:
                target_items.append({
                    "item_id": game_item.id,
                    "qty": 1,
                    "title": game_item.title,
                    "price": discounted_price,
                    "cost_unit_usd": float(game_item.profit_net_usd or 0.0),
                })
                if qty_value > 1:
                    target_items.append({
                        "item_id": game_item.id,
                        "qty": qty_value - 1,
                        "title": game_item.title,
                        "price": base_price,
                        "cost_unit_usd": float(game_item.profit_net_usd or 0.0),
                    })
                return True, discounted_price_raw + (base_price_raw * max(qty_value - 1, 0))

            target_items.append({
                "item_id": game_item.id,
                "qty": qty_value,
                "title": game_item.title,
                "price": base_price,
                "cost_unit_usd": float(game_item.profit_net_usd or 0.0),
            })
            return False, base_price_raw * qty_value

        try:
            raw_items = data.get("items")
            # When sent as form data, items is a JSON-encoded string
            if isinstance(raw_items, str):
                try:
                    raw_items = json.loads(raw_items)
                except Exception:
                    raw_items = []
            items_list = []
            discount_already_applied = False
            order_total_usd_raw = 0.0
            if isinstance(raw_items, list) and raw_items:
                for it_entry in raw_items:
                    try:
                        iid = int(it_entry.get("item_id"))
                    except Exception:
                        continue
                    qty = int(it_entry.get("qty") or 1)
                    if qty <= 0:
                        qty = 1
                    gi = GamePackageItem.query.get(iid)
                    if not gi:
                        continue
                    _before_len = len(items_list)
                    discount_used_now, line_total_raw = _append_order_item(
                        items_list,
                        gi,
                        qty,
                        apply_single_discount=bool(discount_fraction and not discount_already_applied),
                    )
                    _ecid, _ezone, _ = _entry_player_fields(it_entry)
                    if _ecid:
                        for _new_ent in items_list[_before_len:]:
                            _new_ent["customer_id"] = _ecid
                            _new_ent["customer_zone"] = _ezone
                            _enick = _extra_players.get((_ecid, _ezone)) or ""
                            if _enick:
                                _new_ent["player_nick"] = _enick
                    order_total_usd_raw += float(line_total_raw or 0.0)
                    discount_already_applied = discount_already_applied or discount_used_now
            if (not items_list) and item_id:
                gi = GamePackageItem.query.get(item_id)
                if gi:
                    qty = 1
                    _, order_total_usd_raw = _append_order_item(
                        items_list,
                        gi,
                        qty,
                        apply_single_discount=bool(discount_fraction and not discount_already_applied),
                    )
            if items_list:
                o.items_json = json.dumps(items_list)
                order_total_usd = round(sum(float(ent.get("price") or 0.0) * max(int(ent.get("qty") or 1), 1) for ent in items_list), 2)
        except Exception:
            pass
        # Pases de nivel: solo los que ese ID tiene disponibles, y una sola vez.
        try:
            _lp_entries = json.loads(o.items_json or "[]") or [{"item_id": item_id, "qty": 1}]
        except Exception:
            _lp_entries = [{"item_id": item_id, "qty": 1}]
        _lp_error = _level_pass["order_error"](gid, customer_id, _lp_entries)  # agrupa por customer_id de cada entrada
        if _lp_error:
            return jsonify({"ok": False, "error": _lp_error}), 400
        canonical_amount = amount_from_usd(order_total_usd_raw, currency)
        if canonical_amount <= 0:
            return jsonify({"ok": False, "error": "No se pudo calcular un monto válido para la orden"}), 400
        o.amount = canonical_amount
        o.price = round(float(order_total_usd or 0.0), 2)
        # Binance Pay: la comisión la paga el cliente. Solo sube `amount` (lo cobrado);
        # `price` sigue siendo el precio base para estadísticas y comisiones de afiliados.
        binance_pay_fee = 0.0
        if use_binance_pay:
            binance_pay_fee = _binance_pay_fee_for(o.amount)
            o.amount = float(Decimal(str(o.amount)) + Decimal(str(binance_pay_fee)))
            o.fee_amount = float(binance_pay_fee or 0)
        # Pago Móvil: la comisión bancaria la paga el cliente (mismo cálculo que el checkout)
        if method == "pm" and _order_is_bs(o) and _pm_fee_percent() > 0:
            pm_fee = _pm_fee_for(o.amount)
            o.amount = float(int(Decimal(str(o.amount))) + pm_fee)
            o.fee_amount = float(pm_fee)
        # Contabilidad: tasa del día y monto en Bs quedan fijos en la orden.
        _fill_order_fiscal_amounts(o)

        # Optional enforcement: mapped auto-recharge orders must use selected Pabilo method.
        if not use_binance_pay and _is_pabilo_payment_method_enforced_for_order(o):
            required_method = (_pabilo_config().get("method") or "pm").strip().lower()
            if (method or "").strip().lower() != required_method:
                return jsonify({
                    "ok": False,
                    "error": f"Este juego solo acepta pagos por {required_method.upper()} para recarga automática.",
                }), 400

        # Try to resolve special user id now for convenience
        try:
            if special_code:
                su, _ = resolve_special_user_for_code(special_code)
                if su:
                    o.special_user_id = su.id
        except Exception:
            pass
        try:
            db.session.add(o)
            db.session.flush()
            if used_secondary_code and o.special_user_id and customer_id:
                db.session.add(SpecialCodeUsage(
                    special_user_id=o.special_user_id,
                    code=normalized_secondary_code,
                    customer_id=customer_id,
                    order_id=o.id,
                ))
            # Save payment capture image if provided
            try:
                capture_file = request.files.get("payment_capture")
                if capture_file and capture_file.filename:
                    capture_path = _save_capture(capture_file)
                    if capture_path:
                        o.payment_capture = capture_path
                        current_payment_state = _pabilo_get_payment_state(o)
                        _pabilo_set_payment_state(o, {
                            **current_payment_state,
                            "capture_reference": str(o.capture_reference or ""),
                            "capture_reference_status": "pending_fallback",
                            "capture_reference_source": "",
                        })
            except Exception:
                pass
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            if idempotency_key:
                existing_idempotent_order = _find_order_by_idempotency_key(idempotency_key)
                if existing_idempotent_order:
                    _remember_thanks_order(existing_idempotent_order.id)
                    return jsonify(_order_created_payload(existing_idempotent_order, idempotent=True))
            raise
        if use_binance_pay:
            try:
                _binance_pay_create_checkout(o, _public_base_url(), fee=binance_pay_fee)
            except Exception as exc:
                print(f"[BinancePay] No se pudo crear el cobro para la orden #{o.id}: {exc}")
                try:
                    db.session.rollback()
                    SpecialCodeUsage.query.filter_by(order_id=o.id).delete()
                    db.session.delete(o)
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                return jsonify({"ok": False, "error": "No se pudo iniciar el pago con Binance Pay. Intenta de nuevo."}), 502
        try:
            _start_checkout_automation(o.id, current_app._get_current_object())
        except Exception:
            pass
        # Purge per-user beyond latest 30.
        # Seguridad (2026-11-18): antes filtraba por email + customer_id, datos que pone
        # quien compra: cualquiera podía borrar el historial de otro cliente creando 30
        # pedidos con su email e ID de juego, y si ambos venían vacíos el filtro quedaba
        # vacío y borraba TODOS los pedidos de la tienda salvo los 30 últimos. Ahora solo
        # se limpian pedidos de la propia cuenta (user_id); los de invitado no se tocan.
        try:
            purge_uid = getattr(o, "user_id", None)
            uq = Order.query.filter(Order.user_id == purge_uid) if purge_uid else None
            ids = [r.id for r in uq.order_by(Order.created_at.desc()).limit(30).all()] if uq is not None else []
            if ids:
                del_q = uq.filter(~Order.id.in_(ids))
                to_purge = del_q.all()
                if to_purge:
                    _fiscal_sync_orders(to_purge, commit=False)
                for op in to_purge:
                    if not _fiscal_order_should_record(op):
                        _delete_capture(op.payment_capture)
                    db.session.delete(op)
                db.session.commit()
        except Exception:
            db.session.rollback()
        _remember_thanks_order(o.id)
        return jsonify(_order_created_payload(o))
    except Exception as e:
        # Return error to client to help diagnose instead of 500
        try:
            db.session.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"Server error: {str(e)}"}), 500


@app.route("/admin/orders", methods=["GET"])
def admin_orders_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    try:
        page = max(int(request.args.get("page", 1) or 1), 1)
    except Exception:
        page = 1
    try:
        per_page = int(request.args.get("per_page", 20) or 20)
    except Exception:
        per_page = 20
    per_page = 20 if per_page <= 0 else min(per_page, 20)

    # Busqueda por ultimos digitos de la referencia o por ID de jugador
    q = (request.args.get("q") or "").strip()
    base_query = Order.query
    # Filtro por estado (suiche Todas / Pendientes / etc. en el admin)
    status_filter = (request.args.get("status") or "").strip().lower()
    if status_filter in ("pending", "approved", "rejected", "delivered"):
        base_query = base_query.filter(Order.status == status_filter)
    # Filtro "Solo IA": órdenes creadas por Flop IA (clave de idempotencia "ia-…" o la etiqueta en el nombre)
    if (request.args.get("origen") or "").strip().lower() == "ia":
        base_query = base_query.filter(db.or_(Order.idempotency_key.like("ia-%"), Order.name.like("%ORDEN IA%")))
    if q:
        # % y _ son comodines de LIKE: se escapan para que se busquen literales
        safe = q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{safe}%"
        filters = [
            db.func.lower(Order.reference).like(like, escape="\\"),
            db.func.lower(Order.customer_id).like(like, escape="\\"),
            db.func.lower(Order.capture_reference).like(like, escape="\\"),
        ]
        base_query = base_query.filter(db.or_(*filters))
    base_query = base_query.order_by(Order.created_at.desc())
    total_orders = base_query.count()
    total_pages = max((total_orders + per_page - 1) // per_page, 1)
    if page > total_pages:
        page = total_pages

    orders = (
        base_query
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    package_ids = sorted({int(x.store_package_id) for x in orders if int(getattr(x, "store_package_id", 0) or 0) > 0})
    item_ids = sorted({int(x.item_id) for x in orders if int(getattr(x, "item_id", 0) or 0) > 0})
    packages_by_id = {}
    items_by_id = {}
    if package_ids:
        try:
            packages_by_id = {
                int(pkg.id): pkg
                for pkg in StorePackage.query.filter(StorePackage.id.in_(package_ids)).all()
            }
        except Exception:
            packages_by_id = {}
    if item_ids:
        try:
            items_by_id = {
                int(item.id): item
                for item in GamePackageItem.query.filter(GamePackageItem.id.in_(item_ids)).all()
            }
        except Exception:
            items_by_id = {}

    out = []
    active_payment_provider = _payment_verification_provider()
    for x in orders:
        try:
            pkg = packages_by_id.get(int(x.store_package_id or 0)) if x.store_package_id else None
            it = items_by_id.get(int(x.item_id or 0)) if x.item_id else None
            items_payload = []
            if (x.items_json or '').strip():
                parsed = json.loads(x.items_json or '[]')
                if isinstance(parsed, list):
                    items_payload = parsed

            delivery_codes = _email_delivery_codes(x)

            auto_summary = _summarize_order_auto_recharges(_build_order_auto_recharge_units(x))
            payment_state = _pabilo_get_payment_state(x)
            pabilo_request = _pabilo_request_info(x)
            pabilo_eligibility = _pabilo_eligibility_info(x)
            recharge_failure = _order_recharge_failure(x)
            out.append({
                "recharge_failed": bool(recharge_failure.get("recharge_failed")),
                "recharge_error": str(recharge_failure.get("recharge_error") or ""),
                "id": x.id,
                "created_at": x.created_at.isoformat() if x.created_at else "",
                "status": x.status,
                "store_package_id": x.store_package_id,
                "package_name": pkg.name if pkg else "",
                "package_category": (pkg.category if pkg and pkg.category else "mobile"),
                "item_id": x.item_id,
                "item_title": it.title if it else "",
                "item_price_usd": (it.price if it else 0.0),
                "is_auto_mapped": bool(auto_summary.get("total_units")),
                "auto_recharge_summary": auto_summary,
                "payment_verification_provider_active": active_payment_provider,
                "payment_verify": payment_state,
                "pabilo_request": pabilo_request,
                "pabilo_eligible": bool(pabilo_eligibility.get("eligible")),
                "pabilo_eligibility": pabilo_eligibility,
                "items": items_payload,
                "customer_id": x.customer_id,
                "customer_zone": x.customer_zone or "",
                "customer_name": x.customer_name or "",
                "name": x.name,
                "email": x.email,
                "phone": x.phone,
                "method": x.method,
                "currency": x.currency,
                "amount": x.amount,
                "affiliate_code": x.special_code or "",
                "reference": x.reference,
                "capture_reference": x.capture_reference or "",
                "delivery_code": x.delivery_code or "",
                "delivery_codes": delivery_codes,
                "payment_capture": x.payment_capture or "",
                "payment_capture_url": (
                    f"{app.config.get('UPLOAD_URL_PREFIX', '/static/uploads').rstrip('/')}/{x.payment_capture}"
                    if x.payment_capture else ""
                ),
            })
        except Exception as order_error:
            out.append({
                "id": getattr(x, "id", None),
                "created_at": x.created_at.isoformat() if getattr(x, "created_at", None) else "",
                "status": getattr(x, "status", "pending") or "pending",
                "store_package_id": getattr(x, "store_package_id", None),
                "package_name": "",
                "package_category": "mobile",
                "item_id": getattr(x, "item_id", None),
                "item_title": "",
                "item_price_usd": 0.0,
                "is_auto_mapped": False,
                "auto_recharge_summary": {},
                "payment_verification_provider_active": active_payment_provider,
                "payment_verify": {},
                "pabilo_request": {},
                "pabilo_eligible": False,
                "pabilo_eligibility": {},
                "items": [],
                "customer_id": getattr(x, "customer_id", "") or "",
                "customer_zone": getattr(x, "customer_zone", "") or "",
                "customer_name": getattr(x, "customer_name", "") or "",
                "name": getattr(x, "name", "") or "",
                "email": getattr(x, "email", "") or "",
                "phone": getattr(x, "phone", "") or "",
                "method": getattr(x, "method", "") or "",
                "currency": getattr(x, "currency", "") or "",
                "amount": getattr(x, "amount", 0),
                "affiliate_code": getattr(x, "special_code", "") or "",
                "reference": getattr(x, "reference", "") or "",
                "capture_reference": getattr(x, "capture_reference", "") or "",
                "delivery_code": getattr(x, "delivery_code", "") or "",
                "delivery_codes": [],
                "payment_capture": getattr(x, "payment_capture", "") or "",
                "payment_capture_url": "",
                "load_error": f"No se pudo procesar la orden: {str(order_error)}",
            })
    return jsonify({
        "ok": True,
        "orders": out,
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total_orders": total_orders,
            "total_pages": total_pages,
            "has_prev": page > 1,
            "has_next": page < total_pages,
            "q": q,
        },
    })


# ==============================
# Blocked Customers (Player IDs) API
# ==============================

@app.route("/admin/blocked-customers", methods=["GET"])
def admin_blocked_customers_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rows = BlockedCustomer.query.order_by(BlockedCustomer.created_at.desc()).all()
    return jsonify({
        "ok": True,
        "blocked": [
            {
                "id": r.id,
                "customer_id": r.customer_id,
                "reason": r.reason or "",
                "active": bool(r.active),
                "created_at": (r.created_at.isoformat() if r.created_at else "")
            }
            for r in rows
        ]
    })

@app.route("/admin/blocked-customers", methods=["POST"])
def admin_blocked_customers_create():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    customer_id = (data.get("customer_id") or "").strip()
    reason = (data.get("reason") or "").strip()
    if not customer_id:
        return jsonify({"ok": False, "error": "customer_id requerido"}), 400
    # Avoid duplicates (case-insensitive)
    existing = BlockedCustomer.query.filter(db.func.lower(BlockedCustomer.customer_id) == customer_id.lower()).first()
    if existing:
        # If exists, update fields instead of creating a duplicate
        existing.reason = reason or existing.reason
        existing.active = bool(data.get("active", True))
        db.session.commit()
        return jsonify({"ok": True, "blocked": {"id": existing.id, "customer_id": existing.customer_id, "reason": existing.reason or "", "active": bool(existing.active)}})
    row = BlockedCustomer(customer_id=customer_id, reason=reason, active=bool(data.get("active", True)))
    db.session.add(row)
    db.session.commit()
    return jsonify({"ok": True, "blocked": {"id": row.id, "customer_id": row.customer_id, "reason": row.reason or "", "active": bool(row.active)}})

@app.route("/admin/blocked-customers/<int:bid>", methods=["PATCH", "PUT"])
def admin_blocked_customers_update(bid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    row = BlockedCustomer.query.get(bid)
    if not row:
        return jsonify({"ok": False, "error": "No encontrado"}), 404
    if "customer_id" in data and str(data.get("customer_id") or "").strip():
        row.customer_id = str(data.get("customer_id")).strip()
    if "reason" in data:
        row.reason = (data.get("reason") or "").strip()
    if "active" in data:
        row.active = bool(data.get("active"))
    db.session.commit()
    return jsonify({"ok": True, "blocked": {"id": row.id, "customer_id": row.customer_id, "reason": row.reason or "", "active": bool(row.active)}})

@app.route("/admin/blocked-customers/<int:bid>", methods=["DELETE"])
def admin_blocked_customers_delete(bid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    row = BlockedCustomer.query.get(bid)
    if not row:
        return jsonify({"ok": False, "error": "No encontrado"}), 404
    db.session.delete(row)
    db.session.commit()
    return jsonify({"ok": True})

@app.route("/orders/my", methods=["GET"])
def orders_my():
    user = session.get("user")
    if not user:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    q = Order.query
    role = user.get("role")
    if role == "admin":
        email = (request.args.get("email") or "").strip()
        customer_id = (request.args.get("customer_id") or "").strip()
        if email:
            q = q.filter(Order.email == email)
        if customer_id:
            q = q.filter(Order.customer_id == customer_id)
        q = q.order_by(Order.created_at.desc()).limit(50)
    elif role == "user":
        uid = user.get("user_id")
        if not uid:
            return jsonify({"ok": True, "orders": []})
        filters = [Order.user_id == uid]
        # Seguridad (2026-11-18): antes se mostraban también todos los pedidos con el
        # mismo email, pero el registro y /auth/profile no verifican el email, así que
        # bastaba ponerse el email de otro cliente para ver sus pedidos y códigos.
        # Ahora los pedidos de invitado (sin user_id) por email solo se muestran si la
        # cuenta está enlazada a Google (email verificado por Google y no editable).
        u_self = User.query.get(uid)
        if u_self and (u_self.google_sub or "").strip() and (u_self.email or "").strip():
            filters.append(db.and_(
                Order.user_id.is_(None),
                db.func.lower(Order.email) == u_self.email.strip().lower(),
            ))
        q = q.filter(db.or_(*filters)).order_by(Order.created_at.desc()).limit(50)
    else:
        # Affiliates or other roles: do not expose buyer orders
        return jsonify({"ok": True, "orders": []})
    rows = q.all()
    out = []
    for x in rows:
        pkg = StorePackage.query.get(x.store_package_id)
        it = GamePackageItem.query.get(x.item_id) if x.item_id else None
        # Parse items_json if available
        items_payload = []
        try:
            if (x.items_json or '').strip():
                parsed = json.loads(x.items_json or '[]')
                if isinstance(parsed, list):
                    items_payload = parsed
        except Exception:
            items_payload = []
        # Incluye los PINs de la entrega automática (automation_json)
        delivery_codes = _email_delivery_codes(x) if (x.status or "") in ("approved", "delivered") else []
        underpaid_info = {}
        try:
            if (x.status or "").lower() == "pending":
                x_state = _pabilo_get_payment_state(x)
                if x_state.get("underpaid"):
                    underpaid_info = {"underpaid": True,
                                      "remaining": float(_order_partial_summary(x, x_state)["remaining"])}
        except Exception:
            underpaid_info = {}
        # Al cliente solo se le dice que la recarga quedó pendiente (sin el error interno)
        recharge_failed = bool(_order_recharge_failure(x).get("recharge_failed"))
        out.append({
            **underpaid_info,
            "recharge_failed": recharge_failed,
            "id": x.id,
            "created_at": (x.created_at.isoformat() if hasattr(x.created_at, 'isoformat') else str(x.created_at)),
            "status": x.status,
            "store_package_id": x.store_package_id,
            "package_name": pkg.name if pkg else "",
            "package_category": (pkg.category if pkg and pkg.category else "mobile"),
            "item_id": x.item_id,
            "item_title": it.title if it else "",
            "item_price_usd": (it.price if it else 0.0),
            "items": items_payload,
            "customer_id": x.customer_id,
            "customer_zone": x.customer_zone or "",
            "name": x.name,
            "email": x.email,
            "phone": x.phone,
            "method": x.method,
            "currency": x.currency,
            "amount": x.amount,
            "reference": x.reference,
            "capture_reference": x.capture_reference or "",
            "delivery_code": x.delivery_code or "",
            "delivery_codes": delivery_codes,
        })
    return jsonify({"ok": True, "orders": out})

@app.route("/admin/orders/<int:oid>/status", methods=["POST"])
def admin_orders_set_status(oid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    status = (data.get("status") or "").strip().lower()
    skip_payment_verification = bool(data.get("skip_payment_verification"))
    if status not in ("approved", "rejected"):
        return jsonify({"ok": False, "error": "Estado inválido"}), 400
    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404

    # PIN requerido para aprobar manualmente sin verificación de Pabilo (evita aprobaciones accidentales/no autorizadas).
    if status == "approved" and skip_payment_verification:
        submitted_pin = str(data.get("manual_approve_pin") or "").strip()
        if submitted_pin != ADMIN_MANUAL_APPROVE_PIN:
            return jsonify({"ok": False, "error": "PIN incorrecto", "pin_required": True}), 403

    # Bloquea aprobar si la referencia ya fue usada en otra orden activa (previene duplicados).
    if status == "approved" and (o.status or "").lower() == "pending":
        dup_order = _find_existing_order_by_reference(
            o.reference,
            exclude_order_id=o.id,
            statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
        )
        if not dup_order:
            dup_order = _find_existing_order_by_capture_reference(
                o.reference,
                exclude_order_id=o.id,
                statuses=_ACTIVE_REFERENCE_ORDER_STATUSES,
            )
        if dup_order:
            return jsonify({
                "ok": False,
                "error": _reference_conflict_error_message(dup_order),
                "duplicate_reference": True,
            }), 409

    # Enforce payment verification via Pabilo for mapped auto-recharge orders when enabled.
    if status == "approved" and (o.status or "").lower() == "pending" and _order_is_pabilo_eligible(o) and not skip_payment_verification:
        payment_state = _pabilo_get_payment_state(o)
        if not payment_state.get("verified"):
            verification = _pabilo_verify_and_update_order(o, auto_approve_on_verified=False, source="admin_approve")
            if not verification.get("verified"):
                return jsonify({
                    "ok": False,
                    "error": verification.get("message") or "Pago no verificado en Pabilo",
                    "payment_verify": verification,
                }), 409
    elif status == "approved" and (o.status or "").lower() == "pending" and skip_payment_verification:
        pay_state = _pabilo_get_payment_state(o)
        pay_state["provider"] = str(pay_state.get("provider") or "pabilo")
        pay_state["manual_override"] = True
        pay_state["manual_override_at"] = datetime.utcnow().isoformat()
        pay_state["message"] = "Recarga aprobada manualmente por admin sin verificación Pabilo"
        _pabilo_set_payment_state(o, pay_state)
        db.session.commit()
    # Optional: allow passing single or multiple gift codes when approving gift card orders
    code = (data.get("delivery_code") or "").strip()
    if code:
        o.delivery_code = code
    # Multiple codes support
    try:
        codes = data.get("delivery_codes")
        if isinstance(codes, list):
            clean = [str(c or '').strip() for c in codes]
            clean = [c for c in clean if c]
            if clean:
                o.delivery_codes_json = json.dumps(clean)
                # keep first for legacy compatibility
                o.delivery_code = o.delivery_code or clean[0]
    except Exception:
        pass
    prev_status = (o.status or '').lower()
    if status == "approved" and prev_status == "pending":
        db.session.flush()  # persist delivery_code(s) above before the conditional status UPDATE
        if not _try_transition_order_to_approved(o):
            return jsonify({"ok": False, "error": "La orden ya fue procesada por otro proceso (verificación automática)."}), 409
    else:
        o.status = status
        db.session.commit()
    if status == "approved" and prev_status != "approved":
        _credit_affiliate_commission(o)
    # Rechazar un canje devuelve el credito al mini (idempotente)
    if status == "rejected" and _order_paid_with_credit(o):
        _refund_order_credit(o, reason=(data.get("reason") or "Orden rechazada por el administrador").strip())
    # Notify buyer on approval (HTML email)
    try:
        if status == "approved" and (o.email or o.name) and not _order_has_auto_recharges(o):
            pkg = StorePackage.query.get(o.store_package_id)
            it = GamePackageItem.query.get(o.item_id) if o.item_id else None
            to_addr = o.email or None
            brand = _email_brand()
            if to_addr:
                html, text = build_order_approved_email(o, pkg, it)
                subject = _email_subject_for_order(o, pkg, brand)
                try:
                    send_email_html(to_addr, subject, html, text)
                except Exception:
                    send_email_async(to_addr, subject, text)
    except Exception:
        pass
    # Notify buyer on rejection (HTML email)
    try:
        if status == "rejected" and o.email:
            pkg = StorePackage.query.get(o.store_package_id)
            it = GamePackageItem.query.get(o.item_id) if o.item_id else None
            reason = (data.get("reason") or "").strip()
            brand = _email_brand()
            html, text = build_order_rejected_email(o, pkg, it, reason=reason)
            try:
                send_email_html(o.email, f"Orden #{o.id} rechazada - {brand}", html, text)
            except Exception:
                send_email_async(o.email, f"Orden #{o.id} rechazada - {brand}", text)
    except Exception:
        pass

    # ── Auto-recarga vía API marca blanca de Revendedores ──
    auto_dispatch = None
    try:
        if status == "approved" and o.status in ("approved", "delivered") and _order_has_auto_recharges(o):
            auto_dispatch = _dispatch_order_auto_recharges(o)
            auto_summary = auto_dispatch.get("summary") or {}
            if auto_summary.get("total_units", 0) > 0 and auto_summary.get("completed_units", 0) >= auto_summary.get("total_units", 0):
                _send_order_completed_email_if_needed(o)
    except Exception as exc:
        auto_dispatch = {
            "ok": False,
            "error": str(exc),
            "pending_verification": False,
            "order_id": o.id,
            "summary": _summarize_order_auto_recharges(_build_order_auto_recharge_units(o)),
        }

    response_payload = {"ok": True}
    if skip_payment_verification:
        response_payload["manual_override"] = True
    if auto_dispatch and auto_dispatch.get("summary", {}).get("total_units"):
        response_payload["webb_recarga"] = {
            "ok": bool(auto_dispatch.get("ok")),
            "error": auto_dispatch.get("error") or "",
            "pending_verification": bool(auto_dispatch.get("pending_verification")),
            "order_id": o.id,
            "summary": auto_dispatch.get("summary") or {},
        }

    return jsonify(response_payload)


@app.route("/admin/orders/<int:oid>/verify-payment", methods=["POST"])
def admin_orders_verify_payment(oid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404
    if (o.status or "").lower() not in ("pending", "approved", "delivered"):
        return jsonify({"ok": False, "error": "La orden no permite verificación"}), 400
    request_info = _pabilo_request_info(o)
    if not request_info.get("requestable"):
        return jsonify({
            "ok": False,
            "error": "Esta orden no se puede consultar en Pabilo",
            "request": request_info,
            "eligibility": _pabilo_eligibility_info(o),
        }), 400

    result = _pabilo_verify_and_update_order(
        o,
        auto_approve_on_verified=bool(_order_is_pabilo_eligible(o)),
        source="admin_manual",
    )
    return jsonify({"ok": True, "payment_verify": result, "order_status": o.status})


@app.route("/admin/orders/<int:oid>/verify-ubii", methods=["POST"])
def admin_orders_verify_ubii(oid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404
    if (o.status or "").lower() not in ("pending", "approved", "delivered"):
        return jsonify({"ok": False, "error": "La orden no permite verificación"}), 400

    cfg = _ubii_config()
    if _payment_verification_provider() != "ubii":
        return jsonify({"ok": False, "error": "Ubii no es el proveedor activo"}), 400

    data = request.get_json(silent=True) or {}
    text_field = str(cfg.get("text_field") or "texto").strip() or "texto"
    notification_text = _ubii_collect_payload_text(data, cfg)
    if not notification_text:
        return jsonify({
            "ok": False,
            "error": "Debes pegar el texto real de la notificacion de Ubii para verificar manualmente",
        }), 400

    extracted = _ubii_extract_notification_data({text_field: notification_text}, cfg)
    if notification_text and not extracted.get("text"):
        extracted["text"] = notification_text
    if extracted.get("amount") is None or not extracted.get("reference"):
        return jsonify({
            "ok": False,
            "error": "No se pudo extraer una referencia y un monto validos desde el texto de la notificacion de Ubii",
        }), 400

    expected_reference = _ubii_reference_match_key(o.reference or "")
    received_reference = _ubii_reference_match_key(extracted.get("reference") or "")
    if not expected_reference or expected_reference != received_reference:
        return jsonify({
            "ok": False,
            "error": "Los ultimos 4 digitos de la referencia de Ubii no coinciden con la orden",
            "payment_verify": {
                "provider": "ubii",
                "verified": False,
                "message": "Los ultimos 4 digitos de la referencia de Ubii no coinciden con la orden",
            },
        }), 400

    if _pabilo_normalize_method(o.method or "") != _pabilo_normalize_method(cfg.get("method") or "pm"):
        return jsonify({
            "ok": False,
            "error": "El método de pago de la orden no coincide con la configuración de Ubii",
            "payment_verify": {
                "provider": "ubii",
                "verified": False,
                "message": "El método de pago de la orden no coincide con la configuración de Ubii",
            },
        }), 400

    if not _ubii_order_amount_matches(o, extracted.get("amount")):
        return jsonify({
            "ok": False,
            "error": "El monto recibido en Ubii es menor al monto de la orden",
            "payment_verify": {
                "provider": "ubii",
                "verified": False,
                "message": "El monto recibido en Ubii es menor al monto de la orden",
            },
        }), 400

    result = _ubii_verify_and_update_order(
        o,
        extracted,
        payload=data,
        source="admin_manual_ubii",
    )
    return jsonify({"ok": True, "payment_verify": result, "order_status": o.status})


# external_order_id nuestro hacia Revendedores: "INE-{order_id}" o
# "INE-{order_id}-{index}" (multi-unidad), y "MG-{order_id}-..." para premios.
_REV_WEBHOOK_EXT_ID_RE = re.compile(r"^(?:INE|MG)-(\d+)(?:-|$)")


@app.route("/api/v1/webhook-status", methods=["POST"])
def revendedores_webhook_status():
    """Receptor del webhook de la API whitelabel de Revendedores.

    Esta URL ya estaba configurada en la cuenta API pero la ruta no existía
    (los webhooks llegaban a un 404). Revendedores avisa aquí cuando una
    orden suya cambia de estado — en particular cuando su reconciliador
    completa una recarga dinámica que quedó 'procesando'.

    El payload NUNCA decide el resultado (cualquiera podría falsificarlo):
    solo se usa external_order_id como pista de qué orden re-verificar.
    _verify_order_processing_units re-consulta /api/v1/order-status con
    nuestra propia API key bajo el advisory lock por orden — el mismo camino
    que el botón 'Verificar' del admin y el hilo de auto-verificación.
    """
    payload = request.get_json(silent=True) or {}
    ext_id = str((payload.get("order") or {}).get("external_order_id") or "").strip()

    if not payload.get("event") or not ext_id:
        return jsonify({"ok": False, "error": "Payload inválido: falta event o external_order_id"}), 400

    match = _REV_WEBHOOK_EXT_ID_RE.match(ext_id)
    if not match:
        # 200 igual para que Revendedores no reintente un id que no es nuestro.
        return jsonify({"ok": True, "warning": "external_order_id no corresponde a esta tienda"})

    order = Order.query.get(int(match.group(1)))
    if not order:
        return jsonify({"ok": True, "warning": "order not found"})

    if order.status != "pending":
        return jsonify({"ok": True, "result": "already_processed", "order_status": order.status})

    try:
        result = _verify_order_processing_units(order)
    except Exception as exc:
        print(f"[RevWebhook] Error verificando orden #{order.id}: {exc}")
        # No se toca la orden: el hilo de auto-verificación la retomará.
        return jsonify({"ok": True, "warning": "verification failed, ignored"})

    summary = (result or {}).get("summary") or {}
    if result.get("ok") and summary.get("processing_units", 0) <= 0:
        _send_order_completed_email_if_needed(order)
        print(f"[RevWebhook] Orden #{order.id} resuelta por webhook: estado={order.status}")

    return jsonify({"ok": True, "order_status": order.status})


def _verify_order_processing_units(o):
    """Re-consulta contra el proveedor las unidades 'processing' de una orden y
    actualiza su estado/emails. Lógica compartida por el botón 'Verificar' del
    admin y el hilo de auto-verificación (recargas lentas como pases de Blood
    Strike que tardan más de 60s en Revendedores).

    Returns dict: {"ok": bool, "error": str (solo si ok=False),
                   "summary": dict, "units": list}
    """
    lock_handle = _order_dispatch_lock_acquire(o.id)
    if not lock_handle:
        return {
            "ok": False,
            "error": "Esta orden ya se está verificando en otro proceso, intenta de nuevo en unos segundos",
            "summary": _summarize_order_auto_recharges(_build_order_auto_recharge_units(o)),
            "units": [],
        }
    try:
        return _verify_order_processing_units_locked(o)
    finally:
        _order_dispatch_lock_release(lock_handle, o.id)


def _verify_order_processing_units_locked(o):
    auto_resp = _load_order_automation_state(o)
    units = _build_order_auto_recharge_units(o, auto_resp)
    summary = _summarize_order_auto_recharges(units)

    processing_units = [unit for unit in units if (unit.get("status") or "") == "processing"]
    if not processing_units:
        return {"ok": True, "summary": summary, "units": units}

    webb_url, webb_api_key, _, _ = _revendedores_env()
    needs_revendedores = any(_unit_delivery_source(unit) == "revendedores_api" for unit in processing_units)
    if needs_revendedores and (not webb_url or not webb_api_key):
        return {"ok": False, "error": "Revendedores API no configurada", "summary": summary, "units": units}

    for unit in processing_units:
        unit["last_checked_at"] = datetime.utcnow().isoformat()
        if _unit_delivery_source(unit) == "game_script_direct":
            verify_result = _verify_game_script_unit(unit)
            _apply_dispatch_result_to_unit(unit, verify_result)
            continue

        ext_order_id = unit.get("external_order_id") or f"INE-{o.id}"
        try:
            resp = _requests_lib.get(
                f"{webb_url}/api/v1/order-status",
                params={"external_order_id": ext_order_id},
                headers={"X-API-Key": webb_api_key},
                timeout=15,
            )
            data = resp.json() if resp.ok else {}
        except Exception as e:
            return {"ok": False, "error": f"No se pudo verificar: {e}", "summary": summary, "units": units}

        if resp.status_code in (404, 405):
            unit["last_checked_at"] = datetime.utcnow().isoformat()
            unit["status"] = "failed"
            unit["error"] = "El proveedor no expone order-status para esta recarga. Puedes reenviarla manualmente."
            continue

        if not data.get("ok"):
            unit["last_checked_at"] = datetime.utcnow().isoformat()
            unit["status"] = "failed"
            unit["error"] = str(data.get("error") or "Error consultando Revendedores")
            continue

        found = data.get("found", False)
        rev_status = str(data.get("status") or "").strip().lower()
        rev_order = data.get("order", {}) or {}
        unit["last_checked_at"] = datetime.utcnow().isoformat()
        if found and rev_status == "completada":
            pin_result = _pin_result_from_rev(unit, rev_order)
            if bool(unit.get("direct_to_pin")) and not pin_result and not unit.get("pin_code"):
                # Gift card completada pero el código todavía no está: se vuelve a mirar luego
                unit["status"] = "processing"
                continue
            unit["status"] = "completed"
            unit["player_name"] = str(rev_order.get("player_name") or unit.get("player_name") or "")
            unit["reference_no"] = str(rev_order.get("reference_no") or unit.get("reference_no") or "")
            unit["error"] = ""
            if pin_result:
                unit["pin_code"] = pin_result["pin_code"]
                unit["pins"] = pin_result["pins"]
                unit["player_name"] = pin_result["player_name"]
        elif found and rev_status == "fallida":
            unit["status"] = "failed"
            unit["error"] = str(rev_order.get("error") or unit.get("error") or "Recarga falló en Revendedores")
        elif found and rev_status == "procesando":
            unit["status"] = "processing"
        else:
            unit["status"] = "not_found"
            unit["error"] = "No se encontró la recarga en Revendedores"

    summary = _summarize_order_auto_recharges(units)
    auto_resp.update({
        "source": _automation_source_from_units(units),
        "units": units,
        "summary": summary,
        "pending_verification": summary.get("processing_units", 0) > 0,
        "success": summary.get("total_units", 0) > 0 and summary.get("completed_units", 0) == summary.get("total_units", 0),
    })
    if summary.get("retryable_units", 0) > 0:
        auto_resp["error"] = next((str(unit.get("error") or "") for unit in units if unit.get("error")), "")
    elif auto_resp.get("error"):
        auto_resp.pop("error", None)
    o.status = _order_status_from_auto_summary(summary)
    _save_order_automation_state(o, auto_resp)
    _level_pass["consume_units"](o, units)
    db.session.commit()
    if auto_resp.get("success"):
        _ensure_minigame_assignment(o)
    if summary.get("total_units", 0) > 0 and summary.get("completed_units", 0) >= summary.get("total_units", 0):
        _send_order_completed_email_if_needed(o)
    return {"ok": True, "summary": summary, "units": units}


@app.route("/admin/orders/<int:oid>/verify-recharge", methods=["POST"])
def admin_orders_verify_recharge(oid: int):
    """Verifica si la recarga automática realmente se completó."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    o = Order.query.get(oid)
    if not o:
        return jsonify({"ok": False, "error": "No existe"}), 404
    if o.status not in ("pending", "approved"):
        return jsonify({"ok": True, "result": "already_processed", "order_status": o.status})

    auto_resp = _load_order_automation_state(o)
    units = _build_order_auto_recharge_units(o, auto_resp)
    summary = _summarize_order_auto_recharges(units)

    if summary.get("total_units", 0) <= 0:
        return jsonify({"ok": True, "result": "no_verification_needed", "can_approve": True})
    if summary.get("processing_units", 0) <= 0:
        if summary.get("completed_units", 0) >= summary.get("total_units", 0):
            return jsonify({
                "ok": True,
                "result": "completed",
                "order_status": "delivered",
                "summary": summary,
            })
        return jsonify({
            "ok": True,
            "result": "no_verification_needed",
            "can_approve": summary.get("retryable_units", 0) > 0,
            "summary": summary,
        })

    verify_result = _verify_order_processing_units(o)
    if not verify_result.get("ok"):
        return jsonify({"ok": False, "error": verify_result.get("error") or "No se pudo verificar", "can_approve": False})
    summary = verify_result["summary"]
    units = verify_result["units"]
    auto_resp = _load_order_automation_state(o)

    if summary.get("processing_units", 0) <= 0 and summary.get("pending_units", 0) > 0 and summary.get("failed_units", 0) <= 0:
        queued_result = _dispatch_order_auto_recharges(o, binance_auto=bool(auto_resp.get("binance_auto")))
        queued_summary = queued_result.get("summary") or {}
        if queued_summary.get("completed_units", 0) >= queued_summary.get("total_units", 0) and queued_summary.get("total_units", 0) > 0:
            _send_order_completed_email_if_needed(o)
            first_completed = next((unit for unit in (queued_result.get("units") or []) if (unit.get("status") or "") == "completed"), {})
            return jsonify({
                "ok": True,
                "result": "completed",
                "order_status": "delivered",
                "player_name": first_completed.get("player_name", ""),
                "reference_no": first_completed.get("reference_no", ""),
                "summary": queued_summary,
            })
        return jsonify({
            "ok": True,
            "result": "processing",
            "order_status": "pending",
            "can_approve": False,
            "message": f"Cola automática en curso: {queued_summary.get('completed_units', 0)}/{queued_summary.get('total_units', 0)} completadas.",
            "summary": queued_summary,
        })

    if summary.get("completed_units", 0) >= summary.get("total_units", 0):
        _send_order_completed_email_if_needed(o)
        first_completed = next((unit for unit in units if (unit.get("status") or "") == "completed"), {})
        return jsonify({
            "ok": True,
            "result": "completed",
            "order_status": "delivered",
            "player_name": first_completed.get("player_name", ""),
            "reference_no": first_completed.get("reference_no", ""),
            "summary": summary,
        })
    if summary.get("processing_units", 0) > 0:
        return jsonify({
            "ok": True,
            "result": "processing",
            "order_status": "pending",
            "can_approve": False,
            "message": f"Hay {summary.get('processing_units', 0)} recarga(s) aún procesándose en el proveedor automático.",
            "summary": summary,
        })
    return jsonify({
        "ok": True,
        "result": "failed",
        "order_status": "pending",
        "can_approve": summary.get("retryable_units", 0) > 0,
        "message": f"Quedan {summary.get('retryable_units', 0)} recarga(s) por reenviar.",
        "summary": summary,
    })


_REV_AUTO_RETRY_MAX_ATTEMPTS_PER_UNIT = 8


def _revendedores_pending_verification_loop():
    """Background: cada 60s re-verifica órdenes pendientes cuyas recargas siguen
    'processing' en el proveedor (p.ej. pases de Blood Strike, que tardan más de
    los 60s que espera el dispatch), y además reintenta automáticamente las
    unidades que quedaron 'failed'/'not_found' (p.ej. por un timeout o error de
    red puntual al hablar con Revendedores) hasta un máximo de intentos. Así la
    orden se aprueba y entrega sola sin que el admin tenga que darle a
    'Verificar' o 'Reenviar' manualmente."""
    import time as _t
    _t.sleep(75)  # esperar a que la app termine de arrancar
    while not _acquire_singleton_lock(_LOCK_REV_VERIFY):
        _t.sleep(30)
    while True:
        try:
            with app.app_context():
                cutoff = datetime.utcnow() - timedelta(hours=48)
                pending_orders = Order.query.filter(
                    Order.status.in_(("pending", "approved")),
                    Order.created_at >= cutoff,
                ).all()
                for order in pending_orders:
                    try:
                        state = _load_order_automation_state(order)
                        if not state:
                            continue
                        summary = state.get("summary") or {}
                        if state.get("pending_verification") or summary.get("processing_units", 0) > 0:
                            result = _verify_order_processing_units(order)
                            summary = result.get("summary") or {}
                            if result.get("ok") and summary.get("processing_units", 0) <= 0:
                                print(
                                    f"[RevAutoVerify] Orden #{order.id} resuelta: "
                                    f"{summary.get('completed_units', 0)}/{summary.get('total_units', 0)} "
                                    f"completadas, estado={order.status}"
                                )
                            state = _load_order_automation_state(order)
                            summary = state.get("summary") or {}

                        if summary.get("processing_units", 0) <= 0 and summary.get("retryable_units", 0) > 0:
                            units = state.get("units") or []
                            # El reenvío siempre empieza por la PRIMERA unidad pendiente y se corta en cuanto
                            # falla: el tope se mira en esa. Antes bastaba con que cualquier unidad tuviera
                            # intentos libres; con 2 tarjetas y la 1.ª rechazada, la 2.ª (0 intentos, nunca
                            # enviada) mantenía vivo el reintento y la 1.ª se reenvió 912 veces (orden 4965).
                            retryables = [
                                unit for unit in units
                                if (unit.get("status") or "") in ("failed", "not_found", "pending")
                            ]
                            has_retries_left = bool(retryables) and (
                                int(retryables[0].get("attempt_count") or 0) < _REV_AUTO_RETRY_MAX_ATTEMPTS_PER_UNIT
                            )
                            if has_retries_left:
                                retry_result = _dispatch_order_auto_recharges(order, binance_auto=bool(state.get("binance_auto")))
                                retry_summary = retry_result.get("summary") or {}
                                if retry_summary.get("total_units", 0) > 0 and retry_summary.get("completed_units", 0) >= retry_summary.get("total_units", 0):
                                    _send_order_completed_email_if_needed(order)
                                    print(f"[RevAutoVerify] Orden #{order.id} completada tras reintento automático.")
                    except Exception as exc:
                        print(f"[RevAutoVerify] Error orden #{order.id}: {exc}")
                    _t.sleep(2)  # rate-limit entre órdenes
        except Exception as exc:
            print(f"[RevAutoVerify] Thread error: {exc}")
        _t.sleep(60)


_rev_verify_thread = threading.Thread(target=_revendedores_pending_verification_loop, daemon=True)
_rev_verify_thread.start()


_PABILO_AUTO_RETRY_WINDOW_MINUTES = 20
_PABILO_AUTO_RETRY_MAX_ATTEMPTS = 8


def _pabilo_pending_verification_loop():
    """Background: reintenta la verificación de pago Pabilo de órdenes pending
    durante los primeros ~20 minutos tras la creación.

    _start_checkout_automation solo intenta verificar una vez, justo al crear la
    orden. Si el pago del cliente aún no aparecía reflejado en Pabilo en ese
    instante (el banco puede tardar unos segundos/minutos), la orden se quedaba
    'procesando' para siempre hasta que un admin le diera a 'Verificar' a mano.
    Este loop reintenta cada ~45s con un tope de intentos, así la mayoría de las
    órdenes se aprueban solas apenas el pago aparece en Pabilo.
    """
    import time as _t
    _t.sleep(50)
    while not _acquire_singleton_lock(_LOCK_PABILO_VERIFY):
        _t.sleep(30)
    while True:
        try:
            with app.app_context():
                if _payment_verification_provider() in ("pabilo", "bdv"):
                    cutoff = datetime.utcnow() - timedelta(minutes=_PABILO_AUTO_RETRY_WINDOW_MINUTES)
                    candidates = Order.query.filter(
                        Order.status == "pending",
                        Order.created_at >= cutoff,
                    ).all()
                    for order in candidates:
                        try:
                            payment_state = _pabilo_get_payment_state(order)
                            if payment_state.get("verified"):
                                continue
                            attempts = int(payment_state.get("attempts") or 0)
                            max_auto_attempts = (
                                _BDV_AUTO_RETRY_MAX_ATTEMPTS if _payment_verification_provider() == "bdv"
                                else _PABILO_AUTO_RETRY_MAX_ATTEMPTS
                            )
                            if attempts >= max_auto_attempts:
                                continue
                            # BDV: si el banco ya dio una respuesta definitiva (dato
                            # inválido, monto distinto, ya conciliado) reintentar no
                            # cambia nada; la orden queda para revisión del admin.
                            if (str(payment_state.get("bdv_result") or "") in ("already_conciliated", "invalid_field", "amount_mismatch", "underpaid")
                                    or payment_state.get("underpaid")):
                                continue
                            request_info = _pabilo_request_info(order)
                            if not request_info.get("requestable"):
                                continue
                            eligibility = _pabilo_eligibility_info(order)
                            result = _pabilo_verify_and_update_order(
                                order,
                                auto_approve_on_verified=bool(eligibility.get("eligible")),
                                source="pabilo_auto_retry",
                            )
                            if result.get("verified"):
                                print(f"[PabiloAutoRetry] Orden #{order.id} verificada, estado={order.status}")
                        except Exception as exc:
                            print(f"[PabiloAutoRetry] Error orden #{order.id}: {exc}")
                        _t.sleep(2)  # rate-limit entre órdenes
        except Exception as exc:
            print(f"[PabiloAutoRetry] Thread error: {exc}")
        _t.sleep(45)


_pabilo_verify_thread = threading.Thread(target=_pabilo_pending_verification_loop, daemon=True)
_pabilo_verify_thread.start()


@app.route("/admin/minigames/config", methods=["GET"])
def admin_minigames_config_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    _ensure_minigame_tables_ready()

    packages = StorePackage.query.filter_by(active=True).order_by(StorePackage.name.asc()).all()
    items = GamePackageItem.query.filter_by(active=True).order_by(GamePackageItem.store_package_id.asc(), GamePackageItem.title.asc()).all()
    mappings = _get_auto_mappings_for_item_ids([item.id for item in items])
    items_by_package = {}
    for item in items:
        mapping = mappings.get(int(item.id))
        if not mapping or not _minigame_mapping_is_id_game(mapping):
            continue
        items_by_package.setdefault(int(item.store_package_id), []).append({
            "id": item.id,
            "title": str(item.title or "").strip(),
            "price": float(item.price or 0.0),
            "mapping_label": str(mapping.remote_label or "").strip(),
        })

    config_rows = MinigamePrizeConfig.query.order_by(MinigamePrizeConfig.store_package_id.asc(), MinigamePrizeConfig.tier.asc()).all()
    config_by_game = {}
    for row in config_rows:
        config_by_game.setdefault(int(row.store_package_id), {})[int(row.tier)] = int(row.prize_item_id)

    games = []
    for pkg in packages:
        prize_options = items_by_package.get(int(pkg.id), [])
        if not prize_options:
            continue
        games.append({
            "store_package_id": pkg.id,
            "store_package_name": str(pkg.name or "").strip(),
            "config": config_by_game.get(int(pkg.id), {}),
            "prize_options": prize_options,
        })

    return jsonify({
        "ok": True,
        "thresholds": [{"tier": tier, "orders": threshold} for tier, threshold in MINIGAME_TIER_THRESHOLDS],
        "global_order_count": _minigame_config_int(MINIGAME_GLOBAL_COUNT_KEY, 0),
        "cycle_progress": _minigame_config_int(MINIGAME_CYCLE_PROGRESS_KEY, 0),
        "games": games,
    })


@app.route("/admin/minigames/config", methods=["POST"])
def admin_minigames_config_set():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    _ensure_minigame_tables_ready()

    data = request.get_json(silent=True) or {}
    entries = data.get("entries") or []
    if not isinstance(entries, list):
        return jsonify({"ok": False, "error": "Formato inválido"}), 400

    try:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            store_package_id = int(entry.get("store_package_id") or 0)
            if store_package_id <= 0:
                continue
            tiers = entry.get("tiers") or {}
            if not isinstance(tiers, dict):
                continue
            for tier, _threshold in MINIGAME_TIER_THRESHOLDS:
                prize_item_id_raw = tiers.get(str(tier), tiers.get(tier))
                row = MinigamePrizeConfig.query.filter_by(store_package_id=store_package_id, tier=tier).first()
                try:
                    prize_item_id = int(prize_item_id_raw or 0)
                except Exception:
                    prize_item_id = 0
                if prize_item_id <= 0:
                    if row:
                        db.session.delete(row)
                    continue
                item = GamePackageItem.query.get(prize_item_id)
                if not item or int(item.store_package_id or 0) != store_package_id:
                    return jsonify({"ok": False, "error": "El premio debe pertenecer al mismo juego"}), 400
                mapping = _get_auto_mappings_for_item_ids([prize_item_id]).get(prize_item_id)
                if not mapping or not _minigame_mapping_is_id_game(mapping):
                    return jsonify({"ok": False, "error": "Cada premio debe tener recarga automática mapeada para juegos por ID"}), 400
                if not row:
                    row = MinigamePrizeConfig(store_package_id=store_package_id, tier=tier, prize_item_id=prize_item_id)
                    db.session.add(row)
                else:
                    row.prize_item_id = prize_item_id
        db.session.commit()
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"No se pudo guardar configuración: {exc}"}), 500

    return jsonify({"ok": True})


@app.route("/admin/minigames/winners", methods=["GET"])
def admin_minigames_winners_get():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    _ensure_minigame_tables_ready()

    winners = MinigameWinner.query.order_by(MinigameWinner.created_at.desc(), MinigameWinner.id.desc()).all()
    package_ids = {int(row.store_package_id) for row in winners if row.store_package_id}
    prize_item_ids = {int(row.prize_item_id) for row in winners if row.prize_item_id}
    packages = {pkg.id: pkg for pkg in StorePackage.query.filter(StorePackage.id.in_(package_ids)).all()} if package_ids else {}
    prize_items = {item.id: item for item in GamePackageItem.query.filter(GamePackageItem.id.in_(prize_item_ids)).all()} if prize_item_ids else {}

    return jsonify({
        "ok": True,
        "summary": {
            "global_order_count": _minigame_config_int(MINIGAME_GLOBAL_COUNT_KEY, 0),
            "cycle_progress": _minigame_config_int(MINIGAME_CYCLE_PROGRESS_KEY, 0),
            "winners_count": len(winners),
        },
        "winners": [
            {
                "id": row.id,
                "order_id": row.order_id,
                "store_package_id": row.store_package_id,
                "store_package_name": str((packages.get(row.store_package_id).name if packages.get(row.store_package_id) else "") or ""),
                "tier": row.tier,
                "consumed_orders": row.consumed_orders,
                "global_order_no": row.global_order_no,
                "customer_id": row.customer_id,
                "customer_zone": row.customer_zone,
                "prize_item_id": row.prize_item_id,
                "prize_title": str((row.prize_title or (prize_items.get(row.prize_item_id).title if prize_items.get(row.prize_item_id) else "")) or ""),
                "reward_status": row.reward_status,
                "reward_reference": row.reward_reference,
                "reward_player_name": row.reward_player_name,
                "reward_error": row.reward_error,
                "created_at": row.created_at.isoformat() if row.created_at else "",
                "played_at": row.played_at.isoformat() if row.played_at else "",
                "delivered_at": row.delivered_at.isoformat() if row.delivered_at else "",
            }
            for row in winners
        ],
    })


def _package_has_verification(gid: int) -> bool:
    """Return True if the package has a configured ID verification scraper."""
    if _rev_verify_game_for(gid):
        return True
    # Dynamic SmileOne connections
    if SmileOneConnection.query.filter_by(store_package_id=gid, active=True).first():
        return True
    # Legacy config-based
    if (get_config_value("active_login_game_id", "") or "").strip() == str(gid):
        return True
    if (get_config_value("bs_package_id", "") or "").strip() == str(gid):
        return True
    if (get_config_value("ml_package_id", "") or "").strip() == str(gid):
        return True
    return False


@app.route("/store/package/<int:gid>/items")
def store_game_items(gid: int):
    game = StorePackage.query.get(gid)
    if not game or not game.active:
        return jsonify({"ok": False, "error": "No existe"}), 404
    items = (
        GamePackageItem.query
        .filter_by(store_package_id=gid, active=True)
        .order_by(GamePackageItem.sort_order.asc(), GamePackageItem.id.asc())
        .all()
    )
    return jsonify({
        "ok": True,
        "direct_to_pin": bool(game.direct_to_pin),
        "has_verification": _package_has_verification(gid),
        "requires_zone": _package_effective_requires_zone(gid),
        "subcat_label_a": (game.subcat_label_a or "Diamantes"),
        "subcat_label_b": (game.subcat_label_b or "Tarjetas"),
        "items": [
            {"id": it.id, "title": it.title, "subtitle": (it.subtitle or ""), "price": it.price, "description": (it.description or ""), "sticker": (it.sticker or ""), "icon_path": (it.icon_path or ""), "no_discount": bool(it.no_discount), "is_subcat_b": bool(it.is_subcat_b), "points_reward": int(it.points_reward or 0), "level_pass": _level_pass["item_level_for"](it)}
            for it in items
        ]
    })

@app.route("/admin/revendedores/sync", methods=["POST"])
def admin_revendedores_sync_catalog():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    base_url, api_key, catalog_path, _ = _revendedores_env()
    if not base_url:
        return jsonify({"ok": False, "error": "Configura REVENDEDORES_BASE_URL o WEBB_URL"}), 400
    if not api_key:
        return jsonify({"ok": False, "error": "Configura REVENDEDORES_API_KEY o WEBB_API_KEY"}), 400

    normalized = []
    remote_error = ""

    attempted_paths = []
    key_preview = (api_key[:12] + "...") if len(api_key) > 12 else "(vacía)"
    for path in _revendedores_catalog_paths():
        attempted_paths.append(path)
        try:
            resp = _requests_lib.get(
                f"{base_url}{path}",
                headers={"X-API-Key": api_key},
                timeout=30,
            )
            if not resp.ok:
                remote_error = f"HTTP {resp.status_code} en {path} (url={base_url}, key={key_preview}, len={len(api_key)})"
                continue
            try:
                payload = resp.json()
            except Exception:
                snippet = (resp.text or "").strip().replace("\n", " ")[:180]
                remote_error = f"Respuesta no JSON en {path}: {snippet or 'vacía'}"
                continue
            normalized = _normalize_rev_catalog_payload(payload)
            if normalized:
                catalog_path = path
                break
            remote_error = f"Catálogo API sin paquetes válidos en {path}"
        except Exception as exc:
            remote_error = f"No se pudo consultar catálogo API en {path}: {str(exc)}"

    if not normalized:
        tried_paths = ", ".join(attempted_paths) or catalog_path
        return jsonify({"ok": False, "error": f"No se pudo sincronizar catálogo de Revendedores: {remote_error}. Rutas probadas: {tried_paths}"}), 502

    # Per-game breakdown for debugging
    games_summary = {}
    for ent in normalized:
        gname = ent.get("remote_product_name") or "?"
        pid = _revendedores_effective_product_id(
            ent.get("remote_product_id"),
            ent,
            ent.get("remote_product_name") or "",
        )
        k = f"{gname} (pid={pid})"
        games_summary[k] = games_summary.get(k, 0) + 1

    created = 0
    updated = 0
    seen_keys = set()

    try:
        for ent in normalized:
            key = (ent.get("remote_product_id"), ent.get("remote_package_id"))
            seen_keys.add(key)
            row = RevendedoresCatalogItem.query.filter_by(
                remote_product_id=ent.get("remote_product_id"),
                remote_package_id=ent.get("remote_package_id"),
            ).first()
            if not row:
                row = RevendedoresCatalogItem(**ent)
                db.session.add(row)
                created += 1
            else:
                row.remote_product_name = ent.get("remote_product_name", "")
                row.remote_package_name = ent.get("remote_package_name", "")
                row.active = bool(ent.get("active"))
                row.raw_json = ent.get("raw_json", "")
                updated += 1

        deactivated = 0
        for row in RevendedoresCatalogItem.query.all():
            key = (row.remote_product_id, row.remote_package_id)
            if key not in seen_keys:
                if row.active:
                    deactivated += 1
                row.active = False

        db.session.commit()
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"Error guardando catálogo: {str(exc)}"}), 500

    active_count = RevendedoresCatalogItem.query.filter_by(active=True).count()

    return jsonify({
        "ok": True,
        "source": "api",
        "created": created,
        "updated": updated,
        "deactivated": deactivated,
        "total_normalized": len(normalized),
        "active_in_db": active_count,
        "games": games_summary,
    })


@app.route("/admin/revendedores/mapping-data", methods=["GET"])
def admin_revendedores_mapping_data():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    packages = StorePackage.query.filter_by(active=True).order_by(StorePackage.sort_order.asc(), StorePackage.id.asc()).all()
    selected_package_id = request.args.get("store_package_id", type=int)

    store_items = []
    mappings_by_item = {}
    if selected_package_id:
        # Incluye los inactivos: los paquetes importados llegan inactivos y hay que poder mapearlos
        store_items = GamePackageItem.query.filter_by(
            store_package_id=selected_package_id,
        ).order_by(GamePackageItem.id.asc()).all()
    else:
        # Requiere selección explícita de juego para desplegar ítems.
        store_items = []

    item_ids = [it.id for it in store_items]
    if item_ids:
        rows = RevendedoresItemMapping.query.filter(
            RevendedoresItemMapping.store_item_id.in_(item_ids),
            RevendedoresItemMapping.active == True,
        ).all()
        mappings_by_item = {int(r.store_item_id): r for r in rows}

    package_name_by_id = {int(p.id): (p.name or "") for p in packages}

    catalog_rows = RevendedoresCatalogItem.query.filter_by(active=True).order_by(
        RevendedoresCatalogItem.remote_product_name.asc(),
        RevendedoresCatalogItem.remote_package_name.asc(),
        RevendedoresCatalogItem.id.asc(),
    ).all()

    def _extract_price(raw_json_str):
        try:
            obj = json.loads(raw_json_str or "{}")
            p = obj.get("price") or obj.get("precio") or obj.get("cost")
            if p is not None:
                return round(float(p), 2)
        except Exception:
            pass
        return None

    def _extract_catalog_debug(raw_json_str):
        try:
            obj = json.loads(raw_json_str or "{}")
        except Exception:
            obj = {}
        if not isinstance(obj, dict):
            obj = {}

        campos = obj.get("campos") if isinstance(obj.get("campos"), dict) else {}
        provider_package_id = (
            obj.get("provider_package_id")
            or obj.get("packageid")
            or obj.get("package_id")
            or obj.get("packageId")
        )

        mode = str(obj.get("mode") or "").strip()
        field2_label = str(
            campos.get("campo_id2")
            or obj.get("campo_id2")
            or obj.get("input2_label")
            or ""
        ).strip()

        return {
            "provider_package_id": str(provider_package_id).strip() if provider_package_id not in (None, "") else "",
            "mode": mode,
            "field2_label": field2_label,
            "requires_player_id2": _revendedores_catalog_requires_player_id2(obj),
        }

    def _catalog_effective_product_id(catalog_row):
        remote_meta = {}
        try:
            remote_meta = json.loads(catalog_row.raw_json or "{}")
            if not isinstance(remote_meta, dict):
                remote_meta = {}
        except Exception:
            remote_meta = {}
        return _revendedores_effective_product_id(
            catalog_row.remote_product_id,
            remote_meta,
            catalog_row.remote_product_name or "",
        )

    # Build remote_catalog from DB rows
    remote_catalog = [
        {
            "catalog_id": r.id,
            "remote_product_id": _catalog_effective_product_id(r),
            "remote_product_name": r.remote_product_name or "",
            "remote_package_id": r.remote_package_id,
            "remote_package_name": r.remote_package_name or "",
            "price": _extract_price(r.raw_json),
            **_extract_catalog_debug(r.raw_json),
        }
        for r in catalog_rows
    ]

    return jsonify({
        "ok": True,
        "selected_store_package_id": selected_package_id,
        "store_packages": [
            {"id": p.id, "name": p.name, "category": p.category or ""}
            for p in packages
        ],
        "store_items": [
            {
                "id": it.id,
                "title": it.title,
                "active": bool(it.active),
                "price": float(it.price or 0.0),
                "store_package_id": it.store_package_id,
                "store_package_name": package_name_by_id.get(int(it.store_package_id), ""),
                "mapping": {
                    "id": mappings_by_item[it.id].id,
                    "remote_product_id": _revendedores_effective_product_id(
                        mappings_by_item[it.id].remote_product_id,
                        {"name": mappings_by_item[it.id].remote_label or ""},
                        mappings_by_item[it.id].remote_label or "",
                    ),
                    "remote_package_id": mappings_by_item[it.id].remote_package_id,
                    "remote_label": mappings_by_item[it.id].remote_label or "",
                    "auto_enabled": bool(mappings_by_item[it.id].auto_enabled),
                    "direct_to_script": bool(getattr(mappings_by_item[it.id], "direct_to_script", False)),
                } if it.id in mappings_by_item else None,
            }
            for it in store_items
        ],
        "remote_catalog": remote_catalog,
    })


@app.route("/admin/revendedores/mappings/bulk", methods=["POST"])
def admin_revendedores_mappings_bulk_save():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    data = request.get_json(silent=True) or {}
    entries = data.get("entries") or []
    if not isinstance(entries, list):
        return jsonify({"ok": False, "error": "Formato inválido"}), 400

    saved = 0
    disabled = 0

    try:
        for ent in entries:
            if not isinstance(ent, dict):
                continue
            try:
                store_item_id = int(ent.get("store_item_id"))
            except Exception:
                continue

            item = GamePackageItem.query.get(store_item_id)
            if not item:
                continue

            catalog_id_raw = str(ent.get("catalog_id") or "")
            direct_to_script = bool(ent.get("direct_to_script"))
            # Infer direct_to_pin from entry + fallback to package-level flag
            pkg = StorePackage.query.get(item.store_package_id)
            pkg_direct_to_pin = bool(pkg.direct_to_pin) if pkg else False
            direct_to_pin = bool(ent.get("direct_to_pin")) or pkg_direct_to_pin
            # direct_to_pin es modo de ENTREGA, no fuerza el automático: si el admin
            # desmarca "recarga automática" debe respetarse aunque sea gift card
            auto_enabled = bool(ent.get("auto_enabled")) or direct_to_script

            row = RevendedoresItemMapping.query.filter_by(store_item_id=store_item_id).first()

            if not catalog_id_raw:
                if row:
                    row.active = False
                    row.auto_enabled = False
                    row.direct_to_script = False
                    row.direct_to_pin = False
                    disabled += 1
                continue

            try:
                catalog_id = int(catalog_id_raw)
            except Exception:
                continue

            catalog = RevendedoresCatalogItem.query.get(catalog_id)
            if not catalog:
                continue

            remote_meta = {}
            try:
                remote_meta = json.loads(catalog.raw_json or "{}")
                if not isinstance(remote_meta, dict):
                    remote_meta = {}
            except Exception:
                remote_meta = {}

            if _revendedores_catalog_requires_player_id2(remote_meta) and not _package_effective_requires_zone(item.store_package_id):
                remote_name = (
                    f"{(catalog.remote_product_name or '').strip()} · {(catalog.remote_package_name or '').strip()}"
                ).strip(" ·")
                return jsonify({
                    "ok": False,
                    "error": (
                        "Ese mapeo apunta a un paquete remoto que requiere Zone ID / segundo ID. "
                        f"No es compatible con el item local '{item.title}' del paquete #{item.store_package_id}. "
                        f"Mapeo remoto detectado: {remote_name}."
                    ),
                }), 400

            remote_label = (
                f"{(catalog.remote_product_name or '').strip()} · {(catalog.remote_package_name or '').strip()}"
            ).strip(" ·")
            effective_remote_product_id = _revendedores_effective_product_id(
                catalog.remote_product_id,
                remote_meta,
                catalog.remote_product_name or "",
            )

            if not row:
                row = RevendedoresItemMapping(
                    store_package_id=item.store_package_id,
                    store_item_id=store_item_id,
                    remote_product_id=effective_remote_product_id,
                    remote_package_id=catalog.remote_package_id,
                    remote_label=remote_label,
                    auto_enabled=auto_enabled,
                    direct_to_script=direct_to_script,
                    direct_to_pin=direct_to_pin,
                    active=True,
                )
                db.session.add(row)
            else:
                row.store_package_id = item.store_package_id
                row.remote_product_id = effective_remote_product_id
                row.remote_package_id = catalog.remote_package_id
                row.remote_label = remote_label
                row.auto_enabled = auto_enabled
                row.direct_to_script = direct_to_script
                row.direct_to_pin = direct_to_pin
                row.active = True
            saved += 1

        db.session.commit()
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"No se pudo guardar mapeo: {str(exc)}"}), 500

    return jsonify({"ok": True, "saved": saved, "disabled": disabled})


def _split_remote_package_name(name: str):
    """Reparte el nombre de un paquete de Revendedores en título y subtítulo equilibrados.

    'Recarga Free Fire Razer - 1060 Diamantes + 106 Bono' -> ('1060 Diamantes', '+106 Bono')
    '5.600+560 💎'                                         -> ('5.600 💎', '+560 Bono')
    '100 Gold + 5 Bonus'                                   -> ('100 Gold', '+5 Bonus')
    'Strike Pass Elite'                                    -> ('Strike Pass Elite', '')
    """
    import re as _re
    text = ' '.join(_re.sub(r'<[^>]+>', ' ', str(name or '')).split())
    if ' - ' in text:
        # 'Juego Proveedor - 1060 Diamantes...': el prefijo repite el juego, sobra en la tienda
        text = text.split(' - ')[-1].strip()
    if '+' not in text:
        return text[:200], ''
    head, tail = text.split('+', 1)
    head, tail = head.strip(), tail.strip()
    if not head or not tail:
        return text[:200], ''
    # Emoji o unidad al final ('560 💎'): pasa al título, que es la cantidad principal
    m = _re.match(r'^([\d.,\s]+)(.*)$', tail)
    unit = (m.group(2).strip() if m else '')
    if m and unit and not _re.search(r'[A-Za-zÁÉÍÓÚáéíóúñÑ]', unit):
        return f'{head} {unit}'.strip()[:200], f'+{m.group(1).strip()} Bono'[:200]
    return head[:200], f'+{tail}'[:200]


@app.route("/admin/revendedores/import-items", methods=["POST"])
def admin_revendedores_import_items():
    """Crea en un juego de la tienda los paquetes de un juego de Revendedores, ya mapeados.

    Cada paquete nuevo queda INACTIVO con el costo de Revendedores como precio de referencia:
    el admin pone su precio de venta y lo activa. Los que ya estaban mapeados se saltan.
    """
    user = session.get('user')
    if not user or user.get('role') != 'admin':
        return jsonify({'ok': False, 'error': 'No autorizado'}), 401
    data = request.get_json(silent=True) or {}
    try:
        gid = int(data.get('store_package_id') or 0)
        remote_product_id = int(data.get('remote_product_id'))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Elige el juego de la tienda y el juego de Revendedores'}), 400
    pkg = StorePackage.query.get(gid)
    if not pkg:
        return jsonify({'ok': False, 'error': 'Juego de la tienda no encontrado'}), 404

    catalog = RevendedoresCatalogItem.query.filter_by(remote_product_id=remote_product_id, active=True) \
        .order_by(RevendedoresCatalogItem.remote_package_id).all()
    if not catalog:
        return jsonify({'ok': False, 'error': 'Ese juego no tiene paquetes en el catálogo. Pulsa primero Sincronizar catálogo.'}), 404

    # Mapeos huérfanos: el paquete se borró pero el mapeo quedó. No cuentan como 'ya importado'
    # (si no, nunca se vuelve a crear) y se eliminan.
    items_vivos = {it.id for it in GamePackageItem.query.filter_by(store_package_id=gid).all()}
    for m in RevendedoresItemMapping.query.filter_by(store_package_id=gid).all():
        if m.store_item_id not in items_vivos:
            db.session.delete(m)
    db.session.flush()
    ya_mapeados = {
        (int(m.remote_package_id), str(m.remote_label or ''))
        for m in RevendedoresItemMapping.query.filter_by(store_package_id=gid, active=True).all()
        if m.store_item_id in items_vivos
    }
    ya_mapeados_ids = {rp for rp, _ in ya_mapeados}
    zona_local = _package_effective_requires_zone(gid)
    creados, saltados, incompatibles = 0, 0, 0
    try:
        for cat in catalog:
            remote_label = f"{(cat.remote_product_name or '').strip()} · {(cat.remote_package_name or '').strip()}".strip(' ·')
            if int(cat.remote_package_id) in ya_mapeados_ids and any(lbl == remote_label for rp, lbl in ya_mapeados if rp == int(cat.remote_package_id)):
                saltados += 1
                continue
            try:
                meta = json.loads(cat.raw_json or '{}')
                meta = meta if isinstance(meta, dict) else {}
            except Exception:
                meta = {}
            if _revendedores_catalog_requires_player_id2(meta) and not zona_local:
                incompatibles += 1
                continue
            try:
                costo = round(float(meta.get('price') or 0), 2)
            except (TypeError, ValueError):
                costo = 0.0
            titulo, subtitulo = _split_remote_package_name(cat.remote_package_name)
            siguiente_orden = (db.session.query(db.func.max(GamePackageItem.sort_order)).filter_by(store_package_id=gid).scalar() or 0) + 1
            item = GamePackageItem(
                store_package_id=gid,
                title=titulo or f'Paquete {cat.remote_package_id}',
                subtitle=subtitulo,
                price=costo,
                active=False,
                sort_order=siguiente_orden,
            )
            db.session.add(item)
            db.session.flush()
            db.session.add(RevendedoresItemMapping(
                store_package_id=gid,
                store_item_id=item.id,
                remote_product_id=_revendedores_effective_product_id(cat.remote_product_id, meta, cat.remote_product_name or ''),
                remote_package_id=cat.remote_package_id,
                remote_label=remote_label,
                auto_enabled=True,
                direct_to_script=False,
                direct_to_pin=bool(getattr(pkg, 'direct_to_pin', False)),
                active=True,
            ))
            creados += 1
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify({'ok': False, 'error': f'No se pudo importar: {exc}'}), 500
    return jsonify({'ok': True, 'created': creados, 'skipped': saltados, 'incompatible': incompatibles})


@app.route("/admin/package/<int:gid>/items", methods=["GET"])
def admin_game_items_list(gid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    game = StorePackage.query.get(gid)
    if not game:
        return jsonify({"ok": False, "error": "Juego no existe"}), 404
    items = GamePackageItem.query.filter_by(store_package_id=gid).order_by(GamePackageItem.sort_order.asc(), GamePackageItem.id.asc()).all()
    return jsonify({
        "ok": True,
        "items": [
            {
                "id": it.id,
                "title": it.title,
                "subtitle": (it.subtitle or ""),
                "price": it.price,
                "cost_unit_usd": float(it.profit_net_usd or 0.0),
                "description": it.description,
                "sticker": (it.sticker or ""),
                "icon_path": (it.icon_path or ""),
                "active": it.active,
                "is_subcat_b": bool(it.is_subcat_b),
                "points_reward": int(it.points_reward or 0),
                "no_discount": bool(it.no_discount),
            }
            for it in items
        ]
    })

@app.route("/admin/package/<int:gid>/items", methods=["POST"])
def admin_game_items_create(gid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    game = StorePackage.query.get(gid)
    if not game:
        return jsonify({"ok": False, "error": "Juego no existe"}), 404
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    subtitle = (data.get("subtitle") or "").strip()
    description = (data.get("description") or "").strip()
    special_description = (data.get("special_description") or "").strip()
    special_description = (data.get("special_description") or "").strip()
    sticker = (data.get("sticker") or "").strip()
    icon_path = (data.get("icon_path") or "").strip()
    try:
        price = float(data.get("price") or 0)
    except Exception:
        price = 0.0
    if not title:
        return jsonify({"ok": False, "error": "Título requerido"}), 400
    is_subcat_b = bool(data.get("is_subcat_b", False))
    try:
        points_reward = max(int(float(data.get("points_reward") or 0)), 0)
    except Exception:
        points_reward = 0
    item = GamePackageItem(store_package_id=gid, title=title, subtitle=subtitle, description=description, price=price, sticker=sticker, icon_path=icon_path, active=True, is_subcat_b=is_subcat_b, points_reward=points_reward)
    db.session.add(item)
    db.session.commit()
    return jsonify({"ok": True, "item": {"id": item.id, "title": item.title, "subtitle": (item.subtitle or ""), "price": item.price, "description": item.description, "sticker": (item.sticker or ""), "icon_path": (item.icon_path or ""), "active": item.active}})

@app.route("/admin/package/item/<int:item_id>", methods=["PUT", "PATCH"])
def admin_game_items_update(item_id: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    item = GamePackageItem.query.get(item_id)
    if not item:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    if "title" in data:
        item.title = (data.get("title") or "").strip()
    if "subtitle" in data:
        item.subtitle = (data.get("subtitle") or "").strip()
    if "description" in data:
        item.description = (data.get("description") or "").strip()
    if "sticker" in data:
        item.sticker = (data.get("sticker") or "").strip()
    if "icon_path" in data:
        item.icon_path = (data.get("icon_path") or "").strip()
    if "price" in data:
        try:
            item.price = float(data.get("price") or 0)
        except Exception:
            item.price = 0.0
    # Treat profit_net_usd column as cost per unit (USD) in admin APIs
    if "cost_unit_usd" in data:
        try:
            item.profit_net_usd = float(data.get("cost_unit_usd") or 0.0)
        except Exception:
            item.profit_net_usd = 0.0
    elif "profit_net_usd" in data:
        # Backwards compatibility if any client still sends profit_net_usd
        try:
            item.profit_net_usd = float(data.get("profit_net_usd") or 0.0)
        except Exception:
            item.profit_net_usd = 0.0
    if "active" in data:
        item.active = bool(data.get("active"))
    if "is_subcat_b" in data:
        item.is_subcat_b = bool(data.get("is_subcat_b"))
    if "no_discount" in data:
        item.no_discount = bool(data.get("no_discount"))
    if "points_reward" in data:
        try:
            item.points_reward = max(int(float(data.get("points_reward") or 0)), 0)
        except Exception:
            item.points_reward = 0
    db.session.commit()
    return jsonify({"ok": True})

@app.route("/admin/package/item/<int:item_id>", methods=["DELETE"])
def admin_game_items_delete(item_id: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    item = GamePackageItem.query.get(item_id)
    if not item:
        return jsonify({"ok": False, "error": "No existe"}), 404
    # Sin esto el mapeo queda huérfano y el importador cree que el paquete sigue existiendo
    RevendedoresItemMapping.query.filter_by(store_item_id=item.id).delete(synchronize_session=False)
    db.session.delete(item)
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/admin/package/<int:gid>/items/bulk", methods=["PUT"])
def admin_game_items_bulk_update(gid: int):
    """Update multiple items of a package in one request."""
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    game = StorePackage.query.get(gid)
    if not game:
        return jsonify({"ok": False, "error": "Juego no existe"}), 404
    data = request.get_json(silent=True) or {}
    items_data = data.get("items")
    if not isinstance(items_data, list):
        return jsonify({"ok": False, "error": "Se requiere una lista de items"}), 400
    updated = 0
    for entry in items_data:
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("id")
        if not item_id:
            continue
        item = GamePackageItem.query.get(int(item_id))
        if not item or item.store_package_id != gid:
            continue
        if "title" in entry:
            item.title = (entry.get("title") or "").strip()
        if "subtitle" in entry:
            item.subtitle = (entry.get("subtitle") or "").strip()
        if "sticker" in entry:
            item.sticker = (entry.get("sticker") or "").strip()
        if "icon_path" in entry:
            item.icon_path = (entry.get("icon_path") or "").strip()
        if "price" in entry:
            try:
                item.price = float(entry.get("price") or 0)
            except Exception:
                pass
        if "cost_unit_usd" in entry:
            try:
                item.profit_net_usd = float(entry.get("cost_unit_usd") or 0.0)
            except Exception:
                pass
        if "active" in entry:
            item.active = bool(entry.get("active"))
        if "sort_order" in entry:
            try:
                item.sort_order = int(entry.get("sort_order") or 0)
            except (TypeError, ValueError):
                pass
        if "no_discount" in entry:
            item.no_discount = bool(entry.get("no_discount"))
        if "is_subcat_b" in entry:
            item.is_subcat_b = bool(entry.get("is_subcat_b"))
        if "points_reward" in entry:
            try:
                item.points_reward = max(int(float(entry.get("points_reward") or 0)), 0)
            except Exception:
                pass
        updated += 1
    db.session.commit()
    return jsonify({"ok": True, "updated": updated})


@app.route("/admin/packages/reorder", methods=["POST"])
def admin_packages_reorder():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"ok": False, "error": "Lista vacía"}), 400
    try:
        # Assign sort_order by position
        pos = 0
        for pid in ids:
            try:
                pid_int = int(pid)
            except Exception:
                continue
            item = StorePackage.query.get(pid_int)
            if not item:
                continue
            item.sort_order = pos
            pos += 1
        db.session.commit()
        return jsonify({"ok": True})
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"Error: {str(e)}"}), 500


@app.route("/admin/packages/<int:pid>", methods=["PUT", "PATCH"])
def admin_packages_update(pid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    item = StorePackage.query.get(pid)
    if not item:
        return jsonify({"ok": False, "error": "No existe"}), 404
    data = request.get_json(silent=True) or {}
    name = data.get("name")
    image_path = data.get("image_path")
    category = data.get("category")
    description = data.get("description")
    special_description = data.get("special_description")
    requires_zone_id = data.get("requires_zone_id")
    direct_to_pin = data.get("direct_to_pin")
    active = data.get("active")
    if name is not None:
        item.name = (name or '').strip()
    if image_path is not None:
        item.image_path = (image_path or '').strip()
    if category is not None:
        c = (category or 'mobile').strip().lower()
        if c not in ("mobile", "gift", "other"):
            c = "mobile"
        item.category = c
    if description is not None:
        item.description = (description or '').strip()
    if special_description is not None:
        item.special_description = (special_description or '').strip()
    if requires_zone_id is not None:
        item.requires_zone_id = int(bool(requires_zone_id))
    if direct_to_pin is not None:
        item.direct_to_pin = int(bool(direct_to_pin))
    if active is not None:
        item.active = bool(active)
    if data.get("subcat_label_a") is not None:
        item.subcat_label_a = (data.get("subcat_label_a") or "Diamantes").strip()
    if data.get("subcat_label_b") is not None:
        item.subcat_label_b = (data.get("subcat_label_b") or "Tarjetas").strip()
    db.session.commit()
    return jsonify({
        "ok": True,
        "package": {
            "id": item.id,
            "name": item.name,
            "image_path": item.image_path,
            "active": item.active,
            "category": item.category,
            "requires_zone_id": bool(item.requires_zone_id),
            "direct_to_pin": bool(item.direct_to_pin),
            "subcat_label_a": (item.subcat_label_a or "Diamantes"),
            "subcat_label_b": (item.subcat_label_b or "Tarjetas"),
        }
    })


# Admin packages management
@app.route("/admin/packages", methods=["GET"])
def admin_packages_list():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    try:
        items = StorePackage.query.order_by(StorePackage.sort_order.asc(), StorePackage.created_at.desc()).all()
    except Exception:
        items = StorePackage.query.order_by(StorePackage.created_at.desc()).all()
    return jsonify({
        "ok": True,
        "packages": [
            {"id": p.id, "name": p.name, "image_path": p.image_path, "active": p.active, "category": (p.category or 'mobile'), "description": (p.description or ''), "special_description": (p.special_description or ''), "requires_zone_id": bool(p.requires_zone_id), "direct_to_pin": bool(p.direct_to_pin), "sort_order": int(p.sort_order or 0), "subcat_label_a": (p.subcat_label_a or "Diamantes"), "subcat_label_b": (p.subcat_label_b or "Tarjetas")}
            for p in items
        ]
    })


@app.route("/admin/packages", methods=["POST"])
def admin_packages_create():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    image_path = (data.get("image_path") or "").strip()
    category = (data.get("category") or "mobile").strip().lower()
    description = (data.get("description") or "").strip()
    special_description = (data.get("special_description") or "").strip()
    requires_zone_id = int(bool(data.get("requires_zone_id", False)))
    direct_to_pin = int(bool(data.get("direct_to_pin", False)))
    subcat_label_a = (data.get("subcat_label_a") or "Diamantes").strip()
    subcat_label_b = (data.get("subcat_label_b") or "Tarjetas").strip()
    if category not in ("mobile", "gift", "other"):
        category = "mobile"
    if not name or not image_path:
        return jsonify({"ok": False, "error": "Nombre e imagen requeridos"}), 400
    item = StorePackage(name=name, image_path=image_path, active=True, category=category, description=description, special_description=special_description, requires_zone_id=requires_zone_id, direct_to_pin=direct_to_pin, subcat_label_a=subcat_label_a, subcat_label_b=subcat_label_b)
    try:
        db.session.add(item)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[ERROR] admin_packages_create: {e}")
        return jsonify({"ok": False, "error": f"Error DB: {str(e)[:200]}"}), 500
    return jsonify({"ok": True, "package": {"id": item.id, "name": item.name, "image_path": item.image_path, "active": item.active}})


@app.route("/admin/packages/<int:pid>", methods=["DELETE"])
def admin_packages_delete(pid: int):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    item = StorePackage.query.get(pid)
    if not item:
        return jsonify({"ok": False, "error": "No existe"}), 404
    RevendedoresItemMapping.query.filter_by(store_package_id=pid).delete(synchronize_session=False)
    db.session.delete(item)
    db.session.commit()
    return jsonify({"ok": True})


def get_config_value(key: str, default: str = "") -> str:
    row = AppConfig.query.filter_by(key=key).first()
    return row.value if row else default


@app.context_processor
def inject_cfg_helpers():
    # Expose get_config_value so templates can access AppConfig values
    return dict(get_config_value=get_config_value, google_login_enabled=_google_login_enabled(),
                firebase_config_json=json.dumps(_firebase_web_config()))


@app.template_global()
def static_url(filename):
    """Returns a versioned URL for static files using a global deploy version.
    Usage: {{ static_url('css/store.css') }}  →  /static/css/store.css?v=1234567890
    """
    return url_for('static', filename=filename, v=DEPLOY_VERSION)


@app.route("/admin/stats/packages", methods=["GET"])
def admin_stats_packages():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    rows = (
        StorePackage.query
        .order_by(StorePackage.category.asc(), StorePackage.sort_order.asc(), StorePackage.created_at.asc())
        .all()
    )
    return jsonify({
        "ok": True,
        "packages": [
            {
                "id": p.id,
                "name": p.name,
                "category": (p.category or ""),
                "active": bool(p.active),
            }
            for p in rows
        ],
    })


@app.route("/admin/stats/summary", methods=["GET"])
def admin_stats_summary():
    """Global summary of profits and affiliate commissions across all packages.

    This mirrors the logic of admin_stats_package but without filtering by
    package id. Only items with profit_net_usd > 0 are considered for
    profit totals.
    """
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    items = GamePackageItem.query.all()
    items_by_id = {it.id: it for it in items}

    total_profit_net = 0.0
    total_commission_affiliates = 0.0

    # Optional period filter
    period = (request.args.get("period") or "").strip().lower()
    if period == "weekly":
        cutoff = get_stats_reset_cutoff()
        approved_orders = Order.query.filter(
            Order.status.in_(["approved", "delivered"]),
            db.func.coalesce(Order.method, "") != "gift",
            Order.created_at >= cutoff,
        ).all()
    else:
        # Lifetime stats: do not restrict by weekly cutoff so resets don't wipe accumulated totals
        approved_orders = Order.query.filter(
            Order.status.in_(["approved", "delivered"]),
            db.func.coalesce(Order.method, "") != "gift",
        ).all()
    for o in approved_orders:
        try:
            use_affiliate = False
            su = None
            if o.special_user_id:
                su = SpecialUser.query.get(o.special_user_id)
            if (not su) and (o.special_code or ""):
                su = SpecialUser.query.filter(
                    db.func.lower(SpecialUser.code) == (o.special_code or "").lower(),
                    SpecialUser.active == True,
                ).first()
            if su and su.active:
                scope_ok = True
                sc = (su.scope or "all")
                if sc == "package":
                    try:
                        scope_ok = (su.scope_package_id == o.store_package_id)
                    except Exception:
                        scope_ok = False
                use_affiliate = scope_ok

            # items_map: iid -> {qty, revenue, cost_total}
            items_map = {}
            try:
                if (o.items_json or "").strip():
                    payload = json.loads(o.items_json or "[]")
                    if isinstance(payload, list):
                        for ent in payload:
                            try:
                                iid = int(ent.get("item_id") or 0)
                            except Exception:
                                iid = 0
                            if iid <= 0:
                                continue
                            q = int(ent.get("qty") or 1)
                            if q <= 0:
                                q = 1
                            try:
                                p = float(ent.get("price") or 0.0)
                            except Exception:
                                p = 0.0
                            # Usar costo guardado en la orden, o costo actual si no existe
                            it = items_by_id.get(iid)
                            cost_unit = float(ent.get("cost_unit_usd") or (it.profit_net_usd if it else 0.0) or 0.0)
                            
                            cur = items_map.get(iid) or {"qty": 0, "revenue": 0.0, "cost_total": 0.0}
                            cur["qty"] += q
                            cur["revenue"] += (p * q)
                            cur["cost_total"] += (cost_unit * q)
                            items_map[iid] = cur
            except Exception:
                items_map = {}
            if not items_map and o.item_id:
                # Legacy: single item orders without items_json
                try:
                    iid = int(o.item_id)
                    if iid > 0:
                        it = items_by_id.get(iid)
                        if it:
                            cur = items_map.get(iid) or {"qty": 0, "revenue": 0.0, "cost_total": 0.0}
                            cur["qty"] += 1
                            cur["revenue"] += float(it.price or 0.0)
                            cur["cost_total"] += float(it.profit_net_usd or 0.0)
                            items_map[iid] = cur
                except Exception:
                    pass

            # Determinar comisión del influencer una vez por orden (solo para registro)
            comm_pct = 0.0
            if use_affiliate and su:
                comm_pct = float(su.commission_percent or 0.0)

            # Calcular ganancia por cada ítem
            for iid, agg in items_map.items():
                it = items_by_id.get(iid)
                if not it:
                    continue
                qty = int(agg.get("qty") or 0)
                revenue = float(agg.get("revenue") or 0.0)
                cost_total = float(agg.get("cost_total") or 0.0)
                
                if qty <= 0 or cost_total <= 0.0:
                    continue
                
                # Registrar comisión del influencer (solo informativo)
                if use_affiliate and comm_pct > 0:
                    commission_item = round(revenue * (comm_pct / 100.0), 2)
                    total_commission_affiliates += commission_item
                    # Restar comisión del influencer de la ganancia
                    profit_val = revenue - cost_total - commission_item
                else:
                    # Ganancia = precio pagado por cliente - costo guardado en la orden
                    profit_val = revenue - cost_total
                if profit_val < 0.0:
                    profit_val = 0.0
                total_profit_net += profit_val
        except Exception:
            continue

    return jsonify({
        "ok": True,
        "summary": {
            "total_profit_net_usd": round(total_profit_net, 2),
            "total_affiliate_commission_usd": round(total_commission_affiliates, 2),
            "total_profit_after_affiliates_usd": round(total_profit_net, 2),
        },
    })


# ---------- Profit History (snapshots) ----------

def _maybe_snapshot_previous_period():
    """If the previous weekly period has no snapshot yet, compute and save one."""
    try:
        current_cutoff = get_stats_reset_cutoff()
        prev_cutoff = current_cutoff - timedelta(days=7)
        existing = ProfitSnapshot.query.filter_by(period_start=prev_cutoff, period_end=current_cutoff).first()
        if existing:
            return
        prev_orders = Order.query.filter(
            Order.status.in_(["approved", "delivered"]),
            Order.created_at >= prev_cutoff,
            Order.created_at < current_cutoff,
        ).all()
        if not prev_orders:
            return
        all_items = GamePackageItem.query.all()
        items_by_id = {it.id: it for it in all_items}
        profit = 0.0
        commission = 0.0
        for o in prev_orders:
            try:
                su = None
                use_affiliate = False
                if o.special_user_id:
                    su = SpecialUser.query.get(o.special_user_id)
                if (not su) and (o.special_code or ""):
                    su = SpecialUser.query.filter(
                        db.func.lower(SpecialUser.code) == (o.special_code or "").lower(),
                        SpecialUser.active == True,
                    ).first()
                if su and su.active:
                    sc = (su.scope or "all")
                    scope_ok = True
                    if sc == "package":
                        try:
                            scope_ok = (su.scope_package_id == o.store_package_id)
                        except Exception:
                            scope_ok = False
                    use_affiliate = scope_ok
                items_map = {}
                if (o.items_json or "").strip():
                    payload = json.loads(o.items_json or "[]")
                    if isinstance(payload, list):
                        for ent in payload:
                            iid = int(ent.get("item_id") or 0)
                            if iid <= 0:
                                continue
                            q = max(int(ent.get("qty") or 1), 1)
                            p = float(ent.get("price") or 0.0)
                            it = items_by_id.get(iid)
                            cu = float(ent.get("cost_unit_usd") or (it.profit_net_usd if it else 0.0) or 0.0)
                            cur = items_map.get(iid, {"rev": 0.0, "cost": 0.0})
                            cur["rev"] += p * q
                            cur["cost"] += cu * q
                            items_map[iid] = cur
                comm_pct = float(su.commission_percent or 0.0) if use_affiliate and su else 0.0
                for iid, agg in items_map.items():
                    rev = agg["rev"]
                    cost = agg["cost"]
                    if cost <= 0.0:
                        continue
                    if comm_pct > 0:
                        ci = round(rev * (comm_pct / 100.0), 2)
                        commission += ci
                        pv = rev - cost - ci
                    else:
                        pv = rev - cost
                    if pv > 0:
                        profit += pv
            except Exception:
                continue
        snap = ProfitSnapshot(
            period_start=prev_cutoff,
            period_end=current_cutoff,
            profit_usd=round(profit, 2),
            commission_usd=round(commission, 2),
        )
        db.session.add(snap)
        db.session.commit()
    except Exception:
        db.session.rollback()


@app.route("/admin/stats/history", methods=["GET"])
def admin_stats_history():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    _maybe_snapshot_previous_period()
    snaps = ProfitSnapshot.query.order_by(ProfitSnapshot.period_end.desc()).all()
    return jsonify({
        "ok": True,
        "history": [{
            "id": s.id,
            "period_start": s.period_start.strftime("%d/%m/%Y %H:%M") if s.period_start else "",
            "period_end": s.period_end.strftime("%d/%m/%Y %H:%M") if s.period_end else "",
            "profit_usd": round(s.profit_usd or 0, 2),
            "commission_usd": round(s.commission_usd or 0, 2),
        } for s in snaps],
    })


@app.route("/admin/stats/history/<int:snap_id>", methods=["DELETE"])
def admin_stats_history_delete(snap_id):
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    snap = ProfitSnapshot.query.get(snap_id)
    if not snap:
        return jsonify({"ok": False, "error": "No encontrado"}), 404
    db.session.delete(snap)
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/admin/stats/package/<int:pkg_id>", methods=["GET"])
def admin_stats_package(pkg_id: int):
    """Return per-item and aggregate profit stats for a given package.

    Uses GamePackageItem.profit_net_usd as the net profit per unit (USD).
    Influencer commissions are computed based on the same logic used when
    approving orders, using SpecialUser commission percentages.
    """
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401

    pkg = StorePackage.query.get(pkg_id)
    if not pkg:
        return jsonify({"ok": False, "error": "Paquete no existe"}), 404

    items = GamePackageItem.query.filter_by(store_package_id=pkg_id).all()
    items_by_id = {it.id: it for it in items}

    stats = {}
    total_profit_net = 0.0
    total_commission_affiliates = 0.0

    # Optional period filter per package
    period = (request.args.get("period") or "").strip().lower()
    if period == "weekly":
        cutoff = get_stats_reset_cutoff()
        approved_orders = Order.query.filter(
            Order.store_package_id == pkg_id,
            Order.status.in_(["approved", "delivered"]),
            db.func.coalesce(Order.method, "") != "gift",
            Order.created_at >= cutoff,
        ).all()
    else:
        # Lifetime stats per package (no cutoff)
        approved_orders = Order.query.filter(
            Order.store_package_id == pkg_id,
            Order.status.in_(["approved", "delivered"]),
            db.func.coalesce(Order.method, "") != "gift",
        ).all()
    for o in approved_orders:
        try:
            use_affiliate = False
            su = None
            if o.special_user_id:
                su = SpecialUser.query.get(o.special_user_id)
            if (not su) and (o.special_code or ""):
                su = SpecialUser.query.filter(
                    db.func.lower(SpecialUser.code) == (o.special_code or "").lower(),
                    SpecialUser.active == True,
                ).first()
            if su and su.active:
                scope_ok = True
                sc = (su.scope or "all")
                if sc == "package":
                    try:
                        scope_ok = (su.scope_package_id == o.store_package_id)
                    except Exception:
                        scope_ok = False
                use_affiliate = scope_ok

            # items_map: iid -> {qty, revenue, cost_total}
            items_map = {}
            try:
                if (o.items_json or "").strip():
                    payload = json.loads(o.items_json or "[]")
                    if isinstance(payload, list):
                        for ent in payload:
                            try:
                                iid = int(ent.get("item_id") or 0)
                            except Exception:
                                iid = 0
                            if iid <= 0:
                                continue
                            q = int(ent.get("qty") or 1)
                            if q <= 0:
                                q = 1
                            try:
                                p = float(ent.get("price") or 0.0)
                            except Exception:
                                p = 0.0
                            # Usar costo guardado en la orden, o costo actual si no existe
                            it = items_by_id.get(iid)
                            cost_unit = float(ent.get("cost_unit_usd") or (it.profit_net_usd if it else 0.0) or 0.0)
                            
                            cur = items_map.get(iid) or {"qty": 0, "revenue": 0.0, "cost_total": 0.0}
                            cur["qty"] += q
                            cur["revenue"] += (p * q)
                            cur["cost_total"] += (cost_unit * q)
                            items_map[iid] = cur
            except Exception:
                items_map = {}
            if not items_map and o.item_id:
                # Legacy: single item orders without items_json
                try:
                    iid = int(o.item_id)
                    if iid > 0:
                        it = items_by_id.get(iid)
                        if it:
                            cur = items_map.get(iid) or {"qty": 0, "revenue": 0.0, "cost_total": 0.0}
                            cur["qty"] += 1
                            cur["revenue"] += float(it.price or 0.0)
                            cur["cost_total"] += float(it.profit_net_usd or 0.0)
                            items_map[iid] = cur
                except Exception:
                    pass

            # Determinar comisión del influencer una vez por orden (solo para registro)
            comm_pct = 0.0
            if use_affiliate and su:
                comm_pct = float(su.commission_percent or 0.0)

            # Calcular ganancia por cada ítem
            for iid, agg in items_map.items():
                it = items_by_id.get(iid)
                if not it:
                    continue
                
                qty = int(agg.get("qty") or 0)
                revenue = float(agg.get("revenue") or 0.0)
                cost_total = float(agg.get("cost_total") or 0.0)
                
                if qty <= 0 or cost_total <= 0.0:
                    continue
                
                # Costo actual del ítem (para mostrar en UI)
                cost_unit = float(it.profit_net_usd or 0.0)
                # Precio estándar y ganancia estándar por unidad (informativa)
                price_std = float(it.price or 0.0)
                profit_unit_std = price_std - cost_unit
                if profit_unit_std < 0.0:
                    profit_unit_std = 0.0
                
                # Registrar comisión del influencer (solo informativo)
                if use_affiliate and comm_pct > 0:
                    commission_item = round(revenue * (comm_pct / 100.0), 2)
                    total_commission_affiliates += commission_item
                    # Restar comisión del influencer de la ganancia
                    profit_val = revenue - cost_total - commission_item
                else:
                    profit_val = revenue - cost_total
                rec = stats.setdefault(
                    iid,
                    {
                        "id": it.id,
                        "title": it.title,
                        "price": price_std,
                        "cost_unit_usd": cost_unit,
                        "profit_unit_std_usd": profit_unit_std,
                        "revenue_total_usd": 0.0,
                        "revenue_affiliate_usd": 0.0,
                        "qty_total": 0,
                        "qty_normal": 0,
                        "qty_with_affiliate": 0,
                        "profit_total_usd": 0.0,
                    },
                )
                rec["qty_total"] += qty
                if use_affiliate:
                    rec["qty_with_affiliate"] += qty
                    rec["revenue_affiliate_usd"] = rec.get("revenue_affiliate_usd", 0.0) + revenue
                else:
                    rec["qty_normal"] += qty
                # acumular revenue para poder calcular promedio real
                rec["revenue_total_usd"] = rec.get("revenue_total_usd", 0.0) + revenue
                if profit_val < 0.0:
                    profit_val = 0.0
                rec["profit_total_usd"] = rec.get("profit_total_usd", 0.0) + profit_val
                total_profit_net += profit_val
        except Exception:
            continue

    items_out = []
    for it in items:
        price_std = float(it.price or 0.0)
        cost_unit = float(it.profit_net_usd or 0.0)
        # profit estándar por unidad = precio estándar - costo
        profit_unit_std = price_std - cost_unit
        if profit_unit_std < 0.0:
            profit_unit_std = 0.0
        base = stats.get(
            it.id,
            {
                "id": it.id,
                "title": it.title,
                "price": price_std,
                "cost_unit_usd": cost_unit,
                "profit_unit_std_usd": profit_unit_std,
                "revenue_total_usd": 0.0,
                "revenue_affiliate_usd": 0.0,
                "qty_total": 0,
                "qty_normal": 0,
                "qty_with_affiliate": 0,
                "profit_total_usd": 0.0,
            },
        )
        rec_out = dict(base)
        # Calcular ganancia "Con descuento" usando datos reales de órdenes con afiliado
        qty_aff = int(rec_out.get("qty_with_affiliate") or 0)
        rev_aff = float(rec_out.get("revenue_affiliate_usd") or 0.0)
        if qty_aff > 0 and rev_aff > 0:
            avg_price_disc = rev_aff / qty_aff
            profit_with_disc = avg_price_disc - cost_unit
        else:
            # Sin datos reales: estimar con descuento promedio de afiliados activos
            avg_disc = 0.0
            try:
                active_affs = SpecialUser.query.filter_by(active=True).all()
                if active_affs:
                    avg_disc = sum(float(a.discount_percent or 0) for a in active_affs) / len(active_affs) / 100.0
            except Exception:
                pass
            profit_with_disc = (price_std * (1.0 - avg_disc)) - cost_unit
        if profit_with_disc < 0.0:
            profit_with_disc = 0.0
        rec_out["profit_unit_real_avg_usd"] = round(profit_with_disc, 2)
        rec_out["total_profit_net_usd"] = round(float(base.get("profit_total_usd") or 0.0), 2)
        items_out.append(rec_out)

    return jsonify({
        "ok": True,
        "package": {
            "id": pkg.id,
            "name": pkg.name,
            "category": (pkg.category or ""),
        },
        "items": items_out,
        "summary": {
            "total_profit_net_usd": round(total_profit_net, 2),
            "total_affiliate_commission_usd": round(total_commission_affiliates, 2),
            # total_profit_net ya tiene las comisiones descontadas por ítem
            "total_profit_after_affiliates_usd": round(total_profit_net, 2),
        },
    })


def set_config_value(key: str, value: str, *, commit: bool = True) -> None:
    values = {str(key): str(value)}
    if commit:
        set_config_values(values)
        return
    _upsert_config_values(values)


def set_config_values(values: dict[str, str]) -> None:
    """Persist multiple config keys in a single transaction."""
    try:
        _upsert_config_values(values or {})
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def _upsert_config_values(values: dict[str, str]) -> None:
    rows = [
        {"key": str(cfg_key), "value": str(cfg_value)}
        for cfg_key, cfg_value in (values or {}).items()
    ]
    if not rows:
        return

    table = AppConfig.__table__
    bind = None
    try:
        bind = db.session.get_bind(mapper=AppConfig.__mapper__)
    except Exception:
        bind = None
    if bind is None:
        try:
            bind = db.engine
        except Exception:
            bind = None
    dialect = ((bind.dialect.name if bind is not None and getattr(bind, "dialect", None) is not None else "") or "").lower()

    if dialect == "postgresql":
        stmt = pg_insert(table).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[table.c.key],
            set_={"value": stmt.excluded.value},
        )
        db.session.execute(stmt)
        return

    if dialect == "sqlite":
        stmt = sqlite_insert(table).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[table.c.key],
            set_={"value": stmt.excluded.value},
        )
        db.session.execute(stmt)
        return

    # Fallback for other dialects.
    for row_data in rows:
        row = AppConfig.query.filter_by(key=row_data["key"]).first()
        if row:
            row.value = row_data["value"]
        else:
            db.session.add(AppConfig(key=row_data["key"], value=row_data["value"]))


@app.route("/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    if not email or not password:
        return jsonify({"ok": False, "error": "Email y contraseña requeridos"}), 400
    # Admin login (env credentials)
    if (ADMIN_PASSWORD and email.lower() == (ADMIN_EMAIL or "").lower()
            and _hmac_module.compare_digest(password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))):
        session["user"] = {"email": ADMIN_EMAIL, "role": "admin"}
        response = jsonify({"ok": True, "user": session["user"]})
        # Pase de mantenimiento: nginx deja ver la tienda cerrada solo a quien traiga esta cookie.
        # Se entrega únicamente al admin, para que un cliente no pueda comprar antes de la apertura.
        return _attach_maintenance_pass(response)
    # Contador (env credentials): acceso de solo lectura al libro de ventas
    if (CONTADOR_EMAIL and CONTADOR_PASSWORD and email.lower() == CONTADOR_EMAIL.lower()
            and _hmac_module.compare_digest(password.encode("utf-8"), CONTADOR_PASSWORD.encode("utf-8"))):
        session["user"] = {"email": CONTADOR_EMAIL, "role": "contador"}
        return jsonify({"ok": True, "user": session["user"]})
    # Affiliate / mini influencer login (by email, or by their own code)
    su = SpecialUser.query.filter(db.func.lower(SpecialUser.email) == email.lower()).first()
    if not su:
        su = SpecialUser.query.filter(db.func.lower(SpecialUser.code) == email.lower()).first()
    if su and su.password_hash and check_password_hash(su.password_hash, password):
        if (su.status or "approved") == "rejected":
            return jsonify({"ok": False, "error": "Tu perfil no fue aprobado"}), 403
        session["user"] = {
            "email": su.email or email,
            "role": "affiliate",
            "affiliate_id": su.id,
            "name": su.name,
            "kind": su.kind or "affiliate",
            "status": su.status or "approved",
        }
        return jsonify({"ok": True, "user": session["user"]})
    # Normal user login
    u = User.query.filter(db.func.lower(User.email) == email.lower()).first()
    if u and check_password_hash(u.password_hash, password):
        session["user"] = {"email": u.email, "role": "user", "user_id": u.id, "name": u.name}
        return jsonify({"ok": True, "user": session["user"]})
    return jsonify({"ok": False, "error": "Credenciales inválidas"}), 401


@app.route("/auth/logout", methods=["POST"])
def auth_logout():
    session.pop("user", None)
    return jsonify({"ok": True})


@app.route("/auth/session", methods=["GET"])
def auth_session_info():
    u = session.get("user")
    return jsonify({"ok": True, "user": (u or None)})


@app.route("/auth/profile", methods=["GET"])
def auth_profile_get():
    user = session.get("user")
    if not user:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    # Admin profile is kept in AppConfig
    if user.get("role") == "admin":
        name = get_config_value("profile_name", "")
        email = get_config_value("profile_email", user.get("email", ADMIN_EMAIL))
        phone = get_config_value("profile_phone", "")
        return jsonify({"ok": True, "profile": {"name": name, "email": email, "phone": phone}})
    # Affiliate profile comes from SpecialUser
    if user.get("role") == "affiliate":
        su = None
        aff_id = user.get("affiliate_id")
        if aff_id:
            su = SpecialUser.query.get(aff_id)
        if not su:
            return jsonify({"ok": False, "error": "Afiliado no encontrado"}), 404
        return jsonify({"ok": True, "profile": {"name": su.name or "", "email": su.email or "", "phone": ""}})
    # Normal user profile comes from Users table
    u = None
    if user.get("role") == "user":
        uid = user.get("user_id")
        if uid:
            u = User.query.get(uid)
    if not u:
        return jsonify({"ok": False, "error": "Usuario no encontrado"}), 404
    return jsonify({"ok": True, "profile": {"name": u.name, "email": u.email, "phone": u.phone}})


@app.route("/auth/profile", methods=["POST"])
def auth_profile_set():
    user = session.get("user")
    if not user:
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    phone = (data.get("phone") or "").strip()
    if not email:
        return jsonify({"ok": False, "error": "El email es requerido"}), 400
    if user.get("role") == "admin":
        try:
            set_config_values({
                "profile_name": name,
                "profile_email": email,
                "profile_phone": phone,
            })
        except Exception as exc:
            return jsonify({"ok": False, "error": f"No se pudo guardar perfil: {exc}"}), 500
        return jsonify({"ok": True})
    # Normal user update
    if user.get("role") == "user":
        uid = user.get("user_id")
        u = User.query.get(uid) if uid else None
        if not u:
            return jsonify({"ok": False, "error": "Usuario no encontrado"}), 404
        # Email change: ensure unique
        if email.lower() != (u.email or '').lower():
            # Seguridad (2026-11-18): en cuentas de Google el email lo verificó Google y
            # es el que da acceso a los pedidos de invitado: no se puede cambiar a mano.
            if (u.google_sub or "").strip():
                return jsonify({"ok": False, "error": "Tu cuenta usa Google: el email no se puede cambiar"}), 400
            reserved = {(ADMIN_EMAIL or "").lower(), (CONTADOR_EMAIL or "").lower()} - {""}
            if email.lower() in reserved:
                return jsonify({"ok": False, "error": "Email ya está en uso"}), 400
            exists = User.query.filter(db.func.lower(User.email) == email.lower()).first()
            if exists:
                return jsonify({"ok": False, "error": "Email ya está en uso"}), 400
        u.name = name
        u.email = email
        u.phone = phone
        db.session.commit()
        # refresh session email/name
        session["user"].update({"email": u.email, "name": u.name})
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Rol inválido"}), 400

@app.route("/auth/register", methods=["POST"])
def auth_register():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    phone = (data.get("phone") or "").strip()
    password = data.get("password") or ""
    if not email or not password:
        return jsonify({"ok": False, "error": "Email y contraseña requeridos"}), 400
    phone = _bdv_normalize_phone(phone)
    if not phone:
        return jsonify({"ok": False, "error": "Escribe tu teléfono de Pago Móvil (04XX...)"}), 400
    # Unique email
    exists = User.query.filter(db.func.lower(User.email) == email.lower()).first()
    if exists or email.lower() == ADMIN_EMAIL.lower():
        return jsonify({"ok": False, "error": "Este email ya está registrado"}), 400
    if len(password) < 6:
        return jsonify({"ok": False, "error": "La contraseña debe tener al menos 6 caracteres"}), 400
    _signup_ip = _gift_client_ip()
    if _account_creation_limit_reached(_signup_ip):
        return jsonify({"ok": False, "error": REGISTER_ACCOUNTS_LIMIT_MESSAGE}), 429
    _account_creation_record(_signup_ip)
    u = User(name=name, email=email, phone=phone, password_hash=generate_password_hash(password))
    db.session.add(u)
    db.session.commit()
    session["user"] = {"email": u.email, "role": "user", "user_id": u.id, "name": u.name}
    return jsonify({"ok": True, "user": session["user"]})


# ==============================
# Login con Google vía Firebase Authentication
# ==============================
# El navegador inicia sesión con Firebase (ventana de Google) y manda aquí el
# ID token. Se valida con la API de Firebase (accounts:lookup): si el token es
# falso, vencido o de otro proyecto, Firebase lo rechaza.

@app.route("/auth/firebase", methods=["POST"])
def auth_firebase():
    if not _google_login_enabled():
        return jsonify({"ok": False, "error": "Login con Google no disponible"}), 400
    id_token = str((request.get_json(silent=True) or {}).get("idToken") or "").strip()
    if not id_token or len(id_token) > 5000:
        return jsonify({"ok": False, "error": "Token inválido"}), 400
    try:
        resp = _requests_lib.post(
            "https://identitytoolkit.googleapis.com/v1/accounts:lookup",
            params={"key": FIREBASE_API_KEY},
            json={"idToken": id_token},
            timeout=20,
        )
        data = resp.json() if resp.content else {}
    except Exception as exc:
        print(f"[FirebaseLogin] Error: {exc}")
        return jsonify({"ok": False, "error": "No se pudo verificar con Google. Intenta de nuevo."}), 502
    users = data.get("users") if isinstance(data, dict) else None
    if resp.status_code != 200 or not users:
        return jsonify({"ok": False, "error": "Sesión de Google inválida o vencida"}), 401
    info = users[0]
    email = str(info.get("email") or "").strip()
    uid = str(info.get("localId") or "").strip()
    if not email or not uid or not info.get("emailVerified"):
        return jsonify({"ok": False, "error": "Tu cuenta de Google no tiene un correo verificado"}), 401
    if email.lower() == (ADMIN_EMAIL or "").lower():
        return jsonify({"ok": False, "error": "El administrador entra por /admin"}), 403
    if CONTADOR_EMAIL and email.lower() == CONTADOR_EMAIL.lower():
        session["user"] = {"email": CONTADOR_EMAIL, "role": "contador"}
        return jsonify({"ok": True, "user": session["user"], "redirect": "/contador"})
    u = User.query.filter(User.google_sub == uid).first()
    if not u:
        u = User.query.filter(db.func.lower(User.email) == email.lower()).first()
    if not u:
        _signup_ip = _gift_client_ip()
        if _account_creation_limit_reached(_signup_ip):
            return jsonify({"ok": False, "error": REGISTER_ACCOUNTS_LIMIT_MESSAGE}), 429
        _account_creation_record(_signup_ip)
        u = User(
            name=str(info.get("displayName") or email.split("@")[0])[:200],
            email=email,
            phone="",
            password_hash=generate_password_hash(secrets.token_urlsafe(32)),
        )
        db.session.add(u)
    elif not (u.google_sub or "").strip():
        # Seguridad (2026-11-18): la cuenta existía con contraseña y se enlaza a Google
        # por primera vez. Cualquiera pudo registrarla con este email sin verificarlo
        # (robo de cuenta anticipado), así que la contraseña anterior se anula: desde
        # ahora solo entra quien demuestre ser dueño del correo con Google.
        u.password_hash = generate_password_hash(secrets.token_urlsafe(32))
    u.google_sub = uid  # uid de Firebase
    db.session.commit()
    session["user"] = {"email": u.email, "role": "user", "user_id": u.id, "name": u.name}
    return jsonify({"ok": True, "user": session["user"], "has_phone": bool(_bdv_normalize_phone(u.phone))})


@app.route("/auth/me/contact")
def auth_me_contact():
    """Estado de la cuenta para el chat de Flop IA: sesión iniciada y teléfono."""
    user = session.get("user") or {}
    resp = {"ok": True, "logged_in": bool(user), "has_phone": False, "google": _google_login_enabled()}
    if user and user.get("role") == "user" and user.get("user_id"):
        u = User.query.get(int(user["user_id"]))
        resp["has_phone"] = bool(u and _bdv_normalize_phone(u.phone))
        resp["name"] = (u.name if u else "") or ""
    elif user:
        resp["has_phone"] = True  # admin/afiliado: no se les pide
    return jsonify(resp)


@app.route("/auth/me/phone", methods=["POST"])
def auth_me_phone():
    user = session.get("user") or {}
    if not user or user.get("role") != "user" or not user.get("user_id"):
        return jsonify({"ok": False, "error": "Inicia sesión primero"}), 401
    phone = _bdv_normalize_phone((request.get_json(silent=True) or {}).get("phone"))
    if not phone:
        return jsonify({"ok": False, "error": "Escribe un teléfono válido (04XX XXX XXXX)"}), 400
    u = User.query.get(int(user["user_id"]))
    if not u:
        return jsonify({"ok": False, "error": "Usuario no encontrado"}), 404
    u.phone = phone
    db.session.commit()
    return jsonify({"ok": True, "phone": phone})

# ==============================
# Panel del contador (libro de ventas)
# ==============================

def _contador_user_ok() -> bool:
    user = session.get("user") or {}
    return user.get("role") in ("admin", "contador")


def _contador_parse_range():
    """Rango de fechas en hora de Venezuela -> (desde_utc, hasta_utc, desde_txt, hasta_txt)."""
    today = now_ve().date()

    def _parse(raw, default):
        try:
            return datetime.strptime(str(raw or "").strip(), "%Y-%m-%d").date()
        except Exception:
            return default

    desde = _parse(request.args.get("desde"), today.replace(day=1))
    hasta = _parse(request.args.get("hasta"), today)
    if hasta < desde:
        desde, hasta = hasta, desde
    # 00:00 en Venezuela (GMT-4) = 04:00 UTC
    start_utc = datetime(desde.year, desde.month, desde.day) + timedelta(hours=4)
    end_utc = datetime(hasta.year, hasta.month, hasta.day) + timedelta(days=1, hours=4)
    return start_utc, end_utc, desde.isoformat(), hasta.isoformat()


def _contador_sales_in_range(start_utc, end_utc):
    return FiscalSale.query.filter(
        FiscalSale.sale_at >= start_utc,
        FiscalSale.sale_at < end_utc,
    ).order_by(FiscalSale.sale_at.asc(), FiscalSale.id.asc()).all()


def _contador_sync_ledger() -> None:
    try:
        _fiscal_sync_orders()
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f"[Fiscal] Error sincronizando: {exc}")


def _ve_datetime_text(dt) -> str:
    if not dt:
        return ""
    try:
        return dt.replace(tzinfo=timezone.utc).astimezone(VE_TIMEZONE).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(dt)


_METHOD_LABELS = {"pm": "Pago Móvil", "binance": "Binance", "gift": "Código regalo"}


def _fiscal_sale_payload(row) -> dict:
    return {
        "control": row.id,
        "orden": row.order_id,
        "fecha": _ve_datetime_text(row.sale_at),
        "estado": row.status,
        "cliente": row.customer_name,
        "documento": row.customer_doc or "Consumidor final",
        "correo": row.customer_email,
        "telefono": row.customer_phone,
        "producto": row.product,
        "detalle": row.description,
        "cantidad": row.quantity,
        "metodo": _METHOD_LABELS.get(str(row.method or "").lower(), row.method),
        "moneda": row.currency,
        "monto_cobrado": round(float(row.amount_paid or 0), 2),
        "precio_usd": round(float(row.price_usd or 0), 2),
        "tasa": round(float(row.rate_bs_per_usd or 0), 4),
        "tasa_origen": row.rate_source,
        "monto_bs": round(float(row.amount_bs or 0), 2),
        "referencia": row.reference,
        "banco_origen": row.payer_bank,
        "telefono_pagador": row.payer_phone,
        "fecha_pago": row.payment_date,
        "verificado_por": row.verified_by,
        "tiene_comprobante": bool(row.payment_capture),
        "motivo_anulacion": row.void_reason,
    }


@app.route("/contador")
def contador_page():
    site_name = get_config_value("site_name", "InefableStore")
    response = make_response(render_template("contador.html", site_name=site_name, logged=_contador_user_ok()))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/contador/api/resumen")
def contador_api_resumen():
    if not _contador_user_ok():
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    _contador_sync_ledger()
    start_utc, end_utc, desde, hasta = _contador_parse_range()
    rows = _contador_sales_in_range(start_utc, end_utc)
    vigentes = [r for r in rows if r.status == "vigente"]
    anuladas = [r for r in rows if r.status != "vigente"]
    by_method = {}
    for r in vigentes:
        key = _METHOD_LABELS.get(str(r.method or "").lower(), r.method or "Otro")
        agg = by_method.setdefault(key, {"metodo": key, "ventas": 0, "monto_bs": 0.0, "precio_usd": 0.0})
        agg["ventas"] += 1
        agg["monto_bs"] += float(r.amount_bs or 0)
        agg["precio_usd"] += float(r.price_usd or 0)
    for agg in by_method.values():
        agg["monto_bs"] = round(agg["monto_bs"], 2)
        agg["precio_usd"] = round(agg["precio_usd"], 2)
    return jsonify({
        "ok": True,
        "desde": desde,
        "hasta": hasta,
        "ventas": len(vigentes),
        "anuladas": len(anuladas),
        "total_bs": round(sum(float(r.amount_bs or 0) for r in vigentes), 2),
        "total_usd": round(sum(float(r.price_usd or 0) for r in vigentes), 2),
        "verificadas_banco": sum(1 for r in vigentes if r.verified_by not in ("", "manual")),
        "por_metodo": sorted(by_method.values(), key=lambda a: -a["monto_bs"]),
        "filas": [_fiscal_sale_payload(r) for r in rows[-500:]],
        "filas_total": len(rows),
        **_contador_bank_summary(desde, hasta),
    })


def _contador_bank_summary(desde: str, hasta: str) -> dict:
    pagos = BankPayment.query.filter(BankPayment.pay_date >= desde, BankPayment.pay_date <= hasta).all()
    sin_orden = [p for p in pagos if not p.order_id]
    return {
        "banco_pagos": len(pagos),
        "banco_total_bs": round(sum(p.amount for p in pagos), 2),
        "banco_sin_orden": len(sin_orden),
        "banco_sin_orden_bs": round(sum(p.amount for p in sin_orden), 2),
        "banco_sin_orden_filas": [
            {"fecha": p.pay_date, "hora": p.pay_time, "referencia": p.reference, "monto_bs": p.amount,
             "banco": p.bank_code, "pagador": p.payer_id, "telefono": p.payer_phone, "origen": p.source}
            for p in sorted(sin_orden, key=lambda x: (x.pay_date, x.pay_time))[-200:]
        ],
    }


@app.route("/contador/banco.csv")
def contador_banco_csv():
    """Pagos recibidos según el banco y a qué orden se aplicaron (conciliación)."""
    if not _contador_user_ok():
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    _s, _e, desde, hasta = _contador_parse_range()
    pagos = BankPayment.query.filter(BankPayment.pay_date >= desde, BankPayment.pay_date <= hasta)         .order_by(BankPayment.pay_date.asc(), BankPayment.pay_time.asc()).all()
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Fecha", "Hora", "Referencia", "Monto Bs", "Banco origen", "Cédula pagador", "Teléfono pagador",
                "Origen del dato", "N° orden", "N° control libro", "Descripción"])
    controles = {f.order_id: f.id for f in FiscalSale.query.filter(
        FiscalSale.order_id.in_([p.order_id for p in pagos if p.order_id] or [0])).all()}
    for p in pagos:
        w.writerow([p.pay_date, p.pay_time, p.reference, f"{p.amount:.2f}".replace(".", ","), p.bank_code, p.payer_id,
                    p.payer_phone, p.source, p.order_id or "SIN ORDEN", controles.get(p.order_id, ""), p.description])
    resp = Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = f'attachment; filename="pagos-banco_{desde}_a_{hasta}.csv"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/contador/ventas.csv")
def contador_ventas_csv():
    if not _contador_user_ok():
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    _contador_sync_ledger()
    start_utc, end_utc, desde, hasta = _contador_parse_range()
    rows = _contador_sales_in_range(start_utc, end_utc)
    import csv
    import io
    buf = io.StringIO()
    # Excel en español: separador ";" y coma decimal.
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL)

    def _num(value, decimals=2):
        return f"{float(value or 0):.{decimals}f}".replace(".", ",")

    writer.writerow([
        "N° control", "N° orden", "Fecha (hora VE)", "Estado", "Cliente", "Cédula/RIF", "Correo", "Teléfono",
        "Producto", "Detalle", "Cantidad", "Método de pago", "Moneda cobrada", "Monto cobrado",
        "Precio USD", "Tasa Bs/USD", "Origen de la tasa", "Monto Bs", "Referencia", "Banco origen",
        "Teléfono pagador", "Fecha del pago", "Verificado por", "Comprobante", "Motivo anulación",
    ])
    for r in rows:
        p = _fiscal_sale_payload(r)
        writer.writerow([
            p["control"], p["orden"], p["fecha"], p["estado"], p["cliente"], p["documento"], p["correo"], p["telefono"],
            p["producto"], p["detalle"], p["cantidad"], p["metodo"], p["moneda"], _num(p["monto_cobrado"]),
            _num(p["precio_usd"]), _num(p["tasa"], 4), p["tasa_origen"], _num(p["monto_bs"]), p["referencia"],
            p["banco_origen"], p["telefono_pagador"], p["fecha_pago"], p["verificado_por"],
            "sí" if p["tiene_comprobante"] else "no", p["motivo_anulacion"],
        ])
    body = "﻿" + buf.getvalue()  # BOM para que Excel lea bien los acentos
    resp = Response(body, mimetype="text/csv; charset=utf-8")
    resp.headers["Content-Disposition"] = f'attachment; filename="libro-ventas_{desde}_a_{hasta}.csv"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/contador/comprobante/<int:control>")
def contador_comprobante(control: int):
    if not _contador_user_ok():
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    row = FiscalSale.query.get(control)
    if not row or not row.payment_capture:
        return jsonify({"ok": False, "error": "Sin comprobante"}), 404
    rel = str(row.payment_capture or "").replace("\\", "/")
    if ".." in rel.split("/") or not rel.startswith("captures/"):
        return jsonify({"ok": False, "error": "Ruta inválida"}), 400
    folder = os.path.join(app.config["UPLOAD_FOLDER"], "captures")
    resp = send_from_directory(folder, rel[len("captures/"):])
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/webhook-bdv", methods=["POST"])
def webhook_bdv_notificacion():
    """API Notificación de Pago del BDV: el banco avisa cada pago recibido.
    Respuestas que espera el banco (siempre HTTP 200): 00 nuevo, 01 repetido, 99 clave errada."""
    cfg = _bdv_config()
    sent_key = str(request.headers.get("X-API-Key") or "").strip()
    expected = str(cfg.get("webhook_key") or "")
    if not expected or not _hmac_module.compare_digest(sent_key.encode("utf-8"), expected.encode("utf-8")):
        return jsonify({"codigo": "99", "mensajeCliente": "Corrija el API KEY", "mensajeSistema": "Error en API KEY"}), 200
    data = request.get_json(silent=True) or {}
    fecha = re.sub(r"\D", "", str(data.get("fecha") or ""))
    pay_date = f"{fecha[:4]}-{fecha[4:6]}-{fecha[6:8]}" if len(fecha) == 8 else now_ve().strftime("%Y-%m-%d")
    hora = re.sub(r"\D", "", str(data.get("hora") or ""))
    try:
        row, nuevo = _bdv_store_bank_payment(
            source="notificacion",
            reference=str(data.get("referenciaBancoOrdenante") or ""),
            amount=data.get("monto"),
            pay_date=pay_date,
            pay_time=f"{hora[:2]}:{hora[2:4]}" if len(hora) >= 4 else "",
            bank_code=str(data.get("bancoOrdenante") or "")[:4],
            payer_id=str(data.get("idCliente") or ""),
            payer_phone=str(data.get("numeroCliente") or ""),
            description="Notificación Pago Móvil",
            raw=data,
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        print(f"[BDVWebhook] Error guardando notificación: {exc}")
        return jsonify({"codigo": "99", "mensajeCliente": "Error procesando", "mensajeSistema": "error"}), 200
    if row is None:
        return jsonify({"codigo": "99", "mensajeCliente": "Datos incompletos", "mensajeSistema": "error"}), 200
    if not nuevo:
        return jsonify({"codigo": "01", "mensajeCliente": "pago previamente recibido", "mensajeSistema": "renotificado"}), 200
    payment_id = row.id
    app_obj = current_app._get_current_object()

    def _match():
        try:
            with app_obj.app_context():
                _bdv_try_orders_for_payment(payment_id)
        except Exception as exc:
            print(f"[BDVWebhook] Error buscando la orden del pago {payment_id}: {exc}")
    threading.Thread(target=_match, daemon=True, name=f"bdv-notif-{payment_id}").start()
    return jsonify({"codigo": "00", "mensajeCliente": "Aprobado", "mensajeSistema": "Notificado"}), 200


@app.route("/admin/bdv/test", methods=["POST"])
def admin_bdv_test():
    user = session.get("user")
    if not user or user.get("role") != "admin":
        return jsonify({"ok": False, "error": "No autorizado"}), 401
    return jsonify(_bdv_connection_test())


def _fiscal_sync_loop():
    """Registra las ventas cobradas en el libro cada pocos minutos, para que el
    número de control siga el orden de las ventas."""
    import time as _t
    _t.sleep(90)
    while not _acquire_singleton_lock(_LOCK_FISCAL_SYNC):
        _t.sleep(60)
    while True:
        try:
            with app.app_context():
                n = _fiscal_sync_orders()
                if n:
                    print(f"[Fiscal] {n} venta(s) registradas en el libro")
                if _bdv_config().get("account"):
                    today = now_ve().date()
                    sync = _bdv_sync_movements(today - timedelta(days=1), today, force=True)
                    if not sync.get("ok"):
                        print(f"[BDV] Movimientos: {sync.get('message')}")
                    elif sync.get("nuevos"):
                        print(f"[BDV] {sync['nuevos']} pago(s) nuevos del estado de cuenta")
                        for row in BankPayment.query.filter(BankPayment.order_id.is_(None),
                                                            BankPayment.pay_date >= (today - timedelta(days=1)).isoformat()).all():
                            _bdv_try_orders_for_payment(row.id)
        except Exception as exc:
            try:
                db.session.rollback()
            except Exception:
                pass
            print(f"[Fiscal] Error: {exc}")
        _t.sleep(300)


_fiscal_sync_thread = threading.Thread(target=_fiscal_sync_loop, daemon=True)
_fiscal_sync_thread.start()


# App de vendedores (Android): registro único de referencias web + WhatsApp.
from staff_app import init_staff  # noqa: E402
_staff_app = init_staff(app, db, globals())

# App de minijuegos (Android): entrada con la cuenta de la tienda, Google incluido.
from app_login import init_app_login  # noqa: E402
_app_login = init_app_login(app, db, globals())

# App de minijuegos: ruleta en vivo (inscripción por ID, la lanza el dueño) e historial de canjes.
from app_wheel import init_app_wheel  # noqa: E402
_app_wheel = init_app_wheel(app, db, globals())

# Pases de nivel de Free Fire: qué pases puede comprar cada ID (los revisa el navegador del dueño).
from level_pass import init_level_pass  # noqa: E402
_level_pass = init_level_pass(app, db, globals())


if __name__ == "__main__":
    app.run(debug=True)
