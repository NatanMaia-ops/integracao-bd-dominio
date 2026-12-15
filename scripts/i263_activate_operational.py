"""Ativação operacional controlada A1 (piloto), reutilizando infraestrutura provisionada.

Preserva intactos os bloqueios de i263_start_fresh.py e i263_install_fresh.py.
Não recria volumes, credenciais ou bancos; preserva o escopo inicial vazio.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
from uuid import UUID

from i255c_lock import exclusive_lock
from i263_prepare_fresh import (
    COMMON,
    FINAL,
    Docker,
    checked_helper,
    compose_values,
    identity_verify_code,
    operational_names,
    record,
    require,
    validate_operational_params,
)
from i263_start_fresh import (
    TARGETS,
    USERS,
    compose_args,
    digest,
    directory,
    inspect_one,
    load_marker,
    regular,
    service_id,
    validate_markers,
    validate_runtime_config,
    verify_project_empty,
    wait_healthy,
)

PHASES = ("start-receiver", "import-first", "start-web", "recover")
ASO_SOURCES_V3 = frozenset({"monitoramento_saude", "atestados_ocupacionais"})
PENDING_GOVERNANCE = (
    "confirmacao_permissoes_externo",
    "aceitacao_limitacoes_dupla_leitura",
    "validacao_funcional_dp",
)


def resolve_runtime_dir(root: Path, project: str, runtime_dir: str | Path | None) -> Path:
    expected_name = project + "-runtime"
    if runtime_dir is None:
        runtime = root / "artifacts" / expected_name
    else:
        runtime = Path(runtime_dir)
        require(runtime.is_absolute() and ".." not in runtime.parts, "INVALID_RUNTIME_DIR")
        require(runtime.name == expected_name, "RUNTIME_DIR_PROJECT_MISMATCH")
    directory(runtime)
    directory(runtime.parent)
    return runtime


def validate_activation_binding(*, companies, expected_snapshot_id, fonte_aso):
    require(
        isinstance(companies, (list, tuple))
        and len(companies) > 0
        and all(type(c) is int and 1 <= c <= 999999 for c in companies)
        and len(set(companies)) == len(companies),
        "INVALID_OPERATIONAL_COMPANIES",
    )
    require(isinstance(expected_snapshot_id, str), "INVALID_EXPECTED_SNAPSHOT_ID")
    try:
        canonical = str(UUID(expected_snapshot_id))
    except (ValueError, TypeError):
        raise ValueError("INVALID_EXPECTED_SNAPSHOT_ID") from None
    require(canonical == expected_snapshot_id, "INVALID_EXPECTED_SNAPSHOT_ID")
    require(
        isinstance(fonte_aso, str) and fonte_aso in ASO_SOURCES_V3,
        "INVALID_OPERATIONAL_ASO_SOURCE",
    )
    return tuple(sorted(companies)), canonical, fonte_aso


def verify_operational_service(docker, identifier, project, name, names, network, session, *, image_id):
    c = inspect_one(docker, identifier)
    config = c["Config"]
    host = c["HostConfig"]
    labels = config.get("Labels") or {}
    require(
        labels.get("com.docker.compose.project") == project
        and labels.get("com.docker.compose.service") == name
        and c["Image"] == image_id
        and config["User"] == USERS[name],
        "RUNNING_SERVICE_IDENTITY_MISMATCH",
    )
    require(
        host.get("ReadonlyRootfs") is True
        and not host.get("Privileged")
        and not host.get("PortBindings")
        and not host.get("PublishAllPorts"),
        "RUNNING_SERVICE_SECURITY_MISMATCH",
    )
    require(set(c["NetworkSettings"]["Networks"]) == {network}, "RUNNING_NETWORK_MISMATCH")
    mounts = [m for m in c["Mounts"] if m["Type"] != "tmpfs"]
    require(all(m["Destination"] == "/tmp" for m in c["Mounts"] if m["Type"] == "tmpfs"), "UNEXPECTED_TMPFS")
    actual = {m["Name"]: (m["Destination"], not m["RW"]) for m in mounts if m["Type"] == "volume"}
    expected = {names[k]: v for k, v in TARGETS[name].items()}
    require(actual == expected and len(mounts) == len(expected) + (name == "web"), "RUNNING_MOUNTS_MISMATCH")
    if name == "web":
        binds = [m for m in c["Mounts"] if m["Type"] == "bind"]
        require(
            len(binds) == 1
            and binds[0]["Destination"] == "/run/secrets/session_secret"
            and not binds[0]["RW"],
            "RUNNING_SECRET_MOUNT_MISMATCH",
        )


def _operational_helper(docker, names, code, expected, **kwargs):
    wrapped = (
        "try:\n"
        + "\n".join("    " + line for line in code.splitlines())
        + "\nexcept Exception as _ibd_exc:\n"
        + "    _ibd_msg = str(_ibd_exc)\n"
        + "    if type(_ibd_exc) is RuntimeError and _ibd_msg and all(c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_' for c in _ibd_msg):\n"
        + "        print('HELPER_FAILURE=' + _ibd_msg)\n"
        + "    else:\n"
        + "        print('HELPER_FAILURE=HELPER_EXECUTION_FAILED')\n"
    )
    output = docker.helper(names, wrapped, **kwargs)
    lines = output.splitlines()
    for line in lines:
        if line.startswith("HELPER_FAILURE="):
            code_str = line.split("=", 1)[1]
            require(re.fullmatch(r"[A-Z0-9_]+", code_str), "HELPER_EXECUTION_FAILED")
            raise ValueError(code_str)
    require(expected in lines, "HELPER_EVIDENCE_MISSING")
    print(expected, flush=True)


def inbox_and_reception_verify_code(snapshot_id):
    return (
        COMMON
        + f"\nsnapshot_id = {snapshot_id!r}\n"
        + """
p = Path('/v/ingestion/state.sqlite3')
inbox = Path('/v/inbox')
mounted(p.parent)
mounted(inbox)
integrity(p)
with closing(sqlite3.connect(p.as_uri() + '?mode=ro', uri=True)) as c:
    rows = c.execute('SELECT snapshot_id, attempt FROM publication_confirmations').fetchall()
require(len(rows) == 1 and rows[0][0] == snapshot_id, 'EXPECTED_SNAPSHOT_NOT_EXCLUSIVE_OR_MISSING')
expected_attempt = rows[0][1]
entries = sorted(item.name for item in inbox.iterdir())
if entries:
    require(entries == [expected_attempt], 'UNEXPECTED_INBOX_ENTRIES')
    attempt_dir = inbox / expected_attempt
    require(stat.S_ISDIR(attempt_dir.lstat().st_mode), 'UNEXPECTED_INBOX_ENTRY_TYPE')
    files = sorted(item.name for item in attempt_dir.iterdir())
    snapshot_name = snapshot_id + '.snapshot.json'
    manifest_name = snapshot_name + '.manifest.json'
    expected_files = sorted([snapshot_name, manifest_name, 'ready'])
    require(files == expected_files, 'UNEXPECTED_INBOX_SNAPSHOT_FILES')
    for entry_name in expected_files:
        info = (attempt_dir / entry_name).lstat()
        require(stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode) and info.st_nlink == 1, 'UNEXPECTED_INBOX_ENTRY_TYPE')
    manifest_bytes = (attempt_dir / manifest_name).read_bytes()
    ready_bytes = (attempt_dir / 'ready').read_bytes()
    require(1 <= len(manifest_bytes) <= 2048 and ready_bytes == manifest_bytes, 'INCONSISTENT_READY_MARKER')
print('EXPECTED_SNAPSHOT_RECEIVED_AND_INBOX_CLEAN=PASS')
"""
    )


def operational_panel_code(snapshot_id, companies, fonte_aso):
    return (
        COMMON
        + f"\nsnapshot_id = {snapshot_id!r}\ncompanies = {list(companies)!r}\nfonte_aso = {fonte_aso!r}\n"
        + """
from integracao_bd_dominio.snapshots import load_snapshot
p = Path('/v/panel/painel.sqlite3')
mounted(p.parent)
require((os.getuid(), os.getgid()) == (10001, 10001), 'PANEL_READER_IDENTITY')
require(os.access(p, os.R_OK) and not os.access(p, os.W_OK)
        and not os.access(p.parent, os.W_OK), 'PANEL_NOT_READONLY')
integrity(p)
with closing(sqlite3.connect(p.as_uri() + '?mode=ro', uri=True)) as c:
    require(c.execute('select snapshot_id from snapshot_meta').fetchall() == [(snapshot_id,)], 'SNAPSHOT_MISMATCH')
    require(c.execute('select count(*) from snapshot_integrity').fetchone() == (1,), 'INTEGRITY_ROW_MISMATCH')
data = load_snapshot(str(p), allow_v3=True)
require(data['snapshot_id'] == snapshot_id, 'SNAPSHOT_MISMATCH')
require(data['version'] == 3 and data['fonte_aso'] == fonte_aso, 'SNAPSHOT_V3_CONTRACT_MISMATCH')
require(sorted(row['codi_emp'] for row in data['companies']) == sorted(companies), 'SNAPSHOT_COMPANY_SCOPE_MISMATCH')
print('OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS')
"""
    )


def recovery_verify_code(admin_login):
    return (
        COMMON
        + f"\n_admin_login = {admin_login!r}\n"
        + """
integrity(Path('/v/ingestion/state.sqlite3'))
require(integrity(Path('/v/receiver/control/incidents.sqlite3')) == 2, 'INCIDENT_SCHEMA')
require(integrity(Path('/v/identity/identity.sqlite3')) == 1, 'IDENTITY_SCHEMA')
panel_db = Path('/v/panel/painel.sqlite3')
if panel_db.exists():
    integrity(panel_db)
print('RECOVERY_SQLITE_INTEGRITY=PASS')
"""
    )


def _base_binding(runtime, project, prefix, names, compose, *, image, image_id, proxy_network, trusted_proxy_ip, admin_login):
    directory(runtime)
    expected = {
        "project": project,
        "prefix": prefix,
        "image_id": image_id,
        "volumes": names,
        "compose_sha256": digest(compose),
        "environment": "operational",
        "scope": "authorized_operational",
        "image": image,
        "proxy_network": proxy_network,
        "trusted_proxy_ip": trusted_proxy_ip,
        "admin_login": admin_login,
    }
    for phase in ("BOOTSTRAP_INCOMPLETE", "PREPARED_AWAITING_FIRST_IMPORT"):
        marker = load_marker(runtime, phase)
        require(all(marker.get(k) == v for k, v in expected.items()), "PREPARATION_BINDING_MISMATCH")
    for phase in ("01_layout", "02_state"):
        load_marker(runtime, phase)
    session = regular(runtime / "session_secret")
    values = compose_values(
        project, names, session, image=image, proxy_network=proxy_network, trusted_proxy_ip=trusted_proxy_ip
    )
    expected_env = "".join(f"{k}='{v}'\n" for k, v in values.items())
    require(regular(runtime / "compose.env").read_text(encoding="utf-8") == expected_env, "ENV_CHANGED")
    require(re.fullmatch(r"[A-Za-z0-9_-]{43,128}", session.read_text(encoding="ascii")), "SESSION_SECRET_INVALID")
    return expected


def _validate_volumes_exist(docker, project, names, *, allow_referenced=False):
    existing = set(docker.run("volume", "ls", "--format", "{{.Name}}").splitlines())
    require(set(names.values()) <= existing, "VOLUMES_MISSING")
    if not allow_referenced:
        require(docker.volume_inventory(project, names, environment="operational"), "VOLUMES_MISSING")


def _validate_compose_and_image(docker, root, runtime, project, names, *, image, image_id, proxy_network):
    docker.image_check(image=image, image_id=image_id)
    cmd = compose_args(root, runtime, project)
    cfg = json.loads(docker.run(*cmd, "config", "--format", "json"))
    validate_runtime_config(cfg, names, project, runtime / "session_secret", image=image, proxy_network=proxy_network)
    return cmd


def _assert_marker_matches(runtime, name, binding, *, companies, snapshot_id, fonte_aso):
    marker = load_marker(runtime, name)
    require(all(marker.get(k) == v for k, v in binding.items()), "ACTIVATION_BINDING_MISMATCH")
    require(marker.get("companies") == list(companies), "ACTIVATION_COMPANY_MISMATCH")
    require(marker.get("snapshot_id") == snapshot_id, "ACTIVATION_SNAPSHOT_MISMATCH")
    require(marker.get("fonte_aso") == fonte_aso, "ACTIVATION_ASO_SOURCE_MISMATCH")
    return marker


def _safe_stop_service(docker, cmd, service):
    try:
        docker.run(*cmd, "stop", service)
    except Exception:
        pass


def execute(
    docker,
    root,
    *,
    phase,
    apply=False,
    confirm_activation=False,
    operational_prefix,
    authorized_operational_prefix,
    companies,
    expected_snapshot_id,
    fonte_aso="monitoramento_saude",
    image,
    image_id,
    proxy_network,
    trusted_proxy_ip,
    admin_login,
    runtime_dir=None,
):
    require(phase in PHASES, "INVALID_ACTIVATION_PHASE")
    project, prefix, names = operational_names(operational_prefix, authorized_operational_prefix)
    validate_operational_params(
        image=image,
        image_id=image_id,
        proxy_network=proxy_network,
        trusted_proxy_ip=trusted_proxy_ip,
        admin_login=admin_login,
        require_credential=False,
    )
    scope, snapshot_id, aso_source = validate_activation_binding(
        companies=companies, expected_snapshot_id=expected_snapshot_id, fonte_aso=fonte_aso
    )
    runtime = resolve_runtime_dir(root, project, runtime_dir)
    compose = root / "deploy/i25/compose.json"
    helper_kw = {"image_id": image_id}
    id_code = identity_verify_code(admin_login)

    if phase == "start-receiver":
        binding = validate_markers(
            runtime, project, prefix, names, compose,
            environment="operational", image=image, image_id=image_id,
            proxy_network=proxy_network, trusted_proxy_ip=trusted_proxy_ip, admin_login=admin_login,
        )
        require(not os.path.lexists(runtime / "OPERATIONAL_FIRST_IMPORT_AUTHORIZED.json"), "RECEIVER_ALREADY_AUTHORIZED")
        cmd = _validate_compose_and_image(
            docker, root, runtime, project, names, image=image, image_id=image_id, proxy_network=proxy_network
        )
        _validate_volumes_exist(docker, project, names, allow_referenced=False)
        verify_project_empty(docker, project, environment="operational")
        checked_helper(docker, names, FINAL, "PREPARED_LAYOUT_AND_THREE_SQLITE=PASS",
                       readonly=True, caps=("DAC_OVERRIDE",), **helper_kw)
        checked_helper(docker, {"identity": names["identity"]}, id_code,
                       "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS", user="10001:10001", readonly=True, **helper_kw)
        if not apply:
            print("OPERATIONAL_PHASE_PREFLIGHT=PASS; PHASE=start-receiver; ACTION=NOT_EXECUTED")
            return 2
        require(confirm_activation, "EXPLICIT_OPERATIONAL_ACTIVATION_CONFIRMATION_REQUIRED")
        record(
            runtime,
            "OPERATIONAL_FIRST_IMPORT_AUTHORIZED",
            **binding,
            companies=list(scope),
            snapshot_id=snapshot_id,
            fonte_aso=aso_source,
            allowed_services=["https-receiver", "importer"],
            panel_startup_authorized=False,
            pending_governance=list(PENDING_GOVERNANCE),
        )
        started = False
        try:
            docker.run(*cmd, "up", "-d", "--pull", "never", "--no-build", "--no-deps", "https-receiver")
            started = True
            receiver = service_id(docker, cmd, "https-receiver")
            verify_operational_service(
                docker, receiver, project, "https-receiver", names, proxy_network,
                runtime / "session_secret", image_id=image_id,
            )
            wait_healthy(docker, receiver)
            require(not docker.run(*cmd, "ps", "-q", "web").strip(), "PANEL_STARTED_PREMATURELY")
        except Exception:
            if started:
                _safe_stop_service(docker, cmd, "https-receiver")
            raise
        print("OPERATIONAL_RECEIVER_READY=PASS; PANEL_STARTUP=NOT_AUTHORIZED")
        return 0

    binding = _base_binding(
        runtime, project, prefix, names, compose,
        image=image, image_id=image_id, proxy_network=proxy_network,
        trusted_proxy_ip=trusted_proxy_ip, admin_login=admin_login,
    )
    cmd = _validate_compose_and_image(
        docker, root, runtime, project, names, image=image, image_id=image_id, proxy_network=proxy_network
    )
    _validate_volumes_exist(docker, project, names, allow_referenced=True)

    if phase == "import-first":
        auth = _assert_marker_matches(
            runtime, "OPERATIONAL_FIRST_IMPORT_AUTHORIZED", binding,
            companies=scope, snapshot_id=snapshot_id, fonte_aso=aso_source,
        )
        require(auth.get("panel_startup_authorized") is False, "FIRST_IMPORT_GATE_INVALID")
        require(not os.path.lexists(runtime / "OPERATIONAL_FIRST_IMPORT_VALIDATED.json"), "FIRST_IMPORT_ALREADY_VALIDATED")
        receiver = service_id(docker, cmd, "https-receiver")
        verify_operational_service(
            docker, receiver, project, "https-receiver", names, proxy_network,
            runtime / "session_secret", image_id=image_id,
        )
        wait_healthy(docker, receiver)
        require(not docker.run(*cmd, "ps", "-q", "web").strip(), "PANEL_STARTED_PREMATURELY")
        _operational_helper(
            docker,
            {"ingestion": names["ingestion"], "inbox": names["inbox"]},
            inbox_and_reception_verify_code(snapshot_id),
            "EXPECTED_SNAPSHOT_RECEIVED_AND_INBOX_CLEAN=PASS",
            readonly=True,
            caps=("DAC_OVERRIDE",),
            **helper_kw,
        )
        checked_helper(docker, {"identity": names["identity"]}, id_code,
                       "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS", user="10001:10001", readonly=True, **helper_kw)
        if not apply:
            print("OPERATIONAL_PHASE_PREFLIGHT=PASS; PHASE=import-first; ACTION=NOT_EXECUTED")
            return 2
        require(confirm_activation, "EXPLICIT_OPERATIONAL_ACTIVATION_CONFIRMATION_REQUIRED")
        panel_check = operational_panel_code(snapshot_id, scope, aso_source)
        out1 = docker.run(*cmd, "run", "--rm", "--no-deps", "--pull", "never", "importer")
        lines1 = out1.splitlines()
        recovered_interrupted = False
        if "Snapshots novos importados: 1" in lines1:
            print("FIRST_IMPORT_COUNT=1")
            checked_helper(docker, {"panel": names["panel"]}, panel_check,
                           "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS", user="10001:10001", readonly=True, **helper_kw)
            out2 = docker.run(*cmd, "run", "--rm", "--no-deps", "--pull", "never", "importer")
            require("Snapshots novos importados: 0" in out2.splitlines(), "SECOND_IMPORT_COUNT_MISMATCH")
            print("SECOND_IMPORT_COUNT=0")
            checked_helper(docker, {"panel": names["panel"]}, panel_check,
                           "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS", user="10001:10001", readonly=True, **helper_kw)
        elif "Snapshots novos importados: 0" in lines1:
            # Recuperação segura caso a importação já tenha concluído em rodada anterior
            # interrompida antes da gravação de OPERATIONAL_FIRST_IMPORT_VALIDATED.json.
            checked_helper(docker, {"panel": names["panel"]}, panel_check,
                           "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS", user="10001:10001", readonly=True, **helper_kw)
            recovered_interrupted = True
            print("FIRST_IMPORT_RECOVERED_IDEMPOTENT_COUNT=0")
        else:
            raise ValueError("FIRST_IMPORT_COUNT_MISMATCH")
        checked_helper(docker, {"identity": names["identity"]}, id_code,
                       "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS", user="10001:10001", readonly=True, **helper_kw)
        record(
            runtime,
            "OPERATIONAL_FIRST_IMPORT_VALIDATED",
            **binding,
            companies=list(scope),
            snapshot_id=snapshot_id,
            fonte_aso=aso_source,
            idempotency_verified=True,
            recovered_after_interrupted_import=recovered_interrupted,
            initial_scope="empty",
        )
        print("OPERATIONAL_FIRST_IMPORT=PASS; PANEL_STARTUP=ELIGIBLE")
        return 0

    if phase == "start-web":
        validated = _assert_marker_matches(
            runtime, "OPERATIONAL_FIRST_IMPORT_VALIDATED", binding,
            companies=scope, snapshot_id=snapshot_id, fonte_aso=aso_source,
        )
        require(validated.get("idempotency_verified") is True, "FIRST_IMPORT_IDEMPOTENCY_REQUIRED")
        require(not os.path.lexists(runtime / "OPERATIONAL_ACTIVATION_COMPLETED.json"), "WEB_ALREADY_ACTIVATED")
        receiver = service_id(docker, cmd, "https-receiver")
        verify_operational_service(
            docker, receiver, project, "https-receiver", names, proxy_network,
            runtime / "session_secret", image_id=image_id,
        )
        wait_healthy(docker, receiver)
        require(not docker.run(*cmd, "ps", "-q", "web").strip(), "PANEL_ALREADY_RUNNING")
        panel_check = operational_panel_code(snapshot_id, scope, aso_source)
        checked_helper(docker, {"panel": names["panel"]}, panel_check,
                       "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS", user="10001:10001", readonly=True, **helper_kw)
        checked_helper(docker, {"identity": names["identity"]}, id_code,
                       "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS", user="10001:10001", readonly=True, **helper_kw)
        if not apply:
            print("OPERATIONAL_PHASE_PREFLIGHT=PASS; PHASE=start-web; ACTION=NOT_EXECUTED")
            return 2
        require(confirm_activation, "EXPLICIT_OPERATIONAL_ACTIVATION_CONFIRMATION_REQUIRED")
        record(
            runtime,
            "OPERATIONAL_WEB_STARTUP_AUTHORIZED",
            **binding,
            companies=list(scope),
            snapshot_id=snapshot_id,
            fonte_aso=aso_source,
            allowed_services=["https-receiver", "web"],
            initial_scope="empty",
        )
        started = False
        try:
            docker.run(*cmd, "up", "-d", "--pull", "never", "--no-build", "--no-deps", "web")
            started = True
            web = service_id(docker, cmd, "web")
            verify_operational_service(
                docker, web, project, "web", names, proxy_network,
                runtime / "session_secret", image_id=image_id,
            )
            wait_healthy(docker, web)
            checked_helper(docker, {"panel": names["panel"]}, panel_check,
                           "OPERATIONAL_PANEL_SNAPSHOT_VALIDATED=PASS", user="10001:10001", readonly=True, **helper_kw)
            checked_helper(docker, {"identity": names["identity"]}, id_code,
                           "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS", user="10001:10001", readonly=True, **helper_kw)
        except Exception:
            if started:
                _safe_stop_service(docker, cmd, "web")
            raise
        record(
            runtime,
            "OPERATIONAL_ACTIVATION_COMPLETED",
            **binding,
            companies=list(scope),
            snapshot_id=snapshot_id,
            fonte_aso=aso_source,
            initial_scope="empty",
            pending_governance=list(PENDING_GOVERNANCE),
        )
        print("OPERATIONAL_PANEL_READY=PASS; INITIAL_SCOPE=EMPTY")
        return 0

    # phase == "recover": para serviços do projeto sem destruir volumes nem marcadores.
    if not apply:
        print("OPERATIONAL_PHASE_PREFLIGHT=PASS; PHASE=recover; ACTION=NOT_EXECUTED")
        return 2
    require(confirm_activation, "EXPLICIT_OPERATIONAL_ACTIVATION_CONFIRMATION_REQUIRED")
    for service in ("web", "https-receiver"):
        _safe_stop_service(docker, cmd, service)
    require(
        not docker.run("ps", "-q", "--filter", "label=com.docker.compose.project=" + project).strip(),
        "OPERATIONAL_CONTAINER_STILL_ACTIVE",
    )
    checked_helper(
        docker,
        {k: names[k] for k in ("panel", "identity", "ingestion", "receiver")},
        recovery_verify_code(admin_login),
        "RECOVERY_SQLITE_INTEGRITY=PASS",
        readonly=True,
        caps=("DAC_OVERRIDE",),
        **helper_kw,
    )
    checked_helper(
        docker,
        {"identity": names["identity"]},
        id_code,
        "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS",
        user="10001:10001",
        readonly=True,
        **helper_kw,
    )
    print("OPERATIONAL_RECOVERY=PASS; VOLUMES_AND_MARKERS_PRESERVED")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase", choices=PHASES, required=True)
    p.add_argument("--operational-prefix", required=True)
    p.add_argument("--authorized-operational-prefix", required=True)
    p.add_argument("--company", type=int, action="append", required=True)
    p.add_argument("--expected-snapshot-id", required=True)
    p.add_argument("--fonte-aso", choices=sorted(ASO_SOURCES_V3), default="monitoramento_saude")
    p.add_argument("--image", required=True)
    p.add_argument("--image-id", required=True)
    p.add_argument("--proxy-network", required=True)
    p.add_argument("--trusted-proxy-ip", required=True)
    p.add_argument("--admin-login", required=True)
    p.add_argument("--runtime-dir", help="Diretório runtime existente (ex.: de release anterior)")
    p.add_argument("--docker", default=shutil.which("docker"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm-operational-activation", action="store_true")
    a = p.parse_args(argv)
    require(a.docker, "DOCKER_NOT_FOUND")
    root = Path(__file__).resolve().parents[1]
    project, _, _ = operational_names(a.operational_prefix, a.authorized_operational_prefix)
    runtime = resolve_runtime_dir(root, project, a.runtime_dir)
    with exclusive_lock(runtime.parent / ".i255c-capture.lock"):
        return execute(
            Docker(a.docker),
            root,
            phase=a.phase,
            apply=a.apply,
            confirm_activation=a.confirm_operational_activation,
            operational_prefix=a.operational_prefix,
            authorized_operational_prefix=a.authorized_operational_prefix,
            companies=a.company,
            expected_snapshot_id=a.expected_snapshot_id,
            fonte_aso=a.fonte_aso,
            image=a.image,
            image_id=a.image_id,
            proxy_network=a.proxy_network,
            trusted_proxy_ip=a.trusted_proxy_ip,
            admin_login=a.admin_login,
            runtime_dir=runtime,
        )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Exception, KeyboardInterrupt) as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+", str(exc)) else type(exc).__name__
        print("OPERATIONAL_ACTIVATION_REFUSED; PRESERVE_STATE; REASON=" + code, file=sys.stderr)
        raise SystemExit(1) from None
