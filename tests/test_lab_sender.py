import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from integracao_bd_dominio import sync
from integracao_bd_dominio.incidents import initialize_history
from integracao_bd_dominio.snapshots import load_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from scripts import lab_sender

# Em POSIX, a custódia exige identidade SFTP separada (modo compartilhado, que depende
# de chown/root); sem ela o receptor recusa a importação por desenho.
custody_platform = pytest.mark.skipif(
    os.name != "nt",
    reason="Custódia POSIX exige modo compartilhado com identidade SFTP separada (root/Docker)",
)

LAB_HOST = "192.168.253.20"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    root = tmp_path / "lab"
    root.mkdir(mode=0o700)
    for name in ("out", "ssh", "evidence"):
        (root / name).mkdir(mode=0o700)
    for name in ("id_ed25519", "known_hosts"):
        path = root / "ssh" / name
        path.write_bytes(b"fixture sem credenciais\n")
        path.chmod(0o600)
    client = root / ("sftp.exe" if os.name == "nt" else "sftp")
    monkeypatch.setattr(lab_sender, "_openssh_client", lambda *_: str(client))
    monkeypatch.setattr(lab_sender, "_require_windows_acl", lambda _: None)
    for name in os.environ:
        if name.upper().startswith("IBD_DB_"):
            monkeypatch.delenv(name)
    return root


@pytest.mark.parametrize("host", ["example.invalid", "192.168.253.21", "127.0.0.2"])
def test_destination_rejected_before_opening_transport(lab, host):
    factory = Mock()
    with pytest.raises(ValueError, match="Destino"):
        lab_sender.run_lab(lab, host, "A", transport_factory=factory)
    factory.assert_not_called()


def test_sender_cli_requires_explicit_host(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["lab_sender.py", "--lab-root", "C:/synthetic/lab", "--cycle", "A"],
    )

    with pytest.raises(SystemExit) as caught:
        lab_sender.main()

    assert caught.value.code == 2


@pytest.mark.parametrize("option", ["--port", "--user", "--remote-directory"])
def test_sender_cli_rejects_destination_overrides(monkeypatch, option):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "lab_sender.py",
            "--lab-root",
            "C:/synthetic/lab",
            "--host",
            "127.0.0.1",
            "--cycle",
            "A",
            option,
            "1",
        ],
    )

    with pytest.raises(SystemExit) as caught:
        lab_sender.main()

    assert caught.value.code == 2


def test_odbc_environment_rejected_without_leaking_value(lab, monkeypatch, capsys):
    marker = "credencial-ficticia-nao-imprimir"
    monkeypatch.setenv("IBD_DB_PASSWORD", marker)
    factory = Mock()
    monkeypatch.setattr(lab_sender, "_openssh_client", factory)
    monkeypatch.setattr(
        sys,
        "argv",
        ["lab_sender.py", "--lab-root", str(lab), "--host", LAB_HOST, "--cycle", "A"],
    )
    assert lab_sender.main() == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["event"] == "failed"
    assert marker not in output.out + output.err
    factory.assert_not_called()


def test_paths_checked_before_transport(lab, monkeypatch):
    monkeypatch.setattr(lab_sender, "_PROJECT", lab.parent)
    factory = Mock()
    with pytest.raises(ValueError, match="fora do"):
        lab_sender.run_lab(lab, LAB_HOST, "A", transport_factory=factory)
    factory.assert_not_called()


@custody_platform
def test_two_utc_days_and_single_publication_each_day(lab, monkeypatch):
    now = datetime(2025, 1, 1, 23, 59, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(lab_sender, "datetime", Clock)
    inbox = lab / "inbox"
    inbox.mkdir(mode=0o700)
    control = lab / "receiver"
    control.mkdir(mode=0o700)
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    initialize_history(control)
    database = lab / "panel.sqlite3"

    def publish(path, snapshot_id):
        # Mesmo protocolo do SFTPTransport: tentativa própria e marcador por último.
        folder = inbox / ("attempt-" + uuid4().hex)
        folder.mkdir(mode=0o700)
        final = folder / f"{snapshot_id}.snapshot.json"
        final.write_bytes(path.read_bytes())
        sync._manifest_path(final).write_bytes(sync._manifest_path(path).read_bytes())
        (folder / "ready.part").write_bytes(sync._manifest_path(path).read_bytes())
        for entry in folder.iterdir():
            entry.chmod(0o600)
        (folder / "ready.part").rename(folder / "ready")

    transport = Mock()
    transport.send.side_effect = publish
    factory = Mock(return_value=transport)
    events = []

    def run(cycle):
        return lab_sender.run_lab(
            lab, LAB_HOST, cycle, transport_factory=factory, emit=events.append
        )

    first = run("A")
    assert sync.import_inbox(inbox, database) == 1
    assert StoredSource(database).companies()[0]["name"] == "EMPRESA FICTICIA A"
    assert run("B") is None
    # A importação foi verificada pelo receptor; registrar reconciliação explícita.
    sync._status(lab / "out", "sender", "sent", json.loads(first.read_bytes())["snapshot_id"])
    now = datetime(2025, 1, 2, 0, 1, tzinfo=UTC)
    second = run("B")
    assert run("B") is None
    one, two = [json.loads(path.read_bytes()) for path in (first, second)]
    assert one["snapshot_id"] != two["snapshot_id"]
    assert one["companies"][0]["codi_emp"] == 91001
    assert two["companies"][0]["codi_emp"] == 91002
    assert one["employees"][0]["situacao_funcional"] == "ativo"
    assert two["employees"][0]["situacao_funcional"] == "afastado"
    assert sync.import_inbox(inbox, database) == 1
    assert sync.import_inbox(inbox, database) == 0
    assert load_snapshot(database)["snapshot_id"] == two["snapshot_id"]
    assert StoredSource(database).companies()[0]["name"] == "EMPRESA FICTICIA B"
    assert transport.send.call_count == 2
    assert [item["event"] for item in events] == [
        "attempt",
        "sent",
        "already_sent",
        "attempt",
        "sent",
        "already_sent",
    ]
    assert events[4]["sha256"] == hashlib.sha256(second.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "tamper", ["none", "bytes", "forged_evidence", "missing_evidence"]
)
def test_retry_remains_blocked_until_custody_is_validated(lab, tamper):
    attempts = []

    def send(path, snapshot_id):
        attempts.append((path, snapshot_id, path.read_bytes()))
        if len(attempts) == 1:
            raise RuntimeError("Falha simulada")

    factory = Mock(return_value=SimpleNamespace(send=send))
    events = []
    with pytest.raises(RuntimeError, match="simulada"):
        lab_sender.run_lab(
            lab, LAB_HOST, "A", transport_factory=factory, emit=events.append
        )
    _, snapshot_id, content = attempts[0]
    path = lab / "out" / f"{snapshot_id}.snapshot.json"
    evidence = lab / "evidence" / f"{snapshot_id}.json"
    if tamper == "bytes":
        path.write_bytes(content + b"\n")
    elif tamper == "forged_evidence":
        data = json.loads(content)
        data["companies"][0]["nome_emp"] = "Conteúdo estranho à fixture"
        path.write_text(json.dumps(data), encoding="utf-8")
        record = json.loads(evidence.read_bytes())
        record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        evidence.write_text(json.dumps(record), encoding="utf-8")
    elif tamper == "missing_evidence":
        evidence.unlink()

    # Enquanto não há custódia validada, nem confirmação de ausência autoriza
    # automaticamente uma segunda tentativa pelo fluxo compartilhado.
    with pytest.raises(RuntimeError):
        lab_sender.run_lab(
            lab,
            LAB_HOST,
            "B",
            transport_factory=factory,
            emit=events.append,
            retry_absent=snapshot_id,
        )
    assert len(attempts) == 1


def test_existing_lock_prevents_send(lab):
    transport = Mock()
    with sync.exclusive_run(lab / "out", "sender"), pytest.raises(RuntimeError):
        lab_sender.run_lab(
            lab, LAB_HOST, "A", transport_factory=Mock(return_value=transport)
        )
    transport.send.assert_not_called()
    assert not list((lab / "evidence").iterdir())


def test_interruption_during_send_leaves_attempt_blocked(lab):
    transport = Mock()
    transport.send.side_effect = [KeyboardInterrupt, None]
    factory = Mock(return_value=transport)
    with pytest.raises(KeyboardInterrupt):
        lab_sender.run_lab(lab, LAB_HOST, "A", transport_factory=factory)
    snapshot_id = transport.send.call_args.args[1]
    with pytest.raises(lab_sender.ReconciliationRequired):
        lab_sender.run_lab(lab, LAB_HOST, "B", transport_factory=factory)
    with pytest.raises(RuntimeError, match="reconciliação"):
        lab_sender.run_lab(
            lab, LAB_HOST, "B", transport_factory=factory, retry_absent=snapshot_id
        )
    assert transport.send.call_count == 1


@pytest.mark.parametrize(
    ("host", "destination"),
    [
        (LAB_HOST, "192.168.253.20"),
        ("127.0.0.1", "127.0.0.1"),
    ],
)
def test_real_transport_builds_pinned_ssh_command_without_network(
    lab, monkeypatch, host, destination
):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)  # subprocesso simulado
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(sync.subprocess, "run", run)
    result = lab_sender.run_lab(lab, host, "A")
    args, options = run.call_args
    command = args[0]
    assert command[-1] == f"ibd-sftp-lab@{destination}"
    assert command[command.index("-P") + 1] == "2222"
    assert command[command.index("-F") + 1] == "none"
    assert Path(command[command.index("-S") + 1]).parent == lab
    assert "GlobalKnownHostsFile=none" in command
    assert "IdentityAgent=none" in command
    assert "StrictHostKeyChecking=yes" in command
    assert any(option.startswith("UserKnownHostsFile=") for option in command)
    batch = options["input"].splitlines()
    attempt = batch[0][len('mkdir "'):-1]
    assert batch[0].startswith('mkdir "/inbox/attempt-')
    assert batch[1].endswith(f'"{attempt}/{result.name}"')
    assert batch[3].endswith(f'"{attempt}/{result.name}.manifest.json"')
    assert batch[-1] == f'rename "{attempt}/ready.part" "{attempt}/ready"'
    assert not any(line.split()[0] in {"ln", "rm", "rmdir"} for line in batch)
    assert options["timeout"] == 300
    assert options["cwd"] == lab
    assert options["env"]["PATH"] == str(lab)


@pytest.mark.parametrize(
    "path",
    [
        r"\\server\share\lab",
        r"\\?\C:\lab",
        r"\\.\C:\lab",
        r"C:lab",
        r"C:\one\..\lab",
        r"C:\lab\dir:stream",
        r"C:\lab\NUL",
    ],
)
def test_windows_paths_rejected_before_volume_or_metadata(path, monkeypatch):
    volume = Mock()
    attributes = Mock()
    monkeypatch.setattr(lab_sender, "_windows_fixed_volume", volume)
    monkeypatch.setattr(lab_sender, "_windows_attributes", attributes)
    with pytest.raises(ValueError, match="absoluto"):
        lab_sender._windows_local_path(path)
    volume.assert_not_called()
    attributes.assert_not_called()


@pytest.mark.parametrize("mapped", [r"\Device\Mup\server\share", r"\??\C:\outro"])
def test_windows_mapped_drive_or_subst_rejected_before_path_access(mapped, monkeypatch):
    def query(_drive, buffer, _size):
        buffer.value = mapped
        return len(mapped)

    api = Mock(side_effect=lambda name, *_: {"QueryDosDeviceW": query}[name])
    attrs = Mock()
    monkeypatch.setattr(lab_sender, "_win_api", api)
    monkeypatch.setattr(lab_sender, "_windows_attributes", attrs)
    with pytest.raises(ValueError, match="Volume"):
        lab_sender._windows_local_path(r"Z:\lab")
    assert [call.args[0] for call in api.call_args_list] == ["QueryDosDeviceW"]
    attrs.assert_not_called()


def test_windows_junction_stops_before_inspecting_descendant(monkeypatch):
    monkeypatch.setattr(lab_sender, "_windows_fixed_volume", lambda _: True)
    attrs = Mock(side_effect=[0, lab_sender._REPARSE])
    monkeypatch.setattr(lab_sender, "_windows_attributes", attrs)
    with pytest.raises(ValueError, match="Redirecionamento"):
        lab_sender._windows_local_path(r"C:\junction\lab")
    assert [call.args[0] for call in attrs.call_args_list] == [
        PureWindowsPath("C:/"),
        PureWindowsPath("C:/junction"),
    ]


@pytest.fixture
def openssh_installation(tmp_path, monkeypatch):
    windows = tmp_path / "Windows"
    ssh_directory = windows / "System32" / "OpenSSH"
    component = (
        windows
        / "WinSxS"
        / "amd64_openssh-client-components-onecore_31bf3856ad364e35_10.0.26100.1_none_0123456789abcdef"
    )
    ssh_directory.mkdir(parents=True)
    component.mkdir(parents=True)
    (ssh_directory / "ssh.exe").write_bytes(b"ssh fixture")
    (ssh_directory / "sftp.exe").write_bytes(b"sftp fixture")
    for file in ssh_directory.iterdir():
        os.link(file, component / file.name)
    pins = [
        hashlib.sha256(data).hexdigest() for data in (b"ssh fixture", b"sftp fixture")
    ]
    monkeypatch.setenv("SystemRoot", r"Z:\ambient")
    monkeypatch.setenv("PATH", r"Z:\ambient")
    monkeypatch.setattr(
        lab_sender, "_windows_system_directory", lambda: ssh_directory.parent
    )
    monkeypatch.setattr(lab_sender, "_windows_local_path", lambda path: path)
    monkeypatch.setattr(
        lab_sender, "_windows_hard_links", lambda path: (path, component / path.name)
    )
    acl = Mock(return_value=("S-1-5-18", [("S-1-5-32-544", 0x1F01FF)]))
    catalog = Mock()
    monkeypatch.setattr(lab_sender, "_windows_acl", acl)
    monkeypatch.setattr(lab_sender, "_verify_windows_catalog", catalog)
    return ssh_directory, component, pins, acl, catalog


def test_windows_openssh_accepts_official_links_and_ignores_environment(
    openssh_installation,
):
    ssh_directory, component, pins, acl, catalog = openssh_installation
    assert lab_sender._windows_openssh_client(*pins) == str(ssh_directory / "sftp.exe")
    assert catalog.call_count == 2
    inspected = {call.args[0] for call in acl.call_args_list}
    assert {
        ssh_directory,
        ssh_directory.parent,
        component,
        component / "ssh.exe",
    } <= inspected


def test_windows_openssh_rejects_binary_replacement_or_unapproved_hash(
    openssh_installation,
):
    ssh_directory, _, pins, _, catalog = openssh_installation
    with pytest.raises(ValueError, match="obrigatórios"):
        lab_sender._windows_openssh_client(None, pins[1])
    with pytest.raises(ValueError, match="diverge"):
        lab_sender._windows_openssh_client("0" * 64, pins[1])
    catalog.assert_not_called()
    (ssh_directory / "sftp.exe").write_bytes(b"modified fixture")
    with pytest.raises(ValueError, match="diverge"):
        lab_sender._windows_openssh_client(*pins)


@pytest.mark.parametrize("location", ["primary", "alternate"])
def test_windows_openssh_rejects_redirected_path(
    openssh_installation, monkeypatch, location
):
    directory, component, pins, _, catalog = openssh_installation
    redirected = (directory if location == "primary" else component) / "ssh.exe"

    def check(path):
        if path == redirected:
            raise ValueError("Redirecionamento no caminho local")
        return path

    monkeypatch.setattr(lab_sender, "_windows_local_path", check)
    with pytest.raises(ValueError, match="Redirecionamento"):
        lab_sender._windows_openssh_client(*pins)
    catalog.assert_not_called()


def test_windows_openssh_rejects_alias_outside_component_store(
    openssh_installation, monkeypatch
):
    directory, _, pins, _, catalog = openssh_installation
    outside = directory.parent.parent.parent / "ssh.exe"
    primary = directory / "ssh.exe"
    os.link(primary, outside)
    monkeypatch.setattr(lab_sender, "_windows_hard_links", lambda _: (primary, outside))
    with pytest.raises(ValueError, match="fora do componente"):
        lab_sender._windows_openssh_client(*pins)
    catalog.assert_not_called()


def test_windows_openssh_rejects_incomplete_link_inventory(
    openssh_installation, monkeypatch
):
    _, _, pins, _, catalog = openssh_installation
    monkeypatch.setattr(lab_sender, "_windows_hard_links", lambda path: (path,))
    with pytest.raises(ValueError, match="inconclusivo"):
        lab_sender._windows_openssh_client(*pins)
    catalog.assert_not_called()


@pytest.mark.parametrize("location", ["directory", "binary", "store", "owner"])
def test_windows_openssh_rejects_unsafe_acl(openssh_installation, location):
    directory, component, pins, acl, catalog = openssh_installation
    target = {
        "directory": directory,
        "binary": directory / "ssh.exe",
        "store": component,
        "owner": component / "ssh.exe",
    }[location]

    def metadata(path):
        if path == target:
            return (
                "S-1-5-11" if location == "owner" else "S-1-5-18",
                [("S-1-5-11", 0x100 if location == "binary" else 0x40)],
            )
        return "S-1-5-18", []

    acl.side_effect = metadata
    with pytest.raises(ValueError, match="não confiável"):
        lab_sender._windows_openssh_client(*pins)
    catalog.assert_not_called()


def test_windows_openssh_rejects_catalog_failure_even_with_approved_hash(
    openssh_installation,
):
    _, _, pins, _, catalog = openssh_installation
    catalog.side_effect = ValueError("Catálogo do OpenSSH não validado offline")
    with pytest.raises(ValueError, match="Catálogo"):
        lab_sender._windows_openssh_client(*pins)


@pytest.mark.parametrize(
    "relative",
    [
        "ssh/id_ed25519",
        "ssh/known_hosts",
        "out/sender.status.json",
        "out/fixture.snapshot.json",
        "evidence/transfer.pending.json",
    ],
)
def test_sensitive_files_still_require_single_link(lab, relative):
    file = lab / relative
    if not file.exists():
        file.write_bytes(b"fixture")
        file.chmod(0o600)
    os.link(file, file.with_name("second-link"))
    with pytest.raises(ValueError, match="Entrada"):
        lab_sender._check_entry(file)


@pytest.mark.skipif(os.name != "nt", reason="APIs nativas do Windows")
def test_windows_native_links_acl_and_catalog_on_synthetic_file(tmp_path):
    binary = tmp_path / "synthetic.exe"
    binary.write_bytes(b"Fixture sintetica sem catalogo")
    alias = tmp_path / "link.exe"
    os.link(binary, alias)
    assert {Path(link) for link in lab_sender._windows_hard_links(binary)} == {
        binary,
        alias,
    }
    owner, entries = lab_sender._windows_acl(binary)
    assert owner.startswith("S-1-")
    assert entries
    with (
        binary.open("rb") as stream,
        pytest.raises(ValueError, match="Catálogo registrado"),
    ):
        lab_sender._verify_windows_catalog(binary, stream)


@pytest.mark.skipif(os.name != "nt", reason="Handle de arquivo Windows")
@pytest.mark.parametrize("trust_result", [0, -1])
def test_windows_catalog_uses_local_sha256_and_releases_handles(
    tmp_path, monkeypatch, trust_result
):
    binary = tmp_path / "fixture.exe"
    binary.write_bytes(b"fixture sem assinatura real")
    catalog = tmp_path / "fixture.cat"
    release_catalog, release_context = Mock(), Mock()

    def acquire(output, _, algorithm, __, flags):
        assert algorithm == "SHA256" and flags == 0
        output._obj.value = 10
        return 1

    def hash_file(admin, _, size, digest, __):
        assert admin.value == 10 and size._obj.value == 32
        digest[:] = b"a" * 32
        return 1

    def catalog_info(handle, path, _):
        assert handle == 20
        path._obj.path = str(catalog)
        return 1

    def verify(_, __, pointer):
        request = pointer._obj
        assert request.choice == 2
        assert request.flags == 0x1010
        assert request.member.contents.member == str(binary)
        assert request.member.contents.catalog == str(catalog)
        assert request.member.contents.tag == (b"a" * 32).hex().upper()
        return trust_result

    apis = {
        "CryptCATAdminAcquireContext2": acquire,
        "CryptCATAdminCalcHashFromFileHandle2": hash_file,
        "CryptCATAdminEnumCatalogFromHash": lambda *_: 20,
        "CryptCATCatalogInfoFromContext": catalog_info,
        "CryptCATAdminReleaseContext": release_context,
        "CryptCATAdminReleaseCatalogContext": release_catalog,
        "WinVerifyTrust": verify,
    }
    monkeypatch.setattr(lab_sender, "_system_api", lambda _, name, *__: apis[name])
    with binary.open("rb") as stream:
        if trust_result:
            with pytest.raises(ValueError, match="não validado offline"):
                lab_sender._verify_windows_catalog(binary, stream)
        else:
            lab_sender._verify_windows_catalog(binary, stream)
    assert release_catalog.call_args.args[1:] == (20, 0)
    assert release_context.call_args.args[1:] == (0,)


@pytest.mark.skipif(
    os.name != "nt", reason="API e compartilhamento de arquivos Windows"
)
def test_windows_native_path_and_upload_guard(tmp_path):
    assert lab_sender._windows_local_path(tmp_path) == tmp_path
    assert lab_sender._windows_system_directory().name.lower() == "system32"
    with pytest.raises(ValueError, match="ACL"):
        lab_sender._require_windows_acl(False)
    folder = tmp_path / "upload"
    folder.mkdir()
    staged = folder / "stage"
    staged.write_bytes(b"fixture")
    with lab_sender._protect_upload(staged):
        assert staged.read_bytes() == b"fixture"
        with pytest.raises(PermissionError):
            staged.write_bytes(b"inadequado")
        with pytest.raises(PermissionError):
            staged.unlink()
        with pytest.raises(PermissionError):
            folder.rename(tmp_path / "moved")
    assert staged.read_bytes() == b"fixture"


def test_original_replaced_after_validation_does_not_change_upload(lab):
    sent = []

    def emit(event):
        if event["event"] == "attempt":
            original = lab / "out" / f"{event['snapshot_id']}.snapshot.json"
            original.write_bytes(b"arquivo fora da fixture")

    def send(path, _):
        sent.append(path.read_bytes())

    lab_sender.run_lab(
        lab,
        LAB_HOST,
        "A",
        transport_factory=lambda **_: SimpleNamespace(send=send),
        emit=emit,
    )
    assert json.loads(sent[0])["companies"][0]["codi_emp"] == 91001


def test_status_loss_blocks_new_generation(lab):
    transport = Mock()
    factory = Mock(return_value=transport)
    lab_sender.run_lab(lab, LAB_HOST, "A", transport_factory=factory)
    (lab / "out" / "sender.status.json").unlink()
    with pytest.raises(lab_sender.ReconciliationRequired, match="sem status"):
        lab_sender.run_lab(lab, LAB_HOST, "B", transport_factory=factory)
    assert transport.send.call_count == 1


@pytest.mark.parametrize("failure_at", ["transport", "status"])
def test_post_rename_failure_reconciles_without_sending_twice(
    lab, failure_at, monkeypatch
):
    remote = {}
    events = []

    def send(path, snapshot_id):
        remote[snapshot_id] = path.read_bytes()
        if failure_at == "transport":
            raise RuntimeError("Falha sintética após publicação")

    if failure_at == "status":
        original_status = sync._status

        def fail_recording_success(directory, name, result, snapshot_id=None):
            # O sender registra a publicação como não confirmada, não como entregue.
            if result == "published_unconfirmed":
                raise RuntimeError("Falha sintética após publicação")
            original_status(directory, name, result, snapshot_id)

        monkeypatch.setattr(sync, "_status", fail_recording_success)

    transport = Mock(side_effect=send)
    factory = Mock(return_value=SimpleNamespace(send=transport))

    def run(**kwargs):
        return lab_sender.run_lab(
            lab, LAB_HOST, "A", transport_factory=factory, emit=events.append, **kwargs
        )

    with pytest.raises(RuntimeError, match="publicação"):
        run()
    snapshot_id, content = next(iter(remote.items()))
    with pytest.raises(lab_sender.ReconciliationRequired):
        run()
    with pytest.raises(lab_sender.ReconciliationRequired):
        run(retry_absent="00000000-0000-4000-8000-000000000000")
    assert run(confirm_delivered=snapshot_id) is None
    assert events[-1]["event"] == "reconciled"
    assert events[-1]["sha256"] == hashlib.sha256(content).hexdigest()
    assert run() is None
    assert events[-1]["event"] == "already_sent"
    transport.assert_called_once()


def test_laboratory_orphan_lock_is_preserved(lab, monkeypatch):
    lock = lab / "out" / ".sender.lock"
    lock.write_text("synthetic stale lock", encoding="utf-8")
    recover = Mock()
    monkeypatch.setattr(sync, "_recover_stale_lock", recover)
    transport = Mock()
    with pytest.raises(RuntimeError, match="simultânea"):
        lab_sender.run_lab(
            lab, LAB_HOST, "A", transport_factory=Mock(return_value=transport)
        )
    recover.assert_not_called()
    transport.send.assert_not_called()
    assert lock.read_text(encoding="utf-8") == "synthetic stale lock"


def test_pending_is_blocked_before_first_read(lab, monkeypatch):
    send = Mock(side_effect=RuntimeError("interrompido"))
    factory = Mock(return_value=SimpleNamespace(send=send))
    with pytest.raises(RuntimeError, match="interrompido"):
        lab_sender.run_lab(lab, LAB_HOST, "A", transport_factory=factory)
    snapshot_id = send.call_args.args[1]
    pending = lab / "out" / f"{snapshot_id}.snapshot.json"
    check_entry = lab_sender._check_entry
    open_path = Path.open

    def reject_redirected(path, **options):
        if path == pending:
            raise ValueError("snapshot redirecionado")
        return check_entry(path, **options)

    def open_after_check(path, *args, **kwargs):
        assert path != pending
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(lab_sender, "_check_entry", reject_redirected)
    monkeypatch.setattr(Path, "open", open_after_check)
    with pytest.raises(RuntimeError, match="reconciliação"):
        lab_sender.run_lab(
            lab, LAB_HOST, "A", transport_factory=factory, retry_absent=snapshot_id
        )
    send.assert_called_once()


def test_operational_transport_keeps_default_argv_and_process_options(lab, monkeypatch):
    monkeypatch.setattr(sync, "_require_sftp_custody", lambda: None)  # subprocesso simulado
    execute = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(sync.subprocess, "run", execute)
    transport = sync.SFTPTransport(
        host="example.invalid",
        user="operador",
        port=22,
        key_file=lab / "ssh" / "id_ed25519",
        known_hosts=lab / "ssh" / "known_hosts",
        remote_directory="/inbox",
    )
    snapshot_id = "00000000-0000-4000-8000-000000000000"
    path = lab / "out" / f"{snapshot_id}.snapshot.json"
    data = lab_sender._synthetic_snapshot("A", now=datetime.now(UTC), snapshot_id=snapshot_id)
    path.write_text(json.dumps(data), encoding="utf-8")
    sync._local_pair(path, snapshot_id, create=True)
    transport.send(path, snapshot_id)
    assert execute.call_args.args[0] == [
        "sftp",
        "-b",
        "-",
        "-P",
        "22",
        "-i",
        str(transport.key_file),
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={transport.known_hosts}",
        "operador@example.invalid",
    ]
    options = execute.call_args.kwargs
    assert options["text"] is True and options["capture_output"] is True
    assert options["check"] is False and options["timeout"] == 300
    lines = options["input"].splitlines()
    attempt = lines[0][len('mkdir "'):-1]
    assert attempt.startswith("/inbox/attempt-")
    assert lines[1].endswith(f'"{attempt}/{path.name}"')
    assert lines[3].endswith(f'"{attempt}/{path.name}.manifest.json"')
    assert lines[7] == f'rename "{attempt}/ready.part" "{attempt}/ready"'
