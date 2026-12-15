#!/usr/bin/env bash
# Wrapper restrito (root:root 0750) para homologação pós-deploy e rollback de staging na VPS.
# Opera exclusivamente a partir de componentes aprovados em /usr/local/lib/ibd-staging-cd,
# sem executar código do checkout mutável do Easypanel e sem aceitar overrides por env.
set -euo pipefail

readonly PROJECT="sped-c170-fixer_ibd-staging"
readonly TRUSTED_DIR="/usr/local/lib/ibd-staging-cd"
readonly COMPOSE_FILE="${TRUSTED_DIR}/compose.easypanel.yml"
readonly VERIFY_SCRIPT="${TRUSTED_DIR}/verify_deployed_staging.py"
readonly SMOKE_ENV_FILE="/etc/ibd-staging/synthetic-smoke.env"
readonly STATE_DIR="/var/lib/ibd-staging"
readonly LAST_STABLE_FILE="${STATE_DIR}/last_stable_digest"
readonly LOCK_FILE="/run/lock/ibd-staging-cd.lock"
readonly IMAGE_REPO="ghcr.io/natanmaia-ops/integracao-bd-dominio"
readonly DIGEST_RE='^sha256:[0-9a-f]{64}$'

mkdir -p "$STATE_DIR" /run/lock
exec 200>"$LOCK_FILE"
if ! flock -n 200; then
  echo "ERRO: operação concorrente de staging em andamento" >&2
  exit 1
fi

validate_digest() {
  local d="${1:-}"
  if [[ ! "$d" =~ $DIGEST_RE ]]; then
    echo "ERRO: digest OCI inválido" >&2
    exit 2
  fi
}

check_trusted_boundary() {
  python3 - "$TRUSTED_DIR" "$COMPOSE_FILE" "$VERIFY_SCRIPT" "${TRUSTED_DIR}/a1_common.py" <<'PY'
import os, stat, sys

trusted_dir = sys.argv[1]
files = sys.argv[2:]

d_st = os.lstat(trusted_dir)
if not stat.S_ISDIR(d_st.st_mode) or d_st.st_uid != 0 or d_st.st_gid != 0 or (stat.S_IMODE(d_st.st_mode) & 0o022):
    raise SystemExit(f"ERRO: diretório protegido inválido: {trusted_dir}")

for f in files:
    st = os.lstat(f)
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_nlink != 1
        or st.st_uid != 0
        or st.st_gid != 0
        or (stat.S_IMODE(st.st_mode) & 0o022)
    ):
        raise SystemExit(f"ERRO: componente protegido inválido: {f}")
PY
}

check_db_compatibility_with_image() {
  local target_ref="$1"
  if ! docker image inspect "$target_ref" >/dev/null 2>&1; then
    docker pull "$target_ref" >/dev/null
  fi
  local repo_digests
  repo_digests=$(docker image inspect --format '{{json .RepoDigests}}' "$target_ref")
  if [[ "$repo_digests" != *"\"${target_ref}\""* ]]; then
    echo "ERRO: RepoDigests da imagem não corresponde ao artefato aprovado $target_ref" >&2
    exit 1
  fi

  # 1. Ingestion (UID:GID 10003:10003, dir 0700, db 0600, volume :ro exclusivo)
  docker run --rm --pull=never --network none --user 10003:10003 \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --pids-limit 32 --memory 256m \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
    -v ibd-staging-ingestion:/ingestion:ro \
    "$target_ref" python -c '
import sqlite3
from integracao_bd_dominio.ingestion_state import IngestionState

with sqlite3.connect("file:/ingestion/state.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA application_id").fetchone()[0] == 1229080649
    assert db.execute("PRAGMA user_version").fetchone()[0] == 3
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
IngestionState("/ingestion/state.sqlite3").is_published("00000000-0000-4000-8000-000000000000")
print("INGESTION_DB_COMPATIBILITY=PASS")
'

  # 2. Identity (UID:GID 10001:10001, dir 0700, db 0600, volume :ro exclusivo)
  # IdentityStore._connect() abre com ?mode=rw; validamos em :ro e exercitamos IdentityStore sobre cópia efêmera em /tmp.
  docker run --rm --pull=never --network none --user 10001:10001 \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --pids-limit 32 --memory 256m \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
    -v ibd-staging-identity:/identity:ro \
    "$target_ref" python -c '
import shutil, sqlite3
from integracao_bd_dominio.identity_store import IdentityStore

with sqlite3.connect("file:/identity/identity.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA application_id").fetchone()[0] == 1229079625
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
shutil.copyfile("/identity/identity.sqlite3", "/tmp/identity.sqlite3")
store = IdentityStore("/tmp/identity.sqlite3")
assert store.get_by_login("staging-admin") is not None or store.get_user(1) is None
print("IDENTITY_DB_COMPATIBILITY=PASS")
'

  # 3. Panel (UID:GID 10001:10001, dir 0750 10002:10001, db 0640 10002:10001, volume :ro exclusivo)
  docker run --rm --pull=never --network none --user 10001:10001 \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --pids-limit 32 --memory 256m \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
    -v ibd-staging-panel:/panel:ro \
    "$target_ref" python -c '
import sqlite3
from integracao_bd_dominio import snapshots

with sqlite3.connect("file:/panel/painel.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    cols = {
        t: {r[1] for r in db.execute(f"PRAGMA table_info({t})").fetchall()}
        for t in ("snapshot_meta", "snapshot_rows", "import_audit", "receiver_update_failure", "snapshot_integrity")
    }
    assert {"snapshot_id", "version", "generated_at", "imported_at"} <= cols["snapshot_meta"]
    assert {"kind", "key", "payload"} <= cols["snapshot_rows"]
snapshots.load_snapshot("/panel/painel.sqlite3", allow_v3=True)
print("PANEL_DB_COMPATIBILITY=PASS")
'

  print_consolidated="STAGING_TARGET_DB_COMPATIBILITY=PASS"
  echo "$print_consolidated"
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
        local rx_digests web_digests
        rx_digests=$(docker image inspect --format '{{json .RepoDigests}}' "$rx_img" 2>/dev/null || true)
        web_digests=$(docker image inspect --format '{{json .RepoDigests}}' "$web_img" 2>/dev/null || true)
        if [[ "$rx_digests" == *"\"${expected_ref}\""* ]] && [[ "$web_digests" == *"\"${expected_ref}\""* ]]; then
          echo "DEPLOYED_IMAGE_IDENTITY=PASS ($expected_ref)"
          return 0
        fi
      fi
    fi
    sleep 5
  done

  echo "ERRO: timeout aguardando $expected_ref ficar healthy em $PROJECT" >&2
  return 1
}

run_verify_with_safe_env() {
  python3 - "$SMOKE_ENV_FILE" "$VERIFY_SCRIPT" "$PROJECT" "$COMPOSE_FILE" <<'PY'
import os
import re
import stat
import subprocess
import sys

env_path, verify_script, project, compose_file = sys.argv[1:5]
st = os.lstat(env_path)
if (
    not stat.S_ISREG(st.st_mode)
    or st.st_nlink != 1
    or st.st_uid != 0
    or st.st_gid != 0
    or stat.S_IMODE(st.st_mode) != 0o600
):
    raise SystemExit("ERRO: synthetic-smoke.env deve ser arquivo regular 0600 root:root sem hardlinks/symlinks")

parsed = {}
with open(env_path, "r", encoding="ascii") as fh:
    for raw in fh:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, val = line.partition("=")
        if not sep or key not in ("IBD_STAGING_MACHINE_HEX", "IBD_STAGING_WEB_PASS"):
            raise SystemExit(f"ERRO: chave não permitida em synthetic-smoke.env: {key}")
        parsed[key] = val

if not re.fullmatch(r"[0-9a-f]{64}", parsed.get("IBD_STAGING_MACHINE_HEX", "")):
    raise SystemExit("ERRO: IBD_STAGING_MACHINE_HEX inválido")
if len(parsed.get("IBD_STAGING_WEB_PASS", "")) < 8:
    raise SystemExit("ERRO: IBD_STAGING_WEB_PASS ausente ou curto")

child_env = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "IBD_STAGING_MACHINE_HEX": parsed["IBD_STAGING_MACHINE_HEX"],
    "IBD_STAGING_WEB_PASS": parsed["IBD_STAGING_WEB_PASS"],
}
res = subprocess.run(
    [
        sys.executable,
        verify_script,
        "--compose-project",
        project,
        "--compose-file",
        compose_file,
    ],
    env=child_env,
)
sys.exit(res.returncode)
PY
}

if [ "$#" -lt 1 ]; then
  echo "Uso: $0 {wait-and-verify <sha256:64hex>|verify-db <sha256:64hex>|last-stable}" >&2
  exit 2
fi

cmd="$1"
shift

case "$cmd" in
  wait-and-verify)
    [ "$#" -eq 1 ] || { echo "ERRO: wait-and-verify exige exatamente 1 argumento" >&2; exit 2; }
    validate_digest "$1"
    check_trusted_boundary
    expected_ref="${IMAGE_REPO}@$1"
    wait_for_deployed_digest "$expected_ref" 180
    check_db_compatibility_with_image "$expected_ref"
    run_verify_with_safe_env
    printf '%s\n' "$1" > "${LAST_STABLE_FILE}.tmp"
    chmod 0644 "${LAST_STABLE_FILE}.tmp"
    mv "${LAST_STABLE_FILE}.tmp" "$LAST_STABLE_FILE"
    echo "VPS_LAST_STABLE_UPDATED=$1"
    ;;

  verify-db)
    [ "$#" -eq 1 ] || { echo "ERRO: verify-db exige exatamente 1 argumento" >&2; exit 2; }
    validate_digest "$1"
    check_db_compatibility_with_image "${IMAGE_REPO}@$1"
    ;;

  last-stable)
    [ "$#" -eq 0 ] || { echo "ERRO: last-stable não aceita argumentos" >&2; exit 2; }
    if [ -f "$LAST_STABLE_FILE" ]; then
      cat "$LAST_STABLE_FILE"
    else
      echo "NONE"
    fi
    ;;

  *)
    echo "Uso: $0 {wait-and-verify <sha256:64hex>|verify-db <sha256:64hex>|last-stable}" >&2
    exit 2
    ;;
esac
