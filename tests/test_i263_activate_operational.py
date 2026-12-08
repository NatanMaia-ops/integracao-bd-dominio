"""Testes sintéticos direcionados da ativação operacional A1 (piloto empresa 6)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import i263_activate_operational as activate
import i263_install_fresh as install_fresh
import i263_prepare_fresh as prepare_fresh
import i263_start_fresh as start_fresh

PREFIX = "ibd-prod-"
PROJECT = "ibd-prod"
IMAGE = "ibd-i255d-final:20261204-r02-offline"
IMAGE_ID = "sha256:cba0cb4095c7befd37767fb1c0f7cbaffd2555eff3e2458f51ad99f0bac53d31"
NETWORK = "ibd-prod-net"
TRUSTED_IP = "172.30.77.10"
ADMIN_LOGIN = "admin"
SNAPSHOT_ID = "78ec346f-bb4a-4a4a-a0f4-f50a13a7c409"
COMPANIES = (6,)
ASO_SOURCE = "monitoramento_saude"


def _setup_prepared_workspace(tmp_path: Path, *, separate_runtime_release=False):
    if separate_runtime_release:
        old_release = tmp_path / "release-fa97eb8"
        root = tmp_path / "release-new"
        runtime = old_release / "artifacts" / (PROJECT + "-runtime")
    else:
        root = tmp_path
        runtime = root / "artifacts" / (PROJECT + "-runtime")

    deploy = root / "deploy" / "i25"
    deploy.mkdir(parents=True)
    compose = deploy / "compose.json"
    compose.write_text('{"synthetic":"compose"}\n', encoding="utf-8")
    runtime.mkdir(parents=True)

    _, _, names = prepare_fresh.operational_names(PREFIX, PREFIX)
    session = runtime / "session_secret"
    session.write_text("A" * 64, encoding="ascii")
    values = prepare_fresh.compose_values(
        PROJECT, names, session, image=IMAGE, proxy_network=NETWORK, trusted_proxy_ip=TRUSTED_IP
    )
    (runtime / "compose.env").write_text(
        "".join(f"{k}='{v}'\n" for k, v in values.items()), encoding="utf-8"
    )
    binding = {
        "project": PROJECT,
        "prefix": PREFIX,
        "image_id": IMAGE_ID,
        "volumes": names,
        "compose_sha256": hashlib.sha256(compose.read_bytes()).hexdigest(),
        "environment": "operational",
        "scope": "authorized_operational",
        "image": IMAGE,
        "proxy_network": NETWORK,
        "trusted_proxy_ip": TRUSTED_IP,
        "admin_login": ADMIN_LOGIN,
    }
    prepare_fresh.record(runtime, "BOOTSTRAP_INCOMPLETE", **binding)
    prepare_fresh.record(runtime, "01_layout")
    prepare_fresh.record(runtime, "02_state")
    prepare_fresh.record(
        runtime,
        "PREPARED_AWAITING_FIRST_IMPORT",
        **binding,
        startup_authorized=False,
        panel_database="PENDING_FIRST_IMPORT",
    )
    return root, runtime, names, session


class FakeDocker:
    def __init__(self, names, session: Path, *, received=False, imported=False, fail_health_for=None, force_import_count=None):
        self.names = names
        self.session = session
        self.received = received
        self.imported = imported
        self.fail_health_for = fail_health_for
        self.force_import_count = force_import_count
        self.running: dict[str, str] = {}
        self.calls: list[tuple] = []
        self.helper_calls: list[str] = []
        self.volumes_created = 0

    def image_check(self, *, image=IMAGE, image_id=IMAGE_ID):
        assert image == IMAGE and image_id == IMAGE_ID

    def volume_inventory(self, project, names, *, environment="synthetic"):
        assert project == PROJECT and names == self.names and environment == "operational"
        return True

    def create_volumes(self, *_a, **_kw):
        self.volumes_created += 1
        raise AssertionError("Volumes operacionais existentes nao podem ser recriados")

    def helper(self, names, code, **kwargs):
        self.helper_calls.append(code)
        if "PREPARED_LAYOUT_AND_THREE_SQLITE=PASS" in code:
            return "PREPARED_LAYOUT_AND_THREE_SQLITE=PASS\n"
        if "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS" in code:
            return "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS\n"
        if "EXPECTED_SNAPSHOT_RECEIVED_AND_INBOX_CLEAN=PASS" in code:
            if not self.received:
                raise ValueError("DOCKER_COMMAND_FAILED_run_1")
            assert set(names) == {"ingestion", "inbox"}
            return "EXPECTED_SNAPSHOT_RECEIVED_AND_INBOX_CLEAN=PASS\n"
        if "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS" in code:
            if not self.imported:
                raise ValueError("DOCKER_COMMAND_FAILED_run_1")
            assert repr(SNAPSHOT_ID) in code and repr(list(COMPANIES)) in code and repr(ASO_SOURCE) in code
            return "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS\n"
        if "RECOVERY_SQLITE_INTEGRITY=PASS" in code:
            return "RECOVERY_SQLITE_INTEGRITY=PASS\n"
        raise AssertionError(f"Helper inesperado: {code[:80]}")

    def _compose_config(self):
        services = {}
        for svc in prepare_fresh.SERVICES:
            entry = {"image": IMAGE}
            if svc in ("web", "https-receiver"):
                entry["networks"] = {"proxy": {}}
            else:
                entry["network_mode"] = "none"
            if svc in start_fresh.TARGETS:
                entry["user"] = start_fresh.USERS[svc]
                entry["read_only"] = True
                entry["cap_drop"] = ["ALL"]
                entry["security_opt"] = ["no-new-privileges:true"]
                vols = [
                    {"type": "volume", "source": k, "target": tgt, "read_only": ro}
                    for k, (tgt, ro) in start_fresh.TARGETS[svc].items()
                ]
                if svc == "web":
                    vols.append({
                        "type": "bind",
                        "source": str(self.session),
                        "target": "/run/secrets/session_secret",
                        "read_only": True,
                    })
                entry["volumes"] = vols
                if svc == "importer":
                    entry["group_add"] = ["10001", "10003"]
            services[svc] = entry
        return {
            "volumes": {k: {"name": v, "external": True} for k, v in self.names.items()},
            "services": services,
            "networks": {"proxy": {"external": True, "name": NETWORK}},
        }

    def run(self, *args, terminal=False):
        self.calls.append(args)
        if args[:2] == ("volume", "ls"):
            return "\n".join(self.names.values()) + "\n"
        if args[0] == "ps":
            if any("label=com.docker.compose.project=" in a for a in args):
                return "\n".join(self.running.values()) + ("\n" if self.running else "")
            return ""
        if args[0] == "inspect":
            cid = args[1]
            svc = next(name for name, val in self.running.items() if val == cid)
            mounts = [
                {"Type": "volume", "Name": self.names[k], "Destination": tgt, "RW": not ro}
                for k, (tgt, ro) in start_fresh.TARGETS[svc].items()
            ]
            if svc == "web":
                mounts.append({"Type": "bind", "Destination": "/run/secrets/session_secret", "RW": False})
            mounts.append({"Type": "tmpfs", "Destination": "/tmp"})
            health = "unhealthy" if self.fail_health_for == svc else "healthy"
            return json.dumps([{
                "Id": cid,
                "Image": IMAGE_ID,
                "Config": {
                    "User": start_fresh.USERS[svc],
                    "Labels": {"com.docker.compose.project": PROJECT, "com.docker.compose.service": svc},
                },
                "HostConfig": {"ReadonlyRootfs": True, "Privileged": False, "PortBindings": None, "PublishAllPorts": False},
                "NetworkSettings": {"Networks": {NETWORK: {}}},
                "Mounts": mounts,
                "State": {"Running": True, "Health": {"Status": health}},
            }])
        if args[0] == "compose":
            if "config" in args:
                return json.dumps(self._compose_config())
            if "up" in args:
                svc = args[-1]
                self.running[svc] = hashlib.sha256(svc.encode()).hexdigest()[:16]
                return ""
            if "stop" in args:
                svc = args[-1]
                self.running.pop(svc, None)
                return ""
            if "ps" in args:
                svc = args[-1]
                return (self.running[svc] + "\n") if svc in self.running else ""
            if "run" in args and args[-1] == "importer":
                if self.force_import_count is not None:
                    return f"Snapshots novos importados: {self.force_import_count}\n"
                if not self.imported:
                    self.imported = True
                    return "Snapshots novos importados: 1\n"
                return "Snapshots novos importados: 0\n"
        raise AssertionError(f"Comando docker inesperado: {args}")


def _common_kwargs(*, runtime_dir=None):
    return dict(
        operational_prefix=PREFIX,
        authorized_operational_prefix=PREFIX,
        companies=COMPANIES,
        expected_snapshot_id=SNAPSHOT_ID,
        fonte_aso=ASO_SOURCE,
        image=IMAGE,
        image_id=IMAGE_ID,
        proxy_network=NETWORK,
        trusted_proxy_ip=TRUSTED_IP,
        admin_login=ADMIN_LOGIN,
        runtime_dir=runtime_dir,
    )


def test_cli_requires_explicit_image_and_image_id():
    base = [
        "--phase", "start-receiver",
        "--operational-prefix", PREFIX,
        "--authorized-operational-prefix", PREFIX,
        "--company", "6",
        "--expected-snapshot-id", SNAPSHOT_ID,
        "--proxy-network", NETWORK,
        "--trusted-proxy-ip", TRUSTED_IP,
        "--admin-login", ADMIN_LOGIN,
    ]
    with pytest.raises(SystemExit) as e1:
        activate.main(base + ["--image", IMAGE])
    assert e1.value.code == 2
    with pytest.raises(SystemExit) as e2:
        activate.main(base + ["--image-id", IMAGE_ID])
    assert e2.value.code == 2


def test_synthetic_installers_preserve_operational_apply_refusal(tmp_path, monkeypatch):
    root, _, names, session = _setup_prepared_workspace(tmp_path)
    docker = FakeDocker(names, session)
    with pytest.raises(ValueError, match="OPERATIONAL_SYNTHETIC_GATE_REFUSED"):
        start_fresh.execute(
            docker, root, apply=True,
            operational_prefix=PREFIX, authorized_operational_prefix=PREFIX,
            image=IMAGE, image_id=IMAGE_ID, proxy_network=NETWORK,
            trusted_proxy_ip=TRUSTED_IP, admin_login=ADMIN_LOGIN,
        )
    (tmp_path / "artifacts").mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setattr(install_fresh, "__file__", str(tmp_path / "scripts" / "i263_install_fresh.py"))
    with pytest.raises(ValueError):
        install_fresh.main([
            "--operational-prefix", PREFIX, "--authorized-operational-prefix", PREFIX,
            "--proxy-network", NETWORK, "--trusted-proxy-ip", TRUSTED_IP,
            "--admin-login", ADMIN_LOGIN, "--apply",
        ])


def test_reuse_existing_runtime_dir_from_previous_release(tmp_path, capsys):
    root, runtime, names, session = _setup_prepared_workspace(tmp_path, separate_runtime_release=True)
    docker = FakeDocker(names, session, received=True)

    # Executa a partir de release-new reutilizando release-fa97eb8/artifacts/ibd-prod-runtime
    assert activate.execute(docker, root, phase="start-receiver", apply=True, confirm_activation=True,
                            **_common_kwargs(runtime_dir=runtime)) == 0
    assert (runtime / "OPERATIONAL_FIRST_IMPORT_AUTHORIZED.json").exists()
    assert not (root / "artifacts").exists()
    assert docker.volumes_created == 0

    assert activate.execute(docker, root, phase="import-first", apply=True, confirm_activation=True,
                            **_common_kwargs(runtime_dir=runtime)) == 0
    assert activate.execute(docker, root, phase="start-web", apply=True, confirm_activation=True,
                            **_common_kwargs(runtime_dir=runtime)) == 0
    assert (runtime / "OPERATIONAL_ACTIVATION_COMPLETED.json").exists()
    assert docker.volumes_created == 0


def test_import_first_recovers_after_interrupted_import_and_fails_closed_if_panel_missing(tmp_path, capsys):
    root, runtime, names, session = _setup_prepared_workspace(tmp_path)
    # Cenário A: 1ª importação já concluiu no SQLite (imported=True), mas o marcador não foi gravado.
    docker_ok = FakeDocker(names, session, received=True, imported=True)
    assert activate.execute(docker_ok, root, phase="start-receiver", apply=True, confirm_activation=True, **_common_kwargs()) == 0
    assert activate.execute(docker_ok, root, phase="import-first", apply=True, confirm_activation=True, **_common_kwargs()) == 0
    out = capsys.readouterr().out
    assert "FIRST_IMPORT_RECOVERED_IDEMPOTENT_COUNT=0" in out
    marker = json.loads((runtime / "OPERATIONAL_FIRST_IMPORT_VALIDATED.json").read_text(encoding="utf-8"))
    assert marker["recovered_after_interrupted_import"] is True
    assert marker["idempotency_verified"] is True

    # Cenário B: importer retorna 0 mas panel/painel.sqlite3 NÃO tem o snapshot autorizado -> falha fechado!
    root2, runtime2, names2, session2 = _setup_prepared_workspace(tmp_path / "case_b")
    docker_bad = FakeDocker(names2, session2, received=True, imported=False, force_import_count=0)
    assert activate.execute(docker_bad, root2, phase="start-receiver", apply=True, confirm_activation=True, **_common_kwargs()) == 0
    with pytest.raises(ValueError, match="DOCKER_COMMAND_FAILED_run_1"):
        activate.execute(docker_bad, root2, phase="import-first", apply=True, confirm_activation=True, **_common_kwargs())
    assert not (runtime2 / "OPERATIONAL_FIRST_IMPORT_VALIDATED.json").exists()


def test_inbox_guard_blocks_unexpected_snapshots_before_importer(tmp_path):
    """Executa o código real de inbox_and_reception_verify_code em filesystem/SQLite sintético."""
    ing_dir = tmp_path / "ingestion"
    inbox_dir = tmp_path / "inbox"
    ing_dir.mkdir()
    inbox_dir.mkdir()
    db_path = ing_dir / "state.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE publication_confirmations (snapshot_id TEXT PRIMARY KEY, attempt TEXT NOT NULL UNIQUE);
            INSERT INTO publication_confirmations VALUES ('78ec346f-bb4a-4a4a-a0f4-f50a13a7c409', 'attempt-11111111111111111111111111111111');
            """
        )
        conn.commit()
    finally:
        conn.close()

    def run_guard():
        code = activate.inbox_and_reception_verify_code(SNAPSHOT_ID)
        code = code.replace("Path('/v/ingestion/state.sqlite3')", f"Path({str(db_path)!r})")
        code = code.replace("Path('/v/inbox')", f"Path({str(inbox_dir)!r})")
        code = code.replace("mounted(p.parent)", "pass").replace("mounted(inbox)", "pass")
        ns = {}
        exec(code, ns, ns)

    # 1) Inbox vazia (pós-importação interrompida) com confirmação exclusiva -> PASS
    run_guard()

    # 2) Estrutura real do receptor: 3 arquivos (snapshot, manifesto e marcador ready idêntico ao manifesto) -> PASS
    att = inbox_dir / "attempt-11111111111111111111111111111111"
    att.mkdir()
    manifest_payload = '{"snapshot_id":"78ec346f-bb4a-4a4a-a0f4-f50a13a7c409","sha256":"' + ("a" * 64) + '"}'
    (att / f"{SNAPSHOT_ID}.snapshot.json").write_text("{}", encoding="utf-8")
    (att / f"{SNAPSHOT_ID}.snapshot.json.manifest.json").write_text(manifest_payload, encoding="utf-8")
    (att / "ready").write_text(manifest_payload, encoding="utf-8")
    run_guard()

    # 2b) Marcador ready ausente -> RECUSA (UNEXPECTED_INBOX_SNAPSHOT_FILES)
    (att / "ready").unlink()
    with pytest.raises(RuntimeError, match="UNEXPECTED_INBOX_SNAPSHOT_FILES"):
        run_guard()

    # 2c) Marcador ready divergente do manifesto -> RECUSA (INCONSISTENT_READY_MARKER)
    (att / "ready").write_text("divergente", encoding="utf-8")
    with pytest.raises(RuntimeError, match="INCONSISTENT_READY_MARKER"):
        run_guard()
    (att / "ready").write_text(manifest_payload, encoding="utf-8")

    # 3) Tentativa inesperada extra na inbox -> RECUSA (UNEXPECTED_INBOX_ENTRIES)
    extra = inbox_dir / "attempt-22222222222222222222222222222222"
    extra.mkdir()
    with pytest.raises(RuntimeError, match="UNEXPECTED_INBOX_ENTRIES"):
        run_guard()
    extra.rmdir()

    # 4) Arquivo de snapshot inesperado dentro da tentativa -> RECUSA (UNEXPECTED_INBOX_SNAPSHOT_FILES)
    rogue = att / "00000000-0000-4000-8000-000000000000.snapshot.json"
    rogue.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="UNEXPECTED_INBOX_SNAPSHOT_FILES"):
        run_guard()
    rogue.unlink()

    # 5) Segunda confirmação inesperada no banco de ingestão -> RECUSA
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO publication_confirmations VALUES ('00000000-0000-4000-8000-000000000000', 'attempt-33333333333333333333333333333333')"
        )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(RuntimeError, match="EXPECTED_SNAPSHOT_NOT_EXCLUSIVE_OR_MISSING"):
        run_guard()


def test_operational_helper_propagates_sanitized_failure_code():
    class _HelperDocker:
        def helper(self, _names, code, **_kw):
            ns = {}
            import io
            from contextlib import redirect_stdout
            buf = io.StringIO()
            with redirect_stdout(buf):
                exec(code, ns, ns)
            return buf.getvalue()

    failing_code = "raise RuntimeError('UNEXPECTED_INBOX_SNAPSHOT_FILES')"
    with pytest.raises(ValueError, match="^UNEXPECTED_INBOX_SNAPSHOT_FILES$"):
        activate._operational_helper(_HelperDocker(), {}, failing_code, "EXPECTED_OK")


def test_intermediate_failure_stops_failed_service_and_recover_preserves_state(tmp_path, capsys):
    root, runtime, names, session = _setup_prepared_workspace(tmp_path)
    docker = FakeDocker(names, session, received=True, fail_health_for="https-receiver")

    with pytest.raises(ValueError, match="SERVICE_UNHEALTHY"):
        activate.execute(docker, root, phase="start-receiver", apply=True, confirm_activation=True, **_common_kwargs())
    assert docker.running == {}
    assert (runtime / "OPERATIONAL_FIRST_IMPORT_AUTHORIZED.json").exists()

    docker.fail_health_for = None
    docker.running = {"https-receiver": "aaaabbbbccccdddd", "web": "1111222233334444"}
    assert activate.execute(docker, root, phase="recover", apply=True, confirm_activation=True, **_common_kwargs()) == 0
    assert docker.running == {}
    assert "OPERATIONAL_RECOVERY=PASS; VOLUMES_AND_MARKERS_PRESERVED" in capsys.readouterr().out
    assert (runtime / "PREPARED_AWAITING_FIRST_IMPORT.json").exists()
