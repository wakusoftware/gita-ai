#!/usr/bin/env bash
# Escaneo automático de seguridad de gita-ai. Sin instalaciones globales: usa uvx y npm.
# Cada herramienta reporta por separado: OK, FAIL (hallazgos) o NOVERIF (no se pudo correr).
# Sale con 1 si hay algún FAIL.
set -uo pipefail

ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
cd "$ROOT" || exit 2
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

declare -a NAMES=() RESULTS=()
FAILED=0
record() { NAMES+=("$1"); RESULTS+=("$2"); [[ "$2" == FAIL* ]] && FAILED=1; }

section() { echo; echo "=== $1 ==="; }

# 1. Dependencias Python (pip-audit sobre el lock exportado).
section "pip-audit (uv.lock)"
if uv export --frozen --no-hashes --no-emit-project --format requirements-txt >"$TMP/req.txt" 2>"$TMP/err"; then
  # El modelo de spaCy viene de una URL; pip-audit no puede auditarlo.
  grep -v '^es-core-news-md' "$TMP/req.txt" >"$TMP/req-audit.txt"
  out="$(uvx --quiet pip-audit --strict --progress-spinner off -r "$TMP/req-audit.txt" --disable-pip --no-deps 2>&1)"; st=$?
  echo "$out" | tail -n 40
  if [[ $st -eq 0 ]]; then record "pip-audit" "OK   | sin vulnerabilidades conocidas"
  elif echo "$out" | grep -qiE "vulnerab|GHSA|CVE|PYSEC"; then record "pip-audit" "FAIL | ver salida"
  else record "pip-audit" "NOVERIF | $(echo "$out" | tail -n 1)"; fi
else
  cat "$TMP/err"; record "pip-audit" "NOVERIF | uv export falló"
fi

# 2. Dependencias npm (producción) en web/ y mcp/.
for dir in web mcp; do
  section "npm audit ($dir)"
  if [[ -f "$dir/package-lock.json" ]]; then
    out="$(npm --prefix "$dir" audit --omit=dev --audit-level=moderate 2>&1)"; st=$?
    echo "$out" | tail -n 25
    if [[ $st -eq 0 ]]; then record "npm $dir" "OK   | $(echo "$out" | grep -E 'found|vulnerabilit' | tail -n 1)"
    elif echo "$out" | grep -qiE "vulnerabilit"; then record "npm $dir" "FAIL | $(echo "$out" | grep -iE '[0-9]+ (low|moderate|high|critical)|vulnerabilities' | tail -n 1)"
    else record "npm $dir" "NOVERIF | $(echo "$out" | tail -n 1)"; fi
  else
    record "npm $dir" "NOVERIF | sin package-lock.json"
  fi
done

# 3. Código Python (bandit, severidad y confianza media o más).
section "bandit (src/)"
out="$(uvx --quiet bandit -r src -ll -ii -q -f custom --msg-template '{relpath}:{line} {test_id} {severity}/{confidence} {msg}' 2>&1)"; st=$?
echo "$out"
if [[ $st -eq 0 ]]; then record "bandit" "OK   | sin hallazgos medios/altos"
elif echo "$out" | grep -qE ' B[0-9]{3} '; then record "bandit" "FAIL | $(echo "$out" | grep -cE ' B[0-9]{3} ') hallazgos (revisar falsos positivos)"
else record "bandit" "NOVERIF | $(echo "$out" | tail -n 1)"; fi

# 4. Secretos en archivos versionados (detect-secrets).
section "detect-secrets (archivos versionados)"
git ls-files -z | xargs -0 uvx --quiet detect-secrets scan >"$TMP/secrets.json" 2>"$TMP/err"; st=$?
if [[ $st -eq 0 ]]; then
  cat >"$TMP/parse.py" <<'PY'
import json, sys
results = json.load(open(sys.argv[1]))["results"]
for path, hits in results.items():
    for hit in hits:
        print("  %s:%s %s" % (path, hit["line_number"], hit["type"]))
print("TOTAL=%d" % sum(len(h) for h in results.values()))
PY
  out="$(python3 -I "$TMP/parse.py" "$TMP/secrets.json" 2>&1)"
  echo "$out"
  count="$(echo "$out" | sed -n 's/^TOTAL=//p')"
  if [[ "$count" == "0" ]]; then record "detect-secrets" "OK   | 0 posibles secretos"
  elif [[ -n "$count" ]]; then record "detect-secrets" "FAIL | $count posibles secretos (confirmar a mano)"
  else record "detect-secrets" "NOVERIF | no se pudo leer el resultado"; fi
else
  tail -n 5 "$TMP/err"; record "detect-secrets" "NOVERIF | no se pudo ejecutar"
fi

# 5. Higiene del repositorio y de secrets/.
section "repo y secrets/"
problems=()
for p in .env secrets/ data/; do
  git check-ignore -q "$p" || problems+=("$p no está en .gitignore")
done
tracked="$(git ls-files -- .env 'secrets/*' 'data/*' | head -n 5)"
[[ -n "$tracked" ]] && problems+=("versionados: $tracked")
if [[ -d secrets ]]; then
  while IFS= read -r f; do
    perm="$(stat -f '%Lp' "$f" 2>/dev/null || stat -c '%a' "$f")"
    [[ "$perm" != "600" && "$perm" != "400" ]] && problems+=("$f con permisos $perm (esperado 600)")
  done < <(find secrets -type f ! -name '.gitkeep' ! -name 'README*')
fi
grep -qE '^\s*-\s*"?[0-9]+:[0-9]+' compose.yaml && problems+=("compose.yaml publica un puerto sin 127.0.0.1")
socket_services="$(grep -c 'docker.sock' compose.yaml)"
[[ "$socket_services" -gt 1 ]] && problems+=("docker.sock montado $socket_services veces (solo debe estar en sandbox)")
grep -rnE 'npx +-y' --include='*.yaml' --include='*.py' --include='*.json' config src mcp/package.json 2>/dev/null | grep -q . && problems+=("uso de 'npx -y'")
if [[ ${#problems[@]} -eq 0 ]]; then
  echo "sin problemas"; record "repo" "OK   | .gitignore, permisos, puertos, socket"
else
  printf '  - %s\n' "${problems[@]}"; record "repo" "FAIL | ${#problems[@]} problemas"
fi

echo
echo "=== Resumen ==="
for i in "${!NAMES[@]}"; do
  printf '%-16s %s\n' "${NAMES[$i]}" "${RESULTS[$i]}"
done
exit $FAILED
