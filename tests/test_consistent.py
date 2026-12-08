"""Validação simulada da extração por dupla leitura independente, sem conexão ao banco."""

from copy import deepcopy
from traceback import format_exception
from unittest.mock import MagicMock, PropertyMock, call
from uuid import uuid4

import pyodbc
import pytest

from integracao_bd_dominio.consistent import (
    DEFAULT_PASS_INTERVAL_SECONDS,
    GUARANTEE_LABEL,
    DoubleReadInconclusiveError,
    canonical_business_payload,
    canonical_business_sha256,
    extract_consistently,
    extract_double_read,
    observe_connection_state,
    validate_pass_interval,
)


def _sample_snapshot(*, version=1, snapshot_id=None, generated_at="2026-11-30T10:00:00+00:00", nome="Pessoa A"):
    data = {
        "snapshot_id": snapshot_id or str(uuid4()),
        "version": version,
        "generated_at": generated_at,
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa 1"}],
        "employees": [
            {
                "codi_emp": 1,
                "i_empregados": 10,
                "i_filiais": 1,
                "nome": nome,
                "situacao_funcional": "ativo",
            }
        ],
        "vacations": [
            {
                "codi_emp": 1,
                "i_empregados": 10,
                "i_ferias_aquisitivos": 1,
                "data_inicio": "2025-01-01",
                "data_fim": "2025-12-31",
                "limite_para_gozo": "2026-11-30",
                "situacao": "A",
                "dias_direito": 30,
                "dias_gozados": 0,
                "dias_abono": 0,
            }
        ],
        "certificates": [
            {
                "codi_emp": 1,
                "i_empregados": 10,
                **(
                    {"fonte_aso": "monitoramento_saude", "id_aso_origem": 100}
                    if version == 3
                    else {"i_atestado_ocupacional": 100}
                ),
                "data": "2026-01-10",
                "tipo": "periodico",
                "data_vencimento": "2027-01-10",
            }
        ],
    }
    if version == 3:
        data["fonte_aso"] = "monitoramento_saude"
    return data


def _mock_connection(*, autocommit=False, isolation="read committed"):
    connection = MagicMock()
    connection.autocommit = autocommit
    connection.cursor.return_value.fetchone.return_value = (isolation,)
    return connection


def test_legacy_extract_consistently_is_blocked_without_silent_fallback():
    connection = _mock_connection()
    extract = MagicMock()
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_consistently(connection, extract=extract)
    assert raised.value.code == "estrategia_snapshot_removida"
    extract.assert_not_called()
    connection.set_attr.assert_not_called()


def test_double_read_uses_two_independent_connections_only_select_and_returns_pass2():
    conn1 = _mock_connection(autocommit=False, isolation="read committed")
    conn2 = _mock_connection(autocommit=False, isolation="read committed")
    snap1 = _sample_snapshot(version=3, snapshot_id=str(uuid4()), generated_at="2026-11-30T10:00:00+00:00")
    snap2 = _sample_snapshot(version=3, snapshot_id=str(uuid4()), generated_at="2026-11-30T10:00:02+00:00")
    assert snap1["snapshot_id"] != snap2["snapshot_id"]

    events = []
    open_count = 0

    def factory():
        nonlocal open_count
        open_count += 1
        events.append(f"open_{open_count}")
        return conn1 if open_count == 1 else conn2

    def fake_extract(conn):
        if conn is conn1:
            events.append("extract_1")
            return snap1
        assert conn is conn2
        assert conn1.closed or conn1.close.called
        events.append("extract_2")
        return snap2

    sleeps = []
    result = extract_double_read(
        factory,
        extract=fake_extract,
        pass_interval_seconds=1.0,
        sleep_fn=lambda s: (events.append(f"sleep_{s}"), sleeps.append(s)),
        allow_v3=True,
        return_metadata=True,
    )

    assert result.snapshot == snap2
    assert result.snapshot["snapshot_id"] == snap2["snapshot_id"]
    assert result.guarantee == GUARANTEE_LABEL
    assert result.pass1_isolation == "read committed"
    assert result.pass2_isolation == "read committed"
    assert result.pass1_autocommit is False
    assert result.pass2_autocommit is False
    assert sleeps == [1.0]
    assert events == ["open_1", "extract_1", "sleep_1.0", "open_2", "extract_2"]

    for conn in (conn1, conn2):
        conn.set_attr.assert_not_called()
        conn.cursor.return_value.execute.assert_called_once_with("SELECT CONNECTION_PROPERTY('isolation_level')")
        conn.cursor.return_value.close.assert_called_once()
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()


def test_double_read_autocommit_true_skips_rollback_and_closes_both_connections():
    conn1 = _mock_connection(autocommit=True, isolation="0")
    conn2 = _mock_connection(autocommit=True, isolation="0")
    connections = iter([conn1, conn2])

    result = extract_double_read(
        lambda: next(connections),
        extract=lambda _c: _sample_snapshot(version=3),
        pass_interval_seconds=0,
        allow_v3=True,
        return_metadata=True,
    )
    assert result.pass1_autocommit is True and result.pass2_autocommit is True
    assert result.pass1_isolation == "0"
    for conn in (conn1, conn2):
        conn.rollback.assert_not_called()
        conn.close.assert_called_once()


def test_double_read_rejects_reused_connection_object():
    conn = _mock_connection()
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_double_read(
            lambda: conn,
            extract=lambda _c: _sample_snapshot(),
            pass_interval_seconds=0,
        )
    assert raised.value.code == "conexao_reutilizada"


def test_double_read_divergence_raises_inconclusive_without_retry():
    connections = [_mock_connection(), _mock_connection()]
    calls = 0

    def factory():
        nonlocal calls
        calls += 1
        return connections[calls - 1]

    snaps = iter([_sample_snapshot(nome="Antes"), _sample_snapshot(nome="Depois")])
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_double_read(factory, extract=lambda _c: next(snaps), pass_interval_seconds=0)

    assert raised.value.code == "divergencia_dupla_leitura"
    assert calls == 2  # sem retry automático
    assert all(c.close.called for c in connections)


def test_double_read_pass1_failure_aborts_before_pass2_and_masks_secrets():
    conn1 = _mock_connection()
    conn1.cursor.return_value.execute.side_effect = pyodbc.Error("HY000", "PWD=synthetic-secret")
    factory = MagicMock(return_value=conn1)

    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_double_read(factory, extract=lambda _c: _sample_snapshot(), pass_interval_seconds=0)

    assert raised.value.code == "isolamento_observado_indisponivel"
    assert factory.call_count == 1
    assert "synthetic-secret" not in "".join(format_exception(raised.value))
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    conn1.rollback.assert_called_once()
    conn1.close.assert_called_once()


def test_double_read_pass2_failure_aborts_without_retry():
    conn1 = _mock_connection()
    conn2 = _mock_connection()
    factory = MagicMock(side_effect=[conn1, conn2])

    def fake_extract(conn):
        if conn is conn1:
            return _sample_snapshot()
        raise pyodbc.Error("HYT00", "UID=synthetic-secret")

    with pytest.raises(DoubleReadInconclusiveError) as raised:
        extract_double_read(factory, extract=fake_extract, pass_interval_seconds=0)

    assert raised.value.code == "passada_2_falhou"
    assert factory.call_count == 2
    assert "synthetic-secret" not in "".join(format_exception(raised.value))
    conn1.close.assert_called_once()
    conn2.rollback.assert_called_once()
    conn2.close.assert_called_once()


def test_autocommit_non_boolean_fails_closed():
    conn = MagicMock()
    type(conn).autocommit = PropertyMock(return_value="invalid")
    with pytest.raises(DoubleReadInconclusiveError) as raised:
        observe_connection_state(conn)
    assert raised.value.code == "autocommit_indeterminado"


def test_canonical_sha256_excludes_only_volatile_metadata_and_sorts_deterministically():
    snap_a = _sample_snapshot(version=3, snapshot_id=str(uuid4()), generated_at="2026-11-30T10:00:00+00:00")
    snap_a["companies"].append({"codi_emp": 2, "nome_emp": "Empresa 2"})
    snap_a["employees"].append({
        "codi_emp": 2, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa B", "situacao_funcional": "ativo"
    })
    snap_b = deepcopy(snap_a)
    snap_b["snapshot_id"] = str(uuid4())
    snap_b["generated_at"] = "2026-11-30T10:05:00+00:00"
    snap_b["companies"].reverse()
    snap_b["employees"].reverse()

    assert canonical_business_sha256(snap_a, allow_v3=True) == canonical_business_sha256(snap_b, allow_v3=True)
    payload = canonical_business_payload(snap_b, allow_v3=True)
    assert "snapshot_id" not in payload and "generated_at" not in payload
    assert [c["codi_emp"] for c in payload["companies"]] == [1, 2]

    snap_c = deepcopy(snap_a)
    snap_c["employees"][0]["nome"] = "Pessoa Alterada"
    assert canonical_business_sha256(snap_a, allow_v3=True) != canonical_business_sha256(snap_c, allow_v3=True)


def test_double_read_context_managed_closes_and_validates():
    from contextlib import contextmanager

    conn1 = _mock_connection(autocommit=False, isolation="snapshot")
    conn2 = _mock_connection(autocommit=False, isolation="snapshot")
    sequence = iter([conn1, conn2])

    @contextmanager
    def open_ctx():
        conn = next(sequence)
        try:
            yield conn
        finally:
            conn.close()

    result = extract_double_read(
        open_ctx,
        extract=lambda _c: _sample_snapshot(),
        pass_interval_seconds=0,
        context_managed=True,
    )
    assert result["version"] == 1
    conn1.rollback.assert_called_once()
    conn2.rollback.assert_called_once()
    conn1.close.assert_called_once()
    conn2.close.assert_called_once()


@pytest.mark.parametrize("bad", [-1, -0.1, 60.1, float("nan"), float("inf"), True, "1"])
def test_validate_pass_interval_rejects_invalid_values(bad):
    with pytest.raises(ValueError):
        validate_pass_interval(bad)
    assert validate_pass_interval(0) == 0.0
    assert validate_pass_interval(DEFAULT_PASS_INTERVAL_SECONDS) == 1.0
