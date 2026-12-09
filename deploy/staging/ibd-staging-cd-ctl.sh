#!/usr/bin/env bash
# Wrapper restrito (root:root 0750) para homologação pós-deploy e rollback de staging na VPS.
# Autorizar exclusivamente via /etc/sudoers.d/ibd-staging-ci para o usuário ibd-staging-ci
# (sem grupo docker e sem acesso root irrestrito).
set -euo pipefail

PROJECT="${IBD_STAGING_COMPOSE_PROJECT:-sped-c170-fixer_ibd-staging}"
CODE_DIR="${IBD_STAGING_CODE_DIR:-/etc/easypanel/projects/sped-c170-fixer/ibd-staging/code}"
COMPOSE_FILE="${CODE_DIR}/deploy/staging/compose.easypanel.yml"
SMOKE_ENV_FILE="${IBD_STAGING_SMOKE_ENV:-/etc/ibd-staging/synthetic-smoke.env}"
STATE_DIR="/var/lib/ibd-staging"
LAST_STABLE_FILE="${STATE_DIR}/last_stable_digest"
LOCK_FILE="/run/lock/ibd-staging-cd.lock"
IMAGE_REPO="ghcr.io/natanmaia-ops/integracao-bd-dominio"
DIGEST_RE='^sha256:[0-9a-f]{64}$'

mkdir -p "$STATE_DIR" /run/lock
exec 200>"$LOCK_FILE"
if ! flock -n 200; then
  echo "ERRO: operação concorrente de staging em andamento" >&2
  exit 1
fi

validate_digest() {
  local d="${1:-}"
  if [[ ! "$d" =~ $DIGEST_RE ]]; then
    echo "ERRO: digest OCI inválido: '$d'" >&2
    exit 1
  fi
}

check_db_compatibility() {
  local img="${1:-}"
  docker run --rm --pull=never --network none --user 0:0 \
    -v ibd-staging-ingestion:/ingestion:ro \
    -v ibd-staging-identity:/identity:ro \
    -v ibd-staging-panel:/panel:ro \
    "$img" python -c '
import sqlite3
with sqlite3.connect("file:/ingestion/state.sqlite3?mode=ro", uri=True) as db:
    uv = db.execute("PRAGMA user_version").fetchone()[0]
    assert uv == 3, f"ingestion user_version={uv} != 3"
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
with sqlite3.connect("file:/identity/identity.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
with sqlite3.connect("file:/panel/painel.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
print("STAGING_DB_COMPATIBILITY=PASS")
'
}

wait_for_deployed_digest() {
  local expected_ref="$1"
  local timeout_s="${2:-180}"
  local deadline=$(( $(date +%s) + timeout_s ))

  while [ "$(date +%s)" -lt "$deadline" ]; do
    local rx_cid web_cid
    rx_cid=$(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" --filter "label=com.docker.compose.service=https-receiver" | head -n1 || true)
    web_cid=$(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" --filter "label=com.docker.compose.service=web" | head -n1 || true)

    if [ -n "$rx_cid" ] && [ -n "$web_cid" ]; then
      local rx_img web_img rx_health web_health
      rx_img=$(docker inspect --format '{{.Config.Image}}' "$rx_cid" 2>/dev/null || true)
      web_img=$(docker inspect --format '{{.Config.Image}}' "$web_cid" 2>/dev/null || true)
      rx_health=$(docker inspect --format '{{.State.Health.Status}}' "$rx_cid" 2>/dev/null || true)
      web_health=$(docker inspect --format '{{.State.Health.Status}}' "$web_cid" 2>/dev/null || true)

      if [ "$rx_img" = "$expected_ref" ] && [ "$web_img" = "$expected_ref" ] && \
         [ "$rx_health" = "healthy" ] && [ "$web_health" = "healthy" ]; then
        echo "DEPLOYED_IMAGE_IDENTITY=PASS ($expected_ref)"
        return 0
      fi
    fi
    sleep 5
  done

  echo "ERRO: timeout aguardando $expected_ref ficar healthy em $PROJECT" >&2
  return 1
}

cmd="${1:-}"
shift || true

case "$cmd" in
  wait-and-verify)
    digest="${1:-}"
    validate_digest "$digest"
    expected_ref="${IMAGE_REPO}@${digest}"

    if [ ! -f "$SMOKE_ENV_FILE" ] || [ -L "$SMOKE_ENV_FILE" ]; then
      echo "ERRO: arquivo de credenciais sintéticas ausente: $SMOKE_ENV_FILE" >&2
      exit 1
    fi

    wait_for_deployed_digest "$expected_ref" 180
    check_db_compatibility "$expected_ref"

    # Carregar credenciais sintéticas somente em memória para verify_deployed_staging.py
    set -a
    # shellcheck disable=SC1090
    source "$SMOKE_ENV_FILE"
    set +a

    python3 "${CODE_DIR}/scripts/devops/verify_deployed_staging.py" \
      --compose-project "$PROJECT" \
      --compose-file "$COMPOSE_FILE"

    printf '%s\n' "$digest" > "${LAST_STABLE_FILE}.tmp"
    chmod 0644 "${LAST_STABLE_FILE}.tmp"
    mv "${LAST_STABLE_FILE}.tmp" "$LAST_STABLE_FILE"
    echo "VPS_LAST_STABLE_UPDATED=$digest"
    ;;

  verify-db)
    web_cid=$(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" --filter "label=com.docker.compose.service=web" | head -n1 || true)
    if [ -z "$web_cid" ]; then
      echo "ERRO: container web não encontrado em $PROJECT" >&2
      exit 1
    fi
    img=$(docker inspect --format '{{.Config.Image}}' "$web_cid")
    check_db_compatibility "$img"
    ;;

  last-stable)
    if [ -f "$LAST_STABLE_FILE" ]; then
      cat "$LAST_STABLE_FILE"
    else
      echo "NONE"
    fi
    ;;

  *)
    echo "Uso: $0 {wait-and-verify <sha256:64hex>|verify-db|last-stable}" >&2
    exit 2
    ;;
esac
