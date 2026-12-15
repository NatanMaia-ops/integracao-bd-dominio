"""One-shot completion of the exact recovered, empty MVP-05B.15 layout."""

import os
import stat
from pathlib import Path


class FinalizeBlocked(RuntimeError):
    pass


def _directory(path, expected):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise FinalizeBlocked(f"Expected a real directory: {path}")
    actual = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
    if actual != expected:
        raise FinalizeBlocked(f"Unexpected ownership/mode at {path}")
    return info


def _require_absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise FinalizeBlocked(f"Path must be absent: {path}")


def validate_recovered_state(receiver, panel, *, mount_check=os.path.ismount):
    receiver, panel = Path(receiver), Path(panel)
    if not mount_check(receiver) or not mount_check(panel):
        raise FinalizeBlocked("Both expected volume mounts are required")
    _directory(receiver, (0, 0, 0o755))
    _directory(panel, (0, 0, 0o755))
    if {entry.name for entry in receiver.iterdir()} != {"inbox"}:
        raise FinalizeBlocked("Receiver must contain only inbox")
    inbox = receiver / "inbox"
    inbox_info = _directory(inbox, (10002, 10003, 0o3730))
    if next(inbox.iterdir(), None) is not None:
        raise FinalizeBlocked("Inbox must be empty")
    _require_absent(receiver / "control")
    if next(panel.iterdir(), None) is not None:
        raise FinalizeBlocked("Panel volume must be empty")
    return receiver, panel, inbox, inbox_info


def finalize(receiver="/receiver", panel="/panel", *, mount_check=os.path.ismount):
    if getattr(os, "getuid", lambda: None)() != 0:
        raise FinalizeBlocked("Finalization requires the isolated root helper")

    # Complete all precondition checks before the first filesystem mutation.
    receiver, panel, inbox, inbox_before = validate_recovered_state(
        receiver, panel, mount_check=mount_check
    )
    control = receiver / "control"

    # Deliberately no rollback: on any failure preserve the partial state.
    os.mkdir(control, 0o700)
    os.chown(control, 10002, 10002, follow_symlinks=False)
    os.chmod(control, 0o700, follow_symlinks=False)
    os.chown(panel, 10002, 10001, follow_symlinks=False)
    os.chmod(panel, 0o750, follow_symlinks=False)

    _directory(receiver, (0, 0, 0o755))
    _directory(inbox, (10002, 10003, 0o3730))
    _directory(control, (10002, 10002, 0o700))
    _directory(panel, (10002, 10001, 0o750))
    inbox_after = inbox.lstat()
    if (inbox_before.st_dev, inbox_before.st_ino, inbox_before.st_uid,
            inbox_before.st_gid, stat.S_IMODE(inbox_before.st_mode)) != (
            inbox_after.st_dev, inbox_after.st_ino, inbox_after.st_uid,
            inbox_after.st_gid, stat.S_IMODE(inbox_after.st_mode)):
        raise FinalizeBlocked("Recovered inbox identity or mode changed")
    if inbox_after.st_dev != control.stat().st_dev:
        raise FinalizeBlocked("Inbox and control are not on the same filesystem")
    if {entry.name for entry in receiver.iterdir()} != {"inbox", "control"}:
        raise FinalizeBlocked("Unexpected receiver entry after finalization")
    if any(inbox.iterdir()) or any(control.iterdir()) or any(panel.iterdir()):
        raise FinalizeBlocked("Unexpected data after finalization")
    print("PASS_LAYOUT_FINALIZED_HISTORY_AND_SQLITE_ABSENT", flush=True)


if __name__ == "__main__":
    finalize()
