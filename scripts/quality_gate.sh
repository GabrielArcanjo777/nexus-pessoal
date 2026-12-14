#!/usr/bin/env bash
# Gate de qualidade local: tudo que precisa passar antes de commit/merge.
#   scripts/quality_gate.sh          # completo
#   QUICK=1 scripts/quality_gate.sh  # sem suíte de testes
# Falha (exit 1) se qualquer etapa falhar. Ferramenta ausente é PULADA e dita, nunca simulada.
set -uo pipefail
cd "$(dirname "$0")/.."
TOOLS="${NEXUS_TOOLS_BIN:-$HOME/.nexus-tools/bin}"
PY=.venv/bin/python
fail=0
step() { printf '\n== %s\n' "$1"; }
tool() { command -v "$1" 2>/dev/null || { [ -x "$TOOLS/$1" ] && echo "$TOOLS/$1"; }; }
run() { "$@"; local rc=$?; [ $rc -eq 0 ] && echo "PASSOU" || { echo "FALHOU (exit $rc)"; fail=1; }; }

step "ruff (lint)"
run .venv/bin/ruff check agent tests

if [ -z "${QUICK:-}" ]; then
  step "unittest (suíte completa; PostgreSQL se NEXUS_TEST_DATABASE_URL estiver definido)"
  # E2E no navegador entra quando há Chromium do sistema (NEXUS_E2E=0 desliga).
  E2E="${NEXUS_E2E:-$( (command -v chromium || command -v google-chrome) >/dev/null && echo 1 || echo 0)}"
  run env -u CONTEXTFORGE_VAULT -u NEXUS_DATABASE_URL NEXUS_E2E="$E2E" "$PY" -m unittest discover -s tests -q
fi

step "bandit (SAST Python: severidade e confiança altas)"
if B=$(tool bandit); then run "$B" -q -r agent -lll -iii; else echo "PULADO: bandit não instalado"; fi

step "pip-audit (dependências do .venv contra a base OSV/PyPI)"
if A=$(tool pip-audit); then
  REQ=$(mktemp); "$PY" -m pip freeze --exclude-editable > "$REQ"
  run "$A" -r "$REQ" --no-deps --disable-pip --progress-spinner off
  rm -f "$REQ"
else echo "PULADO: pip-audit não instalado"; fi

step "gitleaks (segredos no checkout)"
if G=$(tool gitleaks); then run "$G" dir . -c .gitleaks.toml --no-banner --redact; else echo "PULADO: gitleaks não instalado"; fi

step "semgrep (regras locais, sem enviar nada)"
if S=$(tool semgrep) && [ -f .semgrep.yml ]; then
  run "$S" scan --config .semgrep.yml --metrics=off --error --quiet agent
else echo "PULADO: semgrep ou .semgrep.yml ausente"; fi

printf '\n== RESULTADO: %s\n' "$([ $fail -eq 0 ] && echo 'GATE PASSOU' || echo 'GATE FALHOU')"
exit $fail
