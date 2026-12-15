import importlib.util
import stat
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "docker/mvp05b15-integrated/recover-inbox-setgid.py"
SPEC = importlib.util.spec_from_file_location("layout_recovery", SCRIPT)
recovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recovery)


def info(kind=stat.S_IFDIR, uid=0, gid=0, mode=0o755):
    return SimpleNamespace(st_mode=kind | mode, st_uid=uid, st_gid=gid)


class RecoveryStateTests(unittest.TestCase):
    def state(self, *, inbox_mode=0o1730, inbox_uid=10002, inbox_gid=10003,
              inbox_entries=(), receiver_entries=("inbox",), control_exists=False,
              panel_entries=(), inbox_type=stat.S_IFDIR, mounted=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        receiver, panel = Path(temp.name) / "receiver", Path(temp.name) / "panel"
        receiver.mkdir()
        panel.mkdir()
        inbox = receiver / "inbox"
        inbox.mkdir()
        metadata = {
            str(receiver): info(),
            str(panel): info(),
            str(inbox): info(inbox_type, inbox_uid, inbox_gid, inbox_mode),
        }
        def lstat(path, *args, **kwargs):
            if str(path) not in metadata:
                raise FileNotFoundError(path)
            return metadata[str(path)]
        def iterdir(path):
            names = {str(receiver): receiver_entries, str(inbox): inbox_entries,
                     str(panel): panel_entries}.get(str(path), ())
            return iter(SimpleNamespace(name=name) for name in names)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(Path, "lstat", lstat))
        stack.enter_context(patch.object(Path, "iterdir", iterdir))
        stack.enter_context(patch.object(Path, "exists", lambda path: control_exists if path == receiver / "control" else False))
        stack.enter_context(patch.object(Path, "is_symlink", lambda path: False))
        return receiver, panel, metadata, stack

    def test_recovery_changes_only_the_inbox_mode_after_validation(self):
        receiver, panel, metadata, _ = self.state()
        inbox = receiver / "inbox"
        calls = []
        def chmod(path, mode, *, follow_symlinks):
            calls.append((path, mode, follow_symlinks))
            metadata[str(path)].st_mode = stat.S_IFDIR | mode
        with (
            patch.object(recovery.os, "getuid", return_value=10002, create=True),
            patch.object(recovery.os, "getgroups", return_value=[10002, 10003], create=True),
            patch.object(recovery.os, "chmod", side_effect=chmod),
        ):
            recovery.recover(receiver, panel, mount_check=lambda _: True)
        self.assertEqual(calls, [(inbox, 0o3730, False)])

    def test_invalid_state_never_reaches_chmod(self):
        receiver, panel, _, _ = self.state(receiver_entries=("inbox", "extra"))
        with (
            patch.object(recovery.os, "getuid", return_value=10002, create=True),
            patch.object(recovery.os, "getgroups", return_value=[10002, 10003], create=True),
            patch.object(recovery.os, "chmod") as chmod,
            self.assertRaises(recovery.RecoveryBlocked),
        ):
            recovery.recover(receiver, panel, mount_check=lambda _: True)
        chmod.assert_not_called()

    def test_accepts_entire_known_state_without_writing(self):
        receiver, panel, _, _ = self.state()
        inbox = recovery.validate_known_partial(receiver, panel, mount_check=lambda _: True)
        self.assertEqual(inbox, receiver / "inbox")

    def test_rejects_nonempty_or_unexpected_partial_states(self):
        cases = (
            {"inbox_entries": ("payload",)},
            {"receiver_entries": ("inbox", "control")},
            {"control_exists": True},
            {"panel_entries": ("database",)},
            {"inbox_mode": 0o3730},
            {"inbox_uid": 0},
            {"inbox_gid": 0},
            {"inbox_type": stat.S_IFLNK},
        )
        for values in cases:
            with self.subTest(values=values):
                receiver, panel, _, _ = self.state(**values)
                with self.assertRaises(recovery.RecoveryBlocked):
                    recovery.validate_known_partial(receiver, panel, mount_check=lambda _: True)

    def test_rejects_wrong_mount_before_any_mutation(self):
        receiver, panel, _, _ = self.state()
        with self.assertRaises(recovery.RecoveryBlocked):
            recovery.validate_known_partial(receiver, panel, mount_check=lambda _: False)

    def test_accepts_only_exact_known_partial_state(self):
        expected = info(uid=10002, gid=10003, mode=0o1730)
        with patch.object(Path, "lstat", return_value=expected):
            self.assertEqual(
                recovery._directory(Path("inbox"), (10002, 10003, 0o1730)).st_uid,
                10002,
            )

    def test_rejects_symlink(self):
        with (
            patch.object(
                Path, "lstat", return_value=info(stat.S_IFLNK, 10002, 10003, 0o1730)
            ),
            self.assertRaises(recovery.RecoveryBlocked),
        ):
            recovery._directory(Path("inbox"), (10002, 10003, 0o1730))

    def test_rejects_unexpected_mode_owner_and_group(self):
        for value in (
            info(uid=10002, gid=10003, mode=0o1700),
            info(uid=0, gid=10003, mode=0o1730),
            info(uid=10002, gid=10002, mode=0o1730),
        ):
            with (
                self.subTest(value=value),
                patch.object(Path, "lstat", return_value=value),
                self.assertRaises(recovery.RecoveryBlocked),
            ):
                recovery._directory(Path("inbox"), (10002, 10003, 0o1730))


if __name__ == "__main__":
    unittest.main()
