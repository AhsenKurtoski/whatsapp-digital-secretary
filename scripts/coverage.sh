#!/usr/bin/env bash
# Copertura reale: suite unitaria + self-test dei moduli, poi soglia dell'86%.
# La soglia è applicata qui: senza --fail-under lo script misura ma non blocca.
# Uso: bash scripts/coverage.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"

PYTHON="${PYTHON:-python3}"
COVERAGE="${COVERAGE:-coverage}"
if ! command -v "$COVERAGE" >/dev/null 2>&1; then
  if "$PYTHON" -m coverage --version >/dev/null 2>&1; then
    COVERAGE="$PYTHON -m coverage"
  else
    echo "coverage non installato: python3 -m pip install -r requirements-dev.txt" >&2
    exit 1
  fi
fi

# shellcheck disable=SC2086
$COVERAGE erase
# shellcheck disable=SC2086
$COVERAGE run -m unittest discover -s tests

# I self-test coprono i percorsi CLI e le validazioni: misurarli è parte della
# copertura reale, non un artificio (ogni self-test fa asserzioni vere).
# Un self-test che fallisce però NON viene ignorato: senza quel codice la misura
# non è attendibile, quindi lo script si ferma e dice quale modulo correggere.
failed_modules=()
for module in lead_intel memory cache identity quotas router webhooks stats \
              conversations gdpr backup live setup_wizard gateway_policy approval_store \
              quote_pdf remote_access config site_build seo_audit link_check \
              contacts monitor reminders watchdog healthcheck doctor \
              outbound_safety outbound_queue prompt_firewall pdf_scan upgrade \
              media channels fallback browser phone_check knowledge production_check; do
  if [ -f "$module.py" ]; then
    # shellcheck disable=SC2086
    if ! $COVERAGE run --append "$module.py" --self-test >/dev/null 2>&1; then
      failed_modules+=("$module")
    fi
  fi
done

if [ "${#failed_modules[@]}" -gt 0 ]; then
  echo "Self-test falliti durante la misura: ${failed_modules[*]}" >&2
  echo "La copertura non è attendibile finché restano rotti." >&2
  for module in "${failed_modules[@]}"; do
    echo "  → python3 $module.py --self-test" >&2
  done
  exit 1
fi

# Due decimali: con la sola precisione intera un 85,54% verrebbe stampato come
# "86%" e la soglia passerebbe per arrotondamento. La soglia non cambia.
# shellcheck disable=SC2086
$COVERAGE report --precision=2 --fail-under=86
