# Verwendete Fremdsoftware

| Komponente | Wo | Lizenz |
|---|---|---|
| [jsQR](https://github.com/cozmo/jsQR) 1.4.0 | `server/app/static/jsqr.min.js` (QR-Code lesen in der Verwaltung) | Apache License 2.0 |
| [QR Code Generator](https://github.com/kazuhikoarase/qrcode-generator) 1.4.4 | eingebettet in `firmware/components/ir_remote_ui/web_page.h` (QR-Code auf der Blaster-Seite) | MIT, © 2009 Kazuhiko Arase |
| [ESPHome](https://esphome.io) | Grundlage der Blaster-Firmware | MIT / GPLv3 (je nach Teil) |
| [Eclipse Mosquitto](https://mosquitto.org) | MQTT-Server (Docker-Image `eclipse-mosquitto:2`) | EPL-2.0 / EDL-1.0 |
| FastAPI, Uvicorn, Authlib, paho-mqtt, httpx | Server (`server/requirements.txt`) | MIT / BSD / EPL-2.0 |
