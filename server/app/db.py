"""SQLite-Datenbank für IR-Hub: Gerätemodelle, Tasten mit Codes, Räume, Blaster, Protokoll."""
import sqlite3
import threading
import time

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS models (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  carrier INTEGER NOT NULL DEFAULT 38000
);
CREATE TABLE IF NOT EXISTS buttons (
  id INTEGER PRIMARY KEY,
  model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  pos INTEGER NOT NULL DEFAULT 0,
  code TEXT,                      -- Rohcode: "9000,-4500,560,..." (µs, + an, - aus)
  learned_at TEXT,
  learned_by TEXT
);
CREATE TABLE IF NOT EXISTS rooms (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  blaster TEXT
);
CREATE TABLE IF NOT EXISTS room_models (
  room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
  model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (room_id, model_id)
);
CREATE TABLE IF NOT EXISTS blasters (
  id TEXT PRIMARY KEY,            -- Gerätename = MQTT-Benutzer = Client-ID, z. B. irb-1a2b3c
  online INTEGER NOT NULL DEFAULT 0,
  last_seen TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS firmware (
  id INTEGER PRIMARY KEY CHECK (id = 1),   -- immer nur die aktuelle Datei
  version TEXT NOT NULL,
  md5 TEXT NOT NULL,
  size INTEGER NOT NULL,
  token TEXT NOT NULL,                     -- zufälliger Teil der Download-Adresse
  uploaded_at TEXT,
  uploaded_by TEXT
);
-- aktuelle Firmware je Chip-Typ (ab Version 5.1: Beetle ESP32-C6 und eigene Platine mit ESP8266)
CREATE TABLE IF NOT EXISTS firmwares (
  chip TEXT PRIMARY KEY,                   -- esp32c6 | esp8266
  version TEXT NOT NULL,
  md5 TEXT NOT NULL,
  size INTEGER NOT NULL,
  token TEXT NOT NULL,
  uploaded_at TEXT,
  uploaded_by TEXT
);
CREATE TABLE IF NOT EXISTS users (
  username TEXT PRIMARY KEY,
  name TEXT,
  admin INTEGER NOT NULL DEFAULT 0,
  first_login TEXT,
  last_login TEXT
);
CREATE TABLE IF NOT EXISTS log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  user TEXT,
  room TEXT,
  action TEXT NOT NULL
);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class DB:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.executescript(SCHEMA)
            # Spalten, die in Version 5 dazukamen
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(blasters)")}
            for col, typ in (("fw", "TEXT"), ("ip", "TEXT"), ("rssi", "INTEGER"), ("ota_state", "TEXT"),
                             ("ota_target", "TEXT"), ("ota_started", "REAL"), ("chip", "TEXT")):
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE blasters ADD COLUMN {col} {typ}")
            # Firmware aus Version 5 (nur ESP32-C6) übernehmen
            self.conn.execute("INSERT OR IGNORE INTO firmwares(chip,version,md5,size,token,uploaded_at,uploaded_by) "
                              "SELECT 'esp32c6',version,md5,size,token,uploaded_at,uploaded_by FROM firmware")
            self.conn.execute("DELETE FROM firmware")
            self.conn.commit()

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute("PRAGMA foreign_keys = ON")
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    def log(self, user, room, action):
        self.x("INSERT INTO log(ts,user,room,action) VALUES(?,?,?,?)", (now(), user, room, action))
        # Protokoll klein halten
        self.x("DELETE FROM log WHERE id NOT IN (SELECT id FROM log ORDER BY id DESC LIMIT 2000)")

    # ------------------------------------------------------------ Lesen
    def model_tree(self, model_ids=None):
        models = self.q("SELECT * FROM models ORDER BY name COLLATE NOCASE")
        if model_ids is not None:
            order = {m: i for i, m in enumerate(model_ids)}
            models = sorted([m for m in models if m["id"] in order], key=lambda m: order[m["id"]])
        for m in models:
            m["buttons"] = [
                {"id": b["id"], "name": b["name"], "learned": bool(b["code"]),
                 "pulses": len(b["code"].split(",")) if b["code"] else 0,
                 "learned_at": b["learned_at"], "learned_by": b["learned_by"]}
                for b in self.q("SELECT * FROM buttons WHERE model_id=? ORDER BY pos, id", (m["id"],))
            ]
        return models

    def room_model_ids(self, room_id):
        return [r["model_id"] for r in self.q("SELECT model_id FROM room_models WHERE room_id=? ORDER BY pos", (room_id,))]
