"""MQTT-Anbindung.

Blaster (z. B. irb-1a2b3c) melden sich als <id>/status, schicken angelernte Codes an <id>/learned
und empfangen Befehle auf <id>/send ("<träger>;<pulse>") und <id>/learn ("<sekunden>").
Ab Firmware 5 zusätzlich: <id>/info (Version, IP, Signal), <id>/ota ("<md5>;<url>") und
<id>/rename ("<neuer-name>;<neues-passwort>").

Zugänge werden über Mosquittos Dynamic-Security-Plugin verwaltet: jeder Blaster hat ein eigenes,
zufälliges Passwort und darf nur seine eigenen Topics benutzen."""
import json
import logging
import os
import re
import secrets
import socket
import threading
import time

import paho.mqtt.client as mqtt

from .db import now

log = logging.getLogger("irhub.mqtt")
CONTROL = "$CONTROL/dynamic-security/v1"
# Gerätename = Hostname im Netzwerk: a-z, 0-9, Bindestrich, 3–31 Zeichen
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,29}[a-z0-9]$")


def valid_name(name):
    return bool(NAME_RE.match(name or "")) and not name.startswith("irhub")


def blaster_acls(name):
    return [{"acltype": "publishClientSend", "topic": f"{name}/{t}", "priority": 0, "allow": True}
            for t in ("status", "learned", "info")] + \
           [{"acltype": "subscribePattern", "topic": f"{name}/{t}", "priority": 0, "allow": True}
            for t in ("send", "learn", "ota", "rename")]


class DynsecError(Exception):
    pass


class Bridge:
    def __init__(self, db, host, port, user, password, prefix):
        self.db = db
        self.prefix = prefix
        self.learn = None          # {"blaster","button","deadline","user"}
        self.learn_result = None   # {"button","ok","msg"}
        self.lock = threading.Lock()
        self.connected = False
        self._pending = {}         # correlationData -> [Event, response]
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=f"irhub-{socket.gethostname()}-{os.getpid()}")
        self.client.username_pw_set(user, password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(1, 30)
        self.host, self.port = host, port

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def stop(self):
        self.client.loop_stop()

    # ------------------------------------------------------------ Callbacks
    def _on_connect(self, client, userdata, flags, reason, props):
        self.connected = not reason.is_failure
        if self.connected:
            log.info("MQTT verbunden")
            client.subscribe("+/status", qos=1)
            client.subscribe("+/learned", qos=1)
            client.subscribe(CONTROL + "/response", qos=1)
            # Rechte älterer Installationen ergänzen, erst danach +/info abonnieren (ein verbotenes Abo trennt die
            # Verbindung). Nicht im Callback warten – die Antworten kommen im selben Thread an.
            threading.Thread(target=self._after_connect, daemon=True).start()
        else:
            log.error("MQTT-Verbindung abgelehnt: %s", reason)

    def _on_disconnect(self, client, userdata, flags, reason, props):
        self.connected = False
        log.warning("MQTT getrennt: %s", reason)

    def _on_message(self, client, userdata, msg):
        if msg.topic == CONTROL + "/response":
            self._control_response(msg.payload)
            return
        try:
            blaster, kind = msg.topic.rsplit("/", 1)
        except ValueError:
            return
        if blaster.startswith("$"):
            return
        payload = msg.payload.decode("utf-8", "replace").strip()
        if kind == "status":
            # Nur bekannte (vom Admin angelegte) Blaster; andere kommen über Mosquitto gar nicht rein
            self.db.x("UPDATE blasters SET online=?, last_seen=? WHERE id=?",
                      (1 if payload == "online" else 0, now(), blaster))
        elif kind == "learned":
            self._learned(blaster, payload)
        elif kind == "info" and len(payload) < 600:
            self._info(blaster, payload)

    def _info(self, blaster, payload):
        try:
            d = json.loads(payload) if payload else {}
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        fw = str(d.get("fw", ""))[:12]
        ip = str(d.get("ip", ""))[:45]
        rssi = d.get("rssi") if isinstance(d.get("rssi"), int) else None
        ota = str(d.get("ota", ""))[:20]
        chip = d.get("chip") if d.get("chip") in ("esp32c6", "esp8266") else ("esp32c6" if fw else None)
        row = self.db.one("SELECT ota_state, ota_target FROM blasters WHERE id=?", (blaster,))
        if not row:
            return
        state = row["ota_state"]
        if state == "gesendet" or state == "läuft":
            if ota == "läuft":
                state = "läuft"
            elif ota == "Fehler":
                state = "Fehler"
            elif fw and fw == row["ota_target"]:
                state = "fertig"
        self.db.x("UPDATE blasters SET fw=?, ip=?, rssi=?, ota_state=?, chip=COALESCE(?, chip) WHERE id=?",
                  (fw or None, ip or None, rssi, state, chip, blaster))

    def _learned(self, blaster, payload):
        with self.lock:
            lr = self.learn
            if not lr or lr["blaster"] != blaster or time.time() > lr["deadline"]:
                return
            self.learn = None
        try:
            carrier, pulses = payload.split(";", 1)
            vals = [int(v) for v in pulses.split(",") if v.strip()]
        except ValueError:
            self.learn_result = {"button": lr["button"], "ok": False, "msg": "Ungültiger Code vom Blaster"}
            return
        if len(vals) < 8 or len(vals) > 1000 or any(abs(v) > 100000 for v in vals):
            self.learn_result = {"button": lr["button"], "ok": False, "msg": "Signal unbrauchbar, bitte noch einmal"}
            return
        code = ",".join(str(v) for v in vals)
        self.db.x("UPDATE buttons SET code=?, learned_at=?, learned_by=? WHERE id=?",
                  (code, now(), lr["user"], lr["button"]))
        b = self.db.one("SELECT b.name, m.name AS model FROM buttons b JOIN models m ON m.id=b.model_id WHERE b.id=?",
                        (lr["button"],))
        if not b:
            return
        self.db.log(lr["user"], None, f"angelernt: {b['model']} / {b['name']} über {blaster} ({len(vals)} Pulse)")
        self.learn_result = {"button": lr["button"], "ok": True, "msg": f"„{b['name']}“ angelernt ({len(vals)} Pulse)"}

    # ------------------------------------------------------------ Dynamic Security
    def _control_response(self, payload):
        try:
            data = json.loads(payload)
        except ValueError:
            return
        for r in data.get("responses", []):
            entry = self._pending.get(r.get("correlationData"))
            if entry:
                entry[1] = r
                entry[0].set()

    def _control(self, commands, timeout=5.0):
        """Schickt Befehle an Mosquitto und wartet auf alle Antworten."""
        if not self.connected:
            raise DynsecError("Keine Verbindung zum MQTT-Broker")
        waits = []
        for c in commands:
            cid = secrets.token_hex(8)
            c["correlationData"] = cid
            entry = [threading.Event(), None]
            self._pending[cid] = entry
            waits.append((c["command"], cid, entry))
        self.client.publish(CONTROL, json.dumps({"commands": commands}), qos=1)
        results = []
        try:
            for cmd, cid, (ev, _) in waits:
                if not ev.wait(timeout):
                    raise DynsecError(f"Mosquitto antwortet nicht ({cmd})")
                results.append(self._pending[cid][1])
        finally:
            for _, cid, _ in waits:
                self._pending.pop(cid, None)
        return results

    def _after_connect(self):
        self._upgrade_acls()
        self.client.subscribe("+/info", qos=1)

    def _upgrade_acls(self):
        """Fehlende Rechte nachtragen (z. B. nach Update von Version 4). Doppelte Einträge lehnt Mosquitto ab – egal.
        Kommt wirklich etwas dazu, trennt Mosquitto die betroffenen Clients einmal; sie verbinden sich sofort neu."""
        from .secrets_store import SERVER_ROLE_ACLS
        try:
            cmds = [{"command": "addRoleACL", "rolename": "irhub", "acltype": t, "topic": topic, "priority": 0,
                     "allow": True} for t, topic in SERVER_ROLE_ACLS]
            for b in self.db.q("SELECT id FROM blasters"):
                cmds += [{"command": "addRoleACL", "rolename": "blaster-" + b["id"], **a} for a in blaster_acls(b["id"])]
            self._control(cmds, timeout=8)
        except DynsecError as e:
            log.warning("Rechte konnten nicht geprüft werden: %s", e)

    def create_blaster(self, name):
        if not valid_name(name):
            raise DynsecError("Ungültiger Name: nur a–z, 0–9 und Bindestrich, 3 bis 31 Zeichen, z. B. raum-204")
        password = secrets.token_urlsafe(18)
        role = "blaster-" + name
        acls = blaster_acls(name)
        res = self._control([
            {"command": "createRole", "rolename": role, "acls": acls},
            {"command": "createClient", "username": name, "password": password, "clientid": name,
             "textname": "IR-Blaster", "roles": [{"rolename": role}]},
        ])
        for r in res:
            if r.get("error") and "already exists" not in r["error"]:
                raise DynsecError("Mosquitto: " + r["error"])
        if any(r.get("error") for r in res):  # gab es schon -> Passwort neu setzen
            self.set_password(name, password)
        return password

    def set_password(self, name, password=None):
        password = password or secrets.token_urlsafe(18)
        res = self._control([{"command": "setClientPassword", "username": name, "password": password},
                             {"command": "disableClient", "username": name},
                             {"command": "enableClient", "username": name}])  # trennt alte Verbindung
        if res[0].get("error"):
            raise DynsecError("Mosquitto: " + res[0]["error"])
        return password

    def delete_blaster(self, name):
        self._control([{"command": "deleteClient", "username": name},
                       {"command": "deleteRole", "rolename": "blaster-" + name}])

    def clear_retained(self, name):
        for t in ("status", "info"):
            self.client.publish(f"{name}/{t}", b"", qos=1, retain=True)

    def rename(self, old, new):
        """Neuen Zugang anlegen, Blaster umbenennen lassen, alten Zugang kurz danach löschen."""
        password = self.create_blaster(new)
        info = self.client.publish(f"{old}/rename", f"{new};{password}", qos=1)
        try:
            info.wait_for_publish(5)
        except (RuntimeError, ValueError):
            pass
        if not info.is_published():
            self.delete_blaster(new)
            raise DynsecError("Der Blaster hat den Befehl nicht bekommen")

        def later():
            try:
                self.delete_blaster(old)
            except DynsecError as e:
                log.warning("Alter Zugang %s nicht gelöscht: %s", old, e)
            self.clear_retained(old)
        threading.Timer(20, later).start()

    def ota(self, name, md5, url):
        info = self.client.publish(f"{name}/ota", f"{md5};{url}", qos=1)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    # ------------------------------------------------------------ Aktionen
    def send(self, blaster, carrier, code):
        info = self.client.publish(f"{blaster}/send", f"{carrier};{code}", qos=0)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def start_learn(self, blaster, button, user, seconds=25):
        with self.lock:
            self.learn = {"blaster": blaster, "button": button, "deadline": time.time() + seconds, "user": user}
            self.learn_result = None
        self.client.publish(f"{blaster}/learn", str(seconds), qos=1)

    def cancel_learn(self):
        with self.lock:
            lr, self.learn = self.learn, None
        if lr:
            self.client.publish(f"{lr['blaster']}/learn", "0", qos=1)

    def learn_status(self):
        with self.lock:
            lr = self.learn
            if lr and time.time() > lr["deadline"]:
                self.learn = None
                self.learn_result = {"button": lr["button"], "ok": False, "msg": "Kein Signal empfangen"}
                lr = None
        return {"active": bool(lr), "button": lr["button"] if lr else None,
                "blaster": lr["blaster"] if lr else None, "result": self.learn_result}
