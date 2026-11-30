#!/usr/bin/env bash
# Backup cifrato giornaliero: crea, verifica, aggiorna il link stabile e copia
# fuori sede se `backup_offsite_command` è configurato.
#
# Pensato per systemd (scripts/systemd/openclaw-backup.timer) ma eseguibile a mano:
#   bash scripts/backup-daily.sh
#
# Variabili:
#   SECRETARY_BASE        cartella dati (default ~/.openclaw/secretary)
#   SECRETARY_BACKUP_KEEP quanti archivi tenere (default 14)
#   SECRETARY_BACKUP_LOG  file di log (default $XDG_STATE_HOME/gina/backup-daily.log)
#   PYTHON                interprete (default python3)
#
# Il log non contiene né la passphrase né il contenuto dei file: solo esito,
# nome dell'archivio e SHA-256.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# backup.py importa config/memory dalla propria cartella: funziona anche se lo
# script viene lanciato da una directory diversa (systemd o cron).
cd "$HERE"
PYTHON="${PYTHON:-$(command -v python3 || command -v python || true)}"
BASE="${SECRETARY_BASE:-$HOME/.openclaw/secretary}"
KEEP="${SECRETARY_BACKUP_KEEP:-14}"
# Il log non sta dentro $BASE: verrebbe incluso nell'archivio e la verifica
# fallirebbe perché il file cresce tra la creazione e il controllo.
LOG="${SECRETARY_BACKUP_LOG:-${XDG_STATE_HOME:-$HOME/.local/state}/gina/backup-daily.log}"

if [ -z "$PYTHON" ]; then
  echo "python3 non trovato: installa Python 3.11+." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import cryptography' >/dev/null 2>&1; then
  echo "cryptography assente: $PYTHON -m pip install -r \"$HERE/requirements.txt\"" >&2
  exit 1
fi

mkdir -p "$BASE/backups" "$(dirname "$LOG")"
umask 077
: >>"$LOG"
chmod 600 "$LOG" 2>/dev/null || true

log() { printf '%s %s\n' "$(date -Iseconds)" "$*" >>"$LOG"; }

json_field() {  # json_field <campo>  (legge il JSON da stdin)
  "$PYTHON" -c 'import json, sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1"
}

if ! created="$("$PYTHON" "$HERE/backup.py" --create --keep "$KEEP" 2>>"$LOG")"; then
  log "ERRORE creazione backup"
  exit 1
fi
archive="$(printf '%s' "$created" | json_field path)"
sha="$(printf '%s' "$created" | json_field sha256)"
if [ -z "$archive" ] || [ ! -f "$archive" ]; then
  log "ERRORE archivio assente dopo la creazione: ${archive:-<vuoto>}"
  exit 1
fi

if ! verified="$("$PYTHON" "$HERE/backup.py" --verify "$archive" 2>>"$LOG")"; then
  log "ERRORE verifica $archive"
  exit 1
fi
if ! printf '%s' "$verified" | "$PYTHON" -c 'import json, sys; d = json.load(sys.stdin); sys.exit(0 if d.get("ok") else 1)'; then
  log "ERRORE verifica non riuscita per $archive: $verified"
  exit 1
fi

# Nome stabile per gli script di ripristino e per l'utente.
ln -sfn "$archive" "$BASE/backups/gina-latest.ginabk"

offsite_status="non configurato"
if offsite="$("$PYTHON" "$HERE/backup.py" --offsite "$archive" 2>>"$LOG")"; then
  offsite_status="ok"
else
  # Il comando off-site è opzionale: se non è configurato non è un errore del
  # backup locale, che è già creato e verificato.
  if printf '%s' "$offsite" | grep -q 'nessun comando off-site'; then
    offsite_status="non configurato"
  else
    log "ERRORE copia fuori sede: $offsite"
    exit 1
  fi
fi

log "ok $(basename "$archive") sha256=$sha offsite=$offsite_status"
printf '{"ok": true, "archive": "%s", "sha256": "%s", "offsite": "%s"}\n' \
  "$archive" "$sha" "$offsite_status"
