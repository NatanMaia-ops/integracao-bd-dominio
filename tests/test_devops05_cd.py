"""Testes unitários e estáticos do pipeline de Continuous Delivery e rollback (DEVOPS-05)."""

from pathlib import Path
import shutil

import pytest

from scripts.devops import cd_staging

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
