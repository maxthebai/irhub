"""IR-Hub: zentrale Steuerung der IR-Blaster mit Raum-Dashboards und IServ-Anmeldung."""
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import struct
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import secrets_store
from .db import DB, now
from . import ircodes
from .mqtt import Bridge, DynsecError, valid_name

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("irhub")


def env(name, default=""):
    return os.environ.get(name, default).strip()


BASE_URL = env("BASE_URL", "http://localhost:8080").rstrip("/")
CFG = {
    "base_url": BASE_URL,
    "dev_login": env("DEV_LOGIN") == "1",
    "oidc_url": env("OIDC_DISCOVERY_URL"),
    "oidc_id": env("OIDC_CLIENT_ID"),
    "oidc_secret": env("OIDC_CLIENT_SECRET"),
    "oidc_scope": env("OIDC_SCOPE", "openid profile email"),
    "db_path": env("DB_PATH", "/data/irhub.db"),
    "dynsec_file": env("DYNSEC_FILE", "/mosquitto-data/dynamic-security.json"),
    "mqtt_host": env("MQTT_HOST", "mosquitto"),
    "mqtt_port": int(env("MQTT_PORT", "1883")),
    "prefix": env("BLASTER_PREFIX", "irb-"),
    # Adresse, die auf den Blastern eingetragen wird (aus dem Mobil-WLAN erreichbar)
    "blaster_server": env("BLASTER_SERVER", (urlparse(BASE_URL).hostname or "localhost") + ":1883"),
    "secure_cookie": BASE_URL.startswith("https://"),
    # Adresse, unter der die Blaster Firmware-Dateien vom IR-Hub laden (aus dem Mobil-WLAN erreichbar)
    "firmware_base": env("FIRMWARE_BASE_URL", BASE_URL).rstrip("/"),
}
DATA = Path(CFG["db_path"]).parent
DATA.mkdir(parents=True, exist_ok=True)
for _d in (DATA, Path(CFG["dynsec_file"]).parent):
    if _d.exists() and not os.access(_d, os.W_OK):
        raise SystemExit(f"Keine Schreibrechte in {_d}. Auf dem Server im Projektordner ausführen: "
                         "chown -R 1000:1000 data mosquitto-data")
FW_DIR = DATA / "firmware"
FW_DIR.mkdir(exist_ok=True)
SECRETS = secrets_store.load_or_create(DATA)
if secrets_store.ensure_dynsec_file(Path(CFG["dynsec_file"]), "irhub", SECRETS["mqtt_password"]):
    log.info("Zugangsdatei für Mosquitto angelegt: %s", CFG["dynsec_file"])

db = DB(CFG["db_path"])
bridge = Bridge(db, CFG["mqtt_host"], CFG["mqtt_port"], "irhub", SECRETS["mqtt_password"], CFG["prefix"])


def has_admin():
    return db.one("SELECT 1 AS x FROM users WHERE admin=1") is not None


def announce_setup():
    if has_admin():
        secrets_store.clear_setup_code(DATA)
        return
    code = secrets_store.setup_code(DATA, create=True)
    log.warning("=" * 60)
    log.warning("ERSTEINRICHTUNG: Noch kein Admin. Mit IServ anmelden und diesen Code eingeben:")
    log.warning("    %s", code)
    log.warning("=" * 60)


@asynccontextmanager
async def lifespan(app):
    if CFG["dev_login"]:
        log.warning("DEV_LOGIN=1 – Test-Anmeldung ohne Passwort ist aktiv. Nicht im Schulbetrieb verwenden!")
    announce_setup()
    bridge.start()
    yield
    bridge.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=SECRETS["session_secret"], session_cookie="irhub",
                   same_site="lax", https_only=CFG["secure_cookie"], max_age=60 * 60 * 24 * 14)
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")

oauth = OAuth()
if CFG["oidc_url"]:
    oauth.register("iserv", server_metadata_url=CFG["oidc_url"], client_id=CFG["oidc_id"],
                   client_secret=CFG["oidc_secret"], client_kwargs={"scope": CFG["oidc_scope"]})


# ---------------------------------------------------------------- Anmeldung
# Wer sich anmelden darf, regelt IServ (SSO-Client nur für die Gruppe Lehrer freigegeben).
def remember_user(username, name):
    db.x("INSERT INTO users(username,name,first_login,last_login) VALUES(?,?,?,?) "
         "ON CONFLICT(username) DO UPDATE SET name=excluded.name, last_login=excluded.last_login",
         (username, name, now(), now()))


@app.get("/login")
async def login(request: Request):
    if CFG["dev_login"]:
        return HTMLResponse((STATIC / "devlogin.html").read_text(encoding="utf-8"))
    if not CFG["oidc_url"]:
        return HTMLResponse("IServ-Anmeldung ist nicht konfiguriert (OIDC_DISCOVERY_URL).", status_code=500)
    return await oauth.iserv.authorize_redirect(request, CFG["base_url"] + "/auth/callback")


@app.post("/login")
async def dev_login(request: Request):
    if not CFG["dev_login"]:
        raise HTTPException(404)
    form = await request.form()
    u = re.sub(r"[^a-z0-9._-]", "", str(form.get("username", "")).strip().lower()) or "test"
    remember_user(u, u)
    request.session.clear()
    request.session["user"] = u
    return RedirectResponse("/", status_code=303)


@app.get("/auth/callback")
async def auth_callback(request: Request):
    try:
        token = await oauth.iserv.authorize_access_token(request)
    except OAuthError as e:
        log.warning("Anmeldung fehlgeschlagen: %s", e)
        return HTMLResponse("Anmeldung fehlgeschlagen. <a href='/login'>Erneut versuchen</a>", 400)
    info = dict(token.get("userinfo") or {})
    if not info.get("preferred_username"):
        try:
            info.update(await oauth.iserv.userinfo(token=token))
        except Exception as e:  # noqa: BLE001
            log.info("Userinfo nicht abrufbar: %s", e)
    username = str(info.get("preferred_username") or info.get("sub") or "").lower()
    if not username:
        return HTMLResponse("Anmeldung fehlgeschlagen: kein Benutzername von IServ.", 400)
    remember_user(username, info.get("name") or username)
    request.session.clear()
    request.session["user"] = username
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request, admin=False):
    """Rechte kommen bei jeder Anfrage frisch aus der Datenbank (Entzug wirkt sofort)."""
    username = request.session.get("user")
    u = db.one("SELECT * FROM users WHERE username=?", (username,)) if isinstance(username, str) else None
    if not u:
        raise HTTPException(401, "Nicht angemeldet")
    u["admin"] = bool(u["admin"])
    if admin and not u["admin"]:
        raise HTTPException(403, "Nur für Admins")
    return u


@app.middleware("http")
async def guard(request: Request, call_next):
    # Ändernde Anfragen nur mit eigenem Header (erzwingt CORS-Preflight, fremde Seiten können das nicht)
    if request.method in ("POST", "PATCH", "DELETE") and request.url.path.startswith("/api/"):
        if request.headers.get("x-irhub") != "1":
            return JSONResponse({"detail": "Ungültige Anfrage"}, status_code=403)
        limit = 4_000_000 if request.url.path == "/api/admin/firmware" else 2_000_000
        if int(request.headers.get("content-length") or 0) > limit:
            return JSONResponse({"detail": "Anfrage zu groß"}, status_code=413)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                               "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'")
    return resp


# ---------------------------------------------------------------- Ersteinrichtung
_setup_fails = 0


@app.post("/api/setup")
async def setup(request: Request):
    global _setup_fails
    u = current_user(request)
    if has_admin():
        raise HTTPException(409, "Es gibt schon einen Admin")
    code = secrets_store.setup_code(DATA, create=True)
    given = str((await request.json()).get("code", "")).strip().upper()
    if not hmac.compare_digest(given.encode(), code.encode()):
        _setup_fails += 1
        time.sleep(1)
        if _setup_fails >= 10:  # Raten zwecklos machen: neuen Code erzeugen
            _setup_fails = 0
            secrets_store.clear_setup_code(DATA)
            announce_setup()
        raise HTTPException(403, "Falscher Code")
    db.x("UPDATE users SET admin=1 WHERE username=?", (u["username"],))
    secrets_store.clear_setup_code(DATA)
    db.log(u["username"], None, "Ersteinrichtung: zum Admin gemacht")
    return {"ok": True}


# ---------------------------------------------------------------- Seiten
@app.get("/")
@app.get("/raum/{slug}")
@app.get("/admin")
async def spa(request: Request, slug: str = ""):
    if not request.session.get("user"):
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/impressum")
async def impressum():
    # Ohne Anmeldung erreichbar. Eigene Fassung: data/impressum.html anlegen, sie hat Vorrang.
    own = DATA / "impressum.html"
    return FileResponse(own if own.is_file() else STATIC / "impressum.html", media_type="text/html")


@app.get("/health")
async def health():
    return {"ok": True, "mqtt": bridge.connected}


# ---------------------------------------------------------------- API für alle
def online_map():
    return {b["id"]: bool(b["online"]) for b in db.q("SELECT id, online FROM blasters")}


@app.get("/api/me")
async def me(request: Request):
    u = current_user(request)
    return {"username": u["username"], "name": u["name"], "admin": u["admin"], "mqtt": bridge.connected,
            "setup_required": not has_admin()}


@app.get("/api/rooms")
async def rooms(request: Request):
    current_user(request)
    on = online_map()
    return [{"slug": r["slug"], "name": r["name"], "online": on.get(r["blaster"] or "", False),
             "has_blaster": bool(r["blaster"])} for r in db.q("SELECT * FROM rooms ORDER BY name COLLATE NOCASE")]


@app.get("/api/rooms/{slug}")
async def room(slug: str, request: Request):
    current_user(request)
    r = db.one("SELECT * FROM rooms WHERE slug=?", (slug,))
    if not r:
        raise HTTPException(404, "Raum nicht gefunden")
    return {"slug": r["slug"], "name": r["name"], "blaster": r["blaster"],
            "online": online_map().get(r["blaster"] or "", False),
            "devices": db.model_tree(db.room_model_ids(r["id"]))}


_send_times = defaultdict(deque)


def rate_limit(username, limit=40, window=60):
    """Höchstens 40 Tastendrücke pro Minute und Person (gegen Spam/Skripte)."""
    q = _send_times[username]
    t = time.time()
    while q and q[0] < t - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Zu viele Befehle – kurz warten")
    q.append(t)


@app.post("/api/rooms/{slug}/send")
async def room_send(slug: str, request: Request):
    u = current_user(request)
    rate_limit(u["username"])
    body = await request.json()
    r = db.one("SELECT * FROM rooms WHERE slug=?", (slug,))
    if not r:
        raise HTTPException(404, "Raum nicht gefunden")
    if not r["blaster"]:
        raise HTTPException(409, "Diesem Raum ist kein Blaster zugeordnet")
    b = db.one("SELECT b.*, m.carrier, m.name AS model FROM buttons b JOIN models m ON m.id=b.model_id "
               "JOIN room_models rm ON rm.model_id=b.model_id AND rm.room_id=? WHERE b.id=?",
               (r["id"], int(body.get("button", 0))))
    if not b:
        raise HTTPException(404, "Taste gehört nicht zu diesem Raum")
    if not b["code"]:
        raise HTTPException(409, "Diese Taste ist noch nicht angelernt")
    if not online_map().get(r["blaster"], False):
        raise HTTPException(503, "Der Blaster in diesem Raum ist offline")
    if not bridge.send(r["blaster"], b["carrier"], b["code"]):
        raise HTTPException(503, "Server ist nicht mit MQTT verbunden")
    db.log(u["username"], r["name"], f"{b['model']} / {b['name']}")
    return {"ok": True}


# ---------------------------------------------------------------- Verwaltung
SLUG_RE = re.compile(r"[^a-z0-9-]+")


def slugify(s):
    s = s.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return SLUG_RE.sub("-", s).strip("-")[:40] or "raum"


def clean(s, n=40):
    s = " ".join(str(s or "").split())
    if not s:
        raise HTTPException(400, "Name fehlt")
    return s[:n]


@app.get("/api/admin/state")
async def admin_state(request: Request):
    current_user(request, admin=True)
    rooms = db.q("SELECT * FROM rooms ORDER BY name COLLATE NOCASE")
    for r in rooms:
        r["models"] = db.room_model_ids(r["id"])
    fw = {f["chip"]: dict(f, chip_name=CHIPS.get(f["chip"], f["chip"]))
          for f in db.q("SELECT chip, version, md5, size, uploaded_at, uploaded_by FROM firmwares")}
    return {"models": db.model_tree(), "rooms": rooms,
            "blasters": blaster_list(), "firmwares": fw, "chips": CHIPS,
            "templates": {k: t["name"] for k, t in ircodes.TEMPLATES.items()},
            "learn": bridge.learn_status(), "mqtt": bridge.connected, "base_url": CFG["base_url"],
            "blaster_server": CFG["blaster_server"], "prefix": CFG["prefix"], "me": current_user(request)["username"]}


@app.post("/api/admin/models")
async def add_model(request: Request):
    u = current_user(request, admin=True)
    body = await request.json()
    name = clean(body.get("name"))
    if db.one("SELECT id FROM models WHERE name=?", (name,)):
        raise HTTPException(409, "Gerätemodell gibt es schon")
    tpl = ircodes.TEMPLATES.get(body.get("template") or "")
    if body.get("template") and not tpl:
        raise HTTPException(400, "Unbekannte Vorlage")
    mid = db.x("INSERT INTO models(name, carrier) VALUES(?,?)", (name, tpl["carrier"] if tpl else 38000))
    if tpl:
        # Vorlage: Tasten gleich mit Codes anlegen
        for i, (bname, fmt, value) in enumerate(tpl["buttons"]):
            _, pulses = ircodes.convert(fmt, value)
            db.x("INSERT INTO buttons(model_id,name,pos,code,learned_at,learned_by) VALUES(?,?,?,?,?,?)",
                 (mid, bname, i, ",".join(map(str, pulses)), now(), f"Vorlage {tpl['name']}"))
    else:
        for i, b in enumerate(body.get("buttons") or []):
            db.x("INSERT INTO buttons(model_id,name,pos) VALUES(?,?,?)", (mid, clean(b, 32), i))
    db.log(u["username"], None, f"Gerätemodell angelegt: {name}" + (f" (Vorlage {tpl['name']})" if tpl else ""))
    return {"id": mid}


@app.patch("/api/admin/models/{mid}")
async def edit_model(mid: int, request: Request):
    current_user(request, admin=True)
    body = await request.json()
    if "name" in body:
        db.x("UPDATE models SET name=? WHERE id=?", (clean(body["name"]), mid))
    if "carrier" in body:
        db.x("UPDATE models SET carrier=? WHERE id=?", (max(20000, min(60000, int(body["carrier"]))), mid))
    return {"ok": True}


@app.delete("/api/admin/models/{mid}")
async def del_model(mid: int, request: Request):
    u = current_user(request, admin=True)
    m = db.one("SELECT name FROM models WHERE id=?", (mid,))
    db.x("DELETE FROM models WHERE id=?", (mid,))
    if m:
        db.log(u["username"], None, f"Gerätemodell gelöscht: {m['name']}")
    return {"ok": True}


@app.post("/api/admin/models/{mid}/buttons")
async def add_button(mid: int, request: Request):
    current_user(request, admin=True)
    body = await request.json()
    pos = (db.one("SELECT MAX(pos) AS p FROM buttons WHERE model_id=?", (mid,)) or {}).get("p") or 0
    return {"id": db.x("INSERT INTO buttons(model_id,name,pos) VALUES(?,?,?)", (mid, clean(body.get("name"), 32), pos + 1))}


@app.patch("/api/admin/buttons/{bid}")
async def edit_button(bid: int, request: Request):
    current_user(request, admin=True)
    body = await request.json()
    if "name" in body:
        db.x("UPDATE buttons SET name=? WHERE id=?", (clean(body["name"], 32), bid))
    if "move" in body:
        b = db.one("SELECT * FROM buttons WHERE id=?", (bid,))
        sib = db.q("SELECT id FROM buttons WHERE model_id=? ORDER BY pos, id", (b["model_id"],))
        ids = [s["id"] for s in sib]
        i = ids.index(bid)
        j = i + (1 if body["move"] > 0 else -1)
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            for p, x in enumerate(ids):
                db.x("UPDATE buttons SET pos=? WHERE id=?", (p, x))
    if body.get("forget"):
        db.x("UPDATE buttons SET code=NULL, learned_at=NULL, learned_by=NULL WHERE id=?", (bid,))
    return {"ok": True}


@app.post("/api/admin/buttons/{bid}/code")
async def set_code(bid: int, request: Request):
    """Code ohne Anlernen eintragen: NEC (Hex-Bytes), Pronto-Hex oder rohe Pulse."""
    u = current_user(request, admin=True)
    body = await request.json()
    b = db.one("SELECT b.id, b.name, b.model_id, m.carrier, m.name AS model FROM buttons b "
               "JOIN models m ON m.id=b.model_id WHERE b.id=?", (bid,))
    if not b:
        raise HTTPException(404, "Taste nicht gefunden")
    try:
        carrier, pulses = ircodes.convert(str(body.get("format", "")), str(body.get("value", "")))
    except ircodes.CodeError as e:
        raise HTTPException(400, str(e))
    note = ""
    if carrier and abs(carrier - b["carrier"]) > 1000:
        db.x("UPDATE models SET carrier=? WHERE id=?", (carrier, b["model_id"]))
        note = f" Trägerfrequenz des Modells auf {carrier} Hz gesetzt."
    db.x("UPDATE buttons SET code=?, learned_at=?, learned_by=? WHERE id=?",
         (",".join(map(str, pulses)), now(), u["username"] + " (eingegeben)", bid))
    db.log(u["username"], None, f"Code eingegeben: {b['model']} / {b['name']}")
    return {"ok": True, "pulses": len(pulses), "note": note}


@app.delete("/api/admin/buttons/{bid}")
async def del_button(bid: int, request: Request):
    current_user(request, admin=True)
    db.x("DELETE FROM buttons WHERE id=?", (bid,))
    return {"ok": True}


@app.post("/api/admin/rooms")
async def add_room(request: Request):
    u = current_user(request, admin=True)
    body = await request.json()
    name = clean(body.get("name"))
    slug = slugify(body.get("slug") or name)
    if db.one("SELECT id FROM rooms WHERE slug=?", (slug,)):
        raise HTTPException(409, "Raum mit dieser Adresse gibt es schon")
    rid = db.x("INSERT INTO rooms(slug,name) VALUES(?,?)", (slug, name))
    db.log(u["username"], name, "Raum angelegt")
    return {"id": rid, "slug": slug}


@app.patch("/api/admin/rooms/{rid}")
async def edit_room(rid: int, request: Request):
    current_user(request, admin=True)
    body = await request.json()
    if "name" in body:
        db.x("UPDATE rooms SET name=? WHERE id=?", (clean(body["name"]), rid))
    if "blaster" in body:
        bl = body["blaster"] or None
        if bl:  # ein Blaster gehört zu genau einem Raum
            db.x("UPDATE rooms SET blaster=NULL WHERE blaster=? AND id<>?", (bl, rid))
        db.x("UPDATE rooms SET blaster=? WHERE id=?", (bl, rid))
    if "models" in body:
        db.x("DELETE FROM room_models WHERE room_id=?", (rid,))
        for i, mid in enumerate(body["models"]):
            db.x("INSERT OR IGNORE INTO room_models(room_id,model_id,pos) VALUES(?,?,?)", (rid, int(mid), i))
    return {"ok": True}


@app.delete("/api/admin/rooms/{rid}")
async def del_room(rid: int, request: Request):
    current_user(request, admin=True)
    db.x("DELETE FROM rooms WHERE id=?", (rid,))
    return {"ok": True}


# ---------------------------------------------------------------- Blaster
OTA_TIMEOUT = 300


def blaster_list():
    out = []
    t = time.time()
    for b in db.q("SELECT * FROM blasters ORDER BY id"):
        if b["ota_state"] in ("gesendet", "läuft") and b["ota_started"] and t - b["ota_started"] > OTA_TIMEOUT:
            b["ota_state"] = "Zeitüberschreitung"
            db.x("UPDATE blasters SET ota_state=? WHERE id=?", (b["ota_state"], b["id"]))
        b.pop("ota_started", None)
        b["chip"] = chip_of(b)
        out.append(b)
    return out


def blaster_count():
    return (db.one("SELECT COUNT(*) AS n FROM blasters") or {}).get("n", 0)


PAIR_RE = re.compile(r"^IRB1:([a-z0-9-]{3,31}):([0-9.]{7,15}):([0-9a-f]{16})$")


@app.post("/api/admin/blasters/pair")
async def pair_blaster(request: Request):
    """QR-Code von der Einrichtungsseite des Blasters: Zugang anlegen und direkt auf den Blaster übertragen."""
    u = current_user(request, admin=True)
    code = str((await request.json()).get("code", "")).strip()
    m = PAIR_RE.match(code)
    if not m:
        raise HTTPException(400, "Das ist kein QR-Code eines IR-Blasters (Firmware 5 nötig)")
    name, ip, token = m.groups()
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        raise HTTPException(400, "Ungültige IP-Adresse im QR-Code")
    if not addr.is_private:
        raise HTTPException(400, "Der Blaster muss eine Adresse im lokalen Netz haben")
    if not valid_name(name):
        raise HTTPException(400, "Ungültiger Blaster-Name im QR-Code")
    known = db.one("SELECT id FROM blasters WHERE id=?", (name,))
    if not known and blaster_count() >= 50:
        raise HTTPException(409, "Maximal 50 Blaster")
    try:
        password = bridge.set_password(name) if known else bridge.create_blaster(name)
    except DynsecError as e:
        raise HTTPException(400, str(e))
    if not known:
        db.x("INSERT INTO blasters(id,online,created_at) VALUES(?,0,?)", (name, now()))
    db.log(u["username"], None, f"Blaster per QR-Code {'neu gekoppelt' if known else 'hinzugefügt'}: {name}")
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            r = await client.post(f"http://{addr}/api/pair", headers={"X-IR": "1"},
                                  params={"token": token, "broker": CFG["blaster_server"], "password": password})
        if r.status_code == 200 and r.json().get("ok"):
            return {"ok": True, "name": name}
        msg = (r.json() if r.headers.get("content-type", "").startswith("application/json") else {}).get("error") \
            or f"Antwort {r.status_code}"
        if r.status_code == 403 and "BOOT" in msg:
            msg = "Einrichtungsmodus abgelaufen – BOOT-Taste erneut drücken"
    except (httpx.HTTPError, ValueError) as e:
        log.info("Blaster %s (%s) nicht erreichbar: %s", name, addr, e)
        msg = "Blaster vom Server aus nicht erreichbar"
    # Zugang gilt trotzdem – dann von Hand eintragen
    return {"ok": False, "msg": msg, "name": name, "server": CFG["blaster_server"], "password": password}


@app.post("/api/admin/blasters/{name}/rename")
async def rename_blaster(name: str, request: Request):
    u = current_user(request, admin=True)
    new = str((await request.json()).get("name", "")).strip().lower()
    b = db.one("SELECT * FROM blasters WHERE id=?", (name,))
    if not b:
        raise HTTPException(404, "Blaster nicht gefunden")
    if new == name:
        return {"ok": True, "name": name}
    if not valid_name(new):
        raise HTTPException(400, "Ungültiger Name: nur a–z, 0–9 und Bindestrich, 3 bis 31 Zeichen, z. B. raum-204")
    if db.one("SELECT id FROM blasters WHERE id=?", (new,)):
        raise HTTPException(409, "Diesen Namen hat schon ein anderer Blaster")
    if not b["online"]:
        raise HTTPException(409, "Der Blaster muss online sein, damit er den neuen Namen bekommt")
    if not (b["fw"] or "").isdigit() or int(b["fw"]) < 5:
        raise HTTPException(409, "Umbenennen braucht Firmware 5 auf dem Blaster – zuerst aktualisieren")
    try:
        bridge.rename(name, new)
    except DynsecError as e:
        raise HTTPException(503, str(e))
    with db.lock:
        db.x("INSERT INTO blasters(id,online,last_seen,created_at,fw,ip,rssi) VALUES(?,0,?,?,?,?,?)",
             (new, b["last_seen"], b["created_at"], b["fw"], b["ip"], b["rssi"]))
        db.x("UPDATE rooms SET blaster=? WHERE blaster=?", (new, name))
        db.x("DELETE FROM blasters WHERE id=?", (name,))
    db.log(u["username"], None, f"Blaster umbenannt: {name} → {new}")
    return {"ok": True, "name": new}


# ---------------------------------------------------------------- Firmware-Updates
CHIPS = {"esp32c6": "Beetle ESP32-C6", "esp8266": "IR-Blaster-Platine (ESP8266)"}


def chip_of(b):
    """Chip eines Blasters. Firmware 5 meldete den Chip noch nicht – das waren nur Beetles (ESP32-C6)."""
    return b.get("chip") or ("esp32c6" if b.get("fw") else None)


def firmware_info(data: bytes):
    """Prüft, ob die Datei eine IR-Blaster-Firmware ist, und liest Version und Chip."""
    if len(data) < 100_000 or data[0] != 0xE9:
        raise HTTPException(400, "Keine Firmware-Datei. Bitte die Update-Datei (…ota.bin) wählen.")
    m = re.search(rb"IRBFW:(\d{1,4}(?:\.\d{1,4}){0,2}):(esp32c6|esp8266);", data)
    if not m:
        raise HTTPException(400, "Das ist keine IR-Blaster-Firmware (Version 5 oder neuer nötig)")
    version, chip = m.group(1).decode(), m.group(2).decode()
    if chip == "esp32c6":
        if struct.unpack("<H", data[12:14])[0] != 0x0D:
            raise HTTPException(400, "Diese Firmware ist nicht für den ESP32-C6")
        if struct.unpack("<I", data[32:36])[0] != 0xABCD5432:
            raise HTTPException(400, "Das ist eine Datei für USB (factory.bin). Für Updates „firmware.ota.bin“ wählen.")
    return version, chip


@app.post("/api/admin/firmware")
async def upload_firmware(request: Request):
    u = current_user(request, admin=True)
    data = await request.body()
    if len(data) > 4_000_000:
        raise HTTPException(413, "Datei zu groß")
    version, chip = firmware_info(data)
    token = secrets.token_urlsafe(16)
    md5 = hashlib.md5(data).hexdigest()  # noqa: S324 – Prüfsumme, die ESPHome beim Update verlangt
    old = db.one("SELECT token FROM firmwares WHERE chip=?", (chip,))
    tmp = FW_DIR / (token + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(FW_DIR / (token + ".bin"))
    db.x("INSERT INTO firmwares(chip,version,md5,size,token,uploaded_at,uploaded_by) VALUES(?,?,?,?,?,?,?) "
         "ON CONFLICT(chip) DO UPDATE SET version=excluded.version, md5=excluded.md5, size=excluded.size, "
         "token=excluded.token, uploaded_at=excluded.uploaded_at, uploaded_by=excluded.uploaded_by",
         (chip, version, md5, len(data), token, now(), u["username"]))
    if old:
        (FW_DIR / (old["token"] + ".bin")).unlink(missing_ok=True)
    db.log(u["username"], None, f"Firmware {version} für {CHIPS[chip]} hochgeladen ({len(data) // 1024} KB)")
    return {"version": version, "chip": chip, "chip_name": CHIPS[chip], "md5": md5, "size": len(data)}


@app.get("/fw/{token}.bin")
async def download_firmware(token: str):
    # Ohne Anmeldung (der Blaster kann sich nicht anmelden); die Adresse ist zufällig und wechselt bei jedem Upload
    for fw in db.q("SELECT token FROM firmwares"):
        if hmac.compare_digest(token.encode(), fw["token"].encode()):
            return FileResponse(FW_DIR / (fw["token"] + ".bin"), media_type="application/octet-stream")
    raise HTTPException(404)


def start_update(name):
    b = db.one("SELECT * FROM blasters WHERE id=?", (name,))
    if not b:
        raise HTTPException(404, "Blaster nicht gefunden")
    if not b["online"]:
        raise HTTPException(409, f"{name} ist offline")
    if not (b["fw"] or "").isdigit():
        raise HTTPException(409, f"{name} hat Firmware 4 oder älter – einmal von Hand über seine Seite aktualisieren")
    chip = chip_of(b)
    fw = db.one("SELECT * FROM firmwares WHERE chip=?", (chip,))
    if not fw:
        raise HTTPException(409, f"Keine Firmware für {CHIPS.get(chip, chip)} hochgeladen")
    if not bridge.ota(name, fw["md5"], f"{CFG['firmware_base']}/fw/{fw['token']}.bin"):
        raise HTTPException(503, "Server ist nicht mit MQTT verbunden")
    db.x("UPDATE blasters SET ota_state='gesendet', ota_target=?, ota_started=? WHERE id=?",
         (fw["version"], time.time(), name))
    return fw["version"]


@app.post("/api/admin/blasters/{name}/update")
async def update_blaster(name: str, request: Request):
    u = current_user(request, admin=True)
    version = start_update(name)
    db.log(u["username"], None, f"Firmware-Update {version} gestartet: {name}")
    return {"ok": True}


@app.post("/api/admin/firmware/update-all")
async def update_all(request: Request):
    u = current_user(request, admin=True)
    latest = {f["chip"]: f["version"] for f in db.q("SELECT chip, version FROM firmwares")}
    if not latest:
        raise HTTPException(409, "Zuerst eine Firmware-Datei hochladen")
    started, skipped = [], []
    for b in db.q("SELECT * FROM blasters ORDER BY id"):
        chip = chip_of(b)
        if chip not in latest or b["fw"] == latest[chip]:
            continue
        try:
            start_update(b["id"])
            started.append(b["id"])
        except HTTPException as e:
            skipped.append({"name": b["id"], "why": e.detail})
    if started:
        db.log(u["username"], None, f"Firmware-Update gestartet für {len(started)} Blaster")
    return {"started": started, "skipped": skipped}


# ---------------------------------------------------------------- Blaster koppeln (von Hand)
@app.post("/api/admin/blasters")
async def add_blaster(request: Request):
    u = current_user(request, admin=True)
    name = str((await request.json()).get("name", "")).strip().lower()
    if db.one("SELECT id FROM blasters WHERE id=?", (name,)):
        raise HTTPException(409, "Dieser Blaster ist schon angelegt. Bei Bedarf ein neues Passwort erzeugen.")
    if blaster_count() >= 50:
        raise HTTPException(409, "Maximal 50 Blaster")
    try:
        password = bridge.create_blaster(name)
    except DynsecError as e:
        raise HTTPException(400, str(e))
    db.x("INSERT INTO blasters(id,online,created_at) VALUES(?,0,?)", (name, now()))
    db.log(u["username"], None, f"Blaster angelegt: {name}")
    return {"name": name, "server": CFG["blaster_server"], "password": password}


@app.post("/api/admin/blasters/{name}/password")
async def blaster_password(name: str, request: Request):
    u = current_user(request, admin=True)
    if not db.one("SELECT id FROM blasters WHERE id=?", (name,)):
        raise HTTPException(404, "Blaster nicht gefunden")
    try:
        password = bridge.set_password(name)
    except DynsecError as e:
        raise HTTPException(400, str(e))
    db.x("UPDATE blasters SET online=0 WHERE id=?", (name,))
    db.log(u["username"], None, f"Blaster-Passwort erneuert: {name}")
    return {"name": name, "server": CFG["blaster_server"], "password": password}


@app.delete("/api/admin/blasters/{name}")
async def del_blaster(name: str, request: Request):
    u = current_user(request, admin=True)
    try:
        bridge.delete_blaster(name)
    except DynsecError as e:
        raise HTTPException(503, str(e))
    bridge.clear_retained(name)
    db.x("UPDATE rooms SET blaster=NULL WHERE blaster=?", (name,))
    db.x("DELETE FROM blasters WHERE id=?", (name,))
    db.log(u["username"], None, f"Blaster entfernt: {name}")
    return {"ok": True}


# ---------------------------------------------------------------- Nutzer
@app.get("/api/admin/users")
async def users(request: Request):
    current_user(request, admin=True)
    return db.q("SELECT username, name, admin, first_login, last_login FROM users ORDER BY admin DESC, name COLLATE NOCASE")


@app.patch("/api/admin/users/{username}")
async def edit_user(username: str, request: Request):
    u = current_user(request, admin=True)
    body = await request.json()
    target = db.one("SELECT * FROM users WHERE username=?", (username,))
    if not target:
        raise HTTPException(404, "Nutzer nicht gefunden")
    make_admin = bool(body.get("admin"))
    if not make_admin and target["admin"]:
        n = db.one("SELECT COUNT(*) AS n FROM users WHERE admin=1")["n"]
        if n <= 1:
            raise HTTPException(409, "Der letzte Admin kann nicht entfernt werden")
    db.x("UPDATE users SET admin=? WHERE username=?", (1 if make_admin else 0, username))
    db.log(u["username"], None, f"{username} ist {'jetzt Admin' if make_admin else 'kein Admin mehr'}")
    return {"ok": True}


@app.post("/api/admin/learn")
async def learn(request: Request):
    u = current_user(request, admin=True)
    body = await request.json()
    blaster, button = body.get("blaster"), int(body.get("button", 0))
    if not db.one("SELECT id FROM buttons WHERE id=?", (button,)):
        raise HTTPException(404, "Taste nicht gefunden")
    if not online_map().get(blaster or "", False):
        raise HTTPException(503, "Dieser Blaster ist offline")
    bridge.start_learn(blaster, button, u["username"])
    return bridge.learn_status()


@app.get("/api/admin/learn")
async def learn_status(request: Request):
    current_user(request, admin=True)
    return bridge.learn_status()


@app.post("/api/admin/learn/cancel")
async def learn_cancel(request: Request):
    current_user(request, admin=True)
    bridge.cancel_learn()
    return {"ok": True}


@app.post("/api/admin/test")
async def test_send(request: Request):
    current_user(request, admin=True)
    body = await request.json()
    b = db.one("SELECT b.code, m.carrier FROM buttons b JOIN models m ON m.id=b.model_id WHERE b.id=?",
               (int(body.get("button", 0)),))
    if not b or not b["code"]:
        raise HTTPException(409, "Taste ist nicht angelernt")
    if not online_map().get(body.get("blaster") or "", False):
        raise HTTPException(503, "Dieser Blaster ist offline")
    bridge.send(body["blaster"], b["carrier"], b["code"])
    return {"ok": True}


@app.get("/api/admin/log")
async def get_log(request: Request):
    current_user(request, admin=True)
    return db.q("SELECT * FROM log ORDER BY id DESC LIMIT 200")


@app.get("/api/admin/export")
async def export(request: Request):
    current_user(request, admin=True)
    models = []
    for m in db.q("SELECT * FROM models ORDER BY name"):
        models.append({"name": m["name"], "carrier": m["carrier"],
                       "buttons": [{"name": b["name"], "code": b["code"]}
                                   for b in db.q("SELECT * FROM buttons WHERE model_id=? ORDER BY pos, id", (m["id"],))]})
    data = json.dumps({"format": "irhub-models-1", "models": models}, ensure_ascii=False, indent=1)
    return JSONResponse(json.loads(data), headers={"Content-Disposition": "attachment; filename=irhub-geraete.json"})


@app.post("/api/admin/import")
async def import_models(request: Request):
    u = current_user(request, admin=True)
    data = await request.json()
    if data.get("format") != "irhub-models-1":
        raise HTTPException(400, "Unbekanntes Dateiformat")
    added = 0
    for m in data.get("models", []):
        name = clean(m.get("name"))
        if db.one("SELECT id FROM models WHERE name=?", (name,)):
            name = clean(name + " (Import)")
            if db.one("SELECT id FROM models WHERE name=?", (name,)):
                continue
        mid = db.x("INSERT INTO models(name,carrier) VALUES(?,?)", (name, int(m.get("carrier") or 38000)))
        for i, b in enumerate(m.get("buttons", [])):
            code = b.get("code")
            if code and not re.fullmatch(r"-?\d+(,-?\d+)*", code):
                code = None
            db.x("INSERT INTO buttons(model_id,name,pos,code) VALUES(?,?,?,?)", (mid, clean(b.get("name"), 32), i, code))
        added += 1
    db.log(u["username"], None, f"{added} Gerätemodelle importiert")
    return {"added": added}
