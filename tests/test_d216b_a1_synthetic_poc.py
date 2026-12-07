"""PoC sintetica local ponta a ponta da cadeia A1 (D2.16-B / D216-02).

Exercita exclusivamente com dados ficticios, fonte SQLite temporaria somente
leitura e TLS loopback real os criterios C1 a C6 definidos em
docs/projeto/incrementos/D2.16-B-poc-sintetica-a1-proposta.md, sem alterar
src/ ou scripts/.
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
import socket
import sqlite3
import ssl
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from d216b_a1_worker import (
    AuditRecorder,
    SyntheticReadOnlyConnection,
    create_synthetic_source_db,
)
from integracao_bd_dominio import (
    atomic_inbox,
    https_client,
    https_receiver,
    incidents,
    sftp_payload,
    sync,
)
from integracao_bd_dominio.consistent import SA_SQL_ATTR_TXN_ISOLATION, SA_SQL_TXN_SNAPSHOT
from integracao_bd_dominio.ingestion_delivery_lab import LabDelivery
from integracao_bd_dominio.ingestion_state import IngestionState
from integracao_bd_dominio.snapshots import load_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from test_h044_supervised_isolated import private_destination, storage, supervisor
from tls_ephemeral_fixture import generate_loopback_tls_pair

pytestmark = pytest.mark.skipif(
    os.name != "nt",
    reason="PoC sintetica D2.16-B exige supervisao Windows (Job Object) e custodia NTFS",
)

ROOT = Path(__file__).resolve().parents[1]
WORKER_SCRIPT = Path(__file__).with_name("d216b_a1_worker.py")

SYNTH_DB_SECRET = "SYNTH_DB_PWD_D216B_NEVER_LEAK"
SYNTH_HMAC_HEX = "ab" * 32
SYNTH_HMAC_BYTES = bytes.fromhex(SYNTH_HMAC_HEX)


def _load_send_private_module():
    spec = importlib.util.spec_from_file_location(
        "d216b_send_private_https",
        ROOT / "scripts" / "send_private_https.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sqlite_integrity_ok(db_path: Path) -> bool:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        return rows == [("ok",)]
    finally:
        conn.close()


def _pid_is_terminated(pid: int) -> bool:
    """Confirma via Win32 que o PID do worker nao esta mais ativo."""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return True
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value != STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _seed_dataset_v1(db_path: Path) -> Path:
    """Dataset sintetico #1: empresas 1 e 2 no escopo + empresa 99 fora do escopo."""
    return create_synthetic_source_db(
        db_path,
        companies=[
            (1, "Empresa Sintetica Alfa"),
            (2, "Empresa Sintetica Beta"),
            (99, "Empresa Fora do Escopo"),
        ],
        branches=[
            (1, 10, "Matriz Alfa"),
            (2, 20, "Matriz Beta"),
            (99, 90, "Matriz Oculta"),
        ],
        employees=[
            (1, 101, 10, "Ana Sintetica", "MAT-101", "2023-01-10"),
            (1, 102, 10, "Carlos Sintetico", "MAT-102", "2022-05-01"),
            (2, 201, 20, "Diana Sintetica", "MAT-201", "2024-03-15"),
            (99, 901, 90, "Oculto Fora Escopo", "MAT-901", "2024-01-01"),
        ],
        absences=[
            # codigo 1 = ativo, codigo 5 = afastado, codigo 8 = desligado
            (1, 101, 1, "2023-01-10", None),
            (1, 102, 5, "2026-10-01", None),
            (2, 201, 8, "2026-11-01", None),
            (99, 901, 1, "2024-01-01", None),
        ],
        vacations=[
            (1, 101, 1, "2025-01-10", "2026-01-09", "2026-12-10", 30, 0, 0, "Aberto"),
            (1, 102, 2, "2025-05-01", "2026-04-30", "2027-03-30", 30, 10, 0, "Parcial"),
            (2, 201, 1, "2025-03-15", "2026-03-14", "2027-02-14", 30, 30, 0, "Quitado"),
            (99, 901, 1, "2025-01-01", "2025-12-31", "2026-11-30", 30, 0, 0, "Aberto"),
        ],
        aso_monitoramento=[
            (1, 101, 501, "2026-01-15", "Periodico", "2027-01-15"),
            (1, 102, 502, "2026-02-20", "Retorno", "2027-02-20"),
            (2, 201, 601, "2026-11-02", "Demissional", None),
            (99, 901, 901, "2026-01-05", "Admissional", "2027-01-05"),
        ],
    )


def _seed_dataset_v2(db_path: Path) -> Path:
    """Dataset sintetico #2: valores distintos para provar preservacao de #1 em falhas."""
    return create_synthetic_source_db(
        db_path,
        companies=[
            (1, "Empresa Sintetica Alfa"),
            (2, "Empresa Sintetica Beta"),
        ],
        branches=[
            (1, 10, "Matriz Alfa"),
            (2, 20, "Matriz Beta"),
        ],
        employees=[
            (1, 101, 10, "Bruno Alterado", "MAT-101B", "2025-02-01"),
            (2, 201, 20, "Helena Alterada", "MAT-201B", "2025-04-01"),
        ],
        absences=[
            (1, 101, 1, "2025-02-01", None),
            (2, 201, 1, "2025-04-01", None),
        ],
        vacations=[
            (1, 101, 9, "2026-02-01", "2027-01-31", "2027-12-31", 30, 5, 0, "Alterado"),
        ],
        aso_monitoramento=[
            (1, 101, 999, "2026-11-25", "Periodico", "2027-11-25"),
        ],
    )


def _start_uvicorn_tls(
    app,
    *,
    cert_path: Path,
    key_path: Path,
) -> tuple[uvicorn.Server, threading.Thread, socket.socket, int]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            ssl_certfile=str(cert_path),
            ssl_keyfile=str(key_path),
            log_level="critical",
            access_log=False,
        )
    )
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[listener])),
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2)
        listener.close()
        raise RuntimeError("Receptor TLS sintetico nao iniciou")
    return server, thread, listener, port


def _stop_uvicorn_tls(server, thread, listener) -> None:
    server.should_exit = True
    thread.join(timeout=5)
    if thread.is_alive():
        server.force_exit = True
        thread.join(timeout=2)
    listener.close()


@pytest.fixture
def tls_persistent_receiver(tmp_path, monkeypatch):
    """Sobe receptor HTTPS real sobre TLS loopback com IngestionState e LabDelivery."""
    inbox = tmp_path / "inbox"
    control = tmp_path / "control"
    inbox.mkdir()
    control.mkdir()
    monkeypatch.setenv("IBD_RECEIVER_STATE_DIR", str(control))
    monkeypatch.setenv("IBD_ALLOW_SNAPSHOT_V3", "yes")
    incidents.initialize_history(control)

    state_db = tmp_path / "ingestion_state.sqlite3"
    panel_db = tmp_path / "panel.sqlite3"
    state = IngestionState.initialize(state_db)
    state.migrate_publication()
    delivery = LabDelivery(state, inbox, allow_v3=True)

    app = https_receiver._create_app(
        credentials={("synthetic", "key"): (SYNTH_HMAC_BYTES, {1, 2})},
        allow_v3=True,
        delivery=delivery,
    )
    cert_path, key_path = generate_loopback_tls_pair(tmp_path / "tls")
    server, thread, listener, port = _start_uvicorn_tls(
        app, cert_path=cert_path, key_path=key_path
    )
    try:
        yield type(
            "PersistentTLSReceiver",
            (),
            {
                "url": f"https://localhost:{port}/ingest",
                "port": port,
                "cert": cert_path,
                "inbox": inbox,
                "control": control,
                "state": state,
                "state_db": state_db,
                "panel_db": panel_db,
                "delivery": delivery,
            },
        )()
    finally:
        _stop_uvicorn_tls(server, thread, listener)


def _signed_https_post(
    port: int,
    *,
    cafile: Path,
    snapshot_bytes: bytes,
    manifest_bytes: bytes,
    snapshot_id: str,
    sender: str = "synthetic",
    key: str = "key",
    secret: bytes = SYNTH_HMAC_BYTES,
    timestamp: str | None = None,
    nonce: str | None = None,
    signature: str | None = None,
    snapshot_sha256: str | None = None,
    manifest_sha256: str | None = None,
    body_override: bytes | None = None,
) -> tuple[int, bytes]:
    sh = snapshot_sha256 or hashlib.sha256(snapshot_bytes).hexdigest()
    mh = manifest_sha256 or hashlib.sha256(manifest_bytes).hexdigest()
    ts = timestamp if timestamp is not None else str(int(time.time()))
    nc = nonce if nonce is not None else uuid4().hex + uuid4().hex
    fields = ("POST", "/ingest", sender, key, snapshot_id, sh, mh, ts, nc)
    sig = signature if signature is not None else hmac.new(
        secret, https_client.canonical_request(*fields), "sha256"
    ).hexdigest()
    headers = {
        "Content-Type": "application/vnd.ibd.snapshot-pair",
        "X-IBD-Sender": sender,
        "X-IBD-Key": key,
        "X-IBD-Snapshot": snapshot_id,
        "X-IBD-Snapshot-SHA256": sh,
        "X-IBD-Manifest-SHA256": mh,
        "X-IBD-Timestamp": ts,
        "X-IBD-Nonce": nc,
        "X-IBD-Signature": sig,
    }
    body = (
        body_override
        if body_override is not None
        else len(manifest_bytes).to_bytes(4, "big") + manifest_bytes + snapshot_bytes
    )
    ctx = ssl.create_default_context(cafile=str(cafile))
    conn = http.client.HTTPSConnection("localhost", port, context=ctx, timeout=5)
    try:
        conn.request("POST", "/ingest", body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _wire_supervised_worker(monkeypatch, *, source_db: Path, audit_file: Path, fault: str = ""):
    """Conecta o supervisor real (Job Object Windows) ao worker sintetico D2.16-B."""
    monkeypatch.setenv("IBD_D216B_SOURCE_DB", str(source_db))
    monkeypatch.setenv("IBD_D216B_AUDIT_FILE", str(audit_file))
    if fault:
        monkeypatch.setenv("IBD_D216B_FAULT", fault)
    else:
        monkeypatch.delenv("IBD_D216B_FAULT", raising=False)
    monkeypatch.delenv("SQLCONNECT", raising=False)

    real_supervise = supervisor.supervise
    outcomes = []

    def supervised_with_real_job(command, payload, timeout):
        outcome = real_supervise([sys.executable, "-I", "-B", str(WORKER_SCRIPT)], payload, timeout)
        outcomes.append(outcome)
        return outcome

    monkeypatch.setattr(supervisor, "supervise", supervised_with_real_job)
    monkeypatch.setattr(supervisor, "_hidden_console_ready", lambda: True)
    return outcomes


def _make_prompt(*, destination: Path, forbid_hmac: bool = False):
    def prompt(text: str) -> str:
        if "Destino" in text:
            return str(destination)
        if "HMAC" in text:
            if forbid_hmac:
                raise AssertionError("Transporte HTTPS acionado indevidamente apos falha")
            return SYNTH_HMAC_HEX
        if "file_identity" in text:
            return r"C:\dados\sintetico_d216b.db"
        if "database" in text:
            return "dominio_sintetico"
        if "server" in text:
            return "srv_sintetico"
        if "uid" in text:
            return "EXTERNO"
        return SYNTH_DB_SECRET

    return prompt


def _build_v3_snapshot_dict(*, company_id: int, fonte_aso: str = "monitoramento_saude") -> dict:
    return {
        "snapshot_id": str(uuid4()),
        "version": 3,
        "fonte_aso": fonte_aso,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [{"codi_emp": company_id, "nome_emp": f"Empresa {company_id}"}],
        "employees": [
            {
                "codi_emp": company_id,
                "i_empregados": 1,
                "i_filiais": 1,
                "nome": "Pessoa Sintetica",
                "situacao_funcional": "ativo",
            }
        ],
        "vacations": [
            {
                "codi_emp": company_id,
                "i_empregados": 1,
                "i_ferias_aquisitivos": 1,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": "2026-11-30",
                "situacao": "Aberto",
                "dias_direito": 30,
                "dias_gozados": 0,
                "dias_abono": 0,
            }
        ],
        "certificates": [
            {
                "codi_emp": company_id,
                "i_empregados": 1,
                "fonte_aso": fonte_aso,
                "id_aso_origem": 10,
                "data": "2026-01-10",
                "tipo": "Periodico",
                "data_vencimento": "2027-01-10",
            }
        ],
    }


def _manifest_for(snapshot_bytes: bytes, snapshot_id: str) -> bytes:
    return json.dumps(
        {
            "snapshot_id": snapshot_id,
            "filename": f"{snapshot_id}.snapshot.json",
            "size_bytes": len(snapshot_bytes),
            "sha256": hashlib.sha256(snapshot_bytes).hexdigest(),
        },
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# C1 e C2: Fluxo ponta a ponta real + garantias de somente leitura e higiene
# ---------------------------------------------------------------------------
def test_c1_c2_full_a1_chain_readonly_v3_tls_receiver_import_panel(
    private_destination, tls_persistent_receiver, tmp_path, monkeypatch, capsys
):
    folder, sid, _ = private_destination
    source_db = _seed_dataset_v1(tmp_path / "source_v1.sqlite3")
    source_hash_before = _sha256_file(source_db)
    audit_file = tmp_path / "audit_c1.json"

    supervise_outcomes = _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_file)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder))

    # Spy transparente sobre send_private para comprovar que a conexao SQL e o
    # processo worker ja encerraram ANTES do inicio do transporte HTTPS.
    real_sender_module = _load_send_private_module()
    real_send_private = real_sender_module.send_private
    transport_evidence = {}

    def audited_send_private(*args, **kwargs):
        audit_snapshot = json.loads(audit_file.read_text(encoding="utf-8"))
        transport_evidence["snapshot_id"] = args[1]
        transport_evidence["audit_at_transport_start"] = audit_snapshot
        transport_evidence["worker_terminated_before_transport"] = _pid_is_terminated(
            audit_snapshot["worker_pid"]
        )
        return real_send_private(*args, **kwargs)

    real_sender_module.send_private = audited_send_private
    monkeypatch.setattr(supervisor, "_load_https_sender", lambda: real_sender_module)

    exit_code = supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ])

    captured = capsys.readouterr()
    assert exit_code == 0, captured.out
    assert "CONCLUIDO: publicação na inbox; importação não confirmada." in captured.out
    # Sanitizacao: nenhum segredo sintetico pode vazar em stdout/stderr.
    assert SYNTH_DB_SECRET not in captured.out + captured.err
    assert SYNTH_HMAC_HEX not in captured.out + captured.err

    # Supervisao Windows Job Object real confirmou limpeza.
    assert len(supervise_outcomes) == 1
    assert supervise_outcomes[0]["motivo"] == "concluido"
    assert supervise_outcomes[0]["limpeza_confirmada"] is True

    # Evidencias C2: zero DML/DDL, SNAPSHOT verificado 3x, rollback e close ANTES
    # da custodia privada e ANTES do transporte HTTPS, sem conexao/processo SQL ativo.
    audit = transport_evidence["audit_at_transport_start"]
    assert transport_evidence["worker_terminated_before_transport"] is True
    assert audit["dml_ddl_attempts"] == 0
    assert audit["active_connections"] == 0
    assert audit["closed"] is True
    assert audit["rollback_count"] >= 2  # consistent.py + run_shmem
    assert audit["isolation_set_attrs"] == [[SA_SQL_ATTR_TXN_ISOLATION, SA_SQL_TXN_SNAPSHOT]]
    assert audit["isolation_checks"] == 3
    assert any("bethadba.geempre" in sql.lower() for sql in audit["sql_statements"])
    assert any("bethadba.foempregados" in sql.lower() for sql in audit["sql_statements"])
    assert any("bethadba.foferias_aquisitivos" in sql.lower() for sql in audit["sql_statements"])
    assert any("bethadba.fomonitoramento_saude_trabalhador" in sql.lower() for sql in audit["sql_statements"])
    assert any("bethadba.foafastamentos" in sql.lower() for sql in audit["sql_statements"])
    assert all(
        sql == "SET TEMPORARY OPTION request_timeout = 15" or sql.upper().startswith("SELECT ")
        for sql in audit["sql_statements"]
    )
    assert audit["worker_pid"] != os.getpid()

    event_names = [entry["event"] for entry in audit["events"]]
    idx_connect = event_names.index("connect")
    idx_set_attr = event_names.index("set_attr")
    idx_last_select = max(i for i, name in enumerate(event_names) if name == "sql_select")
    idx_first_rollback = event_names.index("rollback")
    idx_close = event_names.index("close")
    idx_before_write = event_names.index("before_private_write")
    idx_after_write = event_names.index("after_private_write")
    assert idx_connect < idx_set_attr < idx_last_select < idx_first_rollback < idx_close < idx_before_write < idx_after_write

    # Arquivo da fonte SQL sintetica permaneceu byte-a-byte intocado.
    assert _sha256_file(source_db) == source_hash_before

    # Receptor persistiu estado e publicou exatamente 1 tentativa na inbox.
    snapshot_id = transport_evidence["snapshot_id"]
    assert audit["snapshot_id"] == snapshot_id
    assert IngestionState(tls_persistent_receiver.state_db).is_published(snapshot_id)
    assert len(list(tls_persistent_receiver.inbox.glob("attempt-*"))) == 1

    # Importacao real na inbox e leitura pelo painel (StoredSource).
    assert sync.import_inbox(tls_persistent_receiver.inbox, tls_persistent_receiver.panel_db) == 1
    assert sync.import_inbox(tls_persistent_receiver.inbox, tls_persistent_receiver.panel_db) == 0
    assert _sqlite_integrity_ok(tls_persistent_receiver.panel_db)

    source = StoredSource(tls_persistent_receiver.panel_db, allow_v3=True).for_request()
    assert source.snapshot_metadata().snapshot_id == snapshot_id
    assert source.companies() == [
        {"id": 1, "name": "Empresa Sintetica Alfa"},
        {"id": 2, "name": "Empresa Sintetica Beta"},
    ]
    # Empresa 99 fora do escopo nunca pode aparecer no painel.
    vacations = source.vacations()
    assert len(vacations) == 3
    assert {row["company_id"] for row in vacations} == {1, 2}
    statuses_by_employee = {row["employee"]: row["functional_status"] for row in vacations}
    assert statuses_by_employee == {
        "Ana Sintetica": "ativo",
        "Carlos Sintetico": "afastado",
        "Diana Sintetica": "desligado",
    }
    certificates = source.certificates()
    assert len(certificates) == 3
    assert all(row["fonte_aso"] == "monitoramento_saude" for row in certificates)
    assert {row["company_id"] for row in certificates} == {1, 2}


def test_c2_readonly_adapter_blocks_dml_ddl_and_consistent_rejects_non_snapshot(
    private_destination, tls_persistent_receiver, tmp_path, monkeypatch, capsys
):
    folder, _, _ = private_destination
    source_db = _seed_dataset_v1(tmp_path / "source_ro.sqlite3")
    hash_before = _sha256_file(source_db)

    # 1) Prova direta de bloqueio DML/DDL no adaptador + authorizer SQLite.
    audit_direct = AuditRecorder(tmp_path / "audit_ro_direct.json")
    conn = SyntheticReadOnlyConnection(
        source_db,
        identity=("srv_sintetico", "dominio_sintetico", r"C:\dados\sintetico_d216b.db", "EXTERNO", "SharedMemory"),
        audit=audit_direct,
    )
    try:
        cur = conn.cursor()
        try:
            for forbidden in (
                "INSERT INTO bethadba.geempre VALUES (500, 'Bloqueado')",
                "UPDATE bethadba.geempre SET nome_emp = 'X' WHERE codi_emp = 1",
                "DELETE FROM bethadba.geempre WHERE codi_emp = 1",
                "DROP TABLE bethadba.geempre",
                "CREATE TABLE bethadba.invasora (id INT)",
            ):
                with pytest.raises(PermissionError):
                    cur.execute(forbidden)
            # Mesmo chamando o cursor SQLite interno diretamente, PRAGMA query_only + authorizer bloqueiam.
            with pytest.raises(sqlite3.DatabaseError):
                cur._inner.execute("INSERT INTO bethadba.geempre VALUES (501, 'Bloqueado')")
        finally:
            cur.close()
    finally:
        conn.rollback()
        conn.close()
    assert audit_direct.data["dml_ddl_attempts"] == 5
    assert _sha256_file(source_db) == hash_before

    # 2) Se o banco nao confirmar isolamento SNAPSHOT, consistent.py recusa, faz rollback/close e bloqueia custodia/envio.
    audit_file = tmp_path / "audit_no_snapshot.json"
    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_file, fault="no_snapshot_isolation")
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))

    code = supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ])
    assert code == 2
    assert "INCONCLUSIVO" in capsys.readouterr().out
    audit = json.loads(audit_file.read_text(encoding="utf-8"))
    assert audit["rollback_count"] >= 2
    assert audit["closed"] is True
    assert audit["active_connections"] == 0
    assert audit["snapshot_id"] is None
    assert not (folder / "snapshots.sqlite3").exists()
    assert list(tls_persistent_receiver.inbox.glob("attempt-*")) == []


# ---------------------------------------------------------------------------
# C3: Limites de execucao (DataLimits, Job Object timeout, HTTPS global_timeout)
# ---------------------------------------------------------------------------
def test_c3_execution_limits_data_limits_job_timeout_and_https_global_timeout(
    private_destination, tls_persistent_receiver, tmp_path, monkeypatch, capsys
):
    folder, _, _ = private_destination
    source_db = _seed_dataset_v1(tmp_path / "source_c3.sqlite3")

    # C3(a): Excesso de linhas no DataLimits (IBD_MAX_EMPLOYEES=1 com 3 empregados).
    audit_limit = tmp_path / "audit_c3_limits.json"
    monkeypatch.setenv("IBD_MAX_EMPLOYEES", "1")
    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_limit)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))

    code = supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ])
    assert code == 2
    assert "INCONCLUSIVO" in capsys.readouterr().out
    audit = json.loads(audit_limit.read_text(encoding="utf-8"))
    assert audit["closed"] is True
    assert audit["rollback_count"] >= 2
    assert audit["snapshot_id"] is None
    assert not (folder / "snapshots.sqlite3").exists()
    monkeypatch.delenv("IBD_MAX_EMPLOYEES", raising=False)

    # C3(a2): Excesso de bytes no DataLimits (IBD_MAX_SNAPSHOT_BYTES=1024).
    audit_bytes = tmp_path / "audit_c3_bytes.json"
    monkeypatch.setenv("IBD_MAX_SNAPSHOT_BYTES", "1024")
    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_bytes)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))

    code_bytes = supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ])
    assert code_bytes == 2
    assert "INCONCLUSIVO" in capsys.readouterr().out
    audit_b = json.loads(audit_bytes.read_text(encoding="utf-8"))
    assert audit_b["closed"] is True
    assert audit_b["rollback_count"] >= 2
    assert audit_b["snapshot_id"] is None
    assert not (folder / "snapshots.sqlite3").exists()
    monkeypatch.delenv("IBD_MAX_SNAPSHOT_BYTES", raising=False)

    # C3(b): Timeout real no worker encerrado pelo Windows Job Object.
    audit_timeout = tmp_path / "audit_c3_timeout.json"
    outcomes = _wire_supervised_worker(
        monkeypatch, source_db=source_db, audit_file=audit_timeout, fault="sleep_seconds:5"
    )
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))

    started = time.monotonic()
    code_timeout = supervisor.main([
        "--execucao-autorizada",
        "--timeout", "1",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ])
    elapsed_job = time.monotonic() - started
    out_timeout = capsys.readouterr().out
    assert code_timeout == 2
    assert "INCONCLUSIVO: timeout" in out_timeout
    assert elapsed_job < 4.5
    assert outcomes[0]["motivo"] == "timeout"
    assert outcomes[0]["limpeza_confirmada"] is True
    assert not (folder / "snapshots.sqlite3").exists()

    # C3(c): Prazo global do cliente HTTPS (spawn) em receptor lento sintetico.
    slow_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @slow_app.post("/ingest")
    async def slow_ingest():
        await asyncio.sleep(3.5)
        return JSONResponse({"status": "published", "snapshot_id": "slow"}, status_code=201)

    slow_cert, slow_key = generate_loopback_tls_pair(tmp_path / "slow_tls")
    server, thread, listener, slow_port = _start_uvicorn_tls(
        slow_app, cert_path=slow_cert, key_path=slow_key
    )
    try:
        item = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=1), allow_v3=True)
        t0 = time.monotonic()
        with pytest.raises(https_client.DeliveryError):
            https_client.send(
                item,
                url=f"https://localhost:{slow_port}/ingest",
                sender_id="synthetic",
                key_id="key",
                secret=SYNTH_HMAC_BYTES,
                allow_v3=True,
                cafile=str(slow_cert),
                timeout=10,
                global_timeout=1.0,
            )
        elapsed_https = time.monotonic() - t0
        assert elapsed_https < 4.0
    finally:
        _stop_uvicorn_tls(server, thread, listener)
    assert list(tls_persistent_receiver.inbox.glob("attempt-*")) == []


# ---------------------------------------------------------------------------
# C4: Validacao do snapshot v3 (hash adulterado, versao, fonte_aso, escopo)
# ---------------------------------------------------------------------------
def test_c4_snapshot_v3_validation_rejections(tls_persistent_receiver):
    port = tls_persistent_receiver.port
    cafile = tls_persistent_receiver.cert

    # 1) Hash adulterado no corpo do snapshot -> 400
    valid_item = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=1), allow_v3=True)
    corrupted_body = (
        len(valid_item.manifest).to_bytes(4, "big")
        + valid_item.manifest
        + valid_item.snapshot
        + b"x"
    )
    status, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=valid_item.snapshot,
        manifest_bytes=valid_item.manifest,
        snapshot_id=valid_item.snapshot_id,
        body_override=corrupted_body,
    )
    assert status == 400

    # 2) Snapshot v3 sem fonte_aso (assinado com hashes e HMAC coerentes) -> 400
    missing_source = _build_v3_snapshot_dict(company_id=1)
    del missing_source["fonte_aso"]
    raw_missing = json.dumps(missing_source, separators=(",", ":")).encode("utf-8")
    status, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=raw_missing,
        manifest_bytes=_manifest_for(raw_missing, missing_source["snapshot_id"]),
        snapshot_id=missing_source["snapshot_id"],
    )
    assert status == 400

    # 3) Versao divergente (version=99) com hashes e HMAC coerentes -> 400
    bad_version = _build_v3_snapshot_dict(company_id=1)
    bad_version["version"] = 99
    raw_bad_ver = json.dumps(bad_version, separators=(",", ":")).encode("utf-8")
    status, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=raw_bad_ver,
        manifest_bytes=_manifest_for(raw_bad_ver, bad_version["snapshot_id"]),
        snapshot_id=bad_version["snapshot_id"],
    )
    assert status == 400

    # 4) Empresa fora do escopo autorizado da credencial ({1, 2} vs 99) -> 403
    out_of_scope = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=99), allow_v3=True)
    status, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=out_of_scope.snapshot,
        manifest_bytes=out_of_scope.manifest,
        snapshot_id=out_of_scope.snapshot_id,
    )
    assert status == 403

    assert list(tls_persistent_receiver.inbox.glob("attempt-*")) == []


# ---------------------------------------------------------------------------
# C5: Idempotencia (201 -> 200), autenticacao HMAC, replay de nonce e TLS
# ---------------------------------------------------------------------------
def test_c5_idempotency_authentication_replay_and_tls(
    private_destination, tls_persistent_receiver, tmp_path, monkeypatch, capsys
):
    folder, sid, _ = private_destination
    source_db = _seed_dataset_v1(tmp_path / "source_c5.sqlite3")
    audit_file = tmp_path / "audit_c5.json"

    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_file)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))

    # Extrai e grava apenas na custodia privada NTFS (sem enviar ainda).
    code = supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
    ])
    assert code == 0, capsys.readouterr().out
    snapshot_id = json.loads(audit_file.read_text(encoding="utf-8"))["snapshot_id"]

    sender = _load_send_private_module()
    operational_dirs = supervisor._operational_directories()
    send_kwargs = dict(
        operational_dirs=operational_dirs,
        operator_sid=sid,
        url=tls_persistent_receiver.url,
        sender_id="synthetic",
        key_id="key",
        secret=SYNTH_HMAC_BYTES,
        companies=[1, 2],
        snapshot_version=3,
        fonte_aso="monitoramento_saude",
        cafile=str(tls_persistent_receiver.cert),
    )

    # 1o envio -> published (201); 2o envio do mesmo snapshot -> duplicate (200).
    assert sender.send_private(str(folder), snapshot_id, **send_kwargs) == "published"
    assert IngestionState(tls_persistent_receiver.state_db).is_published(snapshot_id)
    assert sender.send_private(str(folder), snapshot_id, **send_kwargs) == "duplicate"
    assert len(list(tls_persistent_receiver.inbox.glob("attempt-*"))) == 1
    assert sync.import_inbox(tls_persistent_receiver.inbox, tls_persistent_receiver.panel_db) == 1
    assert sync.import_inbox(tls_persistent_receiver.inbox, tls_persistent_receiver.panel_db) == 0

    # Rejeicoes de autenticacao sobre TLS loopback real -> 401.
    port = tls_persistent_receiver.port
    cafile = tls_persistent_receiver.cert
    fresh_item = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=1), allow_v3=True)
    # HMAC invalido
    st, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=fresh_item.snapshot,
        manifest_bytes=fresh_item.manifest,
        snapshot_id=fresh_item.snapshot_id,
        signature="0" * 64,
    )
    assert st == 401
    # Chave desconhecida
    st, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=fresh_item.snapshot,
        manifest_bytes=fresh_item.manifest,
        snapshot_id=fresh_item.snapshot_id,
        key="unknown",
    )
    assert st == 401
    # Timestamp expirado (-600 s) e futuro (+600 s)
    for delta in (-600, 600):
        st, _ = _signed_https_post(
            port,
            cafile=cafile,
            snapshot_bytes=fresh_item.snapshot,
            manifest_bytes=fresh_item.manifest,
            snapshot_id=fresh_item.snapshot_id,
            timestamp=str(int(time.time()) + delta),
        )
        assert st == 401

    # Replay de nonce: primeira entrega com nonce fixo -> 201; replay exato -> falha fechada (503).
    fixed_nonce = "c" * 64
    st1, body1 = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=fresh_item.snapshot,
        manifest_bytes=fresh_item.manifest,
        snapshot_id=fresh_item.snapshot_id,
        nonce=fixed_nonce,
    )
    assert st1 == 201
    assert json.loads(body1)["status"] == "published"

    another_item = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=2), allow_v3=True)
    st_replay, _ = _signed_https_post(
        port,
        cafile=cafile,
        snapshot_bytes=another_item.snapshot,
        manifest_bytes=another_item.manifest,
        snapshot_id=another_item.snapshot_id,
        nonce=fixed_nonce,
    )
    assert st_replay == 503
    assert not IngestionState(tls_persistent_receiver.state_db).is_published(another_item.snapshot_id)

    # Rejeicao TLS no cliente real: CA nao confiavel e hostname divergente.
    for host, client_cafile in (("localhost", None), ("127.0.0.1", str(cafile))):
        with pytest.raises(https_client.DeliveryError):
            https_client.send(
                another_item,
                url=f"https://{host}:{port}/ingest",
                sender_id="synthetic",
                key_id="key",
                secret=SYNTH_HMAC_BYTES,
                allow_v3=True,
                cafile=client_cafile,
            )


# ---------------------------------------------------------------------------
# C6: Preservacao da ultima atualizacao valida diante de falhas na tentativa #2
# ---------------------------------------------------------------------------
def test_c6_preserves_last_valid_snapshot_on_all_failure_modes(
    private_destination, tls_persistent_receiver, tmp_path, monkeypatch, capsys
):
    folder, sid, _ = private_destination
    source_db = _seed_dataset_v1(tmp_path / "source_c6.sqlite3")
    audit_v1 = tmp_path / "audit_c6_v1.json"

    # 1) Publica e importa Snapshot #1 valido ponta a ponta.
    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_v1)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder))
    assert supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ]) == 0, capsys.readouterr().out

    snapshot_id_1 = json.loads(audit_v1.read_text(encoding="utf-8"))["snapshot_id"]
    assert sync.import_inbox(tls_persistent_receiver.inbox, tls_persistent_receiver.panel_db) == 1

    baseline_source = StoredSource(tls_persistent_receiver.panel_db, allow_v3=True).for_request()
    baseline_companies = baseline_source.companies()
    baseline_vacations = baseline_source.vacations()
    baseline_certificates = baseline_source.certificates()
    assert baseline_source.snapshot_metadata().snapshot_id == snapshot_id_1

    def assert_panel_preserved():
        assert sync.import_inbox(tls_persistent_receiver.inbox, tls_persistent_receiver.panel_db) == 0
        assert _sqlite_integrity_ok(tls_persistent_receiver.panel_db)
        loaded = load_snapshot(tls_persistent_receiver.panel_db, allow_v3=True)
        assert loaded["snapshot_id"] == snapshot_id_1
        current = StoredSource(tls_persistent_receiver.panel_db, allow_v3=True).for_request()
        assert current.companies() == baseline_companies
        assert current.vacations() == baseline_vacations
        assert current.certificates() == baseline_certificates
        assert all(row["employee"] != "Bruno Alterado" for row in current.vacations())

    # Atualiza fonte sintetica para dataset #2 distinto.
    _seed_dataset_v2(source_db)

    # Falha 1: identidade divergente no worker supervisionado (nao aciona transporte).
    audit_fail_worker = tmp_path / "audit_c6_fail_worker.json"
    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_fail_worker, fault="wrong_identity")
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))
    assert supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
        "--enviar-https",
        "--https-url", tls_persistent_receiver.url,
        "--https-sender-id", "synthetic",
        "--https-key-id", "key",
        "--https-ca-file", str(tls_persistent_receiver.cert),
    ]) == 2
    assert "INCONCLUSIVO" in capsys.readouterr().out
    assert_panel_preserved()

    # Falha 2: carga corrompida (400) no receptor TLS.
    bad_item = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=1), allow_v3=True)
    st, _ = _signed_https_post(
        tls_persistent_receiver.port,
        cafile=tls_persistent_receiver.cert,
        snapshot_bytes=bad_item.snapshot,
        manifest_bytes=bad_item.manifest,
        snapshot_id=bad_item.snapshot_id,
        body_override=len(bad_item.manifest).to_bytes(4, "big") + bad_item.manifest + bad_item.snapshot + b"!",
    )
    assert st == 400
    assert_panel_preserved()

    # Falha 3: empresa nao autorizada (403) no receptor TLS.
    unauth_item = sftp_payload.from_private_snapshot(_build_v3_snapshot_dict(company_id=99), allow_v3=True)
    st, _ = _signed_https_post(
        tls_persistent_receiver.port,
        cafile=tls_persistent_receiver.cert,
        snapshot_bytes=unauth_item.snapshot,
        manifest_bytes=unauth_item.manifest,
        snapshot_id=unauth_item.snapshot_id,
    )
    assert st == 403
    assert_panel_preserved()

    # Falha 4: erro de I/O simulado na publicacao da inbox durante tentativa #2.
    audit_v2 = tmp_path / "audit_c6_v2.json"
    _wire_supervised_worker(monkeypatch, source_db=source_db, audit_file=audit_v2)
    monkeypatch.setattr(supervisor.getpass, "getpass", _make_prompt(destination=folder, forbid_hmac=True))
    assert supervisor.main([
        "--execucao-autorizada",
        "--modo", "extracao-isolada",
        "--empresa", "1",
        "--empresa", "2",
        "--data-base", "2026-11-30",
        "--contrato", "json-v3",
        "--snapshot-version", "3",
        "--fonte-aso", "monitoramento_saude",
    ]) == 0
    snapshot_id_2 = json.loads(audit_v2.read_text(encoding="utf-8"))["snapshot_id"]
    assert snapshot_id_2 != snapshot_id_1

    def fail_publish(*args, **kwargs):
        raise OSError("falha sintetica na publicacao da inbox")

    monkeypatch.setattr(atomic_inbox, "publish", fail_publish)
    sender = _load_send_private_module()
    with pytest.raises(https_client.DeliveryError):
        sender.send_private(
            str(folder),
            snapshot_id_2,
            operational_dirs=supervisor._operational_directories(),
            operator_sid=sid,
            url=tls_persistent_receiver.url,
            sender_id="synthetic",
            key_id="key",
            secret=SYNTH_HMAC_BYTES,
            companies=[1, 2],
            snapshot_version=3,
            fonte_aso="monitoramento_saude",
            cafile=str(tls_persistent_receiver.cert),
        )

    reopened_state = IngestionState(tls_persistent_receiver.state_db)
    assert not reopened_state.is_published(snapshot_id_2)
    assert reopened_state.publication_status(snapshot_id_2)[0] == "committed"
    assert_panel_preserved()

    # Custodia privada NTFS tambem preservou o Snapshot #1 integro.
    preserved_private = storage.read_private_snapshot(
        folder,
        snapshot_id_1,
        operator_sid=sid,
        operational_dirs=supervisor._operational_directories(),
        allow_v3=True,
    )
    assert preserved_private["snapshot_id"] == snapshot_id_1
