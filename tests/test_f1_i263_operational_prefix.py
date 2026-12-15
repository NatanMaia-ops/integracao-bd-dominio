"""Testes direcionados F1-A: adaptação segura de prefixo operacional nos scripts i263_*."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import i263_install_fresh as install_fresh
import i263_prepare_fresh as prepare_fresh
import i263_start_fresh as start_fresh

OP_PREFIX = "ibd-prod-"
OP_PROJECT = "ibd-prod"
OP_IMAGE = "ibd-panel:20261207-prod"
OP_IMAGE_ID = "sha256:" + "b" * 64
OP_NET = "ibd-prod-net"
OP_PROXY_IP = "10.88.0.10"
OP_ADMIN = "admin-ibd"
OP_SENDER = "ibd-office-sender-01"
OP_KEY_ID = "k20261207"
OP_COMPANIES = [6, 12]


def _compose_config(names: dict[str, str], session: Path, *, image: str = OP_IMAGE, network: str = OP_NET) -> dict:
    return {
        "volumes": {k: {"name": v, "external": True} for k, v in names.items()},
        "networks": {"proxy": {"external": True, "name": network}},
        "services": {
            "web": {
                "image": image,
                "user": "10001:10001",
                "read_only": True,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "networks": {"proxy": {}},
                "volumes": [
                    {"type": "volume", "source": "panel", "target": "/panel", "read_only": True},
                    {"type": "volume", "source": "identity", "target": "/identity", "read_only": False},
                    {
                        "type": "bind",
                        "source": str(session),
                        "target": "/run/secrets/session_secret",
                        "read_only": True,
                    },
                ],
            },
            "https-receiver": {
                "image": image,
                "user": "10003:10003",
                "read_only": True,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "networks": {"proxy": {}},
                "volumes": [
                    {"type": "volume", "source": "inbox", "target": "/inbox", "read_only": False},
                    {"type": "volume", "source": "ingestion", "target": "/ingestion", "read_only": False},
                    {"type": "volume", "source": "receipts", "target": "/receipts", "read_only": True},
                    {"type": "volume", "source": "machine-secret", "target": "/run/secrets", "read_only": True},
                ],
            },
            "importer": {
                "image": image,
                "network_mode": "none",
                "user": "10002:10002",
                "group_add": ["10001", "10003"],
                "read_only": True,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "volumes": [
                    {"type": "volume", "source": "receiver", "target": "/receiver", "read_only": False},
                    {"type": "volume", "source": "inbox", "target": "/receiver/inbox", "read_only": False},
                    {"type": "volume", "source": "custody", "target": "/custody", "read_only": False},
                    {"type": "volume", "source": "receipts", "target": "/receipts", "read_only": False},
                    {"type": "volume", "source": "panel", "target": "/panel", "read_only": False},
                ],
            },
            "maintenance": {"image": image, "network_mode": "none"},
            "identity-backup": {"image": image, "network_mode": "none"},
            "ingestion-maintenance": {"image": image, "network_mode": "none"},
        },
    }


def _make_root(tmp_path: Path) -> Path:
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "deploy" / "i25").mkdir(parents=True)
    (tmp_path / "deploy" / "i25" / "compose.json").write_text("{}", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("bad_prefix", ["", "ibd", "ibd-prod", "IBD-PROD-", "ibd_prod-", "-ibd-prod-", "a-"])
def test_invalid_operational_prefix_rejected(bad_prefix):
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_PREFIX"):
        prepare_fresh.operational_names(bad_prefix, bad_prefix)


def test_missing_or_mismatched_operational_authorization_refused():
    with pytest.raises(ValueError, match="EXPLICIT_OPERATIONAL_PREFIX_AUTHORIZATION_REQUIRED"):
        prepare_fresh.operational_names(OP_PREFIX, None)
    with pytest.raises(ValueError, match="EXPLICIT_OPERATIONAL_PREFIX_AUTHORIZATION_REQUIRED"):
        prepare_fresh.operational_names(OP_PREFIX, "ibd-other-")


@pytest.mark.parametrize(
    "protected",
    [
        "ibd-i263-lab-20261205-r05-",
        "ibd-restore-synthetic-01-",
        "easypanel-prod-",
        "sped-c170-fixer-v2-",
        "traefik-edge-",
        "rustdesk-srv-",
        "openbot-main-",
        "evolution-api-",
    ],
)
def test_protected_prefix_collision_refused(protected):
    with pytest.raises(ValueError, match="PROTECTED_PREFIX_COLLISION"):
        prepare_fresh.operational_names(protected, protected)


@pytest.mark.parametrize("bad_net", ["easypanel", "bridge", "host", "none", "ingress", "traefik-net", "openbot-net"])
def test_protected_network_collision_refused(bad_net):
    with pytest.raises(ValueError, match="PROTECTED_NETWORK_COLLISION"):
        prepare_fresh.validate_operational_params(
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=bad_net,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
        )


@pytest.mark.parametrize("bad_ip", ["", "*", "0.0.0.0/0", "::/0", "not-an-ip", "999.1.1.1"])
def test_invalid_trusted_proxy_ip_refused(bad_ip):
    with pytest.raises(ValueError, match="INVALID_TRUSTED_PROXY_IP"):
        prepare_fresh.validate_operational_params(
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=bad_ip,
            admin_login=OP_ADMIN,
        )


def test_synthetic_defaults_rejected_in_operational_mode():
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_ADMIN_LOGIN"):
        prepare_fresh.validate_operational_params(
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login="admin-lab",
        )
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_SENDER_ID"):
        prepare_fresh.validate_operational_params(
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
            sender_id="synthetic-sender",
            key_id=OP_KEY_ID,
            companies=OP_COMPANIES,
            require_credential=True,
        )
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_KEY_ID"):
        prepare_fresh.validate_operational_params(
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
            sender_id=OP_SENDER,
            key_id="key",
            companies=OP_COMPANIES,
            require_credential=True,
        )
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_COMPANIES"):
        prepare_fresh.validate_operational_params(
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
            sender_id=OP_SENDER,
            key_id=OP_KEY_ID,
            companies=[],
            require_credential=True,
        )


def test_exclusive_mode_between_lab_id_and_operational_prefix(tmp_path):
    root = _make_root(tmp_path)
    docker = Mock()
    with pytest.raises(ValueError, match="EXCLUSIVE_TARGET_MODE_REQUIRED"):
        prepare_fresh.prepare(
            docker,
            root,
            "20261205-r05",
            operational_prefix=OP_PREFIX,
            authorized_operational_prefix=OP_PREFIX,
        )
    with pytest.raises(ValueError, match="EXCLUSIVE_TARGET_MODE_REQUIRED"):
        prepare_fresh.prepare(docker, root)
    docker.image_check.assert_not_called()


def test_operational_prepare_dry_run_and_apply_then_start_preflight_and_gate_refusal(tmp_path):
    root = _make_root(tmp_path)
    project, prefix, names = prepare_fresh.operational_names(OP_PREFIX, OP_PREFIX)
    runtime = root / "artifacts" / (project + "-runtime")

    # 1) Dry-run operacional: não cria diretório runtime nem volumes.
    docker_dry = Mock()
    docker_dry.volume_inventory.return_value = False
    rc = prepare_fresh.prepare(
        docker_dry,
        root,
        apply=False,
        operational_prefix=OP_PREFIX,
        authorized_operational_prefix=OP_PREFIX,
        image=OP_IMAGE,
        image_id=OP_IMAGE_ID,
        proxy_network=OP_NET,
        trusted_proxy_ip=OP_PROXY_IP,
        admin_login=OP_ADMIN,
    )
    assert rc == 2
    assert not runtime.exists()
    docker_dry.image_check.assert_called_once_with(image=OP_IMAGE, image_id=OP_IMAGE_ID)
    docker_dry.volume_inventory.assert_called_once_with(project, names, environment="operational")
    docker_dry.create_volumes.assert_not_called()

    # 2) Apply exige confirmação explícita de custódia operacional.
    with pytest.raises(ValueError, match="EXPLICIT_OPERATIONAL_CUSTODY_REVIEW_REQUIRED"):
        prepare_fresh.prepare(
            docker_dry,
            root,
            apply=True,
            confirm_custody=False,
            operational_prefix=OP_PREFIX,
            authorized_operational_prefix=OP_PREFIX,
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
            sender_id=OP_SENDER,
            key_id=OP_KEY_ID,
            companies=OP_COMPANIES,
        )

    # 3) Apply operacional completo com Docker simulado.
    helper_calls = []

    def fake_run(*args, **_kwargs):
        if args and args[0] == "compose":
            return json.dumps(_compose_config(names, runtime / "session_secret"))
        return ""

    def fake_helper(vol_map, code, **kwargs):
        helper_calls.append((vol_map, code, kwargs))
        if "POSIX_LAYOUT=PASS" in code:
            return "POSIX_LAYOUT=PASS\n"
        if "INCIDENT_HISTORY_INITIALIZED=PASS" in code:
            return "INCIDENT_HISTORY_INITIALIZED=PASS\n"
        if "INGESTION_INITIALIZED=PASS" in code:
            return "INGESTION_INITIALIZED=PASS\n"
        if "MACHINE_CREDENTIAL_CREATED=PASS" in code:
            assert repr(OP_SENDER) in code
            assert repr(OP_KEY_ID) in code
            assert repr(OP_COMPANIES) in code
            return "MACHINE_CREDENTIAL_CREATED=PASS\n"
        if "RECEIVER_FACTORY_AND_EFFECTIVE_PERMISSIONS=PASS" in code:
            return "RECEIVER_FACTORY_AND_EFFECTIVE_PERMISSIONS=PASS\n"
        if "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS" in code:
            assert repr(OP_ADMIN) in code
            return "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS\n"
        if "PREPARED_LAYOUT_AND_THREE_SQLITE=PASS" in code:
            return "PREPARED_LAYOUT_AND_THREE_SQLITE=PASS\n"
        return ""

    docker_apply = Mock()
    docker_apply.volume_inventory.side_effect = [False, True, True]
    docker_apply.run.side_effect = fake_run
    docker_apply.helper.side_effect = fake_helper

    with (
        patch.object(sys.stdin, "isatty", return_value=True),
        patch.object(sys.stdout, "isatty", return_value=True),
        patch.object(sys.stderr, "isatty", return_value=True),
    ):
        rc = prepare_fresh.prepare(
            docker_apply,
            root,
            apply=True,
            confirm_custody=True,
            operational_prefix=OP_PREFIX,
            authorized_operational_prefix=OP_PREFIX,
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
            sender_id=OP_SENDER,
            key_id=OP_KEY_ID,
            companies=OP_COMPANIES,
        )
    assert rc == 0
    docker_apply.create_volumes.assert_called_once_with(project, names, environment="operational")
    assert any(
        kwargs.get("module") and "--login" in kwargs["module"] and OP_ADMIN in kwargs["module"]
        for _, _, kwargs in helper_calls
    )
    assert all(kwargs.get("image_id") == OP_IMAGE_ID for _, _, kwargs in helper_calls)

    marker = json.loads((runtime / "PREPARED_AWAITING_FIRST_IMPORT.json").read_text(encoding="utf-8"))
    assert marker["environment"] == "operational"
    assert marker["scope"] == "authorized_operational"
    assert marker["startup_authorized"] is False
    assert marker["image"] == OP_IMAGE
    assert marker["image_id"] == OP_IMAGE_ID
    assert marker["proxy_network"] == OP_NET
    assert marker["trusted_proxy_ip"] == OP_PROXY_IP
    assert marker["admin_login"] == OP_ADMIN
    assert marker["compose_sha256"] == hashlib.sha256(
        (root / "deploy" / "i25" / "compose.json").read_bytes()
    ).hexdigest()

    # 4) i263_start_fresh em modo operacional: preflight passa (rc=2), --apply é recusado fail-closed.
    docker_start = Mock()
    docker_start.volume_inventory.return_value = True
    docker_start.run.side_effect = fake_run
    docker_start.helper.side_effect = fake_helper

    rc_start = start_fresh.execute(
        docker_start,
        root,
        apply=False,
        operational_prefix=OP_PREFIX,
        authorized_operational_prefix=OP_PREFIX,
        image=OP_IMAGE,
        image_id=OP_IMAGE_ID,
        proxy_network=OP_NET,
        trusted_proxy_ip=OP_PROXY_IP,
        admin_login=OP_ADMIN,
    )
    assert rc_start == 2
    docker_start.image_check.assert_called_once_with(image=OP_IMAGE, image_id=OP_IMAGE_ID)
    docker_start.volume_inventory.assert_called_once_with(project, names, environment="operational")

    with pytest.raises(ValueError, match="OPERATIONAL_SYNTHETIC_GATE_REFUSED"):
        start_fresh.execute(
            docker_start,
            root,
            apply=True,
            operational_prefix=OP_PREFIX,
            authorized_operational_prefix=OP_PREFIX,
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
        )


def test_operational_install_fresh_preflight_passes_and_apply_refused(tmp_path):
    root = _make_root(tmp_path)
    docker = Mock()
    docker.run.return_value = ""
    docker.volume_inventory.return_value = False

    rc = install_fresh.execute(
        docker,
        root,
        apply=False,
        operational_prefix=OP_PREFIX,
        authorized_operational_prefix=OP_PREFIX,
        image=OP_IMAGE,
        image_id=OP_IMAGE_ID,
        proxy_network=OP_NET,
        trusted_proxy_ip=OP_PROXY_IP,
        admin_login=OP_ADMIN,
    )
    assert rc == 2

    with pytest.raises(ValueError, match="OPERATIONAL_SYNTHETIC_INSTALL_REFUSED"):
        install_fresh.execute(
            docker,
            root,
            apply=True,
            operational_prefix=OP_PREFIX,
            authorized_operational_prefix=OP_PREFIX,
            image=OP_IMAGE,
            image_id=OP_IMAGE_ID,
            proxy_network=OP_NET,
            trusted_proxy_ip=OP_PROXY_IP,
            admin_login=OP_ADMIN,
        )


def test_check_volume_enforces_environment_label():
    info = {
        "Name": "ibd-prod-panel",
        "Driver": "local",
        "Labels": {
            "ibd.environment": "synthetic",
            "ibd.installation": "ibd-prod",
            "ibd.component": "panel",
        },
    }
    with pytest.raises(ValueError, match="OPERATIONAL_LABEL_REQUIRED"):
        prepare_fresh.check_volume(info, "ibd-prod-panel", "ibd-prod", "panel", environment="operational")
    info["Labels"]["ibd.environment"] = "operational"
    prepare_fresh.check_volume(info, "ibd-prod-panel", "ibd-prod", "panel", environment="operational")
    with pytest.raises(ValueError, match="SYNTHETIC_LABEL_REQUIRED"):
        prepare_fresh.check_volume(info, "ibd-prod-panel", "ibd-prod", "panel", environment="synthetic")


def test_embedded_builders_compile():
    compile(prepare_fresh.credential_code(OP_SENDER, OP_KEY_ID, OP_COMPANIES), "<op_cred>", "exec")
    compile(prepare_fresh.identity_verify_code(OP_ADMIN), "<op_id>", "exec")
