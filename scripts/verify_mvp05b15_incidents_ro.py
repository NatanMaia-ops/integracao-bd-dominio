"""Read-only logical and filesystem check for the MVP-05B.15 v2 history.

Operational paths and identity are fixed. This verifier never repairs state.
It expects Docker to mount receiver and panel read-only and the synthetic
laboratory to be quiescent for the entire inspection.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sqlite3
import stat
import sys
import uuid

RECEIVER = pathlib.Path("/receiver")
PANEL = pathlib.Path("/panel")
MAX_DB_BYTES = 16 * 1024 * 1024
MAX_MARKER_BYTES = 4096


class CheckFailure(Exception):
    """A confirmed contract mismatch."""


class CheckInconclusive(Exception):
    """Inspection could not safely establish a result."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise CheckFailure(code)


def _metadata(
    path: pathlib.Path, kind: str, *, uid: int, gid: int, mode: int,
    enforce_posix: bool = True,
):
    try:
        info = path.lstat()
    except OSError as exc:
        raise CheckInconclusive("filesystem_read") from exc
    require(not stat.S_ISLNK(info.st_mode), "symlink")
    require(
        not (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)),
        "redirected_path",
    )
    require(stat.S_ISDIR(info.st_mode) if kind == "dir" else stat.S_ISREG(info.st_mode), "entry_type")
    require(
        (uid is None or info.st_uid == uid)
        and (gid is None or info.st_gid == gid)
        and (not enforce_posix or stat.S_IMODE(info.st_mode) == mode),
        "ownership_or_mode",
    )
    if kind == "file":
        require(info.st_nlink == 1, "hard_link_count")
    return info


def _fingerprint(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_uid,
        info.st_gid,
        info.st_size,
        info.st_mtime_ns,
    )


def _read_regular(path: pathlib.Path, before, maximum: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            current = os.fstat(stream.fileno())
            require(os.path.samestat(before, current), "file_replaced")
            data = stream.read(maximum + 1)
    except CheckFailure:
        raise
    except OSError as exc:
        raise CheckInconclusive("file_read") from exc
    require(len(data) <= maximum, "file_size_limit")
    return data


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "marker_duplicate_key")
        result[key] = value
    return result


def _canonical_uuid(value) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _authorizer(action, arg1, arg2, database, source):
    if database not in (None, "main") or source is not None:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and arg1 in {
        "sqlite_schema",
        "sqlite_master",
        "incidents",
        "incident_history_meta",
    }:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or arg1 or "").casefold() == "count":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        permitted = {
            ("journal_mode", None),
            ("user_version", None),
            ("integrity_check", None),
            ("table_xinfo", "incidents"),
            ("table_xinfo", "incident_history_meta"),
            ("index_list", "incidents"),
            ("index_xinfo", "sqlite_autoindex_incidents_1"),
            ("index_xinfo", "incident_entry"),
            ("index_xinfo", "incident_destination"),
        }
        if (arg1, arg2) in permitted:
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _compact_ddl(value):
    return re.sub(r"\s+", "", value or "").casefold()


def _check_schema(connection) -> str:
    require(connection.execute("PRAGMA journal_mode").fetchone() == ("delete",), "journal_mode")
    require(connection.execute("PRAGMA user_version").fetchone() == (2,), "schema_version")

    objects = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema"
    ).fetchall()
    expected_objects = {
        ("table", "incidents", "incidents"),
        ("table", "incident_history_meta", "incident_history_meta"),
        ("index", "sqlite_autoindex_incidents_1", "incidents"),
        ("index", "incident_entry", "incidents"),
        ("index", "incident_destination", "incidents"),
    }
    require({row[:3] for row in objects} == expected_objects, "schema_objects")

    expected_incidents = [
        ("event_id", "TEXT", 0, 1, 0),
        ("occurred_at", "TEXT", 1, 0, 0),
        ("event_type", "TEXT", 1, 0, 0),
        ("file_name", "TEXT", 1, 0, 0),
        ("reason_code", "TEXT", 1, 0, 0),
        ("quarantine_status", "TEXT", 1, 0, 0),
        ("resolution_status", "TEXT", 1, 0, 0),
        ("resolved_at", "TEXT", 0, 0, 0),
        ("entry_identity", "TEXT", 0, 0, 0),
        ("rename_identity", "TEXT", 0, 0, 0),
        ("destination", "TEXT", 0, 0, 0),
    ]
    expected_meta = [("singleton", "INTEGER", 0, 1, 0), ("history_id", "TEXT", 1, 0, 0)]
    for table, expected in (
        ("incidents", expected_incidents),
        ("incident_history_meta", expected_meta),
    ):
        rows = connection.execute(f"PRAGMA table_xinfo({table})").fetchall()
        actual = [(row[1], row[2].upper(), row[3], row[5], row[6]) for row in rows]
        require(actual == expected, "schema_columns")

    definitions = {row[1]: row[3] for row in objects}
    expected_ddl = {
        "incidents": "CREATE TABLE incidents (event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL, event_type TEXT NOT NULL, file_name TEXT NOT NULL, reason_code TEXT NOT NULL, quarantine_status TEXT NOT NULL, resolution_status TEXT NOT NULL, resolved_at TEXT, entry_identity TEXT, rename_identity TEXT, destination TEXT)",
        "incident_history_meta": "CREATE TABLE incident_history_meta (singleton INTEGER PRIMARY KEY CHECK(singleton=1), history_id TEXT NOT NULL)",
        "incident_entry": "CREATE UNIQUE INDEX incident_entry ON incidents(file_name, entry_identity, event_type)",
        "incident_destination": "CREATE UNIQUE INDEX incident_destination ON incidents(destination)",
    }
    for name, expected in expected_ddl.items():
        require(_compact_ddl(definitions[name]) == _compact_ddl(expected), "schema_ddl")
    require(definitions["sqlite_autoindex_incidents_1"] is None, "primary_index_schema")

    index_rows = {row[1]: row for row in connection.execute("PRAGMA index_list(incidents)")}
    require(
        set(index_rows)
        == {"sqlite_autoindex_incidents_1", "incident_entry", "incident_destination"},
        "schema_indexes",
    )
    for name, columns in (
        ("sqlite_autoindex_incidents_1", ["event_id"]),
        ("incident_entry", ["file_name", "entry_identity", "event_type"]),
        ("incident_destination", ["destination"]),
    ):
        row = index_rows[name]
        require(row[2] == 1 and row[4] == 0, "schema_index_properties")
        details = connection.execute(f"PRAGMA index_xinfo({name})").fetchall()
        table_columns = [
            "event_id", "occurred_at", "event_type", "file_name", "reason_code",
            "quarantine_status", "resolution_status", "resolved_at",
            "entry_identity", "rename_identity", "destination",
        ]
        expected_details = [
            (seq, table_columns.index(column), column, 0, "BINARY", 1)
            for seq, column in enumerate(columns)
        ] + [(len(columns), -1, None, 0, "BINARY", 0)]
        require(details == expected_details, "schema_index_columns")

    rows = connection.execute(
        "SELECT singleton, history_id FROM incident_history_meta LIMIT 2"
    ).fetchall()
    require(len(rows) == 1 and rows[0][0] == 1 and _canonical_uuid(rows[0][1]), "history_metadata")
    return rows[0][1]


def validate_history(
    control: pathlib.Path, *, expected_uid=10002, expected_gid=10002,
    enforce_posix: bool = True,
):
    """Validate one history pair. Exposed for synthetic unit tests only."""
    control = pathlib.Path(control)
    try:
        cinfo = control.lstat()
    except OSError as exc:
        raise CheckInconclusive("control_unavailable") from exc
    require(not stat.S_ISLNK(cinfo.st_mode) and stat.S_ISDIR(cinfo.st_mode), "control_type")
    require(
        (not enforce_posix or stat.S_IMODE(cinfo.st_mode) == 0o700)
        and (expected_uid is None or cinfo.st_uid == expected_uid)
        and (expected_gid is None or cinfo.st_gid == expected_gid),
        "control_permissions",
    )
    expected_names = {"incidents.initialized", "incidents.sqlite3"}
    try:
        require({item.name for item in control.iterdir()} == expected_names, "control_entries")
    except OSError as exc:
        raise CheckInconclusive("control_read") from exc

    db, marker = control / "incidents.sqlite3", control / "incidents.initialized"
    db_info = _metadata(
        db, "file", uid=expected_uid, gid=expected_gid, mode=0o600,
        enforce_posix=enforce_posix,
    )
    marker_info = _metadata(
        marker, "file", uid=expected_uid, gid=expected_gid, mode=0o600,
        enforce_posix=enforce_posix,
    )
    require(db_info.st_size <= MAX_DB_BYTES, "database_size_limit")
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            require(not os.path.lexists(str(db) + suffix), "sqlite_auxiliary_present")
        except OSError as exc:
            raise CheckInconclusive("auxiliary_check") from exc

    db_bytes = _read_regular(db, db_info, MAX_DB_BYTES)
    marker_bytes = _read_regular(marker, marker_info, MAX_MARKER_BYTES)
    db_hash, marker_hash = hashlib.sha256(db_bytes).digest(), hashlib.sha256(marker_bytes).digest()
    try:
        marker_data = json.loads(
            marker_bytes.decode("utf-8", "strict"), object_pairs_hook=_unique_object
        )
    except CheckFailure:
        raise
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise CheckFailure("marker_json") from exc
    require(
        type(marker_data) is dict
        and set(marker_data) == {"format_version", "history_id"}
        and type(marker_data["format_version"]) is int
        and marker_data["format_version"] == 1
        and _canonical_uuid(marker_data["history_id"]),
        "marker_contract",
    )

    try:
        connection = sqlite3.connect(
            db.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0.25
        )
    except sqlite3.Error as exc:
        raise CheckInconclusive("sqlite_open") from exc
    try:
        connection.execute("PRAGMA query_only=ON")
        require(connection.execute("PRAGMA query_only").fetchone() == (1,), "query_only")
        connection.set_authorizer(_authorizer)
        history_id = _check_schema(connection)
        require(history_id == marker_data["history_id"], "marker_database_binding")
        require(
            connection.execute("SELECT COUNT(*) FROM incidents").fetchone() == (0,),
            "incident_rows_not_empty",
        )
        require(
            connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "integrity_check",
        )
    except CheckFailure:
        raise
    except sqlite3.DatabaseError as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
            raise CheckFailure("sqlite_integrity") from exc
        raise CheckInconclusive("sqlite_read") from exc
    finally:
        connection.close()

    db_after = _metadata(
        db, "file", uid=expected_uid, gid=expected_gid, mode=0o600,
        enforce_posix=enforce_posix,
    )
    marker_after = _metadata(
        marker, "file", uid=expected_uid, gid=expected_gid, mode=0o600,
        enforce_posix=enforce_posix,
    )
    require(
        _fingerprint(db_after) == _fingerprint(db_info)
        and hashlib.sha256(_read_regular(db, db_after, MAX_DB_BYTES)).digest() == db_hash,
        "database_changed",
    )
    require(
        _fingerprint(marker_after) == _fingerprint(marker_info)
        and hashlib.sha256(_read_regular(marker, marker_after, MAX_MARKER_BYTES)).digest() == marker_hash,
        "marker_changed",
    )
    require(
        {item.name for item in control.iterdir()}
        == {"incidents.initialized", "incidents.sqlite3"},
        "control_changed",
    )
    for suffix in ("-wal", "-shm", "-journal"):
        require(not os.path.lexists(str(db) + suffix), "sqlite_auxiliary_created")
    return db_hash.hex().upper(), marker_hash.hex().upper()


def validate_layout(receiver=RECEIVER, panel=PANEL, *, require_mounts=True, enforce_posix=True):
    if enforce_posix and os.name != "posix":
        raise CheckInconclusive("posix_required")
    receiver, panel = pathlib.Path(receiver), pathlib.Path(panel)
    if require_mounts:
        require(os.path.ismount(receiver) and os.path.ismount(panel), "mount_required")
    rinfo = _metadata(receiver, "dir", uid=0, gid=0, mode=0o755, enforce_posix=enforce_posix)
    iinfo = _metadata(receiver / "inbox", "dir", uid=10002, gid=10003, mode=0o3730, enforce_posix=enforce_posix)
    cinfo = _metadata(receiver / "control", "dir", uid=10002, gid=10002, mode=0o700, enforce_posix=enforce_posix)
    _metadata(panel, "dir", uid=10002, gid=10001, mode=0o750, enforce_posix=enforce_posix)
    try:
        require({p.name for p in receiver.iterdir()} == {"inbox", "control"}, "receiver_entries")
        require(list((receiver / "inbox").iterdir()) == [], "inbox_not_empty")
        require(list(panel.iterdir()) == [], "panel_not_empty")
        require(
            os.stat(receiver / "inbox").st_dev == os.stat(receiver / "control").st_dev,
            "receiver_filesystem",
        )
    except OSError as exc:
        raise CheckInconclusive("layout_read") from exc
    require(rinfo.st_dev == iinfo.st_dev == cinfo.st_dev, "receiver_filesystem")
    result = validate_history(
        receiver / "control", expected_uid=10002 if enforce_posix else None,
        expected_gid=10002 if enforce_posix else None, enforce_posix=enforce_posix,
    )
    try:
        require({p.name for p in receiver.iterdir()} == {"inbox", "control"}, "receiver_changed")
        require(list((receiver / "inbox").iterdir()) == [], "inbox_changed")
        require(list(panel.iterdir()) == [], "panel_changed")
    except OSError as exc:
        raise CheckInconclusive("post_read_layout") from exc
    return result


def main() -> int:
    try:
        db_hash, marker_hash = validate_layout()
    except CheckFailure as exc:
        print(f"FAIL:{exc}")
        return 1
    except CheckInconclusive as exc:
        print(f"INCONCLUSIVE:{exc}")
        return 2
    except (OSError, sqlite3.Error):
        print("INCONCLUSIVE:read_error")
        return 2
    print("PASS:layout,marker,schema,binding,zero_incidents,integrity,read_only,preservation")
    print(f"observed_sha256_database={db_hash}")
    print(f"observed_sha256_marker={marker_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
