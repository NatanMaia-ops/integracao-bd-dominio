"""Testes unitários e estáticos do pipeline de Continuous Delivery e rollback (DEVOPS-05)."""

from pathlib import Path
import shutil

import pytest

from scripts.devops import cd_staging, verify_deployed_staging

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "deploy-staging.yml"
CD_CTL = ROOT / "deploy" / "staging" / "ibd-staging-cd-ctl.sh"
LAST_STABLE = ROOT / "deploy" / "staging" / "last-stable.json"
EASYPANEL_COMPOSE = ROOT / "deploy" / "staging" / "compose.easypanel.yml"


def test_cd_staging_digest_validation_and_idempotent_update(tmp_path: Path):
    with pytest.raises(ValueError, match="Digest OCI inválido"):
        cd_staging.validate_digest("latest")

    compose_copy = tmp_path / "compose.easypanel.yml"
    shutil.copyfile(EASYPANEL_COMPOSE, compose_copy)

    new_digest = "sha256:" + ("a" * 64)
    assert cd_staging.update_compose_digest(compose_copy, new_digest) is True
    assert cd_staging.update_compose_digest(compose_copy, new_digest) is False
    updated_text = compose_copy.read_text(encoding="utf-8")
    assert updated_text.count(f"ghcr.io/natanmaia-ops/integracao-bd-dominio@{new_digest}") == 6


def test_cd_staging_record_and_read_last_stable(tmp_path: Path):
    baseline = cd_staging.read_last_stable(LAST_STABLE)
    assert baseline["digest"].startswith("sha256:")
    assert baseline["schema_compatibility"]["ingestion_user_version"] == 3

    stable_file = tmp_path / "last-stable.json"
    digest = "sha256:" + ("b" * 64)
    cd_staging.record_last_stable(stable_file, digest=digest, commit_sha="1234567890abcdef")
    loaded = cd_staging.read_last_stable(stable_file)
    assert loaded["digest"] == digest
    assert loaded["commit_sha"] == "1234567890abcdef"


def test_deploy_staging_workflow_enforces_gates_concurrency_https_and_rollback():
    wf = WORKFLOW.read_text(encoding="utf-8")
    assert "group: deploy-staging" in wf
    assert "cancel-in-progress: false" in wf
    assert "environment: staging" in wf
    assert "[skip ci]" in wf
    assert "https://" in wf
    assert "StrictHostKeyChecking=yes" in wf
    assert "verify_deployed_staging.py" not in wf or "ibd-staging-cd-ctl wait-and-verify" in wf
    assert "deploy/i25/compose.json" not in wf
    assert "branches: [main]" not in wf and "- main" not in wf


def test_cd_ctl_enforces_lock_digest_and_db_compatibility():
    ctl = CD_CTL.read_text(encoding="utf-8")
    assert "flock -n" in ctl
    assert "^sha256:[0-9a-f]{64}$" in ctl
    assert 'readonly PROJECT="sped-c170-fixer_ibd-staging"' in ctl
    assert 'readonly TRUSTED_DIR="/usr/local/lib/ibd-staging-cd"' in ctl
    assert "source " not in ctl
    assert "st.st_uid != 0" in ctl and "0o600" in ctl
    assert '[ "$#" -eq 1 ]' in ctl and '[ "$#" -eq 0 ]' in ctl
    assert "IngestionState" in ctl and "IdentityStore" in ctl and "snapshots.load_snapshot" in ctl
    assert "down -v" not in ctl
    assert "docker.sock" not in ctl

    build_wf = (ROOT / ".github" / "workflows" / "build-ghcr.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/deploy-staging.yml" in build_wf
    assert "STAGING_CD_ENABLED" in build_wf


def test_cd_final_hardening_order_trusted_boundary_and_rollback_scenarios():
    # 1. Importer usa exatamente o digest implantado via IBD_IMAGE e containers isolados
    imp_env = verify_deployed_staging.build_importer_env(
        "ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:" + ("c" * 64)
    )
    assert imp_env["IBD_IMAGE"].endswith("c" * 64)
    v_text = (ROOT / "scripts" / "devops" / "verify_deployed_staging.py").read_text(encoding="utf-8")
    assert '"--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"' in v_text

    # 2. Ordem estrita no workflow: SSH -> gate rollback manual -> pin digest -> webhook -> auto-rollback
    wf = WORKFLOW.read_text(encoding="utf-8")
    idx_ssh = wf.index("Configure and validate restricted SSH before mutating Compose or triggering webhook")
    idx_manual_gate = wf.index("Run DB compatibility gate before manual rollback")
    idx_pin = wf.index("Pin digest in compose.easypanel.yml without triggering CI loop")
    idx_webhook = wf.index("Trigger Easypanel staging webhook over HTTPS")
    idx_auto_rb = wf.index("Automatic rollback to last stable digest on failure")
    assert idx_ssh < idx_manual_gate < idx_pin < idx_webhook < idx_auto_rb
    assert "verify-db ${TARGET_DIGEST}" in wf
    assert "verify-db ${PREV_STABLE}" in wf

    # 3. Fronteira protegida e isolamento do container de verificação no wrapper
    ctl = CD_CTL.read_text(encoding="utf-8")
    assert "0o022" in ctl and "S_ISDIR" in ctl and "S_ISREG" in ctl
    assert "RepoDigests" in ctl
    assert "--pids-limit 32 --memory 256m" in ctl
    assert "--user 10003:10003" in ctl
    assert ctl.count("--user 10001:10001") >= 2
    assert "--user 0:0" not in ctl
    assert "INGESTION_DB_COMPATIBILITY=PASS" in ctl
    assert "IDENTITY_DB_COMPATIBILITY=PASS" in ctl
    assert "PANEL_DB_COMPATIBILITY=PASS" in ctl
    assert "STAGING_TARGET_DB_COMPATIBILITY=PASS" in ctl
    assert 'shutil.copyfile("/identity/identity.sqlite3", "/tmp/identity.sqlite3")' in ctl

    # 4. Registro inicial da versão estável homologada no DEVOPS-04
    stable = cd_staging.read_last_stable(LAST_STABLE)
    assert stable["digest"] == "sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636"
