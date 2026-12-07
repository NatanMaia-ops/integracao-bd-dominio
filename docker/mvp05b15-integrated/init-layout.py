"""Future, explicitly authorized initialization of EMPTY lab volumes only.

No history markers or panel database are fabricated. Partial state is preserved.
Run as root ONLY in the init-layout service, never as part of the importer.
"""

import os
import stat
from pathlib import Path


def directory(path, uid, gid, mode):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise RuntimeError(f"Not a real directory: {path}")
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode):
        raise RuntimeError(f"Unexpected ownership/mode: {path}")
    return info


def main():
    if os.getuid() != 0:
        raise RuntimeError("Initialization requires the separate root helper")
    receiver, panel = Path("/receiver"), Path("/panel")
    # Inspect BOTH volumes completely before the first modification.
    for root in (receiver, panel):
        if not os.path.ismount(root):
            raise RuntimeError(f"Expected a volume mount: {root}")
        directory(root, 0, 0, 0o755)
        if any(root.iterdir()):
            raise RuntimeError(f"Nonempty volume; preserve and reconcile: {root}")
    inbox, control = receiver / "inbox", receiver / "control"
    # chown may clear setgid; CAP_FSETID on this one-shot helper is required
    # for the following chmod to preserve inbox mode 03730.
    for path, uid, gid, mode in (
        (inbox, 10002, 10003, 0o3730),
        (control, 10002, 10002, 0o700),
    ):
        path.mkdir(mode=0o700)
        os.chown(path, uid, gid, follow_symlinks=False)
        os.chmod(path, mode, follow_symlinks=False)
        directory(path, uid, gid, mode)
    os.chown(panel, 10002, 10001, follow_symlinks=False)
    os.chmod(panel, 0o750, follow_symlinks=False)
    directory(panel, 10002, 10001, 0o750)
    if inbox.stat().st_dev != control.stat().st_dev:
        raise RuntimeError("Inbox/control must share one filesystem")
    if set(p.name for p in receiver.iterdir()) != {"inbox", "control"}:
        raise RuntimeError("Unexpected receiver entry")
    if any(inbox.iterdir()) or any(control.iterdir()) or any(panel.iterdir()):
        raise RuntimeError("Unexpected data after layout initialization")
    print("PASS_LAYOUT_ONLY_HISTORY_AND_SQLITE_NOT_INITIALIZED", flush=True)


if __name__ == "__main__":
    main()
