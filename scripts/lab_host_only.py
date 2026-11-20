"""Ensaio manual Host-Only com cargas de teste e destino fixo."""

import argparse
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from integracao_bd_dominio import incidents
from integracao_bd_dominio.extractor import write_snapshot
from integracao_bd_dominio.snapshots import (
    TABLES,
    VERSION,
    database_path,
    load_snapshot,
    validate_snapshot,
)
from integracao_bd_dominio.sync import (
    SFTPTransport,
    SFTPTransportError,
    _read_received,
    exclusive_run,
    import_inbox,
    receiver_layout,
)
from scripts import lab_sender

HOST = "192.168.56.20"
PORT = 22
USER = "ibd-sftp"
REMOTE = "/incoming"
EMPLOYEE_IDS = {"A": (10,), "B": (10, 11)}


def _require_synthetic_environment():
    if any(name.upper().startswith("IBD_DB_") for name in os.environ):
        raise ValueError("Variáveis de banco são incompatíveis com o ensaio")


def _require_windows():
    if os.name != "nt":
        raise ValueError("Este emissor requer Windows")


def _snapshot_id(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("UUID do ensaio inválido")
    return value


def build_snapshot(cycle, *, snapshot_id=None, generated_at=None):
    company = 91900
    return validate_snapshot(
        {
            "snapshot_id": _snapshot_id(snapshot_id) if snapshot_id else str(uuid4()),
            "version": VERSION,
            "generated_at": generated_at or datetime.now(UTC).isoformat(),
            "companies": [
                {"codi_emp": company, "nome_emp": "Empresa Sintética Host-Only"}
            ],
            "employees": [
                {
                    "codi_emp": company,
                    "i_empregados": employee,
                    "i_filiais": 1,
                    "nome": f"Pessoa Sintética {employee}",
                    "situacao_funcional": "desconhecida",
                }
                for employee in EMPLOYEE_IDS[cycle]
            ],
            "vacations": [],
            "certificates": [],
        }
    )


def _fixture(data, cycle):
    expected = build_snapshot(
        cycle, snapshot_id=data["snapshot_id"], generated_at=data["generated_at"]
    )
    if any(data[field] != expected[field] for field in expected):
        raise ValueError("Carga diferente da fixture Host-Only")
    return expected


def _missing(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def send_cycle(
    root,
    cycle,
    *,
    reviewed=False,
    windows_acls_reviewed=False,
    ssh_sha256=None,
    sftp_sha256=None,
    transport_factory=SFTPTransport,
):
    _require_synthetic_environment()
    _require_windows()
    if not reviewed or not windows_acls_reviewed or cycle not in EMPLOYEE_IDS:
        raise ValueError("Revisão Host-Only, ACLs e ciclo válidos são obrigatórios")
    folder = lab_sender._lab_paths(root)
    out, evidence = folder / "out", folder / "evidence"
    key, known_hosts = folder / "ssh" / "id_ed25519", folder / "ssh" / "known_hosts"
    lab_sender._check_entry(key)
    lab_sender._check_entry(known_hosts)
    attempt = evidence / f"host-only-{cycle}.attempt.json"
    completed = evidence / f"host-only-{cycle}.sent.json"
    with exclusive_run(out, "host-only", recover_stale=False):
        if not _missing(out / "sender.status.json") or not _missing(
            out / ".sender.lock"
        ):
            raise ValueError("Use uma raiz exclusiva do ensaio Host-Only")
        if not _missing(attempt) or not _missing(completed):
            raise ValueError("Ciclo já tentado. Preserve evidências e inspecione")
        out_names = {path.name for path in out.iterdir()} - {".host-only.lock"}
        evidence_names = {path.name for path in evidence.iterdir()}
        if cycle == "A" and (out_names or evidence_names):
            raise ValueError("O ciclo A exige uma raiz nova")
        snapshot = build_snapshot(cycle)
        if cycle == "B":
            first_attempt = evidence / "host-only-A.attempt.json"
            previous = evidence / "host-only-A.sent.json"
            if evidence_names != {first_attempt.name, previous.name}:
                raise ValueError("A precisa estar confirmado. Preserve o estado")
            first = json.loads(lab_sender._read_private(previous, 1024))
            expected_a = f"{_snapshot_id(first['snapshot_id'])}.snapshot.json"
            if (
                out_names != {expected_a}
                or first != json.loads(lab_sender._read_private(first_attempt, 1024))
                or first["cycle"] != "A"
                or datetime.fromisoformat(snapshot["generated_at"])
                <= datetime.fromisoformat(first["generated_at"])
            ):
                raise ValueError("A precisa estar enviado e ser anterior a B")
        transport = transport_factory(
            host=HOST,
            port=PORT,
            user=USER,
            remote_directory=REMOTE,
            key_file=key,
            known_hosts=known_hosts,
            executable=lab_sender._windows_openssh_client(ssh_sha256, sftp_sha256),
            isolated_ssh=True,
        )
        path = write_snapshot(snapshot, out)
        with lab_sender._protect_upload(path):
            expected = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).encode(
                "utf-8"
            )
            content = lab_sender._read_private(path, len(expected))
            if content != expected:
                raise ValueError("Bytes diferentes da fixture validada")
            result = {
                "cycle": cycle,
                "snapshot_id": snapshot["snapshot_id"],
                "generated_at": snapshot["generated_at"],
                "sha256": sha256(content).hexdigest(),
            }
            lab_sender._publish_evidence(attempt, result)
            transport.send(path, snapshot["snapshot_id"])
        lab_sender._publish_evidence(completed, result)
    return result


def receive_cycle(
    inbox, db_directory, cycle, snapshot_id, *, previous_id=None, reviewed=False
):
    _require_synthetic_environment()
    if (
        not reviewed
        or cycle not in EMPLOYEE_IDS
        or (cycle == "B") != (previous_id is not None)
    ):
        raise ValueError("Revisão do receptor e UUIDs do ciclo são obrigatórios")
    if "IBD_SQLITE_READ_GID" in os.environ:
        raise ValueError("O SQLite deste ensaio é privado ao importador")
    identifiers = {cycle: _snapshot_id(snapshot_id)}
    if previous_id is not None:
        identifiers["A"] = _snapshot_id(previous_id)
        if previous_id == snapshot_id:
            raise ValueError("A e B devem ter UUIDs diferentes")
    layout = receiver_layout(inbox)
    folder = Path(db_directory)
    if not folder.is_absolute():
        raise ValueError("Use um diretório absoluto e privado para o SQLite")
    lab_sender._check_entry(folder, directory=True)
    folder = folder.resolve(strict=True)
    if any(folder.is_relative_to(path) for path in (layout.inbox, layout.control)):
        raise ValueError("O SQLite Host-Only exige diretório próprio")
    database = folder / "host-only.sqlite3"
    if database_path(database) != database:
        raise ValueError("Caminho do SQLite redirecionado")
    with exclusive_run(folder, "host-only-check", recover_stale=False):
        for suffix in ("-journal", "-wal", "-shm"):
            if not _missing(database.with_name(database.name + suffix)):
                raise ValueError("SQLite ocupado ou pendente de inspeção")
        if not _missing(database):
            if cycle == "A":
                raise ValueError("O ciclo A exige um SQLite novo")
            lab_sender._check_entry(database)
        if incidents.list_pending_incidents(layout.control):
            raise ValueError("Há incidentes que exigem inspeção")
        files = {f"{value}.snapshot.json" for value in identifiers.values()}
        if {path.name for path in layout.inbox.glob("*.snapshot.json")} != files:
            raise ValueError(
                "Inbox deve conter somente as cargas esperadas já publicadas"
            )
        published = {}
        for name, identifier in identifiers.items():
            path = layout.inbox / f"{identifier}.snapshot.json"
            published[name] = _fixture(_read_received(path, layout, path.lstat()), name)
        current = load_snapshot(database)
        if cycle == "B":
            if not current or current["snapshot_id"] != previous_id:
                raise ValueError("O SQLite ainda não contém a carga A")
            if _fixture(current, "A") != published["A"] or datetime.fromisoformat(
                published["B"]["generated_at"]
            ) <= datetime.fromisoformat(current["generated_at"]):
                raise ValueError("A diverge do SQLite ou B não é mais recente")
        imported = import_inbox(layout.inbox, database)
        current = load_snapshot(database)
        if imported != 1 or not current or current["snapshot_id"] != snapshot_id:
            raise ValueError("Importação não confirmou o UUID solicitado")
        if _fixture(current, cycle) != published[cycle]:
            raise ValueError("O SQLite diverge da carga publicada")
        repeated = import_inbox(layout.inbox, database)
        if repeated != 0 or load_snapshot(database) != current:
            raise ValueError("Reexecução não preservou UUID, horário ou conteúdo")
    return {
        "cycle": cycle,
        "imported": imported,
        "reimported": repeated,
        "snapshot_id": current["snapshot_id"],
        "imported_at": current["imported_at"],
        "counts": {name: len(current[name]) for name in TABLES},
        "employee_ids": sorted(row["i_empregados"] for row in current["employees"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sender = commands.add_parser("send")
    sender.add_argument("--lab-root", required=True)
    sender.add_argument("--windows-acls-reviewed", action="store_true", required=True)
    sender.add_argument("--ssh-sha256", required=True)
    sender.add_argument("--sftp-sha256", required=True)
    receiver = commands.add_parser("receive")
    receiver.add_argument("--inbox", required=True)
    receiver.add_argument("--db-directory", required=True)
    receiver.add_argument("--snapshot-id", required=True)
    receiver.add_argument("--previous-id")
    for command in (sender, receiver):
        command.add_argument("--cycle", choices=EMPLOYEE_IDS, required=True)
        command.add_argument("--reviewed", action="store_true", required=True)
    args = vars(parser.parse_args())
    command = args.pop("command")
    try:
        if command == "send":
            result = send_cycle(args.pop("lab_root"), **args)
        else:
            result = receive_cycle(**args)
    except (
        ValueError,
        OSError,
        RuntimeError,
        sqlite3.Error,
        KeyError,
        TypeError,
    ) as error:
        print(json.dumps({"event": "failed", "command": command}))
        if isinstance(error, SFTPTransportError):
            print(
                json.dumps(
                    {"event": "sftp_failure", "stage": error.stage, "code": error.code}
                ),
                file=sys.stderr,
            )
        return 1
    print(json.dumps({"event": command, **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
