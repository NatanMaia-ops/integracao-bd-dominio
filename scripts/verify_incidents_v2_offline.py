"""Read-only structural check, restricted to explicitly approved synthetic fixtures.

No operational mode is provided. The caller must establish fixture provenance and
exclusive use. This is an accidental-use barrier, not a security boundary against
the owner of the process. POSIX mode bits are checked; no filesystem ACL audit is
performed. Windows ACLs and volume locality are not certified.
Reading may update filesystem access times. Never use this on operational state.

The explicitly supplied root must have a synthetic UUID name; no temporary
directory discovery or probing is performed. A name does not prove provenance.
Namespace/byte rechecks detect some races, not transient swap-and-restore or a
different file held by SQLite. External exclusive use remains mandatory.
Busy timeout and the SQL progress deadline are cooperative, not a global deadline
for opening, filesystem I/O, hashing or close. No blocked syscall is terminated.
"""

import hashlib
import json
import ntpath
import os
import re
import sqlite3
import stat
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path, PureWindowsPath
from uuid import UUID

PREFIX = "ibd-incidents-v2-synthetic-"
DATABASE = "incidents.sqlite3"
MARKER = "incidents.initialized"
MAX_DATABASE_BYTES = 16 * 1024 * 1024
QUERY_SECONDS = 2.0
BUSY_SECONDS = 0.25
# incidents.py _migrate(), _LEGACY_COLUMNS and _PLAN_COLUMNS.
INCIDENT_COLUMNS = [
    ("event_id", "TEXT", 0, 1),
    ("occurred_at", "TEXT", 1, 0),
    ("event_type", "TEXT", 1, 0),
    ("file_name", "TEXT", 1, 0),
    ("reason_code", "TEXT", 1, 0),
    ("quarantine_status", "TEXT", 1, 0),
    ("resolution_status", "TEXT", 1, 0),
    ("resolved_at", "TEXT", 0, 0),
    ("entry_identity", "TEXT", 0, 0),
    ("rename_identity", "TEXT", 0, 0),
    ("destination", "TEXT", 0, 0),
]
META_COLUMNS = [("singleton", "INTEGER", 0, 1), ("history_id", "TEXT", 1, 0)]
INDEXES = {
    "incident_entry": ["file_name", "entry_identity", "event_type"],
    "incident_destination": ["destination"],
}


@dataclass
class Result:
    status: str
    reason: str
    checks: dict = field(default_factory=dict)


class Rejected(Exception):
    def __init__(self, status, reason):
        self.status = status
        self.reason = reason


def require(condition, reason, status="FAIL"):
    if not condition:
        raise Rejected(status, reason)


def fingerprint(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        getattr(info, "st_uid", None),
        getattr(info, "st_gid", None),
        info.st_size,
        info.st_mtime_ns,
        # CPython 3.12 Windows lstat/fstat can report different ctime values.
        # File identity, mtime, size and content hashes are still compared.
        info.st_ctime_ns if os.name == "posix" else None,
    )


def entry(path, *, directory=False, private=False):
    info = path.lstat()
    require(
        not stat.S_ISLNK(info.st_mode)
        and not (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ),
        "redirected_entry",
    )
    require(
        stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode),
        "entry_type",
    )
    if not directory:
        require(info.st_nlink == 1, "hard_link")
    if os.name == "posix":
        require(
            info.st_uid == os.getuid() if private else info.st_uid in {0, os.getuid()},
            "owner",
        )
        if private:
            require(
                stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600),
                "permissions",
            )
        elif directory:
            require(
                not info.st_mode & 0o022 or bool(info.st_mode & stat.S_ISVTX),
                "ancestor_permissions",
            )
    return info


def local_path_syntax(value):
    """Classify text only, before Path or any filesystem operation.

    Apply Windows rules on every platform so API strings and CLI Path values
    share the same refusal. normpath/PureWindowsPath do not resolve filesystem
    entries. This rejects UNC/device syntax, not remotely mapped drive letters;
    volume locality and fixture provenance remain external preconditions.
    Return the original validated text, not the Windows-normalized spelling.
    """
    raw = os.fspath(value)
    require(
        isinstance(raw, str) and bool(raw) and "\x00" not in raw,
        "unsafe_path_syntax",
        "INCONCLUSIVO",
    )
    normalized = ntpath.normpath(raw.replace("/", "\\"))
    windows = PureWindowsPath(normalized)
    require(
        not normalized.startswith("\\\\")
        and (not windows.drive or re.fullmatch(r"[A-Za-z]:", windows.drive) is not None)
        and not normalized.casefold().startswith(
            ("\\??\\", "\\device\\", "\\global??\\", "\\dosdevices\\")
        )
        and not any(part in {".", ".."} for part in re.split(r"[/\\]", raw))
        and (os.name != "nt" or ":" not in raw[2:]),
        "unsafe_path_syntax",
        "INCONCLUSIVO",
    )
    return raw


def scope(control, synthetic_root, confirmed):
    # Validate BOTH arguments before even constructing concrete filesystem paths.
    root_text = local_path_syntax(synthetic_root)
    control_text = local_path_syntax(control)
    # Path(PurePath) can convert flavors via as_posix(). Use the exact text
    # checked above: Windows-rooted spellings stay non-absolute on POSIX.
    root, control = Path(root_text), Path(control_text)
    require(confirmed, "synthetic_quiescence_not_confirmed", "INCONCLUSIVO")
    require(
        root.is_absolute() and control.is_absolute(),
        "explicit_absolute_paths_required",
        "INCONCLUSIVO",
    )
    require(
        root.name.startswith(PREFIX)
        and re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            root.name[len(PREFIX) :],
        )
        is not None,
        "outside_synthetic_scope",
        "INCONCLUSIVO",
    )
    # Reject known operational namespaces lexically, before filesystem access.
    forbidden = (
        (Path("/srv"), Path("/var/lib"))
        if os.name == "posix"
        else (Path("C:/IBD-C-Approved"),)
    )
    require(
        not any(root == p or p in root.parents for p in forbidden),
        "outside_synthetic_scope",
        "INCONCLUSIVO",
    )
    require(
        control.parent == root and control.name == "control",
        "outside_synthetic_scope",
        "INCONCLUSIVO",
    )
    for parent in reversed(control.parents):
        entry(parent, directory=True, private=parent == root)
    entry(control, directory=True, private=True)
    require(root.resolve() == root and control.resolve() == control, "scope_redirect")
    return control


def namespace(control):
    """Stable ancestor identity/mode, without mutable parent timestamps."""
    return {
        str(path): fingerprint(
            entry(path, directory=True, private=path in {control, control.parent})
        )[:7]
        for path in (*reversed(control.parents), control)
    }


def recheck(control, baseline, ancestors):
    require(namespace(control) == ancestors, "ancestor_changed", "INCONCLUSIVO")
    require(inspect_files(control) == baseline, "identity_changed", "INCONCLUSIVO")


def inspect_files(control):
    require(
        {p.name for p in control.iterdir()} == {DATABASE, MARKER},
        "missing_pair_or_auxiliaries",
        "INCONCLUSIVO",
    )
    result = {"directory": fingerprint(entry(control, directory=True, private=True))}
    for name, limit in ((DATABASE, MAX_DATABASE_BYTES), (MARKER, 4096)):
        info = entry(control / name, private=True)
        require(info.st_size <= limit, "inspection_size_limit", "INCONCLUSIVO")
        result[name] = fingerprint(info)
    return result


def read_checked(path, expected, limit):
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    with os.fdopen(os.open(path, flags), "rb") as stream:
        require(
            fingerprint(os.fstat(stream.fileno())) == expected,
            "identity_changed",
            "INCONCLUSIVO",
        )
        data = stream.read(limit + 1)
        require(len(data) <= limit, "size_changed", "INCONCLUSIVO")
        require(
            fingerprint(os.fstat(stream.fileno())) == expected,
            "identity_changed",
            "INCONCLUSIVO",
        )
    return data


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "marker_duplicate_fields")
    return fields


def canonical_uuid(value):
    try:
        require(type(value) is str and str(UUID(value)) == value, "noncanonical_uuid")
    except (ValueError, AttributeError):
        raise Rejected("FAIL", "noncanonical_uuid") from None
    return value


def marker_identity(raw):
    try:
        marker = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, UnicodeError, RecursionError):
        raise Rejected("FAIL", "marker_json") from None
    require(
        type(marker) is dict and set(marker) == {"format_version", "history_id"},
        "marker_fields",
    )
    require(
        type(marker["format_version"]) is int and marker["format_version"] == 1,
        "marker_version",
    )
    return canonical_uuid(marker["history_id"])


def authorize(action, first, second, database, source):
    if source is not None or database not in {None, "main"}:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_TRANSACTION and first in {"BEGIN", "ROLLBACK"}:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and (
        first in {"sqlite_master", "sqlite_schema"}
        or first == "incident_history_meta"
        and second in {"singleton", "history_id"}
    ):
        return sqlite3.SQLITE_OK
    pragmas = {
        "journal_mode": {None},
        "user_version": {None},
        "integrity_check": {None},
        "table_xinfo": {"incidents", "incident_history_meta"},
        "index_list": {"incidents"},
        "index_xinfo": {*INDEXES, "sqlite_autoindex_incidents_1"},
    }
    if (
        action == sqlite3.SQLITE_PRAGMA
        and first in pragmas
        and second in pragmas[first]
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def columns(connection, table):
    rows = connection.execute(f"PRAGMA table_xinfo({table})").fetchall()
    require(all(r[4] is None and r[6] == 0 for r in rows), "default_or_hidden_column")
    return [(r[1], r[2], r[3], r[5]) for r in rows]


def ddl_tokens(sql):
    """A bounded grammar, not a general SQLite DDL parser.

    Only simple identifiers (also double-quoted), integers and punctuation from
    the reviewed CREATE TABLE forms are recognized. Unrecognized/equivalent DDL
    is inconclusive, never silently accepted. No DDL is executed here.
    """
    require(
        isinstance(sql, str) and len(sql) <= 16384, "ddl_unconfirmed", "INCONCLUSIVO"
    )
    token = r'\s+|"[A-Za-z_][A-Za-z_0-9]*"|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|[(),=;]'
    parts = re.findall(token, sql)
    require("".join(parts) == sql, "ddl_unconfirmed", "INCONCLUSIVO")
    result = [p.strip('"').lower() for p in parts if not p.isspace()]
    return result[:-1] if result and result[-1] == ";" else result


def schema_definitions(connection):
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema LIMIT 7"
    ).fetchall()
    expected = {
        ("table", "incidents", "incidents"),
        ("table", "incident_history_meta", "incident_history_meta"),
        ("index", "sqlite_autoindex_incidents_1", "incidents"),
        *(("index", name, "incidents") for name in INDEXES),
    }
    require(
        len(rows) == len(expected) and {r[:3] for r in rows} == expected,
        "schema_objects",
    )
    definitions = {r[1]: r[3] for r in rows}
    incident_ddl = (
        "CREATE TABLE incidents ("
        + ", ".join(
            name
            + " "
            + kind
            + (" NOT NULL" if notnull else "")
            + (" PRIMARY KEY" if pk else "")
            for name, kind, notnull, pk in INCIDENT_COLUMNS
        )
        + ")"
    )
    meta_ddl = "CREATE TABLE incident_history_meta (singleton INTEGER PRIMARY KEY CHECK(singleton=1), history_id TEXT NOT NULL)"
    actual_meta = ddl_tokens(definitions["incident_history_meta"])
    missing_check = meta_ddl.replace(" CHECK(singleton=1)", "")
    require(actual_meta != ddl_tokens(missing_check), "metadata_check_missing")
    for table, expected_ddl in (
        ("incidents", incident_ddl),
        ("incident_history_meta", meta_ddl),
    ):
        require(
            ddl_tokens(definitions[table]) == ddl_tokens(expected_ddl),
            "ddl_unconfirmed",
            "INCONCLUSIVO",
        )
    require(definitions["sqlite_autoindex_incidents_1"] is None, "primary_index_schema")


def configure_queries(connection, seconds=QUERY_SECONDS):
    """SQL work budget only; excludes filesystem calls and connection lifetime."""
    connection.set_authorizer(authorize)
    for category, limit in (
        (sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024),
        (sqlite3.SQLITE_LIMIT_SQL_LENGTH, 16384),
        (sqlite3.SQLITE_LIMIT_COLUMN, 64),
        (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 32),
        (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 8),
        (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
    ):
        connection.setlimit(category, limit)
    deadline = time.monotonic() + seconds
    connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
    return deadline


def integrity(connection):
    require(
        connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
        "integrity",
    )


def validate_database(connection, identity, checks):
    require(
        connection.execute("PRAGMA journal_mode").fetchone() == ("delete",),
        "journal_mode",
    )
    require(
        connection.execute("PRAGMA user_version").fetchone() == (2,), "schema_version"
    )
    require(columns(connection, "incidents") == INCIDENT_COLUMNS, "incidents_schema")
    require(
        columns(connection, "incident_history_meta") == META_COLUMNS, "metadata_schema"
    )
    indexes = {
        r[1]
        for r in connection.execute("PRAGMA index_list(incidents)")
        if r[2] and not r[4]
    }
    for name, expected in INDEXES.items():
        actual = connection.execute(f"PRAGMA index_xinfo({name})").fetchall()
        wanted = [
            (i, [c[0] for c in INCIDENT_COLUMNS].index(col), col, 0, "BINARY", 1)
            for i, col in enumerate(expected)
        ] + [(len(expected), -1, None, 0, "BINARY", 0)]
        require(name in indexes and actual == wanted, "index_schema")
    require(
        connection.execute(
            "PRAGMA index_xinfo(sqlite_autoindex_incidents_1)"
        ).fetchall()
        == [(0, 0, "event_id", 0, "BINARY", 1), (1, -1, None, 0, "BINARY", 0)],
        "primary_index_schema",
    )
    rows = connection.execute(
        "SELECT singleton, history_id FROM incident_history_meta LIMIT 2"
    ).fetchall()
    require(len(rows) == 1 and rows[0][0] == 1, "metadata_cardinality")
    schema_definitions(connection)
    checks["schema"] = "PASS"
    actual = canonical_uuid(rows[0][1])
    checks["identity"] = "PASS"
    require(actual == identity, "marker_binding")
    checks["binding"] = "PASS"
    integrity(connection)
    checks["integrity"] = "PASS"


def verify(control, *, synthetic_root, confirm_synthetic_quiescent=False):
    checks = {"posix_permissions": "NOT_CHECKED", "acls": "NOT_CHECKED"}
    connection = None
    baseline = hashes = folder = ancestors = None
    status, reason = "INCONCLUSIVO", "inspection_incomplete"
    try:
        folder = scope(control, synthetic_root, confirm_synthetic_quiescent)
        ancestors = namespace(folder)
        baseline = inspect_files(folder)
        if os.name == "posix":
            checks["posix_permissions"] = "BITS_CHECKED"
        data = {
            n: read_checked(
                folder / n, baseline[n], MAX_DATABASE_BYTES if n == DATABASE else 4096
            )
            for n in (DATABASE, MARKER)
        }
        hashes = {n: hashlib.sha256(raw).digest() for n, raw in data.items()}
        identity = marker_identity(data[MARKER])
        checks["marker"] = "PASS"
        recheck(folder, baseline, ancestors)
        connection = sqlite3.connect(
            (folder / DATABASE).as_uri() + "?mode=ro", uri=True, timeout=BUSY_SECONDS
        )
        recheck(folder, baseline, ancestors)
        deadline = configure_queries(connection)
        connection.execute("BEGIN")
        validate_database(connection, identity, checks)
        connection.execute("ROLLBACK")
        require(time.monotonic() < deadline, "deadline", "INCONCLUSIVO")
        status, reason = "PASS", "synthetic_pair_valid"
    except Rejected as error:
        status, reason = error.status, error.reason
    except sqlite3.DatabaseError as error:
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        status = (
            "FAIL"
            if code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
            else "INCONCLUSIVO"
        )
        reason = (
            "sqlite_integrity_error" if status == "FAIL" else "sqlite_read_unavailable"
        )
    except (OSError, ValueError, RecursionError):
        status, reason = "INCONCLUSIVO", "read_unavailable"
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                status, reason = "INCONCLUSIVO", "close_unconfirmed"
        if baseline is not None:
            try:
                recheck(folder, baseline, ancestors)
                if hashes is not None:
                    for name in (DATABASE, MARKER):
                        current = read_checked(
                            folder / name,
                            baseline[name],
                            MAX_DATABASE_BYTES if name == DATABASE else 4096,
                        )
                        require(
                            hashlib.sha256(current).digest() == hashes[name],
                            "content_changed",
                            "INCONCLUSIVO",
                        )
                recheck(folder, baseline, ancestors)
                checks["preservation"] = "PASS"
            except (Rejected, OSError):
                status, reason = "INCONCLUSIVO", "preservation_unconfirmed"
    return Result(status, reason, checks)


CLI_HELP = """usage: verify_incidents_v2_offline.py [-h] --synthetic-root ROOT
                                      [--confirm-synthetic-quiescent] control

Inspect only explicitly approved synthetic fixtures. Never use operational state.
  control                         Explicit synthetic control directory
  --synthetic-root ROOT           Explicit synthetic root (also accepts =ROOT)
  --confirm-synthetic-quiescent    Confirm synthetic provenance and exclusive use
  -h, --help                      Show this static help and exit
"""


def invalid_arguments():
    print("invalid_arguments", file=sys.stderr)
    raise SystemExit(2)


def parse_arguments(argv):
    """One lexical parser; no Path conversion, gettext, I/O or response files.

    Preserve argparse's observed last-root-wins, repeatable confirmation, '--'
    and negative-number operands. Unknown/excess operands fail at the end so
    a subsequent help action still exits successfully, as before. A missing
    option operand or an explicit value on a zero-operand option fails at once.
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    if not all(isinstance(token, str) for token in tokens):
        invalid_arguments()

    def option(token):
        return (
            len(token) > 1
            and token.startswith("-")
            and re.fullmatch(r"-\d+|-\d*\.\d+", token) is None
        )

    root, confirmed, operands = None, False, []
    options, unknown, index = True, False, 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if options and token == "--":
            options = False
        elif options and token in {"-h", "--help"}:
            print(CLI_HELP, end="")
            raise SystemExit(0)
        elif options and token == "--synthetic-root":
            if index == len(tokens) or option(tokens[index]):
                invalid_arguments()
            root = tokens[index]
            index += 1
        elif options and token.startswith("--synthetic-root="):
            root = token.partition("=")[2]
        elif options and token == "--confirm-synthetic-quiescent":
            confirmed = True
        elif options and (
            token.startswith(("--help=", "--confirm-synthetic-quiescent="))
            or token.startswith("-h")
            and len(token) > 2
        ):
            invalid_arguments()
        elif options and option(token):
            unknown = True
        else:
            operands.append(token)
    if unknown or root is None or len(operands) != 1:
        invalid_arguments()
    return operands[0], root, confirmed


def main(argv=None):
    control, root, confirmed = parse_arguments(argv)
    result = verify(
        control,
        synthetic_root=root,
        confirm_synthetic_quiescent=confirmed,
    )
    print(json.dumps(asdict(result)))
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVO": 2}[result.status]


if __name__ == "__main__":
    raise SystemExit(main())
