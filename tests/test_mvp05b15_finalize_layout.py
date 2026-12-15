import importlib.util
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "docker/mvp05b15-integrated/finalize-layout.py"
SPEC = importlib.util.spec_from_file_location("layout_finalize", SCRIPT)
finalizer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(finalizer)


def info(kind=stat.S_IFDIR, uid=0, gid=0, mode=0o755, dev=7, ino=1):
    return SimpleNamespace(st_mode=kind | mode, st_uid=uid, st_gid=gid,
                           st_dev=dev, st_ino=ino)


class FinalizeLayoutTests(unittest.TestCase):
    def make_state(self, *, receiver_names=("inbox",), inbox_names=(),
                   panel_names=(), inbox_mode=0o3730, inbox_uid=10002,
                   inbox_gid=10003, panel_mode=0o755, panel_uid=0,
                   panel_gid=0, inbox_kind=stat.S_IFDIR, control=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        receiver, panel = Path(temp.name) / "receiver", Path(temp.name) / "panel"
        receiver.mkdir(); panel.mkdir(); (receiver / "inbox").mkdir()
        metadata = {
            str(receiver): info(),
            str(panel): info(uid=panel_uid, gid=panel_gid, mode=panel_mode),
            str(receiver / "inbox"): info(inbox_kind, inbox_uid, inbox_gid, inbox_mode,
                                             dev=7, ino=2),
        }
        if control:
            (receiver / "control").mkdir()
            metadata[str(receiver / "control")] = info(0, 10002, 10002, 0o700,
                                                           dev=7, ino=3)
        def lstat(path, *args, **kwargs):
            value = metadata.get(str(path))
            if value is None:
                raise FileNotFoundError(path)
            return value
        state = {"receiver": list(receiver_names), "inbox": list(inbox_names),
                 "panel": list(panel_names), "control": []}
        def iterdir(path):
            names = {str(receiver): state["receiver"],
                     str(receiver / "inbox"): state["inbox"],
                     str(panel): state["panel"],
                     str(receiver / "control"): state["control"]}.get(str(path), ())
            return iter(SimpleNamespace(name=name) for name in names)
        patcher1 = patch.object(Path, "lstat", lstat); patcher1.start()
        patcher2 = patch.object(Path, "iterdir", iterdir); patcher2.start()
        patcher3 = patch.object(Path, "is_symlink", lambda path: False); patcher3.start()
        self.addCleanup(patcher1.stop); self.addCleanup(patcher2.stop); self.addCleanup(patcher3.stop)
        return receiver, panel, metadata, state

    def test_accepts_exact_recovered_state(self):
        receiver, panel, _, _ = self.make_state()
        result = finalizer.validate_recovered_state(receiver, panel,
                                                     mount_check=lambda _: True)
        self.assertEqual(result[2], receiver / "inbox")

    def test_finalize_creates_only_control_and_changes_panel(self):
        receiver, panel, metadata, state = self.make_state()
        control = receiver / "control"
        calls = []
        def mkdir(path, mode):
            calls.append(("mkdir", path, mode))
            metadata[str(path)] = info(0, 0, 0, mode, dev=7, ino=3)
            state["receiver"].append("control")
            state["control"] = []
        def chown(path, uid, gid, *, follow_symlinks):
            calls.append(("chown", path, uid, gid))
            metadata[str(path)].st_uid = uid
            metadata[str(path)].st_gid = gid
        def chmod(path, mode, *, follow_symlinks):
            calls.append(("chmod", path, mode))
            old = metadata[str(path)]
            old.st_mode = stat.S_IFDIR | mode
        def stat_path(path, *args, **kwargs):
            return metadata[str(path)]
        with (
            patch.object(finalizer.os, "getuid", return_value=0, create=True),
            patch.object(finalizer.os, "mkdir", side_effect=mkdir),
            patch.object(finalizer.os, "chown", side_effect=chown, create=True),
            patch.object(finalizer.os, "chmod", side_effect=chmod),
            patch.object(Path, "stat", stat_path),
        ):
            finalizer.finalize(receiver, panel, mount_check=lambda _: True)
        self.assertEqual(calls, [
            ("mkdir", control, 0o700),
            ("chown", control, 10002, 10002),
            ("chmod", control, 0o700),
            ("chown", panel, 10002, 10001),
            ("chmod", panel, 0o750),
        ])

    def test_invalid_state_fails_before_any_write(self):
        receiver, panel, _, _ = self.make_state(panel_names=("unexpected",))
        with (
            patch.object(finalizer.os, "getuid", return_value=0, create=True),
            patch.object(finalizer.os, "mkdir") as mkdir,
            patch.object(finalizer.os, "chown", create=True) as chown,
            patch.object(finalizer.os, "chmod") as chmod,
            self.assertRaises(finalizer.FinalizeBlocked),
        ):
            finalizer.finalize(receiver, panel, mount_check=lambda _: True)
        mkdir.assert_not_called()
        chown.assert_not_called()
        chmod.assert_not_called()

    def test_rejects_mounts_symlinks_extra_entries_files_and_wrong_metadata(self):
        cases = (
            {"receiver_names": ("inbox", "extra")},
            {"inbox_names": ("payload",)},
            {"panel_names": ("database",)},
            {"inbox_mode": 0o1730},
            {"inbox_uid": 0},
            {"inbox_gid": 0},
            {"inbox_kind": stat.S_IFLNK},
            {"control": True},
            {"panel_uid": 10002},
            {"panel_mode": 0o750},
        )
        for values in cases:
            with self.subTest(values=values):
                receiver, panel, _, _ = self.make_state(**values)
                with self.assertRaises(finalizer.FinalizeBlocked):
                    finalizer.validate_recovered_state(receiver, panel,
                                                        mount_check=lambda _: True)
        receiver, panel, _, _ = self.make_state()
        with self.assertRaises(finalizer.FinalizeBlocked):
            finalizer.validate_recovered_state(receiver, panel,
                                                mount_check=lambda _: False)


if __name__ == "__main__":
    unittest.main()
