"""Testes estáticos de isolamento, limites e compatibilidade de staging (DEVOPS-04)."""

import ipaddress
import json
from pathlib import Path
import re

from cryptography import x509
import pytest

from scripts.devops import a1_common, init_staging_a1, verify_deployed_staging

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_BASE = ROOT / "deploy" / "i25" / "compose.json"
STAGING_DIR = ROOT / "deploy" / "staging"
STAGING_OVERRIDE = STAGING_DIR / "compose.staging.yml"
STAGING_EASYPANEL = STAGING_DIR / "compose.easypanel.yml"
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


def test_easypanel_compose_consolidates_a1_controls_isolation_and_digest():
    base = json.loads(COMPOSE_BASE.read_text(encoding="utf-8"))
    ep_text = STAGING_EASYPANEL.read_text(encoding="utf-8")

    assert "com.ibd.project: ibd-staging" in ep_text
    assert "ports:" not in ep_text
    assert "easypanel" not in ep_text.lower().split("services:", 1)[1]  # no easypanel network in compose spec
    assert ":?" not in ep_text, "compose.easypanel.yml must not require external env vars"
    assert "source: /etc/ibd-staging/session_secret" in ep_text
    assert "- 127.0.0.1\n" in ep_text
    assert 'IBD_ALLOW_SNAPSHOT_V3: "yes"' in ep_text
    assert "networks:\n  proxy:\n    name: ${IBD_PROXY_NETWORK:-ibd-staging-proxy}\n    internal: true" in ep_text
    assert "ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:" in ep_text

    # Every service from deploy/i25/compose.json must exist with A1 security controls and resource limits
    for svc, spec in base["services"].items():
        assert f"  {svc}:" in ep_text, f"missing service {svc} in compose.easypanel.yml"
        assert f'user: "{spec["user"]}"' in ep_text
    assert ep_text.count("read_only: true") >= len(base["services"])
    assert ep_text.count("no-new-privileges:true") >= len(base["services"])
    assert ep_text.count("mem_limit:") >= len(base["services"])
    assert ep_text.count("cpus:") >= len(base["services"])
    assert ep_text.count("pids_limit:") >= len(base["services"])
    assert "profiles:\n      - importer" in ep_text
    assert "profiles:\n      - maintenance" in ep_text

    # All declared staging volumes must default to ibd-staging-* and not reuse production
    for vol_name in base["volumes"]:
        assert re.search(rf"  {re.escape(vol_name)}:\n    name: \$\{{[A-Z0-9_]+:-ibd-staging-{re.escape(vol_name)}\}}", ep_text)


def test_create_tls_includes_dns_and_loopback_ip_in_san(tmp_path: Path):
    a1_common.create_tls(tmp_path)
    cert = x509.load_pem_x509_certificate((tmp_path / "cert.pem").read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns_names = set(san.get_values_for_type(x509.DNSName))
    ips = set(san.get_values_for_type(x509.IPAddress))
    assert {"ibd-smoke-proxy", "https-receiver", "localhost"} <= dns_names
    assert ipaddress.IPv4Address("127.0.0.1") in ips


def test_init_staging_volume_labels_and_idempotent_guards():
    args = init_staging_a1.build_volume_create_args(
        "ibd-staging-panel",
        compose_project="sped-c170-fixer_ibd-staging",
        compose_volume_key="panel",
    )
    assert "com.docker.compose.project=sped-c170-fixer_ibd-staging" in args
    assert "com.docker.compose.volume=panel" in args
    assert args[-1] == "ibd-staging-panel"

    assert "MACHINE_CREDENTIAL=preserved" in a1_common.RECEIVER_INIT_SCRIPT
    assert "INGESTION_DB=preserved" in a1_common.RECEIVER_INIT_SCRIPT
    assert "INCIDENTS_HISTORY=preserved" in a1_common.APP_INIT_SCRIPT
    assert "PANEL_DB=preserved" in a1_common.APP_INIT_SCRIPT
    assert "IDENTITY_DB=preserved" in a1_common.APP_INIT_SCRIPT
    assert "CREATE TABLE IF NOT EXISTS snapshot_meta" in a1_common.APP_INIT_SCRIPT
    assert "A1_STATE_VERIFICATION=PASS" in a1_common.PRE_DEPLOY_VERIFY_SCRIPT

    with pytest.raises(RuntimeError, match="ibd-staging-"):
        init_staging_a1.main(["--volume-prefix", "prod-"])


def test_verify_deployed_staging_guards_and_compose_args(monkeypatch):
    find_args = verify_deployed_staging.build_find_service_args("sped-c170-fixer_ibd-staging", "web")
    assert "label=com.docker.compose.project=sped-c170-fixer_ibd-staging" in find_args
    assert "label=com.docker.compose.service=web" in find_args

    imp_args = verify_deployed_staging.build_importer_compose_args(
        "sped-c170-fixer_ibd-staging",
        STAGING_EASYPANEL,
    )
    assert imp_args[:4] == ["compose", "-p", "sped-c170-fixer_ibd-staging", "-f"]
    assert imp_args[-4:] == ["run", "--rm", "--no-deps", "importer"]

    assert "IBD_A1_LOCAL_TLS_RELAY" in a1_common.HTTPS_SEND_SCRIPT
    assert "IBD_A1_WEB_USER" in a1_common.WEB_VALIDATE_SCRIPT

    with pytest.raises(RuntimeError, match="ibd-staging-"):
        verify_deployed_staging.main(["--network", "easypanel"])

    monkeypatch.delenv("IBD_STAGING_MACHINE_HEX", raising=False)
    monkeypatch.delenv("IBD_STAGING_WEB_PASS", raising=False)
    with pytest.raises(RuntimeError, match="IBD_STAGING_MACHINE_HEX"):
        verify_deployed_staging.main(["--compose-project", "sped-c170-fixer_ibd-staging"])
