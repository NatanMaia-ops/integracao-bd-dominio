"""Testes sintéticos do núcleo; nenhuma conexão ou gravação real."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock
from datetime import date, datetime

import pytest

from test_f2_branch_projection import snapshot
from test_verify_sqlanywhere17_metadata import module as verifier, Connection

path = Path(__file__).resolve().parents[1] / "scripts" / "extract_sqlanywhere17_isolated.py"
spec = importlib.util.spec_from_file_location("isolated_core", path)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    monkeypatch.delenv("IBD_EXTRACTION_SCOPE_MODE", raising=False)
    result = Connection()
    result.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    return result


def invoke(connection, companies=(1, 2)):
    return core.extract_after_guard(verifier, lambda *_a, **_k: connection, companies=companies,
                                    server="engine", database="banco", file_identity=r"C:\dados\base.db",
                                    uid="EXTERNO", pwd="synthetic", reference_date=date(2026, 11, 30))


def test_valid_scope_v1_guards_and_no_output(connection, monkeypatch, capsys):
    extract = Mock(return_value=snapshot())
    monkeypatch.setattr(core, "extract_snapshot", extract)
    consistent = Mock(side_effect=lambda conn, extract: extract(conn))
    monkeypatch.setattr(core, "extract_consistently", consistent)
    result = invoke(connection)
    assert result["version"] == 1 and connection.closed and connection.rolled_back
    assert extract.call_args.kwargs == {"approved_companies": (1, 2), "snapshot_version": 1, "reference_date": date(2026, 11, 30)}
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize('value', [None, '2026-11-30', datetime(2026, 11, 30)])
def test_invalid_reference_date_is_rejected_before_connection(value):
    guard = Mock()
    with pytest.raises(ValueError):
        core.extract_after_guard(guard, Mock(), companies=(1,), server='engine', database='banco',
                                 file_identity='synthetic', uid='EXTERNO', pwd='synthetic', reference_date=value)
    guard.run_shmem.assert_not_called()


@pytest.mark.parametrize('count,code,expected', [(1, 1, 'ativo'), (1, 8, 'desligado'),
                                                 (1, 9, 'desconhecida'), (0, None, 'desconhecida'),
                                                 (2, 1, 'desconhecida'), (1, 999, 'desconhecida')])
def test_isolated_core_activates_existing_v1_classifier(monkeypatch, count, code, expected):
    from integracao_bd_dominio import extractor
    from test_extractor import simulated
    connection, _, rows, _, _ = simulated.__wrapped__(monkeypatch)
    rows[0].update(current_status_count=count, current_status_code=code)
    monkeypatch.setattr(extractor, 'list_employees', Mock(return_value=rows))
    monkeypatch.setattr(core, 'extract_consistently', lambda conn, extract: extract(conn))
    guard = Mock()
    guard.run_shmem.side_effect = lambda _connect, **kwargs: kwargs['_collector'](connection)
    result = core.extract_after_guard(guard, Mock(), companies=(1,), server='engine', database='banco',
                                      file_identity='synthetic', uid='EXTERNO', pwd='synthetic',
                                      reference_date=date(2026, 11, 30))
    assert result['version'] == 1
    assert result['employees'][0]['situacao_funcional'] == expected
    assert extractor.list_employees.call_args.kwargs['reference_date'] == date(2026, 11, 30)


@pytest.mark.parametrize("scope", [(), (True,), (1, 1), (-1,), ("1",)])
def test_invalid_scope_precedes_connection(connection, monkeypatch, scope):
    guard = Mock()
    monkeypatch.setattr(verifier, "run_shmem", guard)
    with pytest.raises(ValueError): invoke(connection, scope)
    guard.assert_not_called()


@pytest.mark.parametrize("failure", ["identity", "protocol", "timeout", "isolation", "extract", "rollback", "close"])
def test_failures_never_return_snapshot(connection, monkeypatch, failure):
    data = snapshot()
    extract = Mock(return_value=data)
    monkeypatch.setattr(core, "extract_snapshot", extract)
    if failure == "identity": connection.identity = ("wrong", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    if failure == "protocol": connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "TCPIP")
    if failure == "timeout": connection.timeout_row = ("0",)
    if failure in ("isolation", "extract"):
        monkeypatch.setattr(core, "extract_consistently", Mock(side_effect=RuntimeError("synthetic_secret")))
    else:
        monkeypatch.setattr(core, "extract_consistently", lambda conn, extract: extract(conn))
    if failure == "rollback": connection.rollback = Mock(side_effect=RuntimeError("synthetic_secret"))
    if failure == "close": connection.close = Mock(side_effect=RuntimeError("synthetic_secret"))
    with pytest.raises(Exception) as error: invoke(connection)
    assert "synthetic_secret" not in str(error.value)
    if failure in ("identity", "protocol", "timeout", "isolation", "extract"):
        extract.assert_not_called()


def test_invalid_snapshot_or_scope_rejected_after_close(connection, monkeypatch):
    data = snapshot()
    data["version"] = 2
    monkeypatch.setattr(core, "extract_consistently", lambda *_a, **_k: data)
    with pytest.raises(ValueError): invoke(connection)
    assert connection.closed and connection.rolled_back


def test_encode_v1_validates_round_trip_without_output(capsys):
    import json
    data = snapshot()
    assert json.loads(core.encode_snapshot(data)) == data
    assert capsys.readouterr().out == ""


def test_encode_rejects_invalid_or_v2():
    data = snapshot()
    data["version"] = 2
    with pytest.raises(ValueError):
        core.encode_snapshot(data)
    data["version"] = 1
    data["employees"] = []
    with pytest.raises(ValueError):
        core.encode_snapshot(data)
