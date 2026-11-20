"""Segurança do catálogo verificada exclusivamente com conexões simuladas."""

import ctypes
import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock

import pytest
from lab_integration import IDENTITY_SQL

from integracao_bd_dominio.config import DatabaseConfig

spec = importlib.util.spec_from_file_location(
    "lab_catalog", Path(__file__).with_name("lab_catalog.py")
)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
STAGES = ("A", "B1", "B2", "B3", "B4", "C", "D", "E", "F", "G", "H")


def config(**changes):
    values = {
        "server": "IBD_M32_LAB",
        "database": "contabil_atual",
        "driver": "SQL Anywhere 17",
        "user": "synthetic-user",
        "password": "synthetic-secret",
    }
    values.update(changes)
    return DatabaseConfig(**values)


def timeout_api():
    api = MagicMock()
    api.SQLSetStmtAttr.return_value = 0

    def get(handle, attr, value, size, length):
        ctypes.cast(value, ctypes.POINTER(ctypes.c_size_t)).contents.value = 15
        return 0

    api.SQLGetStmtAttr.side_effect = get
    return api


@pytest.fixture
def connection(monkeypatch):
    result = MagicMock()
    identity = MagicMock()
    identity.fetchone.return_value = (
        "IBD_M32_LAB",
        "contabil_atual",
        str(lab.EXPECTED_FILE),
    )
    catalog = MagicMock()
    catalog.description = [
        (name,) for name in ("tabela", "coluna", "tipo", "permite_nulo", "ordem_coluna")
    ]
    catalog.fetchmany.return_value = [
        ("foempregados", "campo_sintetico", "integer", "Y", 1)
    ]
    identity.hstmt = ctypes.c_void_p(123)
    catalog.hstmt = ctypes.c_void_p(456)
    api = timeout_api()
    monkeypatch.setattr(lab, "_load_timeout_api", lambda: api)
    result.cursor.side_effect = [identity, catalog]
    return result, identity, catalog


def test_catalog_rejects_sqlconnect_before_driver(monkeypatch):
    monkeypatch.setenv("SQLCONNECT", "UID=fixture-sqlconnect")
    connect = MagicMock()
    result = lab.diagnose_catalog(config(), authorized=True, connect_fn=connect)
    assert ("B1", "FALHA") in result["stages"]
    connect.assert_not_called()


def test_only_select_and_bounded_metadata_after_identity(connection):
    conn, identity, catalog = connection
    connect = MagicMock(return_value=conn)
    rows = lab.read_catalog(
        config(), authorized=True, timeout_verified=True, connect_fn=connect
    )
    assert rows == [
        {
            "tabela": "foempregados",
            "coluna": "campo_sintetico",
            "tipo": "integer",
            "permite_nulo": "Y",
            "ordem_coluna": 1,
        }
    ]
    args, kwargs = connect.call_args
    assert ";LINKS=SharedMemory;ASTART=NO" in args[0]
    assert "Host=" not in args[0]
    assert kwargs == {"autocommit": False, "timeout": 5}
    assert "timeout" not in vars(conn)
    identity.execute.assert_called_once_with(IDENTITY_SQL)
    catalog.execute.assert_called_once_with(lab.CATALOG_SQL, ("bethadba",))
    assert all(
        sql.lstrip().upper().startswith("SELECT")
        for sql in (IDENTITY_SQL, lab.CATALOG_SQL)
    )
    assert "SELECT *" not in lab.CATALOG_SQL
    assert "FROM bethadba." not in lab.CATALOG_SQL
    catalog.fetchmany.assert_called_once_with(501)
    identity.close.assert_called_once()
    catalog.close.assert_called_once()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
    conn.commit.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"server": "OTHER"},
        {"database": "other"},
        {"driver": "Other Driver"},
        {"host": "localhost"},
        {"host": "remote.example"},
        {"user": None, "password": None},
        {"user": "synthetic;Host=remote.example"},
        {"password": "synthetic;LINKS=TCPIP"},
    ],
)
def test_wrong_or_ambiguous_destination_never_connects(changes):
    connect = MagicMock()
    with pytest.raises(RuntimeError):
        lab.read_catalog(
            config(**changes),
            authorized=True,
            timeout_verified=True,
            connect_fn=connect,
        )
    connect.assert_not_called()


def test_authorization_required():
    connect = MagicMock()
    with pytest.raises(RuntimeError):
        lab.read_catalog(config(), authorized=False, connect_fn=connect)
    connect.assert_not_called()


@pytest.mark.parametrize(
    "identity_row",
    [
        None,
        ("IBD_M32_LAB", "contabil_atual", None),
        ("OTHER", "contabil_atual", str(lab.EXPECTED_FILE)),
        ("IBD_M32_LAB", "other", str(lab.EXPECTED_FILE)),
        ("IBD_M32_LAB", "contabil_atual", r"C:\other\contabil.db"),
        ("IBD_M32_LAB", "contabil_atual", "contabil.db"),
    ],
)
def test_identity_mismatch_stops_before_catalog(connection, identity_row):
    conn, identity, catalog = connection
    identity.fetchone.return_value = identity_row
    with pytest.raises(RuntimeError):
        lab.read_catalog(
            config(),
            authorized=True,
            timeout_verified=True,
            connect_fn=lambda *a, **kw: conn,
        )
    catalog.execute.assert_not_called()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


def test_rejected_connection_is_masked():
    with pytest.raises(RuntimeError) as caught:
        lab.read_catalog(
            config(),
            authorized=True,
            connect_fn=MagicMock(side_effect=RuntimeError("PWD=synthetic-secret")),
        )
    assert "synthetic-secret" not in str(caught.value)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "operation", ["identity", "catalog", "fetch", "rollback", "close"]
)
def test_query_or_cleanup_failure_is_masked_and_closes(connection, operation):
    conn, identity, catalog = connection
    target = {
        "identity": identity.execute,
        "catalog": catalog.execute,
        "fetch": catalog.fetchmany,
        "rollback": conn.rollback,
        "close": conn.close,
    }[operation]
    target.side_effect = RuntimeError("PWD=synthetic-secret")
    with pytest.raises(RuntimeError) as caught:
        lab.read_catalog(
            config(),
            authorized=True,
            timeout_verified=True,
            connect_fn=lambda *a, **kw: conn,
        )
    assert "synthetic-secret" not in str(caught.value)
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
    if operation == "identity":
        catalog.execute.assert_not_called()


def test_unavailable_catalog_metadata_closes(connection):
    conn, _, catalog = connection
    catalog.description = None
    with pytest.raises(RuntimeError):
        lab.read_catalog(
            config(),
            authorized=True,
            timeout_verified=True,
            connect_fn=lambda *a, **kw: conn,
        )
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


def test_excessive_metadata_is_rejected(connection):
    conn, _, catalog = connection
    catalog.fetchmany.return_value *= 501
    with pytest.raises(RuntimeError):
        lab.read_catalog(
            config(),
            authorized=True,
            timeout_verified=True,
            connect_fn=lambda *a, **kw: conn,
        )
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


def test_no_execution_without_opt_in(monkeypatch):
    monkeypatch.delenv("IBD_LAB_CATALOG_RUN", raising=False)
    run = MagicMock()
    monkeypatch.setattr(lab, "diagnose_catalog", run)
    with pytest.raises(SystemExit) as caught:
        lab._run_catalog()
    assert caught.value.code == 1
    run.assert_not_called()


def test_main_only_prints_stages_and_total(connection, monkeypatch, capsys):
    monkeypatch.setenv("IBD_LAB_CATALOG_RUN", "yes")
    monkeypatch.setenv("IBD_LAB_AUTHORIZED", "yes")
    monkeypatch.setenv("IBD_LAB_CATALOG_MODE", "catalog")
    monkeypatch.setenv("IBD_LAB_QUERY_TIMEOUT_VERIFIED", "yes")
    monkeypatch.setattr(lab.DatabaseConfig, "from_env", lambda: config())
    conn, _, _ = connection
    original = lab.diagnose_catalog
    monkeypatch.setattr(
        lab,
        "diagnose_catalog",
        lambda cfg, **kw: original(cfg, **kw, connect_fn=lambda *a, **kwargs: conn),
    )
    lab._run_catalog()
    output = capsys.readouterr().out
    assert (
        output
        == "".join(f"{code} OK\n" for code in STAGES) + "total_metadados_lidos=1\n"
    )


@pytest.mark.parametrize("stage", STAGES)
def test_cli_categorizes_each_failure_without_sensitive_output(
    connection, monkeypatch, capsys, stage
):
    conn, identity, catalog = connection
    cfg = config()
    connect = MagicMock(return_value=conn)
    if stage == "A":
        cfg = config(host="remote.example")
    elif stage == "B1":
        monkeypatch.setattr(
            lab,
            "build_connection_string",
            MagicMock(side_effect=RuntimeError("PWD=synthetic-secret")),
        )
    elif stage == "B2":
        connect.side_effect = RuntimeError("PWD=synthetic-secret")
    elif stage == "B3":
        monkeypatch.setattr(
            lab,
            "_load_timeout_api",
            MagicMock(side_effect=RuntimeError("PWD=synthetic-secret")),
        )
    elif stage == "B4":
        conn.cursor.side_effect = RuntimeError("PWD=synthetic-secret")
    elif stage == "C":
        identity.fetchone.return_value = (
            "OTHER",
            "contabil_atual",
            str(lab.EXPECTED_FILE),
        )
    elif stage == "D":
        identity.fetchone.return_value = (
            "IBD_M32_LAB",
            "contabil_atual",
            r"C:\other\contabil.db",
        )
    elif stage == "E":
        catalog.execute.side_effect = RuntimeError("PWD=synthetic-secret")
    elif stage == "F":
        catalog.fetchmany.return_value *= 501
    elif stage == "G":
        conn.rollback.side_effect = RuntimeError("PWD=synthetic-secret")
    elif stage == "H":
        conn.close.side_effect = RuntimeError("PWD=synthetic-secret")
    monkeypatch.setenv("IBD_LAB_CATALOG_RUN", "yes")
    monkeypatch.setenv("IBD_LAB_AUTHORIZED", "yes")
    monkeypatch.setenv("IBD_LAB_CATALOG_MODE", "catalog")
    monkeypatch.setenv("IBD_LAB_QUERY_TIMEOUT_VERIFIED", "yes")
    monkeypatch.setattr(lab.DatabaseConfig, "from_env", lambda: cfg)
    original = lab.diagnose_catalog
    monkeypatch.setattr(
        lab,
        "diagnose_catalog",
        lambda cfg, **kw: original(cfg, **kw, connect_fn=connect),
    )
    with pytest.raises(SystemExit) as caught:
        lab._run_catalog()
    assert caught.value.code == 1
    output = capsys.readouterr().out
    expected = [f"{code} OK" for code in STAGES[: STAGES.index(stage)]]
    expected.append(f"{stage} FALHA")
    if stage in ("B3", "B4", "C", "D", "E", "F"):
        expected += ["G OK", "H OK"]
    elif stage == "G":
        expected.append("H OK")
    if stage in "FGH":
        expected.append(f"total_metadados_lidos={501 if stage == 'F' else 1}")
    assert output.splitlines() == expected
    if stage in ("A", "B1"):
        connect.assert_not_called()
    if stage in "CD":
        catalog.execute.assert_not_called()
    if stage not in ("A", "B1", "B2"):
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()
    else:
        conn.rollback.assert_not_called()
        conn.close.assert_not_called()
    if stage == "B3":
        conn.cursor.assert_not_called()
    if stage == "B4":
        identity.execute.assert_not_called()


def test_original_failure_survives_both_cleanup_failures(connection):
    conn, _, catalog = connection
    catalog.execute.side_effect = RuntimeError("PWD=synthetic-secret")
    conn.rollback.side_effect = RuntimeError("PWD=synthetic-secret")
    conn.close.side_effect = RuntimeError("PWD=synthetic-secret")
    result = lab.diagnose_catalog(
        config(),
        mode="catalog",
        authorized=True,
        timeout_verified=True,
        connect_fn=lambda *a, **kw: conn,
    )
    assert result["stages"][-3:] == [("E", "FALHA"), ("G", "FALHA"), ("H", "FALHA")]
    assert result["rows"] == []
    assert "synthetic-secret" not in repr(result)


@pytest.mark.parametrize("count", [0, 500])
def test_limit_boundaries(connection, count):
    conn, _, catalog = connection
    catalog.fetchmany.return_value *= count
    result = lab.diagnose_catalog(
        config(),
        mode="catalog",
        authorized=True,
        timeout_verified=True,
        connect_fn=lambda *a, **kw: conn,
    )
    assert result["stages"] == [(code, "OK") for code in STAGES]
    assert result["total"] == count
    assert len(result["rows"]) == count


def test_config_construction_error_is_A(monkeypatch, capsys):
    monkeypatch.setenv("IBD_LAB_CATALOG_RUN", "yes")
    monkeypatch.setattr(
        lab.DatabaseConfig,
        "from_env",
        MagicMock(side_effect=ValueError("PWD=synthetic-secret")),
    )
    with pytest.raises(SystemExit) as caught:
        lab._run_catalog()
    assert caught.value.code == 1
    assert capsys.readouterr().out == "A FALHA\n"


def test_missing_catalog_description_is_E(connection):
    conn, _, catalog = connection
    catalog.description = None
    result = lab.diagnose_catalog(
        config(),
        mode="catalog",
        authorized=True,
        timeout_verified=True,
        connect_fn=lambda *a, **kw: conn,
    )
    assert result["stages"][-3:] == [("E", "FALHA"), ("G", "OK"), ("H", "OK")]
    assert result["total"] is None


def test_open_timeout_cursor_and_identity_order(connection, monkeypatch):
    conn, identity, catalog = connection
    events = []
    build = lab.build_connection_string

    def build_recorded(cfg):
        events.append("B1")
        return build(cfg)

    def connect_recorded(*args, **kwargs):
        events.append("B2")
        return conn

    load = lab._load_timeout_api

    def timeout_recorded():
        events.append("B3")
        return load()

    cursors = iter((identity, catalog))

    def cursor_recorded():
        events.append("B4" if not identity.execute.called else "E")
        return next(cursors)

    monkeypatch.setattr(lab, "build_connection_string", build_recorded)
    monkeypatch.setattr(lab, "_load_timeout_api", timeout_recorded)
    conn.cursor.side_effect = cursor_recorded
    identity.execute.side_effect = lambda sql: events.append("C")
    result = lab.diagnose_catalog(
        config(),
        mode="catalog",
        authorized=True,
        timeout_verified=True,
        connect_fn=connect_recorded,
    )
    assert events == ["B1", "B2", "B3", "B4", "C", "E"]
    assert result["stages"] == [(code, "OK") for code in STAGES]
    identity.close.assert_called_once()
    catalog.close.assert_called_once()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


def test_native_statement_timeout_is_set_and_read_back():
    cursor = MagicMock(hstmt=ctypes.c_void_p(123))
    api = timeout_api()
    lab._statement_timeout(cursor, api)
    handle, attribute, value, length = api.SQLSetStmtAttr.call_args.args
    assert handle is cursor.hstmt
    assert attribute == 0  # SQL_ATTR_QUERY_TIMEOUT
    assert value.value == 15
    assert length == 0
    assert api.SQLGetStmtAttr.call_args.args[0] is handle
    assert api.SQLGetStmtAttr.call_args.args[1] == attribute
    lab._statement_timeout(cursor, api, configure=False)
    api.SQLSetStmtAttr.assert_called_once()
    assert api.SQLGetStmtAttr.call_count == 2


@pytest.mark.parametrize("status", [-1, -2, 2])
def test_unsupported_statement_timeout_fails_before_any_sql(
    connection, monkeypatch, status
):
    conn, identity, catalog = connection
    api = timeout_api()
    api.SQLSetStmtAttr.return_value = status
    monkeypatch.setattr(lab, "_load_timeout_api", lambda: api)
    result = lab.diagnose_catalog(
        config(), authorized=True, connect_fn=lambda *a, **kw: conn
    )
    assert result["stages"][-3:] == [("B4", "FALHA"), ("G", "OK"), ("H", "OK")]
    identity.execute.assert_not_called()
    catalog.execute.assert_not_called()
    identity.close.assert_called_once()
    api.SQLGetStmtAttr.assert_not_called()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize("value", [0, 1, 30])
def test_unconfirmed_readback_never_executes_sql(connection, monkeypatch, value):
    conn, identity, _ = connection
    api = timeout_api()

    def get(handle, attr, result, size, length):
        ctypes.cast(result, ctypes.POINTER(ctypes.c_size_t)).contents.value = value
        return 1  # SUCCESS_WITH_INFO não dispensa verificar o valor efetivo.

    api.SQLGetStmtAttr.side_effect = get
    monkeypatch.setattr(lab, "_load_timeout_api", lambda: api)
    result = lab.diagnose_catalog(
        config(), authorized=True, connect_fn=lambda *a, **kw: conn
    )
    assert ("B4", "FALHA") in result["stages"]
    identity.execute.assert_not_called()
    assert result["rows"] == []


def test_get_attribute_error_is_fail_closed(connection, monkeypatch):
    conn, identity, _ = connection
    api = timeout_api()
    api.SQLGetStmtAttr.side_effect = None
    api.SQLGetStmtAttr.return_value = -1
    monkeypatch.setattr(lab, "_load_timeout_api", lambda: api)
    result = lab.diagnose_catalog(
        config(), authorized=True, connect_fn=lambda *a, **kw: conn
    )
    assert ("B4", "FALHA") in result["stages"]
    identity.execute.assert_not_called()


@pytest.mark.parametrize("handle", [None, ctypes.c_void_p(), 123])
def test_public_handle_required(handle):
    api = timeout_api()
    with pytest.raises(RuntimeError):
        lab._statement_timeout(MagicMock(hstmt=handle), api)
    api.SQLSetStmtAttr.assert_not_called()


def test_windows_api_uses_system_dll_and_pointer_sized_types(monkeypatch):
    api = timeout_api()
    load = MagicMock(return_value=api)
    with monkeypatch.context() as patch:
        patch.setattr(lab.os, "name", "nt")
        patch.setattr(lab.ctypes, "WinDLL", load, raising=False)
        assert lab._load_timeout_api() is api
    load.assert_called_once_with("odbc32.dll", winmode=0x800)
    assert api.SQLSetStmtAttr.argtypes[0] is ctypes.c_void_p
    assert api.SQLGetStmtAttr.argtypes[2] is ctypes.c_void_p
    assert api.SQLSetStmtAttr.restype is ctypes.c_int16


def test_default_probe_never_reads_catalog_or_uses_connection_timeout(
    connection, monkeypatch
):
    conn, identity, probe = connection
    probe.fetchone.return_value = (1,)
    monkeypatch.setattr(
        type(conn),
        "timeout",
        PropertyMock(side_effect=AssertionError("setter de conexão proibido")),
        raising=False,
    )
    result = lab.diagnose_catalog(
        config(), authorized=True, connect_fn=lambda *a, **kw: conn
    )
    assert result["stages"] == [(code, "OK") for code in (*STAGES[:7], "T", "G", "H")]
    probe.execute.assert_called_once_with("SELECT 1")
    assert result["total"] is None
    assert result["rows"] == []
    identity.close.assert_called_once()
    probe.close.assert_called_once()


def test_full_catalog_requires_separate_timeout_homologation():
    connect = MagicMock()
    result = lab.diagnose_catalog(
        config(), authorized=True, mode="catalog", connect_fn=connect
    )
    assert result["stages"] == [("A", "FALHA")]
    connect.assert_not_called()
    with pytest.raises(RuntimeError):
        lab.read_catalog(config(), authorized=True, connect_fn=connect)
    connect.assert_not_called()


@pytest.mark.parametrize("operation", ["identity", "probe", "execute", "fetch"])
def test_expired_query_timeout_returns_no_partial_results(connection, operation):
    conn, identity, catalog = connection
    mode = "probe" if operation == "probe" else "catalog"
    target = {
        "identity": identity.execute,
        "probe": catalog.execute,
        "execute": catalog.execute,
        "fetch": catalog.fetchmany,
    }[operation]
    target.side_effect = TimeoutError("HYT00 PWD=synthetic-secret")
    result = lab.diagnose_catalog(
        config(),
        authorized=True,
        mode=mode,
        timeout_verified=True,
        connect_fn=lambda *a, **kw: conn,
    )
    expected = "C" if operation == "identity" else "T" if operation == "probe" else "E"
    assert (expected, "FALHA") in result["stages"]
    assert result["rows"] == []
    assert "synthetic-secret" not in repr(result)
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
