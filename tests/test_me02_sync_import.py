"""Testes da ME-02: dupla leitura por empresa, importação por empresa e sincronização multiempresa."""

import importlib.util
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from integracao_bd_dominio import consistent, snapshots, sync
from integracao_bd_dominio.snapshots import (
    SnapshotRejected,
    import_company_snapshot,
    import_snapshot,
    load_snapshot,
)

NOW = datetime.now(UTC)
HASH = "a" * 64


def company_part(code, *, name=None, employees=1, mark=""):
    """Dados de uma empresa; IDs locais (empregado/aquisitivo/atestado) coincidem entre empresas."""
    rows = {
        "companies": [{"codi_emp": code, "nome_emp": name or f"Empresa {code}"}],
        "employees": [],
        "vacations": [],
        "certificates": [],
    }
    for number in range(1, employees + 1):
        rows["employees"].append({"codi_emp": code, "i_empregados": number, "i_filiais": 1,
                                  "nome": f"Pessoa {code}-{number}{mark}", "situacao_funcional": None})
        rows["vacations"].append({"codi_emp": code, "i_empregados": number, "i_ferias_aquisitivos": 1,
                                  "data_inicio": "2025-01-01", "data_fim": "2025-12-31", "limite_para_gozo": None})
        rows["certificates"].append({"codi_emp": code, "i_empregados": number, "i_atestado_ocupacional": 1,
                                     "data": "2026-01-01", "tipo": "X", "data_vencimento": None})
    return rows


def make_snapshot(parts, *, at=NOW, snapshot_id=None):
    merged = {table: [] for table in ("companies", "employees", "vacations", "certificates")}
    for part in parts:
        for table, rows in part.items():
            merged[table].extend(rows)
    return {"snapshot_id": snapshot_id or str(uuid4()), "version": 1, "generated_at": at.isoformat(), **merged}


def do_import(db, snapshot, scope=(1, 2, 3), sha=None):
    return import_company_snapshot(db, snapshot, authorized_companies=scope, verified_sha256=sha or uuid4().hex * 2)


def names(db):
    return {row["codi_emp"]: row["nome_emp"] for row in load_snapshot(db)["companies"]}


def states(db):
    return {row["codi_emp"]: row for row in load_snapshot(db)["company_state"]}


# --- Dupla leitura por empresa (RF-06, AC-07) -------------------------------------------------

def run_passes(first, second, **kwargs):
    outcomes = iter((first, second))
    observation = consistent.ConnectionObservation(autocommit=True, isolation_level="0")
    return consistent.run_double_read_passes(
        lambda number: (next(outcomes), observation), pass_interval_seconds=0, **kwargs)


def test_double_read_publishes_only_companies_identical_in_both_passes():
    first = make_snapshot([company_part(1), company_part(2), company_part(3)])
    second = make_snapshot([company_part(1), company_part(2, mark="*"), company_part(3)])
    result = run_passes(first, second, per_company=True, return_metadata=True)
    assert [row["codi_emp"] for row in result.snapshot["companies"]] == [1, 3]
    assert {row["codi_emp"] for row in result.snapshot["employees"]} == {1, 3}
    assert result.excluded_companies == (2,)
    assert result.snapshot["snapshot_id"] == second["snapshot_id"]


def test_double_read_excludes_company_missing_in_one_pass_and_rejects_total_divergence():
    first = make_snapshot([company_part(1), company_part(2)])
    second = make_snapshot([company_part(1)])
    assert [r["codi_emp"] for r in run_passes(first, second, per_company=True)["companies"]] == [1]
    with pytest.raises(consistent.DoubleReadInconclusiveError) as error:
        run_passes(make_snapshot([company_part(1)]), make_snapshot([company_part(1, mark="*")]), per_company=True)
    assert error.value.code == "divergencia_dupla_leitura"


def test_double_read_default_still_requires_full_equality():
    first = make_snapshot([company_part(1), company_part(2)])
    second = make_snapshot([company_part(1), company_part(2, mark="*")])
    with pytest.raises(consistent.DoubleReadInconclusiveError):
        run_passes(first, second)


# --- Importação por empresa (RF-07 a RF-10) ----------------------------------------------------

def test_three_companies_with_coincident_local_ids_stay_separate(tmp_path):
    db = tmp_path / "panel.sqlite3"
    assert do_import(db, make_snapshot([company_part(1), company_part(2), company_part(3)]))
    data = load_snapshot(db)
    assert len(data["companies"]) == len(data["employees"]) == len(data["vacations"]) == len(data["certificates"]) == 3
    assert {(row["codi_emp"], row["i_empregados"]) for row in data["employees"]} == {(1, 1), (2, 1), (3, 1)}
    assert set(states(db)) == {1, 2, 3}


def test_partial_update_preserves_failed_company_then_recovers(tmp_path):
    db = tmp_path / "panel.sqlite3"
    t0 = NOW - timedelta(hours=3)
    do_import(db, make_snapshot([company_part(1), company_part(2), company_part(3)], at=t0))
    t1 = NOW - timedelta(hours=2)
    assert do_import(db, make_snapshot([company_part(1, name="Um v2"), company_part(3, name="Três v2")], at=t1))
    assert names(db) == {1: "Um v2", 2: "Empresa 2", 3: "Três v2"}
    state = states(db)
    assert state[2]["generated_at"] == t0.isoformat()          # AC-14: data da empresa preservada não avança
    assert state[1]["generated_at"] == state[3]["generated_at"] == t1.isoformat()
    assert do_import(db, make_snapshot([company_part(2, name="Dois v2")], at=NOW - timedelta(hours=1)))
    assert names(db) == {1: "Um v2", 2: "Dois v2", 3: "Três v2"}   # AC-04
    assert states(db)[1]["generated_at"] == t1.isoformat()


def test_valid_company_without_employees_updates_to_empty_state(tmp_path):
    db = tmp_path / "panel.sqlite3"
    do_import(db, make_snapshot([company_part(1), company_part(2)], at=NOW - timedelta(hours=2)))
    do_import(db, make_snapshot([company_part(2, employees=0)], at=NOW - timedelta(hours=1)))
    data = load_snapshot(db)
    assert {row["codi_emp"] for row in data["employees"]} == {1}
    assert {row["codi_emp"] for row in data["companies"]} == {1, 2}      # empresa 2 existe, vazia
    assert not [r for r in data["vacations"] + data["certificates"] if r["codi_emp"] == 2]


def test_duplicate_stale_and_conflicting_snapshots(tmp_path):
    db = tmp_path / "panel.sqlite3"
    t1 = NOW - timedelta(hours=2)
    first = make_snapshot([company_part(1), company_part(2)], at=t1)
    assert do_import(db, first, sha="b" * 64)
    assert not do_import(db, first, sha="b" * 64)                          # reenvio idêntico: sem efeito
    with pytest.raises(SnapshotRejected) as error:                         # mesmo UUID, bytes diferentes
        do_import(db, first, sha="c" * 64)
    assert error.value.reason == "uuid_hash_conflict"
    same_content_new_id = make_snapshot([company_part(1), company_part(2)], at=t1)
    assert not do_import(db, same_content_new_id)                          # mesma data e conteúdo: idempotente
    conflict = make_snapshot([company_part(1, name="Divergente")], at=t1)
    with pytest.raises(SnapshotRejected) as error:
        do_import(db, conflict)
    assert error.value.reason == "company_content_conflict"
    old = make_snapshot([company_part(1, name="Antigo")], at=t1 - timedelta(hours=1))
    with pytest.raises(SnapshotRejected) as error:
        do_import(db, old)
    assert error.value.reason == "stale_snapshot"
    assert names(db) == {1: "Empresa 1", 2: "Empresa 2"}                   # AC-08: sem regressão


def test_stale_company_is_skipped_while_fresh_company_in_same_snapshot_applies(tmp_path):
    db = tmp_path / "panel.sqlite3"
    do_import(db, make_snapshot([company_part(1)], at=NOW - timedelta(hours=1)))
    do_import(db, make_snapshot([company_part(2)], at=NOW - timedelta(hours=3)))
    mixed = make_snapshot([company_part(1, name="Velho"), company_part(2, name="Novo")], at=NOW - timedelta(hours=2))
    assert do_import(db, mixed)
    assert names(db) == {1: "Empresa 1", 2: "Novo"}


def test_out_of_scope_company_is_rejected_without_mutation(tmp_path):
    db = tmp_path / "panel.sqlite3"
    do_import(db, make_snapshot([company_part(1)], at=NOW - timedelta(hours=1)))
    before = load_snapshot(db)
    with pytest.raises(SnapshotRejected) as error:                         # AC-09
        do_import(db, make_snapshot([company_part(1, name="Ok"), company_part(9)]), scope=(1, 2))
    assert error.value.reason == "company_out_of_scope"
    assert load_snapshot(db) == before


def test_failure_during_import_leaves_no_partial_state(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    do_import(db, make_snapshot([company_part(1), company_part(2)], at=NOW - timedelta(hours=1)))
    before = load_snapshot(db)

    def boom(*args, **kwargs):
        raise OSError("falha sintética")

    monkeypatch.setattr(snapshots, "apply_sqlite_permissions", boom)
    with pytest.raises(OSError):                                           # AC-10
        do_import(db, make_snapshot([company_part(1, name="Novo"), company_part(2, name="Novo")]))
    assert load_snapshot(db) == before


def test_legacy_single_company_database_migrates_additively(tmp_path):
    db = tmp_path / "panel.sqlite3"
    t0 = NOW - timedelta(hours=2)
    import_snapshot(db, make_snapshot([company_part(6)], at=t0), verified_sha256=HASH)
    assert "company_state" not in load_snapshot(db)
    assert do_import(db, make_snapshot([company_part(7)], at=NOW - timedelta(hours=1)), scope=(6, 7))
    state = states(db)
    assert state[6]["generated_at"] == t0.isoformat()                      # empresa 6 herdou a data legada
    assert set(names(db)) == {6, 7}
    # reinício/reprocessamento: mesma entrada novamente não altera nada (AC-15)
    snap = load_snapshot(db)
    assert not do_import(db, make_snapshot([company_part(7)], at=NOW - timedelta(hours=1)), scope=(6, 7))
    assert load_snapshot(db) == snap


def test_v3_source_is_kept_and_mismatch_rejected(tmp_path):
    db = tmp_path / "panel.sqlite3"

    def v3(parts, source, at):
        snap = make_snapshot(parts, at=at)
        snap["version"], snap["fonte_aso"] = 3, source
        for row in snap["certificates"]:
            row.pop("i_atestado_ocupacional")
            row.update(fonte_aso=source, id_aso_origem=1)
        return snap

    import_company_snapshot(db, v3([company_part(1)], "monitoramento_saude", NOW - timedelta(hours=2)),
                            authorized_companies=(1, 2), verified_sha256="d" * 64, allow_v3=True)
    import_company_snapshot(db, v3([company_part(2)], "monitoramento_saude", NOW - timedelta(hours=1)),
                            authorized_companies=(1, 2), verified_sha256="e" * 64, allow_v3=True)
    data = load_snapshot(db, allow_v3=True)
    assert {row["codi_emp"] for row in data["certificates"]} == {1, 2} and data["fonte_aso"] == "monitoramento_saude"
    with pytest.raises(ValueError):
        import_company_snapshot(db, v3([company_part(1)], "atestados_ocupacionais", NOW),
                                authorized_companies=(1, 2), verified_sha256="f" * 64, allow_v3=True)


# --- Receptor (import_inbox) com escopo confiável ----------------------------------------------

def test_import_scope_comes_from_receiver_configuration(monkeypatch):
    assert sync._import_scope(None) is None
    monkeypatch.setenv("IBD_IMPORT_COMPANIES", "6, 7")
    assert sync._import_scope(None) == frozenset({6, 7})
    assert sync._import_scope("8") == frozenset({8})
    monkeypatch.setenv("IBD_IMPORT_COMPANIES", "6,6")
    with pytest.raises(ValueError):
        sync._import_scope(None)


@pytest.mark.skipif(__import__("os").name != "nt", reason="Custódia POSIX exige identidade SFTP separada")
def test_receiver_merges_companies_and_rejects_out_of_scope(tmp_path, monkeypatch):
    from test_sync import publish_attempt, receiver_with_state, write_snapshot

    inbox, control = receiver_with_state(tmp_path, monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    db = tmp_path / "panel.sqlite3"
    publish_attempt(inbox, write_snapshot(make_snapshot([company_part(1), company_part(2)], at=NOW - timedelta(hours=3)), out))
    assert sync.import_inbox(inbox, db, authorized_companies="1,2") == 1
    publish_attempt(inbox, write_snapshot(make_snapshot([company_part(1, name="Um v2")], at=NOW - timedelta(hours=2)), out))
    publish_attempt(inbox, write_snapshot(make_snapshot([company_part(1, name="Velho")], at=NOW - timedelta(hours=5)), out))
    publish_attempt(inbox, write_snapshot(make_snapshot([company_part(9)], at=NOW - timedelta(hours=1)), out))
    assert sync.import_inbox(inbox, db, authorized_companies="1,2") == 1
    assert names(db) == {1: "Um v2", 2: "Empresa 2"}
    rejected = [p for p in (control / "custody").iterdir() if (p / "rejected.json").exists()]
    assert len(rejected) == 1                                                # só a empresa 9


# --- Sincronização Windows multiempresa (RF-05, RF-11) -----------------------------------------

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_operacional_windows.py"
_spec = importlib.util.spec_from_file_location("sync_operacional_windows_me02", SCRIPT)
sync_win = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync_win)


def run_multi(monkeypatch, tmp_path, capsys, report, *, companies=(6, 7, 8)):
    from test_sync_operacional_windows import _sample_bundle

    sent = []
    sup = SimpleNamespace(
        SingleExecutionLock=lambda name: __import__("contextlib").nullcontext(),
        SUPERVISOR_FAILURES=frozenset(), ISOLATED_FAILURES=frozenset(),
        _operational_directories=lambda: (),
        supervise=lambda argv, payload, timeout, **kw: sent.append(json.loads(payload))
        or {"motivo": "concluido", "exit_code": 0, "output": json.dumps(report)},
    )
    snd = SimpleNamespace(send_private=lambda *a, **kw: sent.append(("send", kw["companies"])),
                          is_allowed_diagnostic_code=lambda code: False)
    prv = SimpleNamespace(_current_sid=lambda *a: "S-1", _api=lambda: ())
    monkeypatch.setattr(sync_win, "load_dpapi_credentials", lambda *a, **kw: _sample_bundle(tmp_path))
    monkeypatch.setattr(sync_win, "validate_operational_configuration", lambda *a, **kw: (True, "ok"))
    rc = sync_win.run_sync(credentials_path=tmp_path / "c.dpapi", companies=companies,
                           supervisor_mod=sup, sender_mod=snd, private_mod=prv, reference_date=NOW.date())
    return rc, sent, capsys.readouterr().out


def test_multi_company_sync_publishes_valid_subset_and_reports_per_company(tmp_path, monkeypatch, capsys):
    report = {"status": "CONCLUIDO", "codigo": "snapshot_v3_gravado", "snapshot_id": str(uuid4()),
              "empresas": [6, 8], "omitidas": [7]}
    rc, sent, out = run_multi(monkeypatch, tmp_path, capsys, report)
    assert rc == 3                                                           # parcial
    assert sent[0]["empresas"] == "[6, 7, 8]" and sent[0]["isolar_falhas_empresa"] == "yes"
    assert sent[1] == ("send", [6, 8])
    assert "empresas_publicadas=6,8" in out and "empresas_omitidas=7" in out and "PARCIAL" in out


def test_multi_company_sync_full_success_and_inconsistent_report(tmp_path, monkeypatch, capsys):
    ok = {"status": "CONCLUIDO", "codigo": "snapshot_v3_gravado", "snapshot_id": str(uuid4()),
          "empresas": [6, 7, 8], "omitidas": []}
    rc, _, out = run_multi(monkeypatch, tmp_path, capsys, ok)
    assert rc == 0 and "empresas_omitidas=-" in out
    bad = {**ok, "empresas": [6, 7], "omitidas": []}                         # não cobre o escopo
    rc, sent, out = run_multi(monkeypatch, tmp_path, capsys, bad)
    assert rc == 2 and "resultado_isolado_invalido" in out and all(item[0] != "send" for item in sent[1:] if isinstance(item, tuple))


def test_legacy_sync_payload_unchanged(tmp_path, monkeypatch, capsys):
    report = {"status": "CONCLUIDO", "codigo": "snapshot_v3_gravado", "snapshot_id": str(uuid4())}
    from test_sync_operacional_windows import _sample_bundle

    payloads = []
    sup = SimpleNamespace(
        SingleExecutionLock=lambda name: __import__("contextlib").nullcontext(),
        SUPERVISOR_FAILURES=frozenset(), ISOLATED_FAILURES=frozenset(), _operational_directories=lambda: (),
        supervise=lambda argv, payload, timeout, **kw: payloads.append(json.loads(payload))
        or {"motivo": "concluido", "exit_code": 0, "output": json.dumps(report)},
    )
    snd = SimpleNamespace(send_private=lambda *a, **kw: None, is_allowed_diagnostic_code=lambda code: False)
    prv = SimpleNamespace(_current_sid=lambda *a: "S-1", _api=lambda: ())
    monkeypatch.setattr(sync_win, "load_dpapi_credentials", lambda *a, **kw: _sample_bundle(tmp_path))
    monkeypatch.setattr(sync_win, "validate_operational_configuration", lambda *a, **kw: (True, "ok"))
    assert sync_win.run_sync(credentials_path=tmp_path / "c.dpapi", supervisor_mod=sup, sender_mod=snd,
                             private_mod=prv, reference_date=NOW.date()) == 0
    assert payloads[0]["empresas"] == "[6]" and "isolar_falhas_empresa" not in payloads[0]


# --- Worker do supervisor (RF-05) --------------------------------------------------------------

def _worker_run(monkeypatch, capsys, extra, scope="[1,2,3]"):
    import io
    import sys
    from unittest.mock import Mock

    spec = importlib.util.spec_from_file_location("me02_supervisor", Path(__file__).resolve().parents[1] / "scripts" / "supervise_sqlanywhere17_metadata.py")
    supervisor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(supervisor)
    payload = {"mode": "extracao-isolada", "server": "engine", "database": "banco",
               "file_identity": r"C:\dados\base.db", "uid": "EXTERNO", "pwd": "fixture_secret",
               "empresas": scope, "destino": "synthetic", "contrato": "json-v3", "data_base": "2026-11-30",
               "snapshot_version": "3", "fonte_aso": "monitoramento_saude", "retorno_identificador": "yes", **extra}
    monkeypatch.setattr(supervisor.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
    snap = make_snapshot([company_part(1), company_part(3)])
    snap["version"], snap["fonte_aso"] = 3, "monitoramento_saude"
    extract = Mock(return_value=snap)
    fake_core = SimpleNamespace(executable_extraction_scope=lambda rows: tuple(rows),
                                extract_after_guard=extract, encode_snapshot=lambda value, **kw: b"synthetic")
    fake_private = SimpleNamespace(_api=lambda: (), _current_sid=lambda: "synthetic",
                                   validate_private_directory=lambda *_a, **_k: None)
    fake_storage = SimpleNamespace(write_private_snapshot=lambda *_a, **_k: snap["snapshot_id"],
                                   read_private_snapshot=lambda *_a, **_k: snap)
    monkeypatch.setattr(supervisor, "_load_isolated_core", lambda: fake_core)
    monkeypatch.setattr(supervisor, "_load_private_snapshot", lambda: fake_private)
    monkeypatch.setattr(supervisor, "_load_private_sqlite", lambda: fake_storage)
    monkeypatch.setattr(supervisor, "_load_verifier", lambda: object())
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=Mock()))
    code = supervisor._worker()
    return code, json.loads(capsys.readouterr().out), extract


def test_worker_multi_company_reports_published_and_omitted(monkeypatch, capsys):
    code, report, extract = _worker_run(monkeypatch, capsys, {"isolar_falhas_empresa": "yes"})
    assert code == 0 and report["empresas"] == [1, 3] and report["omitidas"] == [2]
    assert extract.call_args.kwargs["isolate_company_failures"] is True


def test_worker_default_keeps_legacy_report_and_rejects_invalid_flag(monkeypatch, capsys):
    code, report, extract = _worker_run(monkeypatch, capsys, {})
    assert code == 0 and set(report) == {"status", "codigo", "snapshot_id"}
    assert "isolate_company_failures" not in extract.call_args.kwargs
    code, report, _ = _worker_run(monkeypatch, capsys, {"isolar_falhas_empresa": "talvez"})
    assert code == 2 and report["status"] == "INCONCLUSIVO"
