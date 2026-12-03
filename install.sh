#!/usr/bin/env bash
# Gina — punto di ingresso unico per installare o aggiornare.
# Fa quello che fa scripts/install.sh, ma si può lanciare dalla cartella del
# repository senza ricordare il percorso: bash install.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
  cat <<'TXT'
Gina — segreteria digitale WhatsApp

Un comando solo, dalla cartella del repository:

    bash install.sh

Cosa fa:
  - controlla Python >= 3.11 e systemd;
  - installa cryptography e pypdf se mancano (pip utente o venv attivo);
  - se manca la configurazione dell'attività, apre la procedura guidata;
  - installa dashboard, timer, plugin, helper Google e drop-in del gateway;
  - verifica i tool MCP e la dashboard, poi stampa i prossimi passi.

Opzioni:
  --check-compat   mostra il piano di compatibilità senza modificare nulla
  --with-timer     attiva anche il backup cifrato giornaliero
  --help           questo messaggio

Guida passo-passo per chi parte da zero: INSTALL.md
TXT
  exit 0
fi

exec bash "$HERE/scripts/install.sh" "$@"
