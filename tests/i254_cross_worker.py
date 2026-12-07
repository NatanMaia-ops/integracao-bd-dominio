"""Worker sintético usado somente pela regressão Windows H04.4."""
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

spec = importlib.util.spec_from_file_location("h044_supervisor", ROOT / "scripts" / "supervise_sqlanywhere17_metadata.py")
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)
from test_snapshot_v3_contract import v3


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.kind = None

    def execute(self, sql):
        if sql == "SET TEMPORARY OPTION request_timeout = 15":
            self.kind = "set"
        elif sql == "SELECT CONNECTION_PROPERTY('request_timeout')":
            self.kind = "timeout"
        elif sql.startswith("SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File')"):
            self.kind = "identity"
        else:
            raise RuntimeError("query fora do fixture")

    def fetchone(self):
        return ("15",) if self.kind == "timeout" else self.connection.identity

    def close(self):
        return None


class Connection:
    def __init__(self, values):
        self.identity = (values["server"], values["database"], values["file_identity"], "EXTERNO", "SharedMemory")
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return Cursor(self)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def main():
    raw = sys.stdin.buffer.read(supervisor.MAX_INPUT + 1)
    values = json.loads(raw)
    connection = Connection(values)
    if os.environ.get('IBD_CROSS_SYNTHETIC_FAILURE') == 'yes':
        connection.identity = ('wrong', *connection.identity[1:])
    verifier = supervisor._load_verifier()
    core = supervisor._load_isolated_core()
    private = supervisor._load_private_snapshot()
    storage = supervisor._load_private_sqlite()
    core.extract_snapshot = lambda *_a, **_kw: v3.__wrapped__()
    core.extract_consistently = lambda current, extract: extract(current)

    def connect(connection_string, **kwargs):
        if "LINKS=ShMem" not in connection_string or "TCPIP" in connection_string:
            raise RuntimeError("transporte incompatível")
        if kwargs != {"UID": "EXTERNO", "PWD": values["pwd"], "timeout": 15, "autocommit": False}:
            raise RuntimeError("política ODBC incompatível")
        return connection

    pyodbc = SimpleNamespace(connect=connect)
    original_write = storage.write_private_snapshot

    def write_after_close(*args, **kwargs):
        if not connection.rolled_back or not connection.closed:
            raise RuntimeError("fechamento ausente")
        return original_write(*args, **kwargs)

    storage.write_private_snapshot = write_after_close
    sys.modules["pyodbc"] = pyodbc
    supervisor._load_verifier = lambda: verifier
    supervisor._load_isolated_core = lambda: core
    supervisor._load_private_snapshot = lambda: private
    supervisor._load_private_sqlite = lambda: storage
    sys.stdin = SimpleNamespace(buffer=io.BytesIO(raw))
    return supervisor._worker()


if __name__ == "__main__":
    raise SystemExit(main())
