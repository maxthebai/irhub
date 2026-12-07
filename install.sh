#!/usr/bin/env bash
# IR-Hub – Installer und Updater
#
#   curl -fsSL https://raw.githubusercontent.com/maxthebai/irhub/main/install.sh | sudo bash
#
# Fragt alles Wichtige ab, installiert bei Bedarf Docker, lädt den IR-Hub von GitHub,
# schreibt die Einstellungen (.env) und startet alles. Erneut ausgeführt: Update, Einstellungen bleiben.
set -euo pipefail

REPO="${IRHUB_REPO:-maxthebai/irhub}"
BRANCH="${IRHUB_BRANCH:-main}"
TARBALL="${IRHUB_TARBALL:-https://github.com/${REPO}/archive/refs/heads/${BRANCH}.tar.gz}"

# ------------------------------------------------------------------ Ausgabe
if [ -t 1 ]; then
  B=$'\e[1m'; D=$'\e[2m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'
else
  B=""; D=""; G=""; Y=""; R=""; C=""; N=""
fi
say()  { printf '%s\n' "$*"; }
step() { printf '\n%s==> %s%s\n' "$B$C" "$*" "$N"; }
ok()   { printf '%s✔%s %s\n' "$G" "$N" "$*"; }
warn() { printf '%s!%s %s\n' "$Y" "$N" "$*"; }
die()  { printf '\n%s✘ %s%s\n' "$R" "$*" "$N" >&2; exit 1; }

# Eingaben kommen vom Terminal, auch wenn das Skript per "curl | bash" läuft
if ! { exec 3</dev/tty; } 2>/dev/null; then
  die "Kein Terminal gefunden. Bitte direkt in einer Konsole ausführen (nicht über eine Automatisierung)."
fi

# ask VAR "Frage" "Vorgabe"
ask() {
  local _a_var=$1 _a_q=$2 _a_def=${3:-} _a_ans
  if [ -n "$_a_def" ]; then
    printf '%s%s%s %s[%s]%s: ' "$B" "$_a_q" "$N" "$D" "$_a_def" "$N"
  else
    printf '%s%s%s: ' "$B" "$_a_q" "$N"
  fi
  IFS= read -r _a_ans <&3 || true
  printf -v "$_a_var" '%s' "${_a_ans:-$_a_def}"
}
# ask_secret VAR "Frage" (leer = bisherigen Wert behalten, falls vorhanden)
ask_secret() {
  local _s_var=$1 _s_q=$2 _s_old=${3:-} _s_ans
  if [ -n "$_s_old" ]; then
    printf '%s%s%s %s[Enter = unverändert]%s: ' "$B" "$_s_q" "$N" "$D" "$N"
  else
    printf '%s%s%s: ' "$B" "$_s_q" "$N"
  fi
  IFS= read -rs _s_ans <&3 || true
  printf '\n'
  printf -v "$_s_var" '%s' "${_s_ans:-$_s_old}"
}
# ask_yn "Frage" j|n  -> Rückgabewert 0 = ja
ask_yn() {
  local _y_q=$1 _y_def=${2:-j} _y_ans
  while true; do
    if [ "$_y_def" = j ]; then printf '%s%s%s %s[J/n]%s: ' "$B" "$_y_q" "$N" "$D" "$N"
    else printf '%s%s%s %s[j/N]%s: ' "$B" "$_y_q" "$N" "$D" "$N"; fi
    IFS= read -r _y_ans <&3 || true
    _y_ans=${_y_ans:-$_y_def}
    case "${_y_ans,,}" in
      j|ja|y|yes) return 0 ;;
      n|nein|no) return 1 ;;
    esac
  done
}
# ask_choice VAR "Frage" "Vorgabe" Option1 Option2 ...
ask_choice() {
  local _c_var=$1 _c_q=$2 _c_def=$3; shift 3
  local i=1 o _c_ans
  say "$B$_c_q$N"
  for o in "$@"; do say "  $i) $o"; i=$((i + 1)); done
  while true; do
    ask _c_ans "Auswahl" "$_c_def"
    if [[ "$_c_ans" =~ ^[0-9]+$ ]] && [ "$_c_ans" -ge 1 ] && [ "$_c_ans" -le $# ]; then
      printf -v "$_c_var" '%s' "$_c_ans"; return
    fi
  done
}
# Alten Wert als Vorgabe nur behalten, wenn er zur (neuen) IP passt oder ein eigener Name ist
keep_or() {
  local old=$1 derived=$2 host
  host=${old#*://}; host=${host%%[:/]*}
  if [ -z "$old" ]; then echo "$derived"
  elif [[ "$host" =~ ^[0-9.]+$ ]] && [ "$host" != "$IP" ]; then echo "$derived"
  else echo "$old"; fi
}
valid_port() { [[ "$1" =~ ^[0-9]+$ ]] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]; }
env_get() { [ -f "$1" ] && sed -n "s/^$2=//p" "$1" | tail -n1 || true; }

main() {
  # ------------------------------------------------------------------ Begrüßung
  clear 2>/dev/null || true
  cat <<EOF
${B}${C}
  ┌──────────────────────────────────────────────┐
  │   IR-Hub · zentrale IR-Fernbedienungen       │
  │   Installer                                  │
  └──────────────────────────────────────────────┘${N}

Der Installer richtet den IR-Hub mit Docker ein: Webseite für die Lehrkräfte,
Verwaltung und den MQTT-Server, mit dem sich die IR-Blaster verbinden.
Vorgaben in ${D}[eckigen Klammern]${N} mit Enter übernehmen.
EOF

  [ "$(id -u)" -eq 0 ] || die "Bitte als root ausführen, z. B.: curl -fsSL … | sudo bash"
  command -v apt-get >/dev/null || die "Dieser Installer unterstützt Debian und Ubuntu (apt)."

  # ------------------------------------------------------------------ Ziel und Modus
  step "Installationsort"
  ask DIR "Ordner für den IR-Hub" "/opt/irhub"
  DIR=${DIR%/}
  MODE=new
  if [ -f "$DIR/.env" ]; then
    say "In $DIR ist der IR-Hub schon installiert."
    ask_choice c "Was möchtest du tun?" 1 \
      "Aktualisieren – Einstellungen, Räume, Codes und Blaster bleiben" \
      "Einstellungen neu abfragen und aktualisieren" \
      "Abbrechen"
    case $c in 1) MODE=update ;; 2) MODE=reconfigure ;; *) say "Abgebrochen."; exit 0 ;; esac
  fi

  # ------------------------------------------------------------------ Voraussetzungen
  step "Voraussetzungen"
  need=()
  command -v curl >/dev/null || need+=(curl)
  command -v tar  >/dev/null || need+=(tar)
  if [ ${#need[@]} -gt 0 ]; then
    say "Installiere ${need[*]} …"
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}" >/dev/null
  fi

  if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    ok "Docker und Docker Compose sind vorhanden ($(docker compose version --short 2>/dev/null || echo ok))"
  else
    warn "Docker (mit Compose) fehlt."
    if ask_yn "Docker jetzt über das offizielle Installationsskript (get.docker.com) installieren?" j; then
      curl -fsSL https://get.docker.com | sh
      systemctl enable --now docker >/dev/null 2>&1 || true
      docker compose version >/dev/null 2>&1 || die "Docker Compose ist nach der Installation nicht verfügbar."
      ok "Docker installiert"
    else
      die "Ohne Docker geht es nicht. Installieren und den Installer erneut starten."
    fi
  fi
  if ! docker info >/dev/null 2>&1; then
    if [ "$(systemd-detect-virt -c 2>/dev/null || true)" = lxc ]; then
      die "Docker läuft nicht. Im Proxmox-LXC muss unter Optionen → Features „nesting“ aktiv sein (danach Container neu starten)."
    fi
    die "Docker läuft nicht (docker info schlägt fehl)."
  fi

  # ------------------------------------------------------------------ Einstellungen
  IP=$(hostname -I 2>/dev/null | awk '{print $1}')
  IP=${IP:-127.0.0.1}
  ENVF="$DIR/.env"

  if [ "$MODE" != update ]; then
    # bisherige Werte als Vorgaben
    o_base=$(env_get "$ENVF" BASE_URL); o_disc=$(env_get "$ENVF" OIDC_DISCOVERY_URL)
    o_id=$(env_get "$ENVF" OIDC_CLIENT_ID); o_sec=$(env_get "$ENVF" OIDC_CLIENT_SECRET)
    o_bl=$(env_get "$ENVF" BLASTER_SERVER); o_fw=$(env_get "$ENVF" FIRMWARE_BASE_URL)
    o_dev=$(env_get "$ENVF" DEV_LOGIN); o_wp=$(env_get "$ENVF" WEB_PORT); o_mp=$(env_get "$ENVF" MQTT_PUBLIC_PORT)

    step "Netzwerk"
    say "Erkannte IP-Adresse dieses Servers: ${B}${IP}${N}"
    ask IP "IP-Adresse oder Name, unter dem der Server im Schulnetz erreichbar ist" "$IP"
    while true; do ask WEB_PORT "Port für die Webseite" "${o_wp:-8080}"; valid_port "$WEB_PORT" && break; warn "Ungültiger Port"; done
    while true; do ask MQTT_PORT "Port für die IR-Blaster (MQTT)" "${o_mp:-1883}"; valid_port "$MQTT_PORT" && break; warn "Ungültiger Port"; done

    step "Anmeldung"
    [ "${o_dev:-0}" = 1 ] && defl=2 || defl=1
    ask_choice LOGIN "Wie melden sich Lehrkräfte an?" "$defl" \
      "IServ (Single-Sign-On) – für den Schulbetrieb" \
      "Test-Anmeldung ohne Passwort – nur zum Ausprobieren, nie öffentlich erreichbar machen!"

    if [ "$LOGIN" = 1 ]; then
      DEV=0
      cat <<EOF
${D}In der IServ-Verwaltung unter Single-Sign-On einen OAuth/OpenID-Connect-Client anlegen:
  · Zugriff nur für die Gruppe „Lehrer“
  · Scopes: openid profile email
  · Weiterleitungs-URI: <Adresse des IR-Hubs>/auth/callback (steht gleich unten)${N}
EOF
      say "IServ verlangt HTTPS. Der IR-Hub braucht deshalb eine Adresse mit Zertifikat über einen"
      say "Reverse-Proxy (z. B. Nginx Proxy Manager oder Caddy), der auf ${IP}:${WEB_PORT} weiterleitet."
      while true; do
        ask BASE_URL "Adresse, unter der Lehrkräfte den IR-Hub aufrufen" "${o_base:-https://ir.rbg-l.de}"
        BASE_URL=${BASE_URL%/}
        [[ "$BASE_URL" =~ ^https:// ]] && break
        warn "Für IServ muss die Adresse mit https:// beginnen."
      done
      say "Weiterleitungs-URI für IServ: ${B}${BASE_URL}/auth/callback${N}"
      while true; do
        ask DISC "OpenID-Konfigurations-Adresse von IServ (endet auf /.well-known/openid-configuration)" "$o_disc"
        if [[ "$DISC" =~ ^https://.+/\.well-known/openid-configuration$ ]]; then
          if issuer=$(curl -fsS --max-time 8 "$DISC" 2>/dev/null | sed -n 's/.*"issuer" *: *"\([^"]*\)".*/\1/p'); [ -n "$issuer" ]; then
            ok "IServ antwortet (issuer: $issuer)"; break
          fi
          warn "Unter dieser Adresse antwortet kein OpenID-Server."
          ask_yn "Trotzdem verwenden?" n && break
        else
          warn "Die Adresse muss mit https:// beginnen und auf /.well-known/openid-configuration enden."
        fi
      done
      while true; do ask CID "Client-ID aus IServ" "$o_id"; [ -n "$CID" ] && break; done
      while true; do ask_secret CSEC "Client-Secret aus IServ (Eingabe unsichtbar)" "$o_sec"; [ -n "$CSEC" ] && break; done
    else
      DEV=1; DISC=""; CID=""; CSEC=""
      warn "Test-Anmeldung: Jeder, der die Seite erreicht, kann sich mit beliebigem Namen anmelden."
      ask BASE_URL "Adresse des IR-Hubs" "$(keep_or "$o_base" "http://${IP}:${WEB_PORT}")"
      BASE_URL=${BASE_URL%/}
    fi

    step "IR-Blaster"
    say "${D}Diese Adressen müssen aus dem WLAN der Blaster (RBG-Mobil) erreichbar sein.${N}"
    ask BLASTER "Server-Adresse, die auf den Blastern eingetragen wird" "$(keep_or "$o_bl" "${IP}:${MQTT_PORT}")"
    ask FWURL "Adresse, von der die Blaster Firmware-Updates laden" "$(keep_or "$o_fw" "http://${IP}:${WEB_PORT}")"
    FWURL=${FWURL%/}

    step "Zusammenfassung"
    cat <<EOF
  Ordner              $DIR
  Webseite            $BASE_URL   (Port $WEB_PORT auf diesem Server)
  Anmeldung           $([ "$DEV" = 1 ] && echo "Test-Anmeldung (DEV_LOGIN=1)" || echo "IServ, Client-ID $CID")
  Blaster-Server      $BLASTER   (Port $MQTT_PORT)
  Firmware-Downloads  $FWURL
EOF
    ask_yn "So einrichten?" j || { say "Abgebrochen, nichts geändert."; exit 0; }
  fi

  # ------------------------------------------------------------------ Herunterladen
  step "IR-Hub herunterladen (${REPO}, Zweig ${BRANCH})"
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT
  curl -fsSL "$TARBALL" | tar -xz -C "$TMP" || die "Download von $TARBALL fehlgeschlagen."
  SRC=$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -n1)
  [ -f "$SRC/server/docker-compose.yml" ] || die "Unerwarteter Inhalt im Download."
  mkdir -p "$DIR"
  rm -rf "$DIR/app" "$DIR/mosquitto"          # alte Programmdateien ersetzen, Daten bleiben
  cp -a "$SRC/server/." "$DIR/"
  mkdir -p "$DIR/firmware"
  cp -a "$SRC/firmware/bin/." "$DIR/firmware/" 2>/dev/null || true
  ok "Dateien in $DIR"

  # ------------------------------------------------------------------ .env schreiben
  if [ "$MODE" != update ]; then
    [ -f "$ENVF" ] && cp -a "$ENVF" "$ENVF.bak.$(date +%Y%m%d-%H%M%S)"
    umask 077
    cat > "$ENVF" <<EOF
# Erzeugt vom IR-Hub-Installer am $(date '+%d.%m.%Y %H:%M'). Ändern: Installer erneut ausführen
# oder diese Datei bearbeiten und "docker compose up -d" im Ordner $DIR ausführen.
BASE_URL=$BASE_URL
DEV_LOGIN=$DEV
OIDC_DISCOVERY_URL=$DISC
OIDC_CLIENT_ID=$CID
OIDC_CLIENT_SECRET=$CSEC
BLASTER_SERVER=$BLASTER
FIRMWARE_BASE_URL=$FWURL
WEB_PORT=$WEB_PORT
MQTT_PUBLIC_PORT=$MQTT_PORT
EOF
    umask 022
    chmod 600 "$ENVF"
    ok "Einstellungen gespeichert ($ENVF)"
  fi

  # ------------------------------------------------------------------ Starten
  step "Container bauen und starten (dauert beim ersten Mal 1–3 Minuten)"
  cd "$DIR"
  mkdir -p data mosquitto-data
  chown -R 1000:1000 data mosquitto-data   # der IR-Hub und Mosquitto laufen als Nutzer 1000
  docker compose up -d --build --remove-orphans || warn "docker compose meldet einen Fehler – prüfe den Start …"

  WEB_PORT=$(env_get "$ENVF" WEB_PORT); WEB_PORT=${WEB_PORT:-8080}
  printf 'Warte auf den IR-Hub '
  healthy=0
  for _ in $(seq 1 60); do
    if curl -fsS --max-time 2 "http://127.0.0.1:${WEB_PORT}/health" >/dev/null 2>&1; then healthy=1; break; fi
    printf '.'; sleep 2
  done
  printf '\n'
  if [ $healthy = 0 ]; then
    docker compose logs --tail 25 irhub || true
    die "Der IR-Hub startet nicht. Die letzten Log-Zeilen stehen oben."
  fi
  docker compose up -d >/dev/null 2>&1 || true   # Mosquitto wartet auf den gesunden IR-Hub
  ok "IR-Hub läuft"
  if docker compose ps --status running --services 2>/dev/null | grep -qx mosquitto; then
    ok "MQTT-Server für die Blaster läuft"
  else
    warn "Mosquitto läuft noch nicht. Prüfen mit: cd $DIR && docker compose logs mosquitto"
  fi

  # ------------------------------------------------------------------ Abschluss
  BASE=$(env_get "$ENVF" BASE_URL)
  CODE=$(docker compose logs irhub 2>/dev/null | grep -A1 ERSTEINRICHTUNG | grep -oE '[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}' | tail -n1 || true)
  if [ ! -f data/setup-code.txt ]; then CODE=""; fi

  cat <<EOF

${G}${B}Fertig!${N}

  Webseite        ${B}${BASE}${N}
  Ordner          ${DIR}
EOF
  if [ -n "$CODE" ]; then
    cat <<EOF
  ${B}Einrichtungscode${N}  ${Y}${B}${CODE}${N}
                  → nach der ersten Anmeldung eingeben, dann bist du Admin.
EOF
  fi
  cat <<EOF

${B}Noch zu tun${N}
  · Port ${MQTT_PORT:-$(env_get "$ENVF" MQTT_PUBLIC_PORT)} (MQTT) und ${WEB_PORT} (Firmware-Downloads) müssen aus dem Blaster-WLAN erreichbar sein.
  · Blaster-Firmware (eigene Platine: ir-blaster-esp8266-*.bin, Beetle: ir-beetle-*.bin) liegt in ${DIR}/firmware
    und unter https://github.com/${REPO}/tree/${BRANCH}/firmware/bin
  · Impressum anpassen: eigene Datei als ${DIR}/data/impressum.html ablegen.

${B}Nützlich${N}
  Logs ansehen      cd ${DIR} && docker compose logs -f irhub
  Neu starten       cd ${DIR} && docker compose restart
  Aktualisieren     Installer erneut ausführen
EOF
  if [ "$(env_get "$ENVF" DEV_LOGIN)" = 1 ]; then
    warn "Test-Anmeldung ist aktiv. Für den Schulbetrieb den Installer erneut ausführen und IServ wählen."
  fi
}

# Erst hier ausführen: so ist das ganze Skript gelesen, bevor etwas passiert (wichtig bei "curl | bash")
main "$@"
