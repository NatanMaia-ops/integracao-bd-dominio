import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_verify_sqlanywhere17_metadata import module as verifier, Connection

path = Path(__file__).resolve().parents[1] / "scripts" / "list_sqlanywhere17_companies.py"
spec = importlib.util.spec_from_file_location("company_list", path)
companies = importlib.util.module_from_spec(spec)
spec.loader.exec_module(companies)


class Cursor:
    def __init__(self, rows):
        self.rows, self.execute, self.closed = rows, Mock(), False
    def fetchmany(self, size):
        assert size == 129
        return self.rows[:size]
    def close(self):
        self.closed = True


def test_fixed_sql_and_pagination():
    cursor = Cursor([(n,) for n in range(129)])
    report = companies.collect(type("Connection", (), {"cursor": lambda _self: cursor})(), -1)
    assert report == {"codigos": list(range(128)), "proximo": 127}
    cursor.execute.assert_called_once_with(companies.QUERY, (-1,))
    assert cursor.closed and "nome" not in companies.QUERY.lower()
    companies.validate(report, -1)
    cursor = Cursor([(128,), (129,)])
    assert companies.collect(type("Connection", (), {"cursor": lambda _self: cursor})(), 127) == {"codigos": [128, 129], "proximo": None}


@pytest.mark.parametrize("value", ["-2", "1;select", "", "2147483648", "١", None])
def test_invalid_page_before_connection(value):
    with pytest.raises(ValueError): companies.parse_after(value)


@pytest.mark.parametrize("rows", [[(1,), (1,)], [(None,)], [(1, "secret")], [(True,)]])
def test_invalid_rows_and_cleanup(rows):
    cursor = Cursor(rows)
    with pytest.raises(ValueError):
        companies.collect(type("Connection", (), {"cursor": lambda _self: cursor})(), -1)
    assert cursor.closed


@pytest.mark.parametrize("problem", ["identity", "protocol", "usuario"])
def test_guard_failure_prevents_listing(monkeypatch, problem):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    connection = Connection()
    connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    if problem == "identity": connection.identity = ("engine", "banco", "other", "EXTERNO", "SharedMemory")
    if problem == "protocol": connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "TCPIP")
    if problem == "usuario": connection.identity = ("engine", "banco", r"C:\dados\base.db", "OUTRO", "SharedMemory")
    collect = Mock()
    with pytest.raises(verifier.ShmemFailure):
        verifier.run_shmem(lambda *_a, **_kw: connection, server="engine", database="banco", file_identity=r"C:\dados\base.db", uid="EXTERNO", pwd="synthetic", _collector=collect)
    collect.assert_not_called()
    assert connection.rolled_back and connection.closed


def test_output_rejects_extra_fields_and_invalid_cursor():
    with pytest.raises(ValueError): companies.validate({"codigos": [1], "proximo": None, "nome": "secret"}, -1)
    with pytest.raises(ValueError): companies.validate({"codigos": [1], "proximo": 1}, -1)


def test_sql_failure_closes_cursor_and_empty_page():
    cursor = Cursor([])
    connection = type("Connection", (), {"cursor": lambda _self: cursor})()
    assert companies.collect(connection, -1) == {"codigos": [], "proximo": None}
    assert cursor.closed
    cursor = Cursor([])
    cursor.execute.side_effect = RuntimeError("synthetic secret")
    connection = type("Connection", (), {"cursor": lambda _self: cursor})()
    with pytest.raises(RuntimeError):
        companies.collect(connection, -1)
    assert cursor.closed
