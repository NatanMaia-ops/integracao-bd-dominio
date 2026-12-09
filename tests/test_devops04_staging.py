"""Testes estáticos de isolamento, limites e compatibilidade de staging (DEVOPS-04)."""

import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_BASE = ROOT / "deploy" / "i25" / "compose.json"
STAGING_DIR = ROOT / "deploy" / "staging"
STAGING_OVERRIDE = STAGING_DIR / "compose.staging.yml"
STAGING_ENV = STAGING_DIR / "staging.env.example"
STAGING_CTL = STAGING_DIR / "ibd-staging-ctl.sh"


def _parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, _, val = stripped.partition("=")
        values[key.strip()] = val.strip()
    return values


def test_staging_env_isolates_project_volumes_network_and_pins_digest():
    env = _parse_env(STAGING_ENV)
    assert env["COMPOSE_PROJECT_NAME"] == "ibd-staging"
    assert re.fullmatch(
        r"ghcr\.io/natanmaia-ops/integracao-bd-dominio@sha256:[0-9a-f]{64}",
        env["IBD_IMAGE"],
    )
    assert env["IBD_PROXY_NETWORK"].startswith("ibd-staging-")

    volume_keys = [
        "IBD_RECEIVER_VOLUME",
        "IBD_CUSTODY_VOLUME",
        "IBD_INBOX_VOLUME",
        "IBD_INGESTION_VOLUME",
        "IBD_RECEIPTS_VOLUME",
        "IBD_PANEL_VOLUME",
        "IBD_IDENTITY_VOLUME",
        "IBD_BACKUP_VOLUME",
        "IBD_IDENTITY_BACKUP_VOLUME",
        "IBD_MACHINE_SECRET_VOLUME",
    ]
    seen_volumes = set()
    for key in volume_keys:
        val = env[key]
        assert val.startswith("ibd-staging-"), f"{key} must use ibd-staging- prefix"
        assert "prod" not in val.lower()
        assert val not in seen_volumes, f"duplicate staging volume: {val}"
        seen_volumes.add(val)

    assert env["IBD_SESSION_SECRET_FILE"].startswith("/etc/ibd-staging/")


def test_staging_override_matches_base_services_with_resource_limits_and_no_ports():
    base = json.loads(COMPOSE_BASE.read_text(encoding="utf-8"))
    override_text = STAGING_OVERRIDE.read_text(encoding="utf-8")

    # Ensure every service in deploy/i25/compose.json has staging resource limits and no public ports
    for svc in base["services"]:
        assert f"  {svc}:" in override_text, f"missing staging override for {svc}"
        assert "ports" not in base["services"][svc]
    assert "ports:" not in override_text
    assert "mem_limit:" in override_text
    assert "cpus:" in override_text
    assert "pids_limit:" in override_text
    assert "com.ibd.project: ibd-staging" in override_text


def test_staging_ctl_enforces_isolation_and_no_docker_socket_exposure():
    ctl = STAGING_CTL.read_text(encoding="utf-8")
    assert 'PROJECT_NAME="ibd-staging"' in ctl
    assert "^ghcr\\.io/natanmaia-ops/integracao-bd-dominio@sha256:[0-9a-f]{64}$" in ctl
    assert "down -v" not in ctl
    assert "docker.sock" not in ctl
    assert "usermod" not in ctl
