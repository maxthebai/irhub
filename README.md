# IR-Hub

Zentrale IR-Fernbedienungen für die Klassenräume am Robert-Bosch-Gymnasium Langenau.
Statt einer Fernbedienung pro Beamer oder digitaler Tafel steuern Lehrkräfte die Geräte über eine Webseite.
In jedem Raum sitzt ein kleiner IR-Blaster (DFRobot Beetle ESP32-C6), der die Befehle als Infrarot-Signal sendet.

```
Lehrkraft (Handy/Tablet) ──HTTPS──► IR-Hub (Docker)  ◄──MQTT──  IR-Blaster (je Raum, im WLAN)
                                    ├─ Webseite + Verwaltung (IServ-Anmeldung)
                                    ├─ Datenbank: Gerätemodelle, Codes, Räume, Nutzer
                                    └─ Mosquitto: eigener Zugang pro Blaster
```

## Installation

Auf einem Debian- oder Ubuntu-Server (z. B. Proxmox-LXC mit aktiviertem *nesting*) als root:

```bash
curl -fsSL https://raw.githubusercontent.com/maxthebai/irhub/main/install.sh | sudo bash
```

Der Installer

* installiert bei Bedarf Docker,
* fragt Adresse, Ports und Anmeldung ab (IServ oder Test-Anmeldung) und prüft die IServ-Adresse,
* lädt den IR-Hub, schreibt die Einstellungen nach `/opt/irhub/.env` und startet alles,
* zeigt am Ende den **Einrichtungscode**: Wer ihn nach der ersten Anmeldung eingibt, wird Admin.

**Aktualisieren:** denselben Befehl erneut ausführen und „Aktualisieren“ wählen. Einstellungen, Räume,
angelernte Codes und Blaster bleiben erhalten.

Voraussetzungen im Netz: Die Blaster müssen den Server auf dem MQTT-Port (Standard 1883) und dem Web-Port
(Standard 8080, für Firmware-Updates) erreichen. Für IServ braucht der IR-Hub eine HTTPS-Adresse über einen
Reverse-Proxy.

## Blaster einrichten

1. `firmware/bin/ir-beetle-v5.factory.bin` per USB über [web.esphome.io](https://web.esphome.io) flashen und
   dabei das WLAN eintragen.
2. Am Blaster die **BOOT-Taste** drücken und seine Seite öffnen. Dort erscheint ein QR-Code.
3. Im IR-Hub unter **Verwaltung → Blaster → QR-Code scannen**. Der Blaster wird automatisch gekoppelt.

Danach gehen Firmware-Updates (`firmware/bin/firmware-v5.ota.bin` hochladen) und das Umbenennen direkt
aus der Verwaltung.

## Inhalt

| Ordner | |
|---|---|
| `install.sh` | Installer und Updater |
| `server/` | IR-Hub (FastAPI, SQLite, Mosquitto, Docker Compose) – ausführliche Anleitung in [`server/README.md`](server/README.md) |
| `firmware/` | ESPHome-Konfiguration und Komponente der Blaster, fertige Dateien in `firmware/bin/` |

Eigene Firmware bauen: `IRB_FW_VERSION` in `firmware/components/ir_remote_ui/ir_remote_ui.h` hochzählen,
dann `esphome compile firmware/ir-beetle.yaml`.

## Impressum

Das Impressum steht unter `/impressum` und ist unten auf jeder Seite verlinkt.
Eine eigene Fassung kommt als `data/impressum.html` in den Installationsordner.

Fremdsoftware und Lizenzen: [THIRD_PARTY.md](THIRD_PARTY.md)

Entwickelt von der Maker AG des Robert-Bosch-Gymnasiums Langenau.
