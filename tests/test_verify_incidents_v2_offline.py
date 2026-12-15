import errno
import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from scripts import verify_incidents_v2_offline as verifier


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(
        "socket.socket", Mock(side_effect=AssertionError("network forbidden"))
    )
    monkeypatch.setattr(
        "subprocess.run", Mock(side_effect=AssertionError("subprocess forbidden"))
    )


@pytest.fixture
def pair(tmp_path):
    # The test owns its entire temporary tree, including the synthetic root.
    root = tmp_path / (verifier.PREFIX + str(uuid4()))
    root.mkdir(mode=0o700)
    control = root / "control"
    control.mkdir(mode=0o700)
    database = control / verifier.DATABASE
    identity = str(uuid4())
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
            CREATE TABLE incidents (
                event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL,
                event_type TEXT NOT NULL, file_name TEXT NOT NULL,
                reason_code TEXT NOT NULL, quarantine_status TEXT NOT NULL,
                resolution_status TEXT NOT NULL, resolved_at TEXT,
                entry_identity TEXT, rename_identity TEXT, destination TEXT
            );
            CREATE UNIQUE INDEX incident_entry ON incidents(file_name, entry_identity, event_type);
            CREATE UNIQUE INDEX incident_destination ON incidents(destination);
            CREATE TABLE incident_history_meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), history_id TEXT NOT NULL
            );
            PRAGMA user_version=2;
        """)
        connection.execute(
            "INSERT INTO incident_history_meta VALUES (1, ?)", (identity,)
        )
        # The verifier must never select or disclose this synthetic operational row.
        connection.execute(
            "INSERT INTO incidents VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "SENSITIVE_SYNTHETIC_EVENT",
                "2026-01-01",
                "rejected",
                "DO_NOT_PRINT",
                "invalid_snapshot",
                "pending",
                "pending",
                None,
                None,
                None,
                None,
            ),
        )
    marker = control / verifier.MARKER
    marker.write_text(json.dumps({"format_version": 1, "history_id": identity}))
    database.chmod(0o600)
    marker.chmod(0o600)
    return root, control


def run(pair):
    root, control = pair
    return verifier.verify(
        control, synthetic_root=root, confirm_synthetic_quiescent=True
    )


def edit(pair, sql):
    with (
        closing(sqlite3.connect(pair[1] / verifier.DATABASE)) as connection,
        connection,
    ):
        connection.executescript(sql)


def hashes(control):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in control.iterdir()
    }


def test_valid_pair_preserved_and_separate_checks(pair, monkeypatch):
    before = hashes(pair[1])
    connect = verifier.sqlite3.connect
    calls = []

    def recorded(filename, **kwargs):
        calls.append((filename, kwargs))
        connection = connect(filename, **kwargs)
        connection.set_trace_callback(lambda sql: calls.append(sql))
        return connection

    monkeypatch.setattr(verifier.sqlite3, "connect", recorded)
    result = run(pair)
    assert result.status == "PASS", result
    for check in (
        "schema",
        "identity",
        "binding",
        "marker",
        "integrity",
        "preservation",
    ):
        assert result.checks[check] == "PASS"
    assert hashes(pair[1]) == before
    uri, kwargs = calls[0]
    assert uri.endswith("?mode=ro") and kwargs["uri"] is True
    assert "immutable" not in uri
    assert all("FROM incidents" not in sql for sql in calls[1:])


@pytest.mark.parametrize("name", [verifier.DATABASE, verifier.MARKER])
def test_missing_pair_does_not_open(pair, monkeypatch, name):
    (pair[1] / name).unlink()
    connect = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(verifier.sqlite3, "connect", connect)
    assert run(pair).status == "INCONCLUSIVO"
    connect.assert_not_called()


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        '{"format_version":1,"format_version":1,"history_id":"x"}',
        '{"format_version":2,"history_id":"x"}',
        '{"format_version":true,"history_id":"x"}',
        '{"format_version":1,"history_id":"ABCDEF01-2222-4333-8444-555555555555"}',
        '{"format_version":1,"history_id":"11111111-2222-4333-8444-555555555555","extra":0}',
    ],
)
def test_invalid_marker(pair, monkeypatch, raw):
    (pair[1] / verifier.MARKER).write_text(raw)
    connect = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(verifier.sqlite3, "connect", connect)
    assert run(pair).status == "FAIL"
    connect.assert_not_called()


@pytest.mark.parametrize(
    "sql,reason",
    [
        ("PRAGMA user_version=1", "schema_version"),
        ("ALTER TABLE incidents ADD COLUMN surprise TEXT", "incidents_schema"),
        ("DROP INDEX incident_entry", "index_schema"),
        (
            "DROP INDEX incident_destination; CREATE INDEX incident_destination ON incidents(destination)",
            "index_schema",
        ),
        (
            "DROP INDEX incident_entry; CREATE UNIQUE INDEX incident_entry ON incidents(event_type, file_name, entry_identity)",
            "index_schema",
        ),
        (
            "DROP INDEX incident_entry; CREATE UNIQUE INDEX incident_entry ON incidents(file_name, entry_identity, event_type) WHERE event_type='rejected'",
            "index_schema",
        ),
        ("DELETE FROM incident_history_meta", "metadata_cardinality"),
        ("UPDATE incident_history_meta SET history_id='bad'", "noncanonical_uuid"),
        (
            "UPDATE incident_history_meta SET history_id='11111111-2222-4333-8444-555555555555'",
            "marker_binding",
        ),
    ],
)
def test_database_contract(pair, sql, reason):
    edit(pair, sql)
    result = run(pair)
    assert (result.status, result.reason) == ("FAIL", reason)


def test_multiple_metadata_rows(pair):
    edit(
        pair,
        """
        DROP TABLE incident_history_meta;
        CREATE TABLE incident_history_meta(singleton INTEGER PRIMARY KEY, history_id TEXT NOT NULL);
        INSERT INTO incident_history_meta VALUES (1,'11111111-2222-4333-8444-555555555555');
        INSERT INTO incident_history_meta VALUES (2,'11111111-2222-4333-8444-555555555555');
    """,
    )
    assert run(pair).reason == "metadata_cardinality"


def test_integrity_failure_simulated(pair, monkeypatch):
    monkeypatch.setattr(
        verifier, "integrity", lambda c: verifier.require(False, "integrity")
    )
    result = run(pair)
    assert (result.status, result.reason) == ("FAIL", "integrity")
    assert "integrity" not in result.checks


@pytest.mark.parametrize(
    "extra",
    [
        "incidents.sqlite3-wal",
        "incidents.sqlite3-shm",
        "incidents.sqlite3-journal",
        ".receiver.lock",
        ".receiver.lock.recovery",
        "unexpected.tmp",
    ],
)
def test_auxiliary_stops_before_open(pair, monkeypatch, extra):
    (pair[1] / extra).write_bytes(b"placeholder")
    before = hashes(pair[1])
    connect = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(verifier.sqlite3, "connect", connect)
    assert run(pair).status == "INCONCLUSIVO"
    assert hashes(pair[1]) == before
    connect.assert_not_called()


@pytest.mark.parametrize("kind", ["hardlink", "directory", "symlink"])
def test_unsafe_file(pair, kind):
    marker = pair[1] / verifier.MARKER
    if kind == "hardlink":
        (pair[0] / "alias").hardlink_to(marker)
    elif kind == "directory":
        marker.unlink()
        marker.mkdir()
    else:
        original = pair[0] / "original"
        marker.rename(original)
        try:
            marker.symlink_to(original)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314 or error.errno in {
                errno.ENOSYS,
                errno.ENOTSUP,
                errno.EOPNOTSUPP,
            }:
                pytest.skip("Symlink privilege/support unavailable")
            raise
    assert run(pair).status == "FAIL"


@pytest.mark.skipif(os.name != "posix", reason="Real POSIX modes require Linux")
def test_posix_permissions(pair):
    (pair[1] / verifier.DATABASE).chmod(0o640)
    assert run(pair).reason == "permissions"


def test_changed_identity_during_open(pair, monkeypatch):
    connect = verifier.sqlite3.connect

    def changed(*args, **kwargs):
        connection = connect(*args, **kwargs)
        marker = pair[1] / verifier.MARKER
        content = marker.read_bytes()
        marker.unlink()
        marker.write_bytes(content)
        marker.chmod(0o600)
        return connection

    monkeypatch.setattr(verifier.sqlite3, "connect", changed)
    assert run(pair).status == "INCONCLUSIVO"


def test_authorizer_blocks_writes_and_operational_rows(pair):
    path = pair[1] / verifier.DATABASE
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.set_authorizer(verifier.authorize)
        for sql in (
            "DELETE FROM incidents",
            "SELECT * FROM incidents",
            "ATTACH ':memory:' AS extra",
            "PRAGMA user_version=1",
            "PRAGMA writable_schema=ON",
            "CREATE TEMP TABLE leak(x)",
        ):
            with pytest.raises(sqlite3.DatabaseError):
                connection.execute(sql)


def test_read_error_is_inconclusive_and_sanitized(pair, monkeypatch, capsys):
    monkeypatch.setattr(
        verifier.sqlite3,
        "connect",
        Mock(side_effect=sqlite3.OperationalError("PRIVATE_PATH SECRET")),
    )
    code = verifier.main(
        [
            str(pair[1]),
            "--synthetic-root",
            str(pair[0]),
            "--confirm-synthetic-quiescent",
        ]
    )
    output = capsys.readouterr().out
    assert code == 2 and json.loads(output)["status"] == "INCONCLUSIVO"
    assert "SECRET" not in output and "PRIVATE_PATH" not in output


def test_valid_output_contains_no_operational_rows(pair, capsys):
    assert (
        verifier.main(
            [
                str(pair[1]),
                "--synthetic-root",
                str(pair[0]),
                "--confirm-synthetic-quiescent",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "DO_NOT_PRINT" not in output and "SENSITIVE_SYNTHETIC_EVENT" not in output
    assert "history_id" not in output


def test_scope_rejection_before_target_access(pair, monkeypatch):
    connect = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(verifier.sqlite3, "connect", connect)
    for control, root, confirmation in (
        (Path("/srv/P1/control"), pair[0], True),
        (pair[1], pair[0], False),
        (pair[1], pair[0].parent, True),
    ):
        result = verifier.verify(
            control, synthetic_root=root, confirm_synthetic_quiescent=confirmation
        )
        assert result.status == "INCONCLUSIVO"
    connect.assert_not_called()


def test_cli_requires_explicit_paths(capsys):
    with pytest.raises(SystemExit) as error:
        verifier.main([])
    assert error.value.code == 2
    capsys.readouterr()


def test_integrity_result_is_exactly_ok():
    connection = Mock()
    connection.execute.return_value.fetchall.return_value = [
        ("synthetic corruption detail",)
    ]
    with pytest.raises(verifier.Rejected) as error:
        verifier.integrity(connection)
    assert error.value.reason == "integrity"
    connection.execute.assert_called_once_with("PRAGMA integrity_check")


def test_corrupt_database_reports_fail_without_raw_error(pair):
    (pair[1] / verifier.DATABASE).write_bytes(b"synthetic non-SQLite bytes")
    before = hashes(pair[1])
    result = run(pair)
    assert result.status == "FAIL"
    assert result.reason == "sqlite_integrity_error"
    assert hashes(pair[1]) == before


def test_marker_size_limit_stops_before_open(pair, monkeypatch):
    (pair[1] / verifier.MARKER).write_bytes(b" " * 4097)
    connect = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(verifier.sqlite3, "connect", connect)
    assert run(pair).reason == "inspection_size_limit"
    connect.assert_not_called()


def test_reparse_logic_without_privilege(tmp_path):
    path = Mock()
    info = SimpleNamespace(st_mode=0o100600, st_file_attributes=0x400)
    path.lstat.return_value = info
    with pytest.raises(verifier.Rejected, match="redirected_entry"):
        verifier.entry(path)


@pytest.mark.skipif(os.name != "posix", reason="Real POSIX modes require Linux")
@pytest.mark.parametrize("target", ["root", "control", "marker"])
def test_posix_private_directories_and_marker(pair, target):
    root, control = pair
    path = {"root": root, "control": control, "marker": control / verifier.MARKER}[
        target
    ]
    path.chmod(0o750 if path.is_dir() else 0o640)
    assert run(pair).status == "FAIL"


def test_after_read_mutation_is_inconclusive(pair, monkeypatch):
    original = verifier.integrity

    def mutate(connection):
        original(connection)
        marker = pair[1] / verifier.MARKER
        marker.write_bytes(marker.read_bytes() + b" ")

    monkeypatch.setattr(verifier, "integrity", mutate)
    result = run(pair)
    assert (result.status, result.reason) == (
        "INCONCLUSIVO",
        "preservation_unconfirmed",
    )


def test_deadline_fails_closed(pair, monkeypatch):
    ticks = iter([0.0, 3.0])
    monkeypatch.setattr(verifier.time, "monotonic", lambda: next(ticks, 3.0))
    assert run(pair).status == "INCONCLUSIVO"


def test_scope_has_no_probe_or_creation(pair, monkeypatch):
    import tempfile

    forbidden = Mock(side_effect=AssertionError("scope must not write or probe"))
    with monkeypatch.context() as patch:
        patch.setattr(tempfile, "gettempdir", forbidden)
        for name in ("open", "write", "mkdir", "unlink", "rmdir", "chmod"):
            patch.setattr(os, name, forbidden)
        assert verifier.scope(pair[1], pair[0], True) == pair[1]
    forbidden.assert_not_called()


def test_inspection_opens_only_readonly_files(pair, monkeypatch):
    import builtins
    import io

    before = hashes(pair[1])
    original_open = os.open

    def checked_open(path, flags, *args, **kwargs):
        assert (
            flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            == 0
        )
        return original_open(path, flags, *args, **kwargs)

    def read_only(original):
        def checked(file, mode="r", *args, **kwargs):
            assert not any(flag in mode for flag in "wax+")
            return original(file, mode, *args, **kwargs)

        return checked

    forbidden = Mock(side_effect=AssertionError("inspection must not write"))
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", checked_open)
        patch.setattr(builtins, "open", read_only(builtins.open))
        patch.setattr(io, "open", read_only(io.open))
        for name in ("write", "mkdir", "unlink", "rmdir", "chmod"):
            patch.setattr(os, name, forbidden)
        assert run(pair).status == "PASS"
    forbidden.assert_not_called()
    assert hashes(pair[1]) == before


@pytest.mark.parametrize("target", ["control", "root"])
def test_relative_and_traversal_rejected_before_access(pair, monkeypatch, target):
    root, control = map(str, pair)
    value = "../" + (root if target == "root" else control)
    forbidden = Mock(side_effect=AssertionError("must reject before access"))
    monkeypatch.setattr(verifier, "entry", forbidden)
    result = verifier.verify(
        value if target == "control" else control,
        synthetic_root=value if target == "root" else root,
        confirm_synthetic_quiescent=True,
    )
    assert result.status == "INCONCLUSIVO"
    forbidden.assert_not_called()


@pytest.mark.parametrize(
    "suffix", ["fixture", "not-a-uuid-000000000000000000000000000"]
)
def test_arbitrary_root_is_rejected_before_open(pair, monkeypatch, suffix):
    root = pair[0].parent / (verifier.PREFIX + suffix)
    connect = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(verifier.sqlite3, "connect", connect)
    assert (
        verifier.verify(
            root / "control", synthetic_root=root, confirm_synthetic_quiescent=True
        ).status
        != "PASS"
    )
    connect.assert_not_called()


def replace_definition(pair, table, transform):
    """Preparation only: rebuild a synthetic table, never used by inspection."""
    with (
        closing(sqlite3.connect(pair[1] / verifier.DATABASE)) as connection,
        connection,
    ):
        ddl = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        rows = connection.execute(f"SELECT * FROM {table}").fetchall()
        connection.execute(f"DROP TABLE {table}")
        connection.execute(transform(ddl))
        if rows:
            placeholders = ",".join("?" for _ in rows[0])
            connection.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
        if table == "incidents":
            for name, cols in verifier.INDEXES.items():
                connection.execute(
                    f"CREATE UNIQUE INDEX {name} ON incidents({','.join(cols)})"
                )


def test_missing_singleton_check_fails_with_one_valid_row(pair):
    replace_definition(
        pair,
        "incident_history_meta",
        lambda sql: sql.replace(" CHECK(singleton=1)", ""),
    )
    result = run(pair)
    assert (result.status, result.reason) == ("FAIL", "metadata_check_missing")


def test_unrecognized_check_is_inconclusive(pair):
    replace_definition(
        pair,
        "incident_history_meta",
        lambda sql: sql.replace("singleton=1", "singleton IN (1,2)"),
    )
    result = run(pair)
    assert (result.status, result.reason) == ("INCONCLUSIVO", "ddl_unconfirmed")


@pytest.mark.parametrize("change", ["default", "generated", "stored_generated"])
def test_default_and_generated_columns_rejected(pair, change):
    if change == "default":
        replace_definition(
            pair,
            "incidents",
            lambda sql: sql.replace(
                "resolved_at TEXT", "resolved_at TEXT DEFAULT 'unexpected'"
            ),
        )
    else:
        storage = "STORED" if change == "stored_generated" else "VIRTUAL"
        edit(
            pair,
            f"ALTER TABLE incidents ADD COLUMN generated TEXT GENERATED ALWAYS AS (event_id) {storage}"
            if storage == "VIRTUAL"
            else "DELETE FROM incidents; ALTER TABLE incidents ADD COLUMN generated TEXT GENERATED ALWAYS AS (event_id) STORED",
        )
    assert run(pair).reason == "default_or_hidden_column"


@pytest.mark.parametrize(
    "definition", ["destination COLLATE NOCASE", "destination DESC"]
)
def test_index_collation_and_direction_rejected(pair, definition):
    edit(
        pair,
        "DROP INDEX incident_destination; CREATE UNIQUE INDEX incident_destination ON incidents("
        + definition
        + ")",
    )
    assert run(pair).reason == "index_schema"


def test_nonindexed_column_collation_is_not_silently_accepted(pair):
    replace_definition(
        pair,
        "incidents",
        lambda sql: sql.replace("reason_code TEXT", "reason_code TEXT COLLATE NOCASE"),
    )
    result = run(pair)
    assert (result.status, result.reason) == ("INCONCLUSIVO", "ddl_unconfirmed")


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE additional(x)",
        "CREATE VIEW additional AS SELECT 1",
        "CREATE INDEX additional ON incidents(event_type)",
        "CREATE TRIGGER additional AFTER INSERT ON incidents BEGIN SELECT 1; END",
    ],
)
def test_additional_objects_rejected(pair, sql):
    edit(pair, sql)
    assert run(pair).reason == "schema_objects"


def test_ddl_grammar_accepts_case_spacing_and_quoted_identifiers(pair):
    replace_definition(
        pair,
        "incident_history_meta",
        lambda sql: (
            sql.lower()
            .replace("incident_history_meta", '"incident_history_meta"')
            .replace("(", "( ")
            .replace(")", " )")
        ),
    )
    assert run(pair).status == "PASS"


@pytest.mark.parametrize("target", ["database", "root"])
def test_swapped_database_or_ancestor_is_inconclusive(pair, monkeypatch, target):
    connect = verifier.sqlite3.connect
    old = pair[0].parent / ("retained-" + str(uuid4()))

    def swapped(*args, **kwargs):
        # Swap before SQLite opens: the namespace no longer matches the hashes.
        root, control = pair
        if target == "root":
            root.rename(old)
            root.mkdir(mode=0o700)
            new_control = root / "control"
            new_control.mkdir(mode=0o700)
            for name in (verifier.DATABASE, verifier.MARKER):
                new_file = new_control / name
                new_file.write_bytes((old / "control" / name).read_bytes())
                new_file.chmod(0o600)
        else:
            database = control / verifier.DATABASE
            database.rename(old)
            database.write_bytes(old.read_bytes())
            database.chmod(0o600)
        return connect(*args, **kwargs)

    monkeypatch.setattr(verifier.sqlite3, "connect", swapped)
    result = run(pair)
    assert result.status == "INCONCLUSIVO"
    assert result.checks.get("schema") != "PASS"


def test_permissions_not_checked_on_early_rejection(pair):
    result = verifier.verify(pair[1], synthetic_root=pair[0])
    assert result.checks["posix_permissions"] == "NOT_CHECKED"
    assert result.checks["acls"] == "NOT_CHECKED"


def test_permissions_not_checked_on_filesystem_error(pair, monkeypatch):
    monkeypatch.setattr(
        verifier, "entry", Mock(side_effect=PermissionError("PRIVATE_PATH"))
    )
    result = run(pair)
    assert result.status == "INCONCLUSIVO"
    assert result.checks["posix_permissions"] == "NOT_CHECKED"


def test_permissions_claim_only_posix_bits(pair):
    result = run(pair)
    assert result.checks["posix_permissions"] == (
        "BITS_CHECKED" if os.name == "posix" else "NOT_CHECKED"
    )
    assert result.checks["acls"] == "NOT_CHECKED"


def test_long_read_query_is_cooperatively_interrupted(pair):
    with closing(
        sqlite3.connect((pair[1] / verifier.DATABASE).as_uri() + "?mode=ro", uri=True)
    ) as connection:
        verifier.configure_queries(connection, seconds=0.01)
        sql = "SELECT a.name FROM " + ",".join(
            f"sqlite_schema AS {letter}" for letter in "abcdefghijk"
        )
        with pytest.raises(sqlite3.OperationalError) as error:
            connection.execute(sql).fetchall()
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT
        # The progress deadline aborts actual VM work; it is not a global watchdog.
        connection.set_progress_handler(None, 0)
        assert connection.execute("SELECT 1").fetchone() == (1,)


def test_sql_limits_are_applied(pair):
    with closing(
        sqlite3.connect((pair[1] / verifier.DATABASE).as_uri() + "?mode=ro", uri=True)
    ) as connection:
        verifier.configure_queries(connection)
        assert connection.getlimit(sqlite3.SQLITE_LIMIT_ATTACHED) == 0
        assert connection.getlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH) == 16384
        assert connection.getlimit(sqlite3.SQLITE_LIMIT_COLUMN) == 64


@pytest.mark.parametrize(
    "arguments",
    [
        ["--PRIVATE_PATH", "SECRET_UUID"],
        ["--synthetic-root=SECRET_PATH"],
        ["SECRET_PATH", "--synthetic-root", "SECRET_OTHER", "--unexpected=SECRET"],
    ],
)
def test_argument_errors_are_sanitized(arguments, capsys):
    with pytest.raises(SystemExit) as error:
        verifier.main(arguments)
    output = capsys.readouterr()
    assert error.value.code == 2
    assert output.out == ""
    assert output.err == "invalid_arguments\n"


def test_close_error_prevents_pass_and_is_sanitized(pair, monkeypatch, capsys):
    connect = verifier.sqlite3.connect

    class FailedClose(sqlite3.Connection):
        def close(self):
            # Inject an error AFTER releasing the actual handle. This verifies
            # classification/sanitization, not cleanup of a handle still open.
            super().close()
            raise sqlite3.OperationalError("PRIVATE_PATH SECRET_CLOSE")

    monkeypatch.setattr(
        verifier.sqlite3,
        "connect",
        lambda *args, **kwargs: connect(*args, factory=FailedClose, **kwargs),
    )
    code = verifier.main(
        [
            str(pair[1]),
            "--synthetic-root",
            str(pair[0]),
            "--confirm-synthetic-quiescent",
        ]
    )
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert code == 2
    assert result["reason"] == "close_unconfirmed"
    assert "SECRET" not in output.out and "PRIVATE_PATH" not in output.out
    assert output.err == ""


@pytest.mark.parametrize("kind", ["read", "busy"])
def test_unavailable_read_is_inconclusive(pair, monkeypatch, kind):
    before = hashes(pair[1])
    if kind == "read":
        monkeypatch.setattr(
            verifier, "read_checked", Mock(side_effect=PermissionError("SECRET"))
        )
    else:
        monkeypatch.setattr(
            verifier.sqlite3,
            "connect",
            Mock(side_effect=sqlite3.OperationalError("database is locked SECRET")),
        )
    result = run(pair)
    assert result.status == "INCONCLUSIVO"
    assert "SECRET" not in repr(result)
    assert hashes(pair[1]) == before


@pytest.mark.parametrize(
    "raw", [r"\\unapproved\share\state", "//unapproved/share/state"]
)
def test_unc_is_rejected_without_filesystem_access(pair, monkeypatch, raw):
    forbidden = Mock(side_effect=AssertionError("must not access UNC"))
    monkeypatch.setattr(verifier, "entry", forbidden)
    result = verifier.verify(
        raw, synthetic_root=pair[0], confirm_synthetic_quiescent=True
    )
    assert result.reason == "unsafe_path_syntax"
    forbidden.assert_not_called()


def test_migration_style_ddl_is_supported(pair):
    # Reproduce the shape emitted by incidents._migrate's three ALTERs, using
    # only this test-owned SQLite and no operational module initialization.
    with (
        closing(sqlite3.connect(pair[1] / verifier.DATABASE)) as connection,
        connection,
    ):
        connection.execute("DROP TABLE incidents")
        connection.execute("""CREATE TABLE incidents (
            event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL,
            event_type TEXT NOT NULL, file_name TEXT NOT NULL,
            reason_code TEXT NOT NULL, quarantine_status TEXT NOT NULL,
            resolution_status TEXT NOT NULL, resolved_at TEXT
        )""")
        for column in ("entry_identity", "rename_identity", "destination"):
            connection.execute(f"ALTER TABLE incidents ADD COLUMN {column} TEXT")
        for name, cols in verifier.INDEXES.items():
            connection.execute(
                f"CREATE UNIQUE INDEX {name} ON incidents({','.join(cols)})"
            )
    assert run(pair).status == "PASS"


N1_PREFIXES = [
    r"\\synthetic-server\share",
    "//synthetic-server/share",
    "\\/synthetic-server/share",
    "/\\synthetic-server/share",
    r"\\synthetic-server/share",
    r"\\?\UNC\synthetic-server\share",
    "//?/UNC/synthetic-server/share",
    "\\/?/UNC/synthetic-server/share",
    "/\\?/UNC/synthetic-server/share",
    r"\\?\C:\synthetic",
    "//?/C:/synthetic",
    r"\\.\C:\synthetic",
    "//./C:/synthetic",
    r"\\.\GLOBALROOT\Device\synthetic",
    r"\??\C:\synthetic",
    r"\Device\synthetic",
    r"\GLOBAL??\C:\synthetic",
    r"\DosDevices\C:\synthetic",
    r"\\synthetic-server",  # Incomplete UNC is not a local drive.
    "///synthetic-server/share",
    "\\/./C:/synthetic",
    "/\\./GLOBALROOT/Device/synthetic",
    "\\/./pipe/synthetic",
    "/\\?/GLOBALROOT/Device/synthetic",
    r"\DosDevices/UNC/synthetic-server/share",
    r"\??/UNC/synthetic-server/share",
]


@contextmanager
def forbid_inspection_io(monkeypatch):
    """Keep lexical classification real; make any inspection I/O fail the test."""
    import builtins
    import io
    import socket
    import subprocess

    forbidden = Mock(side_effect=AssertionError("N1 must reject before I/O"))
    with monkeypatch.context() as patch:
        for name in (
            "lstat",
            "stat",
            "resolve",
            "exists",
            "is_dir",
            "is_file",
            "iterdir",
            "open",
            "read_bytes",
            "write_bytes",
            "mkdir",
            "unlink",
        ):
            patch.setattr(Path, name, forbidden)
        for name in (
            "stat",
            "lstat",
            "open",
            "read",
            "write",
            "scandir",
            "listdir",
            "mkdir",
            "unlink",
        ):
            patch.setattr(os, name, forbidden)
        patch.setattr(builtins, "open", forbidden)
        patch.setattr(io, "open", forbidden)
        patch.setattr(verifier.sqlite3, "connect", forbidden)
        patch.setattr(socket, "socket", forbidden)
        patch.setattr(socket, "getaddrinfo", forbidden)
        patch.setattr(subprocess, "run", forbidden)
        patch.setattr(subprocess, "Popen", forbidden)
        yield forbidden
    forbidden.assert_not_called()


@pytest.mark.parametrize("prefix", N1_PREFIXES)
@pytest.mark.parametrize("target", ["root", "control"])
@pytest.mark.parametrize("interface", ["api-str", "api-path", "api-purewindows", "cli"])
def test_n1_refuses_before_any_filesystem_access(
    pair, monkeypatch, capsys, prefix, target, interface
):
    synthetic_name = verifier.PREFIX + "11111111-2222-4333-8444-555555555555"
    bad_root = prefix + "/" + synthetic_name
    # Exactly one invalid argument. The other is an existing local fixture path.
    root = bad_root if target == "root" else pair[0]
    control = bad_root + "/control" if target == "control" else pair[1]
    assert (root == pair[0]) == (target == "control")
    assert (control == pair[1]) == (target == "root")
    # Convert only the argument under test; preserve the other's native type.
    if interface == "api-path":
        root, control = Path(root), Path(control)
    elif interface == "api-purewindows":
        if target == "root":
            root = PureWindowsPath(root)
        else:
            control = PureWindowsPath(control)
    elif interface in {"api-str", "cli"}:
        root, control = str(root), str(control)
    expected_reason = "unsafe_path_syntax"
    if (
        os.name == "posix"
        and interface == "api-path"
        and prefix == "///synthetic-server/share"
    ):
        # PosixPath already discarded the third leading slash before verify().
        # That original spelling is unavailable; the represented local path
        # must instead fail the synthetic parent/child scope, still before I/O.
        expected_reason = "outside_synthetic_scope"
    before = hashes(pair[1])
    with forbid_inspection_io(monkeypatch):
        if interface != "cli":
            result = verifier.verify(
                control, synthetic_root=root, confirm_synthetic_quiescent=True
            )
            assert (result.status, result.reason) == (
                "INCONCLUSIVO",
                expected_reason,
            )
        else:
            code = verifier.main(
                [control, "--synthetic-root", root, "--confirm-synthetic-quiescent"]
            )
            assert code == 2
    output = capsys.readouterr()
    if interface == "cli":
        result = json.loads(output.out)
        assert result["reason"] == "unsafe_path_syntax"
        assert prefix not in output.out
    else:
        assert output.out == ""
    assert output.err == ""
    assert hashes(pair[1]) == before


@pytest.mark.parametrize("error_number", [errno.EACCES, errno.EIO])
def test_symlink_unexpected_failure_is_not_skipped(pair, monkeypatch, error_number):
    error = OSError(error_number, "synthetic failure")
    monkeypatch.setattr(Path, "symlink_to", Mock(side_effect=error))
    with pytest.raises(OSError) as caught:
        test_unsafe_file(pair, "symlink")
    assert caught.value is error


@pytest.mark.parametrize("error_number", [errno.ENOSYS, errno.ENOTSUP])
def test_symlink_known_support_failure_is_classified(pair, monkeypatch, error_number):
    monkeypatch.setattr(
        Path,
        "symlink_to",
        Mock(side_effect=OSError(error_number, "synthetic unsupported")),
    )
    with pytest.raises(pytest.skip.Exception, match="privilege/support unavailable"):
        test_unsafe_file(pair, "symlink")


@pytest.mark.parametrize("interface", ["api-string", "api-path", "cli"])
def test_local_synthetic_paths_remain_supported(pair, capsys, interface):
    root, control = pair
    before = hashes(control)
    if interface == "cli":
        code = verifier.main(
            [
                str(control).replace("\\", "/"),
                "--synthetic-root",
                str(root).replace("\\", "/"),
                "--confirm-synthetic-quiescent",
            ]
        )
        assert code == 0
        assert json.loads(capsys.readouterr().out)["status"] == "PASS"
    else:
        if interface == "api-string":
            root, control = str(root), str(control)
        assert (
            verifier.verify(
                control, synthetic_root=root, confirm_synthetic_quiescent=True
            ).status
            == "PASS"
        )
    assert hashes(pair[1]) == before


@pytest.mark.parametrize(
    "raw", ["synthetic-relative", "Z:synthetic-relative", r"\synthetic-root-relative"]
)
@pytest.mark.parametrize("target", ["root", "control"])
@pytest.mark.parametrize("interface", ["api-str", "api-path", "api-purewindows", "cli"])
def test_nonabsolute_paths_refused_before_io(
    pair, monkeypatch, capsys, raw, target, interface
):
    root, control = pair
    invalid = {"api-path": Path, "api-purewindows": PureWindowsPath}.get(
        interface, str
    )(raw)
    if target == "root":
        root = invalid
        assert control == pair[1]
    else:
        control = invalid
        assert root == pair[0]
    before = hashes(pair[1])
    with forbid_inspection_io(monkeypatch):
        if interface == "cli":
            code = verifier.main(
                [
                    str(control),
                    "--synthetic-root",
                    str(root),
                    "--confirm-synthetic-quiescent",
                ]
            )
            assert code == 2
        else:
            result = verifier.verify(
                control, synthetic_root=root, confirm_synthetic_quiescent=True
            )
            assert (result.status, result.reason) == (
                "INCONCLUSIVO",
                "explicit_absolute_paths_required",
            )
    output = capsys.readouterr()
    assert output.err == ""
    if interface == "cli":
        result = json.loads(output.out)
        assert (result["status"], result["reason"]) == (
            "INCONCLUSIVO",
            "explicit_absolute_paths_required",
        )
        assert raw not in output.out
    else:
        assert output.out == ""
    assert hashes(pair[1]) == before


@pytest.mark.parametrize("target", ["root", "control"])
def test_native_local_fixture_with_purewindowspath(pair, monkeypatch, target):
    root, control = pair
    if target == "root":
        root = PureWindowsPath(root)
    else:
        control = PureWindowsPath(control)
    before = hashes(pair[1])
    if os.name == "nt":
        result = verifier.verify(
            control, synthetic_root=root, confirm_synthetic_quiescent=True
        )
        assert result.status == "PASS"
    else:
        # A Windows-rooted spelling of a POSIX local path is non-native. Do not
        # extend the API or resolve it to make this a positive case on Linux.
        with forbid_inspection_io(monkeypatch):
            result = verifier.verify(
                control, synthetic_root=root, confirm_synthetic_quiescent=True
            )
            assert (result.status, result.reason) == (
                "INCONCLUSIVO",
                "explicit_absolute_paths_required",
            )
    assert hashes(pair[1]) == before


@pytest.mark.parametrize(
    "case", ["normalized-n1", "root-relative", "fixture-purewindows"]
)
@pytest.mark.parametrize("target", ["root", "control"])
def test_reported_cases_with_posix_lexical_model(monkeypatch, case, target):
    """Model Path's POSIX lexical flavor only; not a Linux/permissions test."""
    root = PurePosixPath(
        "/h2-synthetic/ibd-incidents-v2-synthetic-11111111-2222-4333-8444-555555555555"
    )
    values = [root, root / "control"]
    index = 0 if target == "root" else 1
    if case == "normalized-n1":
        values[index] = PurePosixPath(
            "///synthetic-server/share/" + root.name + ("/control" if index else "")
        )
        # The reported api-path input is already a normalized POSIX object.
        assert str(values[index]).startswith("/synthetic-server/")
        expected_reason = "outside_synthetic_scope"
    elif case == "root-relative":
        values[index] = PureWindowsPath(r"\synthetic-root-relative")
        # CPython converts foreign PurePath objects differently from their text.
        assert PurePosixPath(values[index]).is_absolute()
        assert not PurePosixPath(os.fspath(values[index])).is_absolute()
        expected_reason = "explicit_absolute_paths_required"
    else:
        values[index] = PureWindowsPath(values[index])
        assert PurePosixPath(values[index]).is_absolute()
        assert not PurePosixPath(os.fspath(values[index])).is_absolute()
        expected_reason = "explicit_absolute_paths_required"
    with monkeypatch.context() as model:
        model.setattr(verifier, "Path", PurePosixPath)
        with forbid_inspection_io(model) as forbidden:
            model.setattr(verifier, "entry", forbidden)
            result = verifier.verify(
                values[1], synthetic_root=values[0], confirm_synthetic_quiescent=True
            )
            assert (result.status, result.reason) == ("INCONCLUSIVO", expected_reason)


@pytest.mark.parametrize("kind", [str, Path, PureWindowsPath])
def test_native_path_constructed_from_exact_validated_text(pair, monkeypatch, kind):
    root, control = (kind(value) for value in pair)
    expected = [os.fspath(root), os.fspath(control)]
    native_path = verifier.Path
    constructed = []

    def record(text):
        assert isinstance(text, str)
        constructed.append(text)
        return native_path(text)

    before = hashes(pair[1])
    monkeypatch.setattr(verifier, "Path", record)
    result = verifier.verify(
        control, synthetic_root=root, confirm_synthetic_quiescent=True
    )
    if os.name == "nt" or kind is not PureWindowsPath:
        assert result.status == "PASS"
    else:
        assert (result.status, result.reason) == (
            "INCONCLUSIVO",
            "explicit_absolute_paths_required",
        )
    assert constructed[:2] == expected
    assert hashes(pair[1]) == before


@pytest.mark.parametrize("target", ["root", "control"])
def test_pathlike_text_is_captured_once(pair, target):
    class CountedPath:
        def __init__(self, value):
            self.text = os.fspath(value)
            self.calls = 0

        def __fspath__(self):
            self.calls += 1
            assert self.calls == 1, "do not reinterpret the original object"
            return self.text

    root, control = pair
    counted = CountedPath(root if target == "root" else control)
    if target == "root":
        root = counted
    else:
        control = counted
    result = verifier.verify(
        control, synthetic_root=root, confirm_synthetic_quiescent=True
    )
    assert result.status == "PASS"
    assert counted.calls == 1


@pytest.mark.parametrize(
    "value",
    [
        "C:/synthetic",
        r"C:\synthetic",
        PureWindowsPath("C:/synthetic"),
        PurePosixPath("/h2-synthetic"),
    ],
)
def test_lexical_validation_returns_original_text(monkeypatch, value):
    with forbid_inspection_io(monkeypatch):
        assert verifier.local_path_syntax(value) == os.fspath(value)


@pytest.mark.parametrize(
    "argv, expected",
    [
        (["CONTROL", "--synthetic-root", "ROOT"], ("CONTROL", "ROOT", False)),
        (["--synthetic-root", "ROOT", "CONTROL"], ("CONTROL", "ROOT", False)),
        (["--synthetic-root=ROOT", "CONTROL"], ("CONTROL", "ROOT", False)),
        (
            ["CONTROL", "--confirm-synthetic-quiescent", "--synthetic-root", "ROOT"],
            ("CONTROL", "ROOT", True),
        ),
        (
            ["--confirm-synthetic-quiescent", "--synthetic-root", "ROOT", "CONTROL"],
            ("CONTROL", "ROOT", True),
        ),
        (
            ["CONTROL", "--synthetic-root=ROOT", "--confirm-synthetic-quiescent"],
            ("CONTROL", "ROOT", True),
        ),
        (
            ["--synthetic-root", "ONE", "CONTROL", "--synthetic-root", "TWO"],
            ("CONTROL", "TWO", False),
        ),
        (
            ["CONTROL", "--synthetic-root=ONE", "--synthetic-root=TWO"],
            ("CONTROL", "TWO", False),
        ),
        (
            [
                "CONTROL",
                "--synthetic-root=ROOT",
                "--confirm-synthetic-quiescent",
                "--confirm-synthetic-quiescent",
            ],
            ("CONTROL", "ROOT", True),
        ),
        (["--synthetic-root", "ROOT", "--", "-CONTROL"], ("-CONTROL", "ROOT", False)),
        (["--synthetic-root=ROOT", "--", "--help"], ("--help", "ROOT", False)),
        (["--synthetic-root=-ROOT", "CONTROL"], ("CONTROL", "-ROOT", False)),
        (["CONTROL", "--synthetic-root", "-1"], ("CONTROL", "-1", False)),
        (["-1", "--synthetic-root", "ROOT"], ("-1", "ROOT", False)),
        (["-.5", "--synthetic-root=-.25"], ("-.5", "-.25", False)),
        (["-", "--synthetic-root", "ROOT"], ("-", "ROOT", False)),
        (["CONTROL", "--synthetic-root="], ("CONTROL", "", False)),
        (["@CONTROL", "--synthetic-root=$ROOT"], ("@CONTROL", "$ROOT", False)),
    ],
)
def test_lexical_cli_contract_without_io(monkeypatch, argv, expected):
    with forbid_inspection_io(monkeypatch):
        assert verifier.parse_arguments(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["CONTROL"],
        ["--synthetic-root"],
        ["--synthetic-root", "ROOT"],
        ["CONTROL", "EXTRA", "--synthetic-root", "ROOT"],
        ["CONTROL", "--synthetic-root", "--help"],
        ["CONTROL", "--synthetic-root", "-ROOT"],
        ["CONTROL", "--synthetic-root=ROOT", "--UNKNOWN_SECRET"],
        ["CONTROL", "--synthetic", "ROOT"],
        ["CONTROL", "--synthetic-root=ROOT", "--confirm-synthetic-quiescent=SECRET"],
        ["CONTROL", "--synthetic-root=ROOT", "--help=SECRET"],
        ["CONTROL", "--synthetic-root=ROOT", "-hSECRET"],
        ["--", "CONTROL", "--synthetic-root", "ROOT"],
        ["CONTROL", "--synthetic-root=ROOT", "EXTRA"],
    ],
)
def test_invalid_cli_syntax_without_io_or_disclosure(monkeypatch, capsys, argv):
    with forbid_inspection_io(monkeypatch):
        with pytest.raises(SystemExit) as error:
            verifier.main(argv)
        assert error.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "invalid_arguments\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["-h"],
        ["--UNKNOWN_SECRET", "--help"],
        ["SECRET_ONE", "SECRET_TWO", "--help"],
        ["CONTROL", "--synthetic-root=ROOT", "--help"],
    ],
)
def test_cli_help_is_static_without_io(monkeypatch, capsys, argv):
    with forbid_inspection_io(monkeypatch):
        with pytest.raises(SystemExit) as error:
            verifier.main(argv)
        assert error.value.code == 0
    output = capsys.readouterr()
    assert output.out == verifier.CLI_HELP
    assert output.err == ""
    assert "SECRET" not in output.out


@pytest.mark.parametrize("locale", ["C", "C.UTF-8", "pt_BR.UTF-8"])
@pytest.mark.parametrize("target", ["root", "control"])
def test_cli_refuses_paths_without_gettext_or_filesystem(
    pair, monkeypatch, capsys, locale, target
):
    import gettext

    for key in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.setenv(key, locale)
    untranslated = Mock(side_effect=AssertionError("CLI must not consult translations"))
    monkeypatch.setattr(gettext, "find", untranslated)
    monkeypatch.setattr(gettext, "translation", untranslated)
    root, control = map(str, pair)
    bad = "\\/synthetic-server/share/" + pair[0].name
    if target == "root":
        root = bad
    else:
        control = bad + "/control"
    before = hashes(pair[1])
    with forbid_inspection_io(monkeypatch):
        code = verifier.main(
            [control, "--synthetic-root", root, "--confirm-synthetic-quiescent"]
        )
        assert code == 2
    untranslated.assert_not_called()
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["status"], result["reason"]) == (
        "INCONCLUSIVO",
        "unsafe_path_syntax",
    )
    assert output.err == ""
    assert hashes(pair[1]) == before


def test_cli_passes_raw_text_without_normalization(monkeypatch, capsys):
    # Delegation-only test; real security guards are exercised by the N1 matrix.
    inspect = Mock(return_value=verifier.Result("INCONCLUSIVO", "synthetic_probe"))
    monkeypatch.setattr(verifier, "verify", inspect)
    control, root = "@synthetic/../CONTROL", "$SYNTHETIC_ROOT/./ROOT"
    with forbid_inspection_io(monkeypatch):
        code = verifier.main(
            [control, "--synthetic-root=" + root, "--confirm-synthetic-quiescent"]
        )
        assert code == 2
    inspect.assert_called_once_with(
        control, synthetic_root=root, confirm_synthetic_quiescent=True
    )
    assert capsys.readouterr().err == ""


def test_cli_default_argv_without_io(monkeypatch, capsys):
    import sys

    monkeypatch.setattr(sys, "argv", ["PRIVATE_PROGRAM_PATH", "--help"])
    with forbid_inspection_io(monkeypatch):
        with pytest.raises(SystemExit) as error:
            verifier.main()
        assert error.value.code == 0
    output = capsys.readouterr()
    assert output.out == verifier.CLI_HELP and output.err == ""
    assert "PRIVATE_PROGRAM_PATH" not in output.out


def test_cli_empty_path_is_not_normalized_to_dot(monkeypatch, capsys):
    with forbid_inspection_io(monkeypatch):
        code = verifier.main(["CONTROL", "--synthetic-root="])
        assert code == 2
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["reason"]) == (
        "INCONCLUSIVO",
        "unsafe_path_syntax",
    )


def test_cli_reordered_and_repeated_options_preserve_real_fixture(pair, capsys):
    root, control = pair
    before = hashes(control)
    code = verifier.main(
        [
            "--synthetic-root=unused",
            "--confirm-synthetic-quiescent",
            str(control),
            "--synthetic-root",
            str(root),
            "--confirm-synthetic-quiescent",
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "PASS"
    assert hashes(control) == before
