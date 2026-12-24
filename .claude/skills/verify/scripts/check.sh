#!/usr/bin/env bash
# Gates automáticos de gita-ai: ruff, pytest y, si cambió web/ (o con --web), typecheck y build.
# Sale con 1 si algún gate falla. No usa el modelo real ni el Llavero.
set -uo pipefail

ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
cd "$ROOT" || exit 2
export ASISTENTE_KEYCHAIN=0

FORCE_WEB=0
[[ "${1:-}" == "--web" ]] && FORCE_WEB=1

declare -a NAMES=() RESULTS=()
FAILED=0

run_gate() {
  local name="$1"; shift
  echo
  echo "=== $name: $* ==="
  local out status
  out="$("$@" 2>&1)"; status=$?
  echo "$out" | tail -n 40
  NAMES+=("$name")
  if [[ $status -eq 0 ]]; then
    RESULTS+=("OK   | $(echo "$out" | grep -v '^\s*$' | tail -n 1)")
  else
    RESULTS+=("FAIL | exit $status | $(echo "$out" | grep -v '^\s*$' | tail -n 1)")
    FAILED=1
  fi
}

run_gate "ruff" uv run ruff check .
run_gate "pytest" uv run pytest -q

# Frontend: solo si hay cambios (staged, sin stage o sin seguimiento) en web/, o si se fuerza.
WEB_CHANGED="$( { git diff --name-only HEAD -- web; git ls-files --others --exclude-standard -- web; } | head -n 1)"
if [[ $FORCE_WEB -eq 1 || -n "$WEB_CHANGED" ]]; then
  if [[ ! -d web/node_modules ]]; then
    NAMES+=("web"); RESULTS+=("FAIL | web/node_modules no existe: npm --prefix web ci"); FAILED=1
  else
    run_gate "web typecheck" npm --prefix web run typecheck
    run_gate "web build" npm --prefix web run build
  fi
else
  NAMES+=("web"); RESULTS+=("SKIP | sin cambios en web/")
fi

echo
echo "=== Resumen ==="
for i in "${!NAMES[@]}"; do
  printf '%-14s %s\n' "${NAMES[$i]}" "${RESULTS[$i]}"
done
exit $FAILED
