#!/usr/bin/env python3
"""WLAN eines IR-Blasters per USB ändern (Improv-Serial, wie web.esphome.io – nur ohne Browser).

Aufruf:  python3 wlan.py [/dev/ttyUSB0] [SSID] [PASSWORT]
Fehlende Angaben werden abgefragt. Braucht pyserial (kommt mit ESPHome mit).
Hub-Adresse, Kopplung und angelernte Tasten bleiben erhalten – nur das WLAN wird ersetzt.
"""
import getpass
import glob
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("pyserial fehlt:  pip install pyserial   (oder ESPHome installieren)")

STATES = {1: "bereit", 2: "bereit", 3: "verbinde …", 4: "verbunden"}
ERRORS = {1: "ungültiges Paket", 2: "unbekannter Befehl", 3: "Verbindung fehlgeschlagen (SSID/Passwort prüfen)", 4: "nicht freigegeben"}


def packet(ptype, data):
    raw = b"IMPROV" + bytes([1, ptype, len(data)]) + data
    return raw + bytes([sum(raw) & 0xFF]) + b"\n"


def rpc(cmd, payload=b""):
    return packet(0x03, bytes([cmd, len(payload)]) + payload)


def read_packets(port, timeout):
    """Liefert (Typ, Daten) aus dem seriellen Strom; Log-Zeilen dazwischen werden übersprungen."""
    buf = b""
    end = time.time() + timeout
    while time.time() < end:
        buf += port.read(256)
        while True:
            i = buf.find(b"IMPROV")
            if i < 0:
                buf = buf[-5:]
                break
            if len(buf) < i + 9:
                buf = buf[i:]
                break
            n = buf[i + 8]
            if len(buf) < i + 10 + n:
                buf = buf[i:]
                break
            raw, chk = buf[i:i + 9 + n], buf[i + 9 + n]
            buf = buf[i + 10 + n:]
            if sum(raw) & 0xFF == chk:
                yield raw[7], raw[9:]
    return


def show_ip(port, timeout=20):
    """Firmware 7 schreibt nach dem Verbinden „IP-Adresse: …“ ins Log – die Zeile heraussuchen."""
    import re
    print("Warte auf die IP-Adresse aus dem Log …")
    buf, end = b"", time.time() + timeout
    while time.time() < end:
        buf += port.read(256)
        m = re.search(rb"IP-Adresse: ([0-9.]+)", buf)
        if m:
            ip = m.group(1).decode()
            print(f"IP-Adresse: {ip}   →  http://{ip}/")
            return
        buf = buf[-200:]
    print("Keine IP im Log gesehen – Port neu öffnen startet den Blaster neu und zeigt sie:")
    print(f"  python3 -m serial.tools.miniterm {port.port} 115200   (beenden mit Strg+])")


def main():
    args = sys.argv[1:]
    ports = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
    dev = args[0] if args else (ports[0] if len(ports) == 1 else input(f"Port {ports}: ").strip())
    ssid = args[1] if len(args) > 1 else input("WLAN-Name (SSID): ").strip()
    pw = args[2] if len(args) > 2 else getpass.getpass("WLAN-Passwort: ")
    s, p = ssid.encode(), pw.encode()
    if not s or len(s) > 32 or len(p) > 63:
        sys.exit("SSID 1–32 Zeichen, Passwort höchstens 63 Zeichen.")

    port = serial.Serial()
    port.port, port.baudrate, port.timeout = dev, 115200, 0.2
    port.dtr = port.rts = False          # Blaster beim Öffnen nicht neu starten
    try:
        port.open()
    except serial.SerialException as e:
        sys.exit(f"{dev} lässt sich nicht öffnen: {e}\nTipp: sudo usermod -aG dialout $USER, dann neu anmelden.")

    time.sleep(0.5)
    port.reset_input_buffer()
    port.write(rpc(0x02))                # aktuellen Zustand abfragen
    found = False
    for t, d in read_packets(port, 4):
        if t == 0x01:
            found = True
            print(f"Blaster gefunden ({STATES.get(d[0], d[0])}).")
            break
    if not found:
        sys.exit("Keine Antwort. Richtiger Port? Läuft Firmware 7 (mit Improv)? Notfalls USB kurz ab- und anstecken.")

    print(f"Sende WLAN „{ssid}“ …")
    port.write(rpc(0x01, bytes([len(s)]) + s + bytes([len(p)]) + p))
    for t, d in read_packets(port, 40):
        if t == 0x02 and d and d[0]:
            sys.exit("Fehler: " + ERRORS.get(d[0], str(d[0])))
        if t == 0x01 and d and d[0] == 3:
            print("Verbinde …")
        if t == 0x04:
            url = d[3:3 + d[2]].decode(errors="replace") if len(d) > 2 and d[2] else ""
            print("Fertig – verbunden." + (f"  Seite des Blasters: {url}" if url else ""))
            show_ip(port)
            return
    sys.exit("Keine Bestätigung innerhalb von 40 s – SSID/Passwort prüfen, ist das WLAN in Reichweite (2,4 GHz)?")


if __name__ == "__main__":
    main()
