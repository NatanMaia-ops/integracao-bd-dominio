import hashlib
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_sqlanywhere17_metadata.py"
spec = importlib.util.spec_from_file_location("verify_metadata", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.rows = []
        self.closed = False

    def tables(self, *, table, schema, tableType):
        assert schema == module.OWNER and tableType == "TABLE"
        self.rows = [] if table in self.connection.missing_table else [(None, schema, table, "TABLE")]
        return self

    def columns(self, *, table, schema):
        types = {"integer": "INTEGER", "text": "VARCHAR", "date": "DATE", "number": "NUMERIC", "text_or_integer": "CHAR"}
        self.rows = []
        for name, kind in module.EXPECTED[table].items():
            if (table, name) in self.connection.missing:
                continue
            selected = self.connection.types.get((table, name), types[kind])
            row = [None] * 18
            row[1:4] = [schema, table, name]
            row[5], row[10] = selected, 1
            self.rows.append(tuple(row))
        return self

    def primaryKeys(self, *, table, schema):
        self.rows = [(None, schema, table, name, n, None) for n, name in enumerate(module.EXPECTED_KEYS.get(table, ()), 1)]
        return self

    def foreignKeys(self, *, foreignTable, foreignSchema):
        self.rows = []
        for label, (source, target, pairs) in module.RELATIONS.items():
            if source != foreignTable or label in self.connection.missing_fk:
                continue
            for n, (fk, pk) in enumerate(pairs, 1):
                self.rows.append((None, module.OWNER, target, pk, None, foreignSchema, source, fk, n, None, None, label, None, None))
        return self

    def execute(self, sql):
        if sql == "SET TEMPORARY OPTION request_timeout = 15":
            self.connection.events.append("set")
            return self
        if sql == "SELECT CONNECTION_PROPERTY('request_timeout')":
            self.connection.events.append("read")
            self.is_timeout = True
            return self
        assert sql in ("SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CONNECTION_PROPERTY('Encryption')",
                       "SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CURRENT USER, CONNECTION_PROPERTY('CommNetworkLink')")
        self.connection.identity_calls += 1
        return self

    def fetchone(self):
        if getattr(self, "is_timeout", False):
            return self.connection.timeout_row
        return self.connection.identity

    def fetchmany(self, size):
        assert size == module.MAX_ROWS + 1
        if self.connection.fail_fetch:
            raise RuntimeError("senha e destino sinteticos nao devem aparecer")
        if self.connection.too_many:
            return [None] * size
        return self.rows[:size]

    def close(self):
        self.closed = True


class Connection:
    def __init__(self):
        self.missing, self.types, self.missing_fk = set(), {}, set()
        self.missing_table = set()
        self.identity = ("engine", "banco", r"C:\dados\base.db", "RSA_TLS")
        self.fail_fetch = self.too_many = False
        self.identity_calls = 0
        self.cursors = []
        self.timeout = 0
        self.timeout_row = ("15",)
        self.events = []
        self.rolled_back = self.closed = False

    def cursor(self):
        value = Cursor(self)
        self.cursors.append(value)
        return value

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def test_expected_columns_and_fk_are_compared():
    connection = Connection()
    result = module.collect(connection)
    assert all(item["estado"] == "CONFIRMADO" for item in result["tabelas"].values())
    assert result["tabelas"]["geempre"]["chave_primaria_candidata"] == "CONFIRMADO"
    assert all(value == "CONFIRMADO" for value in result["relacionamentos"].values())
    assert connection.cursors[0].closed


def test_missing_columns_and_incompatible_types_are_visible():
    connection = Connection()
    connection.missing.add(("foempregados", "nome"))
    connection.types[("foempregados", "i_empregados")] = "VARCHAR"
    connection.types[("foempregados", "admissao")] = "NEW_VENDOR_TYPE"
    columns = module.collect(connection)["tabelas"]["foempregados"]["colunas"]
    assert columns["nome"] == {"estado": "INCONCLUSIVO", "motivo": "coluna_nao_observada"}
    assert columns["i_empregados"]["estado"] == "DIVERGENTE"
    assert columns["admissao"]["estado"] == "INCONCLUSIVO"


def test_absent_fk_does_not_prove_no_relationship():
    connection = Connection()
    connection.missing_fk.add("empregado_filial")
    assert module.collect(connection)["relacionamentos"]["empregado_filial"] == "INCONCLUSIVO"


def test_unobserved_table_does_not_claim_absence():
    connection = Connection()
    connection.missing_table.add("fofiliais")
    assert module.collect(connection)["tabelas"]["fofiliais"] == {
        "estado": "INCONCLUSIVO", "motivo": "tabela_nao_confirmada"
    }


@pytest.mark.parametrize("failure", ["fail_fetch", "too_many"])
def test_metadata_failure_is_sanitized_and_cursor_closed(failure):
    connection = Connection()
    setattr(connection, failure, True)
    result = module.collect(connection)
    assert all(item["estado"] == "INCONCLUSIVO" for item in result["tabelas"].values())
    assert "senha" not in str(result)
    assert connection.cursors[0].closed


@pytest.fixture
def kwargs(tmp_path):
    ca = tmp_path / "fixture.pem"
    ca.write_bytes(b"synthetic certificate bytes")
    return dict(server="engine", database="banco", host="host.example", port="1234", ca=str(ca),
                ca_sha256=hashlib.sha256(ca.read_bytes()).hexdigest(), certificate="host.example",
                file_identity=r"C:\dados\base.db", uid="fake_uid", pwd="fake_secret")


def test_identity_tls_and_credentials_are_separate(kwargs):
    connection = Connection()
    calls = []
    def fake_connect(string, **options):
        calls.append((string, options))
        return connection
    module.run(fake_connect, **kwargs)
    string, options = calls[0]
    assert "fake_uid" not in string and "fake_secret" not in string
    assert options["UID"] == "fake_uid" and options["PWD"] == "fake_secret"
    assert "ENC=TLS(" in string and "ASTART=NO" in string
    assert connection.rolled_back and connection.closed and all(cursor.closed for cursor in connection.cursors)


def test_unicode_certificate_path(tmp_path, kwargs):
    directory = tmp_path / "Automação"
    directory.mkdir()
    certificate = directory / "âncora.pem"
    certificate.write_bytes(b"synthetic certificate")
    kwargs["ca"] = str(certificate)
    kwargs["ca_sha256"] = hashlib.sha256(certificate.read_bytes()).hexdigest()
    connection, calls = Connection(), []
    def fake_connect(string, **options):
        calls.append(string)
        return connection
    module.run(fake_connect, **kwargs)
    assert f"TRUSTED_CERTIFICATE={certificate};" in calls[0]
    assert connection.closed


@pytest.mark.parametrize("suffix", [";UID=x", ")", "(", "=x", "{x}", "\n", "\r", "\x00", "\u202e", "\u2028", "\t"])
def test_certificate_path_rejects_delimiters_and_controls(kwargs, suffix):
    kwargs["ca"] += suffix
    with pytest.raises(ValueError):
        module.run(lambda *_a, **_kw: pytest.fail("driver chamado"), **kwargs)


@pytest.mark.parametrize("value", [r"\\servidor\pasta\cert.pem", r"C:\pasta\..\cert.pem", "relative.pem"])
def test_certificate_path_rejects_unc_traversal_and_relative(kwargs, value):
    kwargs["ca"] = value
    with pytest.raises(ValueError):
        module.run(lambda *_a, **_kw: pytest.fail("driver chamado"), **kwargs)


def test_certificate_path_rejects_windows_alternate_stream(kwargs):
    if module.os.name != "nt":
        pytest.skip("caminho Windows")
    kwargs["ca"] += ":stream"
    with pytest.raises(ValueError):
        module.run(lambda *_a, **_kw: pytest.fail("driver chamado"), **kwargs)


@pytest.fixture
def local_args(monkeypatch):
    monkeypatch.delenv("SQLCONNECT", raising=False)
    return dict(server="engine", database="banco", file_identity=r"C:\dados\base.db", uid="EXTERNO", pwd="fixture_secret")


def test_shmem_exclusive_and_closes(local_args):
    connection = Connection()
    connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    calls = []
    def connect(string, **options):
        calls.append((string, options))
        return connection
    module.run_shmem(connect, **local_args)
    string, options = calls[0]
    assert string == "DRIVER={SQL Anywhere 17};ServerName=engine;DatabaseName=banco;LINKS=ShMem;ASTART=NO"
    assert all(x not in string.lower() for x in ("tcp", "dsn", "host", "port", "fixture_secret"))
    assert options["PWD"] == "fixture_secret" and connection.rolled_back and connection.closed
    assert connection.events == ["set", "read"]
    assert all(cursor.closed for cursor in connection.cursors)


@pytest.mark.parametrize("identity", [
    ("other", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory"),
    ("engine", "other", r"C:\dados\base.db", "EXTERNO", "SharedMemory"),
    ("engine", "banco", "other", "EXTERNO", "SharedMemory"),
    ("engine", "banco", r"C:\dados\base.db", "OTHER", "SharedMemory"),
    ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "TCPIP"),
    ("engine", "banco", r"C:\dados\base.db", "EXTERNO", None),
])
def test_shmem_invalid_identity_never_collects(local_args, identity):
    connection = Connection()
    connection.identity = identity
    with pytest.raises(ValueError):
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert len(connection.cursors) == 3 and connection.closed and connection.rolled_back


def test_shmem_inherited_connection_rejected_before_connect(local_args, monkeypatch):
    monkeypatch.setenv("SQLCONNECT", "Host=synthetic;LINKS=TCPIP")
    with pytest.raises(ValueError):
        module.run_shmem(lambda *_a, **_kw: pytest.fail("driver chamado"), **local_args)


def test_shmem_property_unavailable_closes_and_does_not_collect(local_args, monkeypatch):
    connection = Connection()
    def unavailable(_self, _sql):
        if _sql.startswith("SELECT PROPERTY"):
            raise RuntimeError("unavailable")
        return original(_self, _sql)
    original = Cursor.execute
    monkeypatch.setattr(Cursor, "execute", unavailable)
    with pytest.raises(module.ShmemFailure, match="consulta_propriedades_falhou"):
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert len(connection.cursors) == 3 and all(c.closed for c in connection.cursors)
    assert connection.closed and connection.rolled_back


@pytest.mark.parametrize("failure", ["set", "read", "fetch", "empty", "wrong", "close"])
def test_shmem_timeout_setup_fails_closed(local_args, monkeypatch, failure):
    connection = Connection()
    original_execute, original_fetch, original_close = Cursor.execute, Cursor.fetchone, Cursor.close
    def execute(self, sql):
        if (failure == "set" and sql.startswith("SET TEMPORARY")) or (failure == "read" and sql.startswith("SELECT CONNECTION_PROPERTY")):
            raise RuntimeError("fixture_secret")
        return original_execute(self, sql)
    def fetch(self):
        if getattr(self, "is_timeout", False):
            if failure == "fetch":
                raise RuntimeError("fixture_secret")
            if failure == "empty":
                return None
            if failure == "wrong":
                return ("0",)
        return original_fetch(self)
    def close(self):
        if failure == "close":
            raise RuntimeError("fixture_secret")
        return original_close(self)
    monkeypatch.setattr(Cursor, "execute", execute)
    monkeypatch.setattr(Cursor, "fetchone", fetch)
    monkeypatch.setattr(Cursor, "close", close)
    with pytest.raises(module.ShmemFailure) as error:
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert error.value.code == ("limpeza_falhou" if failure == "close" else "limite_instrucao_falhou")
    assert connection.identity_calls == 0 and connection.closed and connection.rolled_back
    assert "fixture_secret" not in repr(error.value)


@pytest.mark.parametrize("identity, code", [
    (("other", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory"), "servidor_banco_divergente"),
    (("engine", "other", r"C:\dados\base.db", "EXTERNO", "SharedMemory"), "servidor_banco_divergente"),
    (("engine", "banco", "other", "EXTERNO", "SharedMemory"), "arquivo_divergente"),
    (("engine", "banco", r"C:\dados\base.db", "other", "SharedMemory"), "usuario_divergente"),
    (("engine", "banco", r"C:\dados\base.db", "EXTERNO", None), "protocolo_inconclusivo"),
    (None, "propriedades_inconclusivas"),
])
def test_shmem_fixed_diagnostic_and_clean_close(local_args, identity, code):
    connection = Connection()
    connection.identity = identity
    with pytest.raises(module.ShmemFailure) as error:
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert error.value.code == code and error.value.cleanup == ()
    assert connection.rolled_back and connection.closed
    assert "fixture_secret" not in repr(error.value)


def test_shmem_failure_preserved_if_rollback_and_close_fail(local_args):
    connection = Connection()
    connection.identity = ("wrong", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    def fail_rollback(): raise RuntimeError("secret")
    def fail_close(): raise RuntimeError("secret")
    connection.rollback, connection.close = fail_rollback, fail_close
    with pytest.raises(module.ShmemFailure) as error:
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert error.value.code == "servidor_banco_divergente"
    assert error.value.cleanup == ("rollback_falhou", "fechamento_conexao_falhou")


def test_shmem_metadata_and_cleanup_failures(local_args, monkeypatch):
    connection = Connection()
    connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    def fail(_connection): raise RuntimeError("secret")
    monkeypatch.setattr(module, "collect", fail)
    with pytest.raises(module.ShmemFailure) as error:
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert error.value.code == "consulta_metadados_falhou"
    assert connection.rolled_back and connection.closed


@pytest.mark.parametrize("operation, expected", [
    ("rollback", "rollback_falhou"),
    ("close", "fechamento_conexao_falhou"),
    ("cursor", "fechamento_cursor_falhou"),
])
def test_shmem_cleanup_failure_alone_is_inconclusive(local_args, monkeypatch, operation, expected):
    connection = Connection()
    connection.identity = ("engine", "banco", r"C:\dados\base.db", "EXTERNO", "SharedMemory")
    def fail(*_args): raise RuntimeError("fixture_secret")
    if operation == "cursor":
        monkeypatch.setattr(Cursor, "close", fail)
    else:
        setattr(connection, operation, fail)
    with pytest.raises(module.ShmemFailure) as error:
        module.run_shmem(lambda *_a, **_kw: connection, **local_args)
    assert error.value.code == "limpeza_falhou"
    assert error.value.cleanup == (expected,)
    if operation != "close":
        assert connection.closed
    if operation != "rollback":
        assert connection.rolled_back


def test_shmem_rejects_unexpected_login_before_connect(local_args):
    local_args["uid"] = "OTHER"
    with pytest.raises(ValueError):
        module.run_shmem(lambda *_a, **_kw: pytest.fail("driver chamado"), **local_args)


def test_shmem_failure_never_retries_and_rejects_conflicting_parameters(local_args):
    calls = []
    def fail(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("fixture_secret")
    with pytest.raises(RuntimeError):
        module.run_shmem(fail, **local_args)
    assert len(calls) == 1
    with pytest.raises(TypeError):
        module.run_shmem(fail, host="bad", **local_args)
    assert len(calls) == 1


@pytest.mark.parametrize("identity", [("other", "banco", r"C:\dados\base.db", "RSA_TLS"), ("engine", "banco", r"C:\dados\base.db", "NONE"), ("engine", "banco", "other", "RSA_TLS")])
def test_bad_identity_blocks_metadata_and_closes(kwargs, identity):
    connection = Connection()
    connection.identity = identity
    with pytest.raises(ValueError):
        module.run(lambda *_args, **_kwargs: connection, **kwargs)
    assert connection.rolled_back and connection.closed
    assert len(connection.cursors) == 1


def test_bad_ca_hash_blocks_connection(kwargs):
    kwargs["ca_sha256"] = "0" * 64
    def forbidden(*_args, **_kwargs):
        pytest.fail("conexão não deveria ser chamada")
    with pytest.raises(ValueError):
        module.run(forbidden, **kwargs)


def test_main_requires_authorization(capsys):
    assert module.main([]) == 2
    assert "nenhuma conexão aberta" in capsys.readouterr().out


def test_cli_sanitizes_driver_exception(monkeypatch, capsys):
    monkeypatch.setattr(module.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(module.getpass, "getpass", lambda _prompt: "fixture_secret")
    def fail(*_args, **_kwargs):
        raise RuntimeError("fixture_secret fixture_host")
    monkeypatch.setattr(module, "run", fail)
    assert module.main(["--execucao-autorizada"]) == 2
    output = capsys.readouterr()
    assert "fixture_secret" not in output.out + output.err
    assert "fixture_host" not in output.out + output.err


def test_malformed_pk_sequence_is_inconclusive(monkeypatch):
    connection = Connection()
    original = Cursor.primaryKeys
    def bad_sequence(self, *, table, schema):
        result = original(self, table=table, schema=schema)
        if table == "foempregados":
            self.rows = [(None, schema, table, "codi_emp", 2, None)]
        return result
    monkeypatch.setattr(Cursor, "primaryKeys", bad_sequence)
    result = module.collect(connection)
    assert result["tabelas"]["foempregados"]["estado"] == "INCONCLUSIVO"
    assert result["relacionamentos"]["empregado_filial"] == "INCONCLUSIVO"
