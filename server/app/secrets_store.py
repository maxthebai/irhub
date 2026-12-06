"""Automatisch erzeugte Geheimnisse: Sitzungsschlüssel, MQTT-Zugang des Servers, Einrichtungscode.

Nichts davon muss von Hand in eine Datei geschrieben werden. Alles liegt in /data (Volume)."""
import base64
import hashlib
import json
import os
import secrets
from pathlib import Path


def _write_private(path: Path, data: str):
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, path)


def load_or_create(data_dir: Path) -> dict:
    path = data_dir / "secrets.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    s = {"session_secret": secrets.token_hex(32), "mqtt_password": secrets.token_urlsafe(24)}
    _write_private(path, json.dumps(s))
    return s


def dynsec_hash(password: str) -> dict:
    """Passwort-Format der Mosquitto Dynamic-Security-Datei (PBKDF2-HMAC-SHA512, 12 Byte Salt, 101 Runden)."""
    salt = os.urandom(12)
    h = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 101)
    return {"password": base64.b64encode(h).decode(), "salt": base64.b64encode(salt).decode(), "iterations": 101}


SERVER_ROLE_ACLS = [
    # Verwaltung der Blaster-Zugänge
    ("publishClientSend", "$CONTROL/dynamic-security/#"),
    ("publishClientReceive", "$CONTROL/dynamic-security/#"),
    ("subscribePattern", "$CONTROL/dynamic-security/#"),
    # Status und angelernte Codes aller Blaster lesen
    ("subscribePattern", "+/status"),
    ("subscribePattern", "+/learned"),
    ("publishClientReceive", "+/status"),
    ("publishClientReceive", "+/learned"),
    ("subscribePattern", "+/info"),
    ("publishClientReceive", "+/info"),
    # Befehle an Blaster
    ("publishClientSend", "+/send"),
    ("publishClientSend", "+/learn"),
    ("publishClientSend", "+/ota"),
    ("publishClientSend", "+/rename"),
    # alte, festgehaltene Meldungen umbenannter/entfernter Blaster löschen
    ("publishClientSend", "+/status"),
    ("publishClientSend", "+/info"),
]


def ensure_dynsec_file(path: Path, mqtt_user: str, mqtt_password: str):
    """Legt die Zugangsdatei für Mosquitto an, falls es sie noch nicht gibt (erster Start)."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "clients": [{"username": mqtt_user, "textName": "IR-Hub Server", "roles": [{"rolename": "irhub"}],
                     **dynsec_hash(mqtt_password)}],
        "roles": [{"rolename": "irhub",
                   "acls": [{"acltype": t, "topic": topic, "priority": 0, "allow": True} for t, topic in SERVER_ROLE_ACLS]}],
        "groups": [],
        "defaultACLAccess": {"publishClientSend": False, "publishClientReceive": True,
                             "subscribe": False, "unsubscribe": True},
    }
    _write_private(path, json.dumps(doc, indent=1))
    return True


def setup_code(data_dir: Path, create: bool) -> str | None:
    """Einmaliger Code, mit dem sich die erste Person zum Admin macht. Steht im Container-Log."""
    path = data_dir / "setup-code.txt"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    if not create:
        return None
    code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
    _write_private(path, code)
    return code


def clear_setup_code(data_dir: Path):
    try:
        (data_dir / "setup-code.txt").unlink()
    except FileNotFoundError:
        pass
