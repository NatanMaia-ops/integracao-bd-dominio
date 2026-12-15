#!/usr/bin/env bash
# Wrapper administrativo estrito para operações de staging (ibd-staging).
# Instalar como /usr/local/sbin/ibd-staging-ctl (0750 root:root) e autorizar
# via /etc/sudoers.d/ibd-staging-deploy sem conceder acesso ao socket Docker.
set -euo pipefail

APP_DIR="${IBD_STAGING_APP_DIR:-/opt/ibd-staging}"
ENV_FILE="${IBD_STAGING_ENV_FILE:-/etc/ibd-staging/staging.env}"
COMPOSE_BASE="${APP_DIR}/deploy/i25/compose.json"
COMPOSE_OVERRIDE="${APP_DIR}/deploy/staging/compose.staging.yml"
PROJECT_NAME="ibd-staging"
DIGEST_REGEX='^ghcr\.io/natanmaia-ops/integracao-bd-dominio@sha256:[0-9a-f]{64}$'

dc() {
  docker compose \
    -p "$PROJECT_NAME" \
    --env-file "$ENV_FILE" \
    -f "$COMPOSE_BASE" \
    -f "$COMPOSE_OVERRIDE" \
    "$@"
}

require_env_file() {
  if [ ! -f "$ENV_FILE" ] || [ -L "$ENV_FILE" ]; then
    echo "ERRO: staging.env ausente ou inválido em $ENV_FILE" >&2
    exit 1
  fi
}

check_isolation() {
  require_env_file
  # Garantir que nenhum volume/rede de staging omita o prefixo ibd-staging-
  local bad=0
  for key in IBD_PROXY_NETWORK IBD_RECEIVER_VOLUME IBD_CUSTODY_VOLUME IBD_INBOX_VOLUME \
             IBD_INGESTION_VOLUME IBD_RECEIPTS_VOLUME IBD_PANEL_VOLUME IBD_IDENTITY_VOLUME \
             IBD_BACKUP_VOLUME IBD_IDENTITY_BACKUP_VOLUME IBD_MACHINE_SECRET_VOLUME; do
    val=$(grep -E "^${key}=" "$ENV_FILE" | head -n1 | cut -d= -f2- || true)
    if [[ ! "$val" =~ ^ibd-staging- ]]; then
      echo "ERRO: $key deve usar prefixo ibd-staging- (atual: '$val')" >&2
      bad=1
    fi
  done
  local img
  img=$(grep -E '^IBD_IMAGE=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)
  if [[ ! "$img" =~ $DIGEST_REGEX ]]; then
    echo "ERRO: IBD_IMAGE deve estar fixada por digest OCI válido (atual: '$img')" >&2
    bad=1
  fi
  if [ "$bad" -ne 0 ]; then
    exit 1
  fi
  dc --profile importer --profile maintenance config --quiet
}

cmd="${1:-}"
shift || true

case "$cmd" in
  validate)
    check_isolation
    echo "STAGING_ISOLATION_AND_CONFIG=PASS"
    ;;

  init-storage)
    check_isolation
    # shellcheck disable=SC1090
    set -a; source "$ENV_FILE"; set +a
    for vol in "$IBD_RECEIVER_VOLUME" "$IBD_CUSTODY_VOLUME" "$IBD_INBOX_VOLUME" \
               "$IBD_INGESTION_VOLUME" "$IBD_RECEIPTS_VOLUME" "$IBD_PANEL_VOLUME" \
               "$IBD_IDENTITY_VOLUME" "$IBD_BACKUP_VOLUME" "$IBD_IDENTITY_BACKUP_VOLUME" \
               "$IBD_MACHINE_SECRET_VOLUME"; do
      docker volume inspect "$vol" >/dev/null 2>&1 || docker volume create "$vol" >/dev/null
    done
    docker network inspect "$IBD_PROXY_NETWORK" >/dev/null 2>&1 || \
      docker network create --internal "$IBD_PROXY_NETWORK" >/dev/null
    echo "STAGING_STORAGE_READY=PASS"
    ;;

  pull)
    digest_ref="${1:-}"
    if [[ ! "$digest_ref" =~ $DIGEST_REGEX ]]; then
      echo "ERRO: referência de imagem deve ser digest OCI completo (ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:<64hex>)" >&2
      exit 1
    fi
    docker pull "$digest_ref"
    ;;

  up)
    check_isolation
    dc up -d https-receiver web
    ;;

  stop)
    require_env_file
    dc stop https-receiver web
    ;;

  status)
    require_env_file
    dc ps
    ;;

  health)
    require_env_file
    for svc in https-receiver web; do
      cid=$(dc ps -q "$svc")
      if [ -z "$cid" ]; then
        echo "ERRO: serviço $svc não está em execução" >&2
        exit 1
      fi
      status=$(docker inspect --format '{{.State.Health.Status}}' "$cid")
      ports=$(docker inspect --format '{{json .NetworkSettings.Ports}}' "$cid")
      echo "$svc: health=$status ports=$ports"
      if [ "$status" != "healthy" ]; then
        exit 1
      fi
      if [ "$ports" != "{}" ] && [ "$ports" != "null" ]; then
        echo "ERRO: serviço $svc expôs portas publicamente: $ports" >&2
        exit 1
      fi
    done
    echo "STAGING_HEALTH_AND_ISOLATION=PASS"
    ;;

  import)
    check_isolation
    dc --profile importer run --rm importer
    ;;

  logs)
    require_env_file
    svc="${1:-}"
    case "$svc" in
      web|https-receiver)
        dc logs --tail 100 "$svc"
        ;;
      *)
        echo "ERRO: serviço permitido para logs: web | https-receiver" >&2
        exit 1
        ;;
    esac
    ;;

  *)
    echo "Uso: $0 {validate|init-storage|pull <digest>|up|stop|status|health|import|logs <web|https-receiver>}" >&2
    exit 2
    ;;
esac
