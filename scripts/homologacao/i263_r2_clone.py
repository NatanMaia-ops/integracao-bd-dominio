"""Clone only dedicated synthetic volumes, with source mounts read-only."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys

COMPONENTS = ("panel", "identity", "ingestion", "inbox", "receipts", "machine-secret")

def inventory(root):
    result = {}
    for p in [root, *sorted(root.rglob("*"))]:
        s = p.lstat()
        if p.is_symlink() or not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
            raise ValueError("NONREGULAR_ENTRY")
        if stat.S_ISREG(s.st_mode) and s.st_nlink != 1:
            raise ValueError("HARDLINK_REFUSED")
        digest = None
        if p.is_file():
            with p.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
        result[p.relative_to(root).as_posix()] = (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode),digest)
    return result

def clone(source, dest, entries):
    if not source.is_mount() or not dest.is_mount() or any(dest.iterdir()):
        raise ValueError("DESTINATION_NOT_EMPTY")
    for name, (uid,gid,mode,digest) in entries.items():
        a,b = source/name,dest/name
        if digest is None:
            if name != ".":
                b.mkdir(mode=0o700)
        else:
            with a.open("rb") as f,b.open("xb") as g:
                shutil.copyfileobj(f,g)
        os.chown(b,uid,gid)
        os.chmod(b,mode)
    if inventory(dest) != entries or inventory(source) != entries:
        raise ValueError("CLONE_MISMATCH")

def main():
    before = {}
    for n in COMPONENTS:
        root = Path("/source")/n
        if not root.is_mount():
            raise ValueError("SOURCE_MOUNT_REQUIRED")
        before[n] = inventory(root)
    if sys.argv[1] == "copy":
        for n in COMPONENTS:
            clone(Path("/source")/n, Path("/dest")/n, before[n])
    elif sys.argv[1] != "inspect":
        raise ValueError("MODE")
    print(json.dumps({n:hashlib.sha256(json.dumps(v,sort_keys=True).encode()).hexdigest()
                      for n,v in before.items()},sort_keys=True))

if __name__=="__main__":
    main()
