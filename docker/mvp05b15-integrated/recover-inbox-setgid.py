"""One-state repair for the known interrupted MVP-05B.15 layout attempt.

Run only after stopping all users of these two volumes. It never creates,
removes, chowns, or repairs any path; it only adds setgid to the exact inbox
state 10002:10003 mode 01730 after validating both volumes completely.
"""

import os
import stat
from pathlib import Path


class RecoveryBlocked(RuntimeError):
    pass


def _directory(path, expected):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise RecoveryBlocked(f"Expected a real directory: {path}")
    actual = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
    if actual != expected:
        raise RecoveryBlocked(f"Unexpected ownership/mode at {path}")
    return info


def validate_known_partial(receiver, panel, *, mount_check=os.path.ismount):
    receiver, panel = Path(receiver), Path(panel)
    if not mount_check(receiver) or not mount_check(panel):
        raise RecoveryBlocked("Both expected volume mounts are required")
    _directory(receiver, (0, 0, 0o755))
    _directory(panel, (0, 0, 0o755))
    receiver_names = {entry.name for entry in receiver.iterdir()}
    if receiver_names != {"inbox"}:
        raise RecoveryBlocked("Receiver must contain only inbox")
    inbox = receiver / "inbox"
    _directory(inbox, (10002, 10003, 0o1730))
    if next(inbox.iterdir(), None) is not None:
        raise RecoveryBlocked("Inbox must be empty")
    if (receiver / "control").exists() or (receiver / "control").is_symlink():
        raise RecoveryBlocked("Control must be absent")
    if next(panel.iterdir(), None) is not None:
        raise RecoveryBlocked("Panel volume must be empty")
    return inbox


def recover(receiver="/receiver", panel="/panel", *, mount_check=os.path.ismount):
    inbox = validate_known_partial(receiver, panel, mount_check=mount_check)
    # Caller runs as UID 10002, member of GID 10003, so it owns inbox and is a
    # member of its group. This preserves setgid without adding a capability.
    getuid = getattr(os, "getuid", lambda: None)
    getgroups = getattr(os, "getgroups", lambda: ())
    if getuid() != 10002 or 10003 not in getgroups():
        raise RecoveryBlocked("Recovery requires UID 10002 and supplementary GID 10003")
    os.chmod(inbox, 0o3730, follow_symlinks=False)
    _directory(inbox, (10002, 10003, 0o3730))
    if next(inbox.iterdir(), None) is not None:
        raise RecoveryBlocked("Inbox changed during recovery")
    print("PASS_RECOVERED_KNOWN_INBOX_SETGID_ONLY", flush=True)


if __name__ == "__main__":
    recover()
