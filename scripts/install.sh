#!/usr/bin/env bash
# Installa la segreteria digitale accanto a OpenClaw (Linux/WSL2 con systemd utente).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE="${SECRETARY_BASE:-$HOME/.openclaw/secretary}"
CONFIG="${SECRETARY_CONFIG:-$HOME/.config/digital-secretary/config.json}"
OPENCLAW_CONFIG="${OPENCLAW_CONFIG:-$HOME/.openclaw/openclaw.json}"
UNIT_DIR="$HOME/.config/systemd/user"
DROPIN="$UNIT_DIR/openclaw-gateway.service.d"
PYTHON="${PYTHON:-$(command -v python3 || command -v python || true)}"
WITH_TIMER=0
for arg in "$@"; do
  if [ "$arg" = "--with-timer" ]; then
    WITH_TIMER=1
  fi
done

if [ -z "$PYTHON" ]; then
  echo "python3 non trovato. Installalo prima di continuare." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
  echo "Python 3.11+ richiesto. Aggiorna python3 e riprova." >&2
  exit 1
fi

# Modalità isolata per test/debug: non tocca file, systemd o configurazione.
if [ "${1:-}" = "--check-compat" ]; then
  exec "$PYTHON" "$HERE/scripts/openclaw_compat.py" --install-plan
fi

# Dipendenze runtime: senza cryptography la memoria clienti e i backup cifrati
# (AES-256-GCM) falliscono con ModuleNotFoundError. requirements.txt è la fonte
# unica di verità; l'interprete controllato è lo stesso usato dai servizi.
# Se mancano, l'installer prova da solo (pip utente o venv); se il sistema lo
# vieta (PEP 668) stampa i due comandi esatti invece di fallire in silenzio.
install_requirements() {
  if "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.prefix != sys.base_prefix else 1)' >/dev/null 2>&1; then
    "$PYTHON" -m pip install -q -r "$HERE/requirements.txt"
  else
    "$PYTHON" -m pip install -q --user -r "$HERE/requirements.txt"
  fi
}
if ! "$PYTHON" -c 'import cryptography' >/dev/null 2>&1; then
  echo "Dipendenze Python mancanti: cryptography (memoria clienti e backup cifrati AES-256-GCM)."
  echo "Provo a installarle con $PYTHON …"
  if ! install_requirements || ! "$PYTHON" -c 'import cryptography' >/dev/null 2>&1; then
    echo "errore: installazione automatica non riuscita." >&2
    echo "Rimedio: $PYTHON -m pip install -r \"$HERE/requirements.txt\"" >&2
    echo "Debian/Ubuntu (PEP 668): sudo apt install python3-cryptography python3-pypdf" >&2
    echo "oppure crea un venv: python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt" >&2
    exit 1
  fi
fi

# pypdf non blocca l'avvio: senza di esso pdf_scan.py mette in quarantena ogni
# PDF (fail-closed). Ma un'installazione che rifiuta tutti gli allegati non è
# "aggiornata", quindi va detto subito, non scoperto dal primo cliente.
if ! "$PYTHON" -c 'import pypdf' >/dev/null 2>&1; then
  echo "pypdf assente: provo a installarlo (serve a leggere i PDF in ingresso) …"
  install_requirements >/dev/null 2>&1 || true
  if ! "$PYTHON" -c 'import pypdf' >/dev/null 2>&1; then
    echo "warning: pypdf assente: i PDF in ingresso finiranno in quarantena (nessuna esecuzione, nessun crash)." >&2
    echo "warning: installa con: $PYTHON -m pip install -r \"$HERE/requirements.txt\"" >&2
  fi
fi

# Vocali e immagini: senza un motore restano non letti (fail-closed, nessuna
# invenzione). Un'installazione che non trascrive i vocali non è "completa",
# quindi l'avviso arriva ora e non dal primo cliente che manda un vocale.
HAS_VOICE=0
if command -v ffmpeg >/dev/null 2>&1 && [ -n "${GINA_WHISPER_MODEL:-}" ]; then
  HAS_VOICE=1
elif grep -qE '^(GROQ_API_KEY|GEMINI_API_KEY|GOOGLE_API_KEY)=' "$BASE/secrets.env" 2>/dev/null; then
  HAS_VOICE=1
fi
if [ "$HAS_VOICE" = 0 ]; then
  echo "warning: nessun motore per i vocali: installa ffmpeg + whisper.cpp (GINA_WHISPER_BIN, GINA_WHISPER_MODEL)" >&2
  echo "warning: oppure imposta GROQ_API_KEY o GEMINI_API_KEY (piani gratuiti, senza carta di credito)." >&2
fi

if ! command -v systemctl >/dev/null 2>&1; then
  echo "systemd non disponibile: avvia i processi manualmente o usa una macchina con systemd utente (Linux/WSL2)." >&2
  exit 1
fi
if [ ! -f "$CONFIG" ]; then
  # Un comando solo: se c'è un terminale, parte la procedura guidata; senza
  # terminale (CI, script) non si blocca in attesa di input.
  if [ -t 0 ]; then
    echo "Configurazione assente: avvio la procedura guidata (una volta sola) …"
    "$PYTHON" "$HERE/setup.py" --wizard || true
  fi
  if [ ! -f "$CONFIG" ]; then
    echo "Configurazione assente. Esegui prima: python3 setup.py" >&2
    exit 1
  fi
fi
if [ ! -f "$OPENCLAW_CONFIG" ]; then
  echo "OpenClaw non configurato: esegui prima 'openclaw onboard'." >&2
  exit 1
fi

# Questi file sono necessari al funzionamento dell'installazione: se mancano,
# l'installer deve fermarsi subito invece di produrre un'installazione incompleta.
for required in remote_access.py gog-secretary; do
  if [ ! -f "$HERE/$required" ]; then
    echo "File richiesto mancante: $HERE/$required" >&2
    exit 1
  fi
done

# L'unità dashboard legge dashboard_port dal JSON. Usa lo stesso valore anche
# per i controlli HTTP finali, rispettando DASHBOARD_PORT se già impostata.
if [ -z "${DASHBOARD_PORT:-}" ]; then
  DASHBOARD_PORT="$(
    PYTHONPATH="$HERE" SECRETARY_CONFIG="$CONFIG" \
      "$PYTHON" -c 'import config; print(config.get("dashboard_port", 8787))'
  )"
fi

# Rileva versione e feature prima di installare: le versioni vecchie non
# conoscono --accept-capabilities o allowConversationAccess. Il probe non
# modifica la configurazione.
OC_PRESENT=0
OC_VERSION=""
OC_VERSION_OK=0
OC_ACCEPT_CAPABILITIES=0
OC_CONVERSATION_ACCESS=0
OC_INSTALL_ALLOWED=0
OC_REFUSE=0
OC_SET_CONVERSATION_ACCESS=0
OC_BURST_ONLY=0
OC_PLAN_WARNING=""
OC_MIN_VERSION="2026.4.22"
if command -v openclaw >/dev/null 2>&1; then
  if compat="$("$PYTHON" "$HERE/scripts/openclaw_compat.py" --shell 2>/dev/null)" && [ -n "$compat" ]; then
    eval "$compat"
  fi
fi
if [ "$OC_REFUSE" = 1 ]; then
  echo "${OC_PLAN_WARNING:-OpenClaw ${OC_VERSION:-sconosciuto} non supportato: serve >= ${OC_MIN_VERSION}.}" >&2
  exit 1
fi
if [ "$OC_INSTALL_ALLOWED" != 1 ]; then
  echo "${OC_PLAN_WARNING:-warning: compatibilità OpenClaw non disponibile; plugin saltato.}" >&2
elif [ "$OC_ACCEPT_CAPABILITIES" = 0 ]; then
  echo "warning: OpenClaw non conosce --accept-capabilities; tento l'installazione legacy. Aggiorna se richiede consenso." >&2
fi

mkdir -p "$BASE" "$UNIT_DIR" "$DROPIN"
chmod 700 "$BASE"

install -m 700 "$HERE/config.py" "$BASE/config.py"
install -m 700 "$HERE/dashboard.py" "$BASE/dashboard.py"
install -m 644 "$HERE/dashboard.html" "$BASE/dashboard.html"
install -m 644 "$HERE/i18n.json" "$BASE/i18n.json"
install -m 700 "$HERE/sync_fallbacks.py" "$BASE/sync_fallbacks.py"
install -m 700 "$HERE/watchdog.py" "$BASE/watchdog.py"
install -m 700 "$HERE/healthcheck.py" "$BASE/healthcheck.py"
install -m 700 "$HERE/monitor.py" "$BASE/monitor.py"
install -m 700 "$HERE/digest.py" "$BASE/digest.py"
install -m 700 "$HERE/approval_store.py" "$BASE/approval_store.py"
install -m 700 "$HERE/email_template.py" "$BASE/email_template.py"
install -m 700 "$HERE/quote_pdf.py" "$BASE/quote_pdf.py"
install -m 700 "$HERE/contacts.py" "$BASE/contacts.py"
install -m 700 "$HERE/reminders.py" "$BASE/reminders.py"
install -m 700 "$HERE/gateway_policy.py" "$BASE/gateway_policy.py"
install -m 700 "$HERE/approval_mcp.py" "$BASE/approval_mcp.py"
install -m 700 "$HERE/approval_setup.py" "$BASE/approval_setup.py"
install -m 700 "$HERE/doctor.py" "$BASE/doctor.py"
install -m 700 "$HERE/remote_access.py" "$BASE/remote_access.py"
# Moduli della piattaforma: dashboard, MCP e plugin li importano dalla copia
# installata, quindi devono essere presenti con i permessi privati.
for module in lead_intel memory cache identity quotas router webhooks stats \
              conversations gdpr backup live outbound_safety outbound_queue prompt_firewall \
              pdf_scan upgrade media channels fallback browser knowledge; do
  install -m 700 "$HERE/$module.py" "$BASE/$module.py"
done
mkdir -p "$BASE/plugins"
chmod 700 "$BASE/plugins"
rm -rf "$BASE/plugins/secretary-guard"
cp -r "$HERE/plugins/secretary-guard" "$BASE/plugins/secretary-guard"
chmod -R u+rwX,go-rwx "$BASE/plugins/secretary-guard"

# `git pull` aggiorna il repo, non la persona già generata: senza questo passo
# un'installazione esistente continuerebbe con le regole vecchie (niente
# sezione sul contenuto non fidato) e la guardia nuova non basterebbe.
# `--persona-only` non tocca config.json né secrets.env.
if ! "$PYTHON" "$HERE/setup.py" --persona-only; then
  echo "warning: persona non rigenerata. Rimedio: python3 $HERE/setup.py --persona-only" >&2
fi

# Registro delle versioni installate: serve a doctor/upgrade per accorgersi di
# file vecchi o manomessi anche quando il repository non è più disponibile.
if ! "$PYTHON" "$BASE/upgrade.py" --write-record --repo "$HERE" >/dev/null; then
  echo "warning: versions.json non scritto; il controllo aggiornamenti resterà non verificabile." >&2
fi

install -m 700 "$HERE/google-bridge/bridge_client.py" "$BASE/bridge_client.py"
mkdir -p "$BASE/google-bridge"
chmod 700 "$BASE/google-bridge"
install -m 600 "$HERE/google-bridge/Code.gs" "$BASE/google-bridge/Code.gs"
install -m 600 "$HERE/google-bridge/appsscript.json" "$BASE/google-bridge/appsscript.json"
install -m 700 "$HERE/google-bridge/installa-bridge.sh" "$BASE/google-bridge/installa-bridge.sh"
install -m 600 "$HERE/google-bridge/Config.gs.example" "$BASE/google-bridge/Config.gs.example"
install -m 600 "$HERE/google-bridge/README.md" "$BASE/google-bridge/README.md"
mkdir -p "$HOME/.local/bin"
install -m 700 "$HERE/gog-secretary" "$HOME/.local/bin/gog-secretary"

for unit in openclaw-dashboard.service openclaw-watchdog.service openclaw-watchdog.timer \
            openclaw-secretary-monitor.service openclaw-secretary-monitor.timer \
            openclaw-secretary-digest.service openclaw-secretary-digest.timer \
            openclaw-secretary-health.service openclaw-secretary-health.timer \
            openclaw-secretary-reminders.service openclaw-secretary-reminders.timer; do
  install -m 644 "$HERE/systemd/$unit" "$UNIT_DIR/$unit"
done
install -m 644 "$HERE/systemd/gateway-secrets.conf" "$DROPIN/secretary.conf"
install -m 644 "$HERE/systemd/dns.conf" "$DROPIN/20-dns.conf"

# Macchine leggere (< 4 GB o `low_memory` esplicito): il gateway Node riceve un
# limite morbido, così il sistema resta reattivo senza rischiare un OOM kill del
# bot. MemoryHigh rallenta e fa recuperare memoria, non uccide il processo.
if ( cd "$HERE" && "$PYTHON" -c 'import config, sys; sys.exit(0 if config.low_memory() else 1)' ); then
  cat > "$DROPIN/30-low-memory.conf" <<'EOF'
[Service]
MemoryHigh=1200M
EOF
  echo "profilo low_memory attivo: limite morbido di 1200 MB per il gateway"
else
  rm -f "$DROPIN/30-low-memory.conf"
fi

cat > "$DROPIN/timeout.conf" <<'EOF'
[Service]
TimeoutStartSec=180
EOF

# Backup cifrato giornaliero: le unità vivono nel repo, così `git pull` le
# aggiorna. Il timer si attiva solo con --with-timer: pianificare un job sul
# computer di qualcuno è una scelta sua, non un effetto collaterale.
mkdir -p "$UNIT_DIR"
sed "s#@HERE@#$HERE#g" "$HERE/scripts/systemd/openclaw-backup.service.in" \
  > "$UNIT_DIR/openclaw-backup.service"
cp "$HERE/scripts/systemd/openclaw-backup.timer" "$UNIT_DIR/openclaw-backup.timer"
if [ "$WITH_TIMER" = "1" ]; then
  systemctl --user daemon-reload
  systemctl --user enable --now openclaw-backup.timer
  echo "Backup giornaliero attivo: systemctl --user list-timers openclaw-backup.timer"
fi

systemctl --user daemon-reload

"$PYTHON" "$BASE/sync_fallbacks.py" || true
# Anti-raffica WhatsApp: unisce debounce e queue senza sovrascrivere le scelte
# già presenti nel file openclaw.json.
"$PYTHON" "$BASE/gateway_policy.py" || true
# La registrazione dei tool è obbligatoria: senza di essa il bot non può
# preparare preventivi o email. Un errore qui non va ignorato.
if ! "$PYTHON" "$BASE/approval_setup.py"; then
  echo "errore: registrazione dei tool di approvazione non riuscita. Il bot non potrebbe creare preventivi." >&2
  exit 1
fi
# Verifica il runtime MCP della copia installata: tools/list e motore PDF.
if ! "$PYTHON" "$BASE/approval_mcp.py" --selftest; then
  echo "errore: il server MCP installato non espone i tool. Rilancia: bash scripts/install.sh" >&2
  exit 1
fi

systemctl --user enable --now openclaw-dashboard.service
systemctl --user enable --now openclaw-watchdog.timer
systemctl --user enable --now openclaw-secretary-monitor.timer
systemctl --user enable --now openclaw-secretary-digest.timer
systemctl --user enable --now openclaw-secretary-health.timer
systemctl --user enable --now openclaw-secretary-reminders.timer
systemctl --user restart openclaw-dashboard.service

if [ "$OC_INSTALL_ALLOWED" = 1 ]; then
  INSTALL_ARGS=(--link "$BASE/plugins/secretary-guard" --force)
  ENABLE_ARGS=(secretary-guard)
  if [ "$OC_ACCEPT_CAPABILITIES" = 1 ]; then
    INSTALL_ARGS+=(--accept-capabilities)
    ENABLE_ARGS+=(--accept-capabilities)
  fi
  if ! openclaw plugins install "${INSTALL_ARGS[@]}" >/dev/null 2>&1; then
    echo "warning: plugin secretary-guard non installato; riesegui: openclaw plugins install ${INSTALL_ARGS[*]}" >&2
    if [ "$OC_ACCEPT_CAPABILITIES" = 0 ]; then
      echo "warning: questa versione non supporta --accept-capabilities; aggiorna a >= ${OC_MIN_VERSION} se l'installazione richiede consenso." >&2
    fi
  elif ! openclaw plugins enable "${ENABLE_ARGS[@]}" >/dev/null 2>&1; then
    echo "warning: plugin secretary-guard non abilitato; riesegui: openclaw plugins enable ${ENABLE_ARGS[*]}" >&2
  fi
  # agent_end osserva la fine del turno per rilasciare il retry dopo un errore.
  # before_dispatch non richiede questo permesso; senza di esso la guardia
  # inbound funziona ma un messaggio fallito resterebbe soppresso mentre è in coda.
  if [ "$OC_SET_CONVERSATION_ACCESS" = 1 ]; then
    if ! openclaw config set 'plugins.entries.secretary-guard.hooks.allowConversationAccess' true >/dev/null 2>&1; then
      echo "warning: permesso retry del plugin non impostato; esegui: openclaw config set 'plugins.entries.secretary-guard.hooks.allowConversationAccess' true" >&2
    fi
  elif [ "$OC_BURST_ONLY" = 1 ]; then
    echo "warning: questa versione non espone allowConversationAccess; burst attivo, retry disattivato. Aggiorna OpenClaw >= ${OC_MIN_VERSION}." >&2
  else
    echo "warning: permesso retry del plugin non disponibile; aggiorna OpenClaw >= ${OC_MIN_VERSION}." >&2
  fi
fi

# Riavvia il gateway per caricare i drop-in e la nuova allowlist dei tool; è
# normale che WhatsApp impieghi qualche decina di secondi a riconnettersi.
# Un riavvio fallito NON va ignorato: il bot resterebbe in esecuzione con la
# lista dei tool vecchia e direbbe al cliente che il preventivo non esiste.
if ! systemctl --user restart openclaw-gateway.service; then
  echo "errore: riavvio di openclaw-gateway.service non riuscito." >&2
  echo "Il bot resterebbe senza i tool di approvazione (niente preventivi PDF)." >&2
  echo "Controlla: systemctl --user status openclaw-gateway.service --no-pager" >&2
  echo "Poi riprova: systemctl --user restart openclaw-gateway.service" >&2
  exit 1
fi

# Verifica autorevole: il gateway rilegge la configurazione e dice quali tool
# MCP espone davvero. Se request_quote non c'è, il bot non può creare il PDF.
gateway_tools="$(openclaw mcp probe secretary --json 2>/dev/null | "$PYTHON" -c '
import json, sys
raw = sys.stdin.read()
start = raw.find("{")
try:
    data = json.loads(raw[start:]) if start >= 0 else {}
except Exception:
    raise SystemExit(0)
server = ((data.get("servers") or {}).get("secretary") or {}) if isinstance(data, dict) else {}
names = sorted({str(x).rsplit("__", 1)[-1] for x in (data.get("tools") or [])})
error = str(server.get("error") or "")
print(("ERRORE: " + error) if error else ",".join(names))
' 2>/dev/null || true)"
case "$gateway_tools" in
  "")
    echo "warning: non ho potuto interrogare il gateway (openclaw mcp probe)." >&2
    echo "warning: verifica a mano con: openclaw mcp probe secretary --json" >&2
    ;;
  ERRORE:*)
    echo "errore: il gateway non riesce ad avviare il server MCP secretary: ${gateway_tools#ERRORE: }" >&2
    echo "Il bot non può creare preventivi. Rilancia: bash scripts/install.sh; poi: systemctl --user restart openclaw-gateway.service" >&2
    ;;
  *request_quote*)
    echo "bot tools: $gateway_tools"
    ;;
  *)
    echo "errore: il gateway non espone request_quote (tool visti: $gateway_tools)." >&2
    echo "Il bot direbbe al cliente che il preventivo non è disponibile. Correggi con: python3 $BASE/approval_setup.py && systemctl --user restart openclaw-gateway.service" >&2
    ;;
esac

for _ in $(seq 1 30); do
  if curl -fsS -o /dev/null "http://127.0.0.1:$DASHBOARD_PORT/" 2>/dev/null; then break; fi
  sleep 1
done

if [ -f "$BASE/dashboard_token" ]; then
  token="$(tr -d '\r\n' < "$BASE/dashboard_token")"
  unauth="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$DASHBOARD_PORT/api/status" || true)"
  auth="$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" "http://127.0.0.1:$DASHBOARD_PORT/api/status" || true)"
  echo "dashboard: http=$unauth (senza token), authenticated=$auth"
fi

echo "dashboard: http://127.0.0.1:$DASHBOARD_PORT"
echo "token:     $BASE/dashboard_token"
echo
echo "Prossimi passi:"
echo "  1. Apri http://127.0.0.1:$DASHBOARD_PORT e incolla il token quando lo chiede."
echo "  2. Prova vocali, foto e PDF dal telefono: python3 $BASE/phone_check.py"
echo "  3. Scheda Conoscenza: aggiungi listino e FAQ con la fonte, senza toccare il JSON."
echo
echo "Diagnosi installazione:" || true
"$PYTHON" "$BASE/doctor.py" --short || true
current_user="${USER:-$(id -un 2>/dev/null || true)}"
if command -v loginctl >/dev/null 2>&1 && [ -n "$current_user" ]; then
  linger="$(loginctl show-user "$current_user" -p Linger --value 2>/dev/null || true)"
  if [ "$linger" != "yes" ]; then
    echo "nota: per mantenere i servizi senza login esegui 'sudo loginctl enable-linger $current_user'" >&2
  fi
fi
