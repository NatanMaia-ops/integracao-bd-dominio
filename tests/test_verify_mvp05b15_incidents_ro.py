import hashlib
import json
import pathlib
import sqlite3
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from contextlib import closing
from unittest import mock
from uuid import uuid4

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import verify_mvp05b15_incidents_ro as verifier  # noqa: E402


class ReadOnlyIncidentVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mvp05b15-incidents-ro-")
        self.root = pathlib.Path(self.temp.name)
        self.receiver = self.root / "receiver"
        self.panel = self.root / "panel"
        self.inbox = self.receiver / "inbox"
        self.control = self.receiver / "control"
        self.inbox.mkdir(parents=True)
        self.control.mkdir()
        self.panel.mkdir()
        self.history_id = str(uuid4())
        self.db = self.control / "incidents.sqlite3"
        self.marker = self.control / "incidents.initialized"
        self._create_history()
        for path in (self.control, self.db, self.marker):
            path.chmod(0o700 if path.is_dir() else 0o600)

    def tearDown(self):
        self.temp.cleanup()

    def _create_history(self):
        with closing(sqlite3.connect(self.db)) as con:
            with con:
                con.executescript(
                """
                CREATE TABLE incidents (
                    event_id TEXT PRIMARY KEY,
                    occurred_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    quarantine_status TEXT NOT NULL,
                    resolution_status TEXT NOT NULL,
                    resolved_at TEXT
                );
                ALTER TABLE incidents ADD COLUMN entry_identity TEXT;
                ALTER TABLE incidents ADD COLUMN rename_identity TEXT;
                ALTER TABLE incidents ADD COLUMN destination TEXT;
                CREATE UNIQUE INDEX incident_entry
                    ON incidents(file_name, entry_identity, event_type);
                CREATE UNIQUE INDEX incident_destination ON incidents(destination);
                CREATE TABLE incident_history_meta (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    history_id TEXT NOT NULL
                );
                PRAGMA user_version=2;
                """
                )
                con.execute(
                    "INSERT INTO incident_history_meta VALUES (1, ?)", (self.history_id,)
                )
        self.marker.write_text(
            json.dumps({"format_version": 1, "history_id": self.history_id}),
            encoding="utf-8",
        )

    def _validate(self):
        return verifier.validate_history(
            self.control, expected_uid=None, expected_gid=None, enforce_posix=False
        )

    def test_valid_empty_history_passes_and_leaves_no_sqlite_auxiliaries(self):
        before = (hashlib.sha256(self.db.read_bytes()).digest(), self.marker.read_bytes())
        db_hash, marker_hash = self._validate()
        self.assertEqual(db_hash, hashlib.sha256(self.db.read_bytes()).hexdigest().upper())
        self.assertEqual(marker_hash, hashlib.sha256(self.marker.read_bytes()).hexdigest().upper())
        self.assertEqual(before, (hashlib.sha256(self.db.read_bytes()).digest(), self.marker.read_bytes()))
        self.assertEqual(sorted(p.name for p in self.control.iterdir()), [
            "incidents.initialized", "incidents.sqlite3"
        ])

    def test_duplicate_marker_key_is_rejected(self):
        self.marker.write_text(
            '{"format_version":1,"format_version":1,"history_id":"%s"}'
            % self.history_id,
            encoding="utf-8",
        )
        with self.assertRaisesRegex(verifier.CheckFailure, "marker_duplicate_key"):
            self._validate()

    def test_marker_database_identity_mismatch_is_rejected(self):
        other = str(uuid4())
        self.marker.write_text(
            json.dumps({"format_version": 1, "history_id": other}), encoding="utf-8"
        )
        with self.assertRaisesRegex(verifier.CheckFailure, "marker_database_binding"):
            self._validate()

    def test_incident_row_is_rejected_without_exposing_row(self):
        with closing(sqlite3.connect(self.db)) as con:
            with con:
                con.execute(
                    "INSERT INTO incidents VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (str(uuid4()), "2026-11-24T00:00:00+00:00", "rejected",
                     "00000000-0000-0000-0000-000000000000.snapshot.json",
                     "invalid_snapshot", "pending", "pending", None, None, None, None),
                )
        with self.assertRaisesRegex(verifier.CheckFailure, "incident_rows_not_empty"):
            self._validate()

    def test_unexpected_sqlite_auxiliary_is_rejected(self):
        auxiliary = pathlib.Path(str(self.db) + "-wal")
        auxiliary.write_bytes(b"synthetic")
        with self.assertRaisesRegex(verifier.CheckFailure, "control_entries"):
            self._validate()

    def test_schema_version_mismatch_is_rejected(self):
        with closing(sqlite3.connect(self.db)) as con:
            con.execute("PRAGMA user_version=1")
        with self.assertRaisesRegex(verifier.CheckFailure, "schema_version"):
            self._validate()

    def test_symlink_metadata_is_rejected(self):
        fake = SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777,
            st_file_attributes=0,
            st_uid=10002,
            st_gid=10002,
            st_nlink=1,
        )
        with mock.patch.object(pathlib.Path, "lstat", return_value=fake):
            with self.assertRaisesRegex(verifier.CheckFailure, "symlink"):
                verifier._metadata(
                    self.control / "alias", "dir", uid=10002, gid=10002,
                    mode=0o700, enforce_posix=False,
                )

    def test_authorizer_blocks_write_even_on_readonly_connection(self):
        before = hashlib.sha256(self.db.read_bytes()).digest()
        con = sqlite3.connect(self.db.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            con.set_authorizer(verifier._authorizer)
            with self.assertRaises(sqlite3.DatabaseError):
                con.execute("DELETE FROM incidents")
        finally:
            con.close()
        self.assertEqual(
            hashlib.sha256(self.db.read_bytes()).digest(), before,
        )

    def test_layout_accepts_expected_empty_synthetic_fixture(self):
        with mock.patch.object(verifier.os.path, "ismount", return_value=True), mock.patch.object(
            verifier, "_metadata", side_effect=lambda path, kind, **kwargs: pathlib.Path(path).lstat()
        ):
            self.assertEqual(
                verifier.validate_layout(
                    self.receiver, self.panel, require_mounts=False, enforce_posix=False
                )[0],
                hashlib.sha256(self.db.read_bytes()).hexdigest().upper(),
            )

    def test_panel_database_and_inbox_entry_are_rejected(self):
        (self.panel / "painel.sqlite3").write_bytes(b"synthetic")
        (self.inbox / "unexpected.synthetic").write_bytes(b"synthetic")
        with mock.patch.object(verifier.os.path, "ismount", return_value=True), mock.patch.object(
            verifier, "_metadata", side_effect=lambda path, kind, **kwargs: pathlib.Path(path).lstat()
        ):
            with self.assertRaisesRegex(verifier.CheckFailure, "inbox_not_empty"):
                verifier.validate_layout(
                    self.receiver, self.panel, require_mounts=False, enforce_posix=False
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
