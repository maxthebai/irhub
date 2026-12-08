# IR-Hub – zentrale IR-Fernbedienungen für alle Räume (Pilot)

Ein kleiner Server mit Datenbank, Raum-Dashboards und IServ-Anmeldung. Die IR-Blaster
(eigene Platine mit ESP8266 oder Beetle ESP32-C6, Firmware ab Version 5) verbinden sich über das RBG-Mobil-WLAN per MQTT.

```
Lehrkraft (Handy/Tablet) ──HTTPS──► IR-Hub (Docker)  ◄──MQTT 1883──  Blaster irb-xxxxxx (je Raum)
                                    ├─ Web + API (Port 8080, hinter Reverse-Proxy)
                                    ├─ SQLite: Gerätemodelle, Codes, Räume, Nutzer, Protokoll
                                    └─ Mosquitto (Zugänge verwaltet der IR-Hub)
```

## Sicherheitskonzept in Kürze

* **Anmeldung nur über IServ.** Wer rein darf, legt der SSO-Client in IServ fest (nur Gruppe Lehrer).
* **Admins** werden im IR-Hub verwaltet. Den ersten Admin legt ihr beim ersten Start mit einem Einrichtungscode
  aus dem Container-Log fest, danach ernennen Admins weitere Admins unter **Verwaltung → Nutzer**.
* **Keine Passwörter in Dateien von Hand.** Sitzungsschlüssel, Server-Zugang zu Mosquitto und Einrichtungscode
  erzeugt der IR-Hub beim ersten Start selbst (Ordner `data/`, nur für den Container lesbar).
* **Jeder Blaster hat ein eigenes, zufälliges Passwort** und darf nur seine eigenen Topics nutzen.
  Ein Blaster kann andere Blaster weder steuern noch mitlesen. Passwort erneuern oder Blaster entfernen
  sperrt den alten Zugang sofort.
* **Am Blaster gibt es kein festes Passwort und keinen Hotspot.** Einrichtungsseite, lokale Tests und Firmware-Updates
  sind gesperrt, bis jemand am Gerät die **BOOT-Taste** drückt (dann 10 Minuten offen, LED blinkt).

## Schnellinstallation

Auf dem Server (Debian/Ubuntu) als root – der Installer fragt alles ab und startet den IR-Hub:

```bash
curl -fsSL https://raw.githubusercontent.com/maxthebai/irhub/main/install.sh | sudo bash
```

Die folgenden Abschnitte beschreiben dasselbe von Hand.

## 1. Container auf Proxmox

Empfehlung: Debian-12-LXC (unprivilegiert, 1 CPU, 512 MB RAM, 4 GB Disk) mit aktiviertem
„Nesting“ (Optionen → Features → nesting=1), feste IP im Schulnetz.

```bash
apt update && apt install -y docker.io docker-compose-plugin
# Projektordner hierher kopieren, z. B. nach /opt/irhub
cd /opt/irhub
cp .env.example .env
mkdir -p data mosquitto-data && chown 1000:1000 data mosquitto-data
```

## 2. IServ-Anmeldung einrichten

In der IServ-Verwaltung einen Single-Sign-On-Client (OAuth/OpenID Connect) anlegen – wie für Mastodon:

* Weiterleitungs-URI: `https://<server>/auth/callback`
* Scopes: `openid profile email`
* Zugriff auf die Gruppe **Lehrer** beschränken
* Client-ID, Secret und die OpenID-Konfigurations-Adresse (endet auf `/.well-known/openid-configuration`)
  in `.env` eintragen

## 3. Starten

```bash
nano .env                                  # BASE_URL, OIDC_*, BLASTER_SERVER
docker compose up -d --build
docker compose logs irhub | grep -A1 ERSTEINRICHTUNG    # Einrichtungscode
```

Davor einen Reverse-Proxy mit HTTPS setzen (z. B. Nginx Proxy Manager oder Caddy) auf Port 8080.
`BASE_URL` muss genau die Adresse sein, die Lehrkräfte aufrufen.

Dann im Browser anmelden (IServ), den Einrichtungscode eingeben – du bist der erste Admin.

**Port 1883** muss aus dem RBG-Mobil-WLAN zum Server erreichbar sein (TCP). `BLASTER_SERVER` ist die Adresse,
unter der die Blaster den Server dort erreichen.

## 4. Blaster einrichten (pro Raum)

1. Per USB über web.esphome.io flashen – dieselbe Datei für alle Räume: `firmware/bin/ir-blaster-esp8266-v7.bin`
   (eigene Platine) bzw. `firmware/bin/ir-beetle-v7.factory.bin` (Beetle).
   Direkt danach fragt die Seite nach dem WLAN: RBG-Mobil-WLAN eintragen.
2. **BOOT-Taste am Blaster kurz drücken** (LED blinkt) und seine Seite öffnen (`http://irb-xxxxxx.local` oder IP).
   Unter **„Zentraler Server“** zeigt er einen QR-Code.
3. Im IR-Hub: **Verwaltung → Blaster → QR-Code scannen** und den Code fotografieren. Der IR-Hub legt den Zugang an und
   überträgt ihn direkt auf den Blaster. Er startet neu und erscheint als „online“. Unter **Räume** zuordnen.
   * Live-Kamera geht nur über HTTPS; ohne HTTPS (z. B. zuhause) mit **Foto aufnehmen**.
   * Erreicht der Server den Blaster nicht direkt, zeigt der IR-Hub Server und Passwort zum Eintragen von Hand.

**Umbenennen:** Verwaltung → Blaster → **Umbenennen** (z. B. `raum-204`). Der Blaster bekommt einen neuen Zugang,
startet neu und heißt dann auch im Netzwerk so (`http://raum-204.local`, Hostname im WLAN). Raum-Zuordnung bleibt.

Bereits laufende Beetles (Version 2–4) einmal über ihre Seite unten bei „Firmware-Update“ mit
`ir-beetle-v7.ota.bin` aktualisieren (bei Version 4 vorher BOOT drücken). WLAN, angelernte Tasten und Kopplung bleiben erhalten.

## Firmware-Updates aus der Verwaltung

**Verwaltung → Blaster → Firmware-Updates:** Update-Datei hochladen (`ir-blaster-esp8266-v7.bin` bzw.
`ir-beetle-v7.ota.bin`). Der IR-Hub prüft, ob es wirklich eine IR-Blaster-Firmware ist, erkennt den Chip und hält
je Chip die neueste Datei bereit. Jeder Blaster bekommt nur die Firmware für seinen Chip. Dann **Alle aktualisieren** oder einzeln
**Aktualisieren**. Die Blaster laden die Datei vom IR-Hub (`FIRMWARE_BASE_URL`, Standard `BASE_URL`) und schreiben sie nur,
wenn die MD5-Prüfsumme aus dem MQTT-Kanal stimmt. Die Liste zeigt Version, Fortschritt, IP und WLAN-Signal jedes Blasters.

Eigene Firmware bauen: `IRB_FW_VERSION` in `components/ir_remote_ui/ir_remote_ui.h` hochzählen, dann
`esphome compile ir-blaster-8266.yaml` (eigene Platine) bzw. `esphome compile ir-beetle.yaml` (Beetle).

## 5. Codes anlernen

**Verwaltung → Gerätemodelle**: Modell anlegen (Standard-Tasten kommen automatisch dazu), oben den Blaster
wählen, über den angelernt wird, dann bei jeder Taste **Anlernen** und die echte Fernbedienung auf diesen
Blaster richten. Mit **Testen** prüfen. Danach das Modell bei den passenden Räumen anhaken.

## Auf neue Version aktualisieren (Server)

Die Ordner `data/` und `mosquitto-data/` und die Datei `.env` behalten, alles andere durch die neue Version ersetzen, dann
`docker compose up -d --build`. Datenbank und Mosquitto-Rechte werden beim Start automatisch ergänzt.

## Impressum

Unter `/impressum` (ohne Anmeldung erreichbar, verlinkt unten auf jeder Seite) steht das Impressum des RBG Langenau.
Eigene Fassung: HTML-Datei als `data/impressum.html` ablegen, sie hat Vorrang.

## Codes ohne Anlernen

Wenn keine Fernbedienung da ist: **Verwaltung → Gerätemodelle → Code eingeben** bei einer Taste. Möglich sind
**NEC** (Hex-Bytes wie im Handbuch, z. B. `32 CD 02 FD`), **Pronto-Hex** (aus Code-Datenbanken) und **Roh-Pulse**.
Für **Optoma**-Beamer gibt es beim Anlegen eine **Vorlage**, die alle üblichen Tasten gleich mit Codes anlegt.

## Betrieb

* **Sicherung:** `data/` und `mosquitto-data/` sichern (Proxmox-Backup des Containers reicht).
  Unter **Verwaltung → Sicherung** lassen sich zusätzlich alle Gerätemodelle mit Codes als JSON exportieren.
* **Fernbedienungen behalten:** Während des Pilots die echten Fernbedienungen im Raum lassen (z. B. im Lehrerpult) –
  fällt das System aus, wird einfach wieder die Fernbedienung benutzt.
* **Blaster ohne WLAN** (z. B. WLAN-Passwort geändert): per USB über web.esphome.io neu verbinden, es gibt bewusst keinen Hotspot.

## Bekannte Grenzen im Pilot

* MQTT läuft unverschlüsselt. Die Blaster-Passwörter sind pro Gerät, können aber im Mobil-WLAN mitgeschnitten werden.
  Für den Regelbetrieb: Mosquitto-Listener mit TLS (8883) ergänzen.
* Die Einrichtungsseite des Blasters ist während der 10 Minuten nach dem BOOT-Druck ohne Passwort im WLAN erreichbar.
* Firmware-Updates: Die Download-Adresse ist zufällig, aber ohne Anmeldung abrufbar (die Firmware enthält keine Geheimnisse).
  Schutz gegen untergeschobene Dateien ist die Prüfsumme über den Blaster-Zugang – solange MQTT unverschlüsselt ist,
  gilt dafür dieselbe Grenze wie oben.
* Im Protokoll steht, wer welche Taste gedrückt hat. Vor dem Regelbetrieb mit Datenschutzbeauftragtem/Personalrat klären
  oder Protokollierung reduzieren.

## Ohne IServ ausprobieren (z. B. zuhause)

In `.env` `DEV_LOGIN=1`, `BASE_URL=http://<ip>:8080` und `BLASTER_SERVER=<ip>:1883` setzen. Dann gibt es eine
Test-Anmeldung ohne Passwort. **Im Schulbetrieb unbedingt `DEV_LOGIN=0`.**
