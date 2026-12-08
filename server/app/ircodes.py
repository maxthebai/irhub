"""IR-Codes ohne Anlernen: NEC, Pronto-Hex und rohe Pulse in das interne Format umwandeln.

Internes Format wie beim Anlernen: Liste von Mikrosekunden, positiv = Licht an (Mark), negativ = aus (Space).
"""
import re

MAX_PULSES = 1000
MAX_US = 100000


class CodeError(ValueError):
    pass


def _check(pulses):
    if not 8 <= len(pulses) <= MAX_PULSES:
        raise CodeError(f"Ein Code braucht 8 bis {MAX_PULSES} Pulse, hier sind es {len(pulses)}")
    if any(p == 0 or abs(p) > MAX_US for p in pulses):
        raise CodeError("Pulse müssen zwischen 1 und 100000 µs lang sein")
    return pulses


# ---------------------------------------------------------------- NEC
NEC_HDR = (9000, -4500)
NEC_BIT_MARK = 560
NEC_ONE = -1690
NEC_ZERO = -560


def _hex_bytes(text):
    """„32 CD 02 FD“, „0x32,0xCD,0x02,0xFD“ oder „32CD02FD“."""
    t = re.sub(r"0[xX]", " ", text).strip()
    if re.fullmatch(r"[0-9a-fA-F]+", t) and len(t) % 2 == 0:
        parts = [t[i:i + 2] for i in range(0, len(t), 2)]
    else:
        parts = [p for p in re.split(r"[\s,;:\-]+", t) if p]
    if not parts or not all(re.fullmatch(r"[0-9a-fA-F]{1,2}", p) for p in parts):
        raise CodeError("Bitte Hex-Bytes eingeben, z. B. „32 CD 02 FD“")
    return [int(p, 16) for p in parts]


def nec_bytes(text):
    """2 Bytes (Adresse, Befehl), 3 Bytes (erweiterte Adresse + Befehl) oder 4 Bytes wie im Handbuch."""
    b = _hex_bytes(text)
    if len(b) == 2:
        b = [b[0], b[0] ^ 0xFF, b[1], b[1] ^ 0xFF]
    elif len(b) == 3:
        b = [b[0], b[1], b[2], b[2] ^ 0xFF]
    elif len(b) != 4:
        raise CodeError("NEC braucht 2, 3 oder 4 Bytes, z. B. „32 CD 02 FD“")
    if b[2] ^ b[3] != 0xFF:
        raise CodeError(f"Byte 3 und 4 passen nicht zusammen ({b[2]:02X} {b[3]:02X}) – das 4. Byte muss das Gegenstück "
                        f"zum 3. sein (hier {b[2] ^ 0xFF:02X}). Tippfehler?")
    return b


def nec_to_pulses(text):
    pulses = list(NEC_HDR)
    for byte in nec_bytes(text):
        for i in range(8):  # niederwertigstes Bit zuerst
            pulses += [NEC_BIT_MARK, NEC_ONE if (byte >> i) & 1 else NEC_ZERO]
    pulses.append(NEC_BIT_MARK)
    return _check(pulses)


# ---------------------------------------------------------------- Pronto
def pronto_to_pulses(text):
    words = [int(w, 16) for w in re.findall(r"[0-9a-fA-F]{4}", text)]
    if len(words) < 6 or words[0] != 0x0000:
        raise CodeError("Pronto-Hex beginnt mit „0000“, z. B. „0000 006D 0022 0002 0157 00AC …“")
    unit = words[1] * 0.241246  # µs je Trägerperiode
    if unit <= 0:
        raise CodeError("Ungültige Trägerfrequenz im Pronto-Code")
    carrier = round(1_000_000 / unit)
    n1, n2 = words[2], words[3]
    body = words[4:]
    if len(body) < 2 * (n1 + n2):
        raise CodeError("Pronto-Code ist zu kurz für die angegebene Länge")
    seq = body[:2 * n1] if n1 else body[2 * n1:2 * (n1 + n2)]
    pulses = []
    for i, w in enumerate(seq):
        us = round(w * unit)
        pulses.append(us if i % 2 == 0 else -us)
    if not 20000 <= carrier <= 60000:
        raise CodeError(f"Trägerfrequenz {carrier} Hz wird nicht unterstützt (20–60 kHz)")
    return carrier, _check(pulses)


# ---------------------------------------------------------------- Roh
def raw_to_pulses(text):
    nums = [int(x) for x in re.findall(r"[+-]?\d+", text)]
    if not nums:
        raise CodeError("Keine Zahlen gefunden")
    if any(n < 0 for n in nums):
        # schon mit Vorzeichen (+ an, - aus), wie ESPHome-Logs „Received Raw“
        pulses = nums
    else:
        # nur Längen: abwechselnd an/aus, beginnend mit an
        pulses = [n if i % 2 == 0 else -n for i, n in enumerate(nums)]
    return _check(pulses)


def convert(fmt, value):
    """Gibt (träger_oder_None, pulse) zurück."""
    value = (value or "").strip()
    if len(value) > 20000:
        raise CodeError("Eingabe zu lang")
    if fmt == "nec":
        return None, nec_to_pulses(value)
    if fmt == "pronto":
        return pronto_to_pulses(value)
    if fmt == "raw":
        return None, raw_to_pulses(value)
    raise CodeError("Unbekanntes Format")


# ---------------------------------------------------------------- Vorlagen
# Optoma: NEC mit Kundencode 32 CD, Tastencodes aus den Optoma-Handbüchern (Abschnitt „IR remote codes“),
# gängige Belegung der Modelle mit getrennten Ein-/Aus-Codes (z. B. HD39HDR/EH412, TH7500, ZK400).
# Ältere Modelle haben nur „Ein/Aus“ (81) statt getrennter Ein- und Aus-Befehle.
TEMPLATES = {
    "optoma": {
        "name": "Optoma (NEC 32 CD)",
        "carrier": 38000,
        "buttons": [
            ("Ein", "nec", "32 CD 02 FD"),
            ("Aus", "nec", "32 CD 2E D1"),
            ("Ein/Aus (ältere Modelle)", "nec", "32 CD 81 7E"),
            ("Quelle", "nec", "32 CD 18 E7"),
            ("HDMI 1", "nec", "32 CD 16 E9"),
            ("HDMI 2", "nec", "32 CD 30 CF"),
            ("VGA 1", "nec", "32 CD 1B E4"),
            ("Re-Sync", "nec", "32 CD 04 FB"),
            ("Bild aus (AV-Stumm)", "nec", "32 CD 03 FC"),
            ("Freeze", "nec", "32 CD 06 F9"),
            ("Lauter", "nec", "32 CD 09 F6"),
            ("Leiser", "nec", "32 CD 0C F3"),
            ("Menü", "nec", "32 CD 88 77"),
            ("Hoch", "nec", "32 CD C6 39"),
            ("Runter", "nec", "32 CD C7 38"),
            ("Links", "nec", "32 CD C8 37"),
            ("Rechts", "nec", "32 CD C9 36"),
            ("OK", "nec", "32 CD C5 3A"),
        ],
    },
}
