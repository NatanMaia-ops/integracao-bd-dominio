"""Linux helper for an offline, read-only volume capture; no Docker privileges."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from uuid import uuid4
from integracao_bd_dominio.coordinated_backup import COMPONENTS, DATABASES, validate_bundle


def capture(source, destination, identifier):
    source, destination = Path(source), Path(destination)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identifier):
        raise ValueError('Invalid backup identifier')
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError('Invalid backup directory')
    if os.name == 'posix' and (destination.stat().st_uid != os.geteuid() or stat.S_IMODE(destination.stat().st_mode) & 0o077):
        raise ValueError('Backup directory must be private')
    final = destination / identifier
    if os.path.lexists(final):
        raise FileExistsError('Backup already exists')
    stage = destination / ('.partial-' + uuid4().hex)
    stage.mkdir(mode=0o700)
    metadata = {}
    try:
        for component in COMPONENTS:
            root = source / component
            if root.is_symlink() or not root.is_dir():
                raise ValueError('Missing component')
            for path in [root, *sorted(root.rglob('*'))]:
                info = path.lstat()
                relative = Path(component) / path.relative_to(root)
                target = stage / relative
                if stat.S_ISDIR(info.st_mode):
                    target.mkdir(exist_ok=True)
                elif stat.S_ISREG(info.st_mode):
                    if info.st_nlink != 1:
                        raise ValueError('Unexpected hard link')
                    if relative.as_posix() in DATABASES:
                        with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(target) as dst:
                            src.backup(dst)
                    elif path.name.endswith(('-wal', '-shm', '-journal')) and (relative.as_posix().rsplit('-', 1)[0] in DATABASES):
                        continue
                    else:
                        shutil.copyfile(path, target)
                else:
                    raise ValueError('Unexpected file type')
                metadata[relative.as_posix()] = {'uid': info.st_uid, 'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode), 'directory': stat.S_ISDIR(info.st_mode)}
        if os.name == 'posix':
            for name, entry in reversed(list(metadata.items())):
                path = stage / name
                os.chown(path, entry['uid'], entry['gid'])
                os.chmod(path, entry['mode'])
        metadata_path = stage / 'receiver' / '.ibd-backup-metadata.json'
        if metadata_path.exists():
            raise ValueError('Reserved name exists')
        metadata_path.write_text(json.dumps(metadata, sort_keys=True), encoding='utf-8')
        files = {}
        for path in stage.rglob('*'):
            if path.is_file():
                with path.open('rb') as stream:
                    files[path.relative_to(stage).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
        (stage / 'manifest.json').write_text(json.dumps({'version': 1, 'files': files}, sort_keys=True), encoding='utf-8')
        validate_bundle(stage)
        if os.name == 'nt':
            os.rename(stage, final)
        else:
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(final), 1) != 0:
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error))
        return final
    except BaseException:
        # Partial directories are private and retained for inspection.
        raise


def restore(backup, backup_id, destinations):
    phase='manifest_validation'
    copy_started=False
    try:
        backup=Path(backup)/backup_id
        validate_bundle(backup)
        phase='component_verification'
        metadata=json.loads((backup/'receiver'/'.ibd-backup-metadata.json').read_text(encoding='utf-8'))
        if set(destinations)!=set(COMPONENTS): raise ValueError('Invalid inventory')
        for name in COMPONENTS:
            target=Path(destinations[name])
            if target.is_symlink() or not target.is_dir() or any(target.iterdir()): raise ValueError('Destination not empty')
        phase='file_copy'
        copy_started=True
        copied_count=0
        fail_after=int(os.environ.get('IBD_RESTORE_FAIL_AFTER','0'))
        for name in COMPONENTS:
            source=backup/name; target=Path(destinations[name])
            for entry in sorted(source.rglob('*')):
                rel=entry.relative_to(source); relative=(Path(name)/rel).as_posix()
                if relative=='receiver/.ibd-backup-metadata.json':
                    continue
                info=entry.lstat(); out=target/rel
                if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)): raise ValueError('Unsupported entry')
                if stat.S_ISDIR(info.st_mode): out.mkdir()
                else: shutil.copyfile(entry,out)
                copied_count+=1
                if fail_after and copied_count>=fail_after: raise OSError('Injected restore failure')
        phase='ownership_and_mode'
        for relative,info in metadata.items():
            path=Path(destinations[relative.split('/')[0]])
            if '/' in relative: path=path.joinpath(*Path(relative).parts[1:])
            os.chown(path,info['uid'],info['gid']); os.chmod(path,info['mode'])
        phase='hash_verification'
        for relative,digest in json.loads((backup/'manifest.json').read_text(encoding='utf-8'))['files'].items():
            if relative == 'receiver/.ibd-backup-metadata.json':
                continue  # Bundle metadata was already validated and is not operational state.
            path=Path(destinations[relative.split('/')[0]]).joinpath(*Path(relative).parts[1:])
            with path.open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=digest: raise ValueError('Hash mismatch')
        phase='sqlite_integrity'
        for relative in DATABASES:
            path=Path(destinations[relative.split('/')[0]])/Path(relative).name
            with sqlite3.connect(path) as db:
                if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]: raise ValueError('SQLite invalid')
        phase='completion'
        for name in COMPONENTS:
            Path(destinations[name],'RESTORE_VALIDATED').write_text(backup_id,encoding='ascii')
        print('RESTORE_VALIDATED='+backup_id,flush=True)
    except Exception:
        if copy_started:
            for name in COMPONENTS:
                target=Path(destinations[name])
                (target/'RESTORE_VALIDATED').unlink(missing_ok=True)
                try: (target/'RESTORE_INCOMPLETE').write_text(phase,encoding='ascii')
                except OSError: pass
        print('RESTORE_FAILED_PHASE='+phase,file=__import__('sys').stderr,flush=True)
        raise


if __name__ == '__main__':
    import sys
    try:
        if len(sys.argv) > 1 and sys.argv[1] == 'restore':
            restore('/backup', sys.argv[2], {name:'/restore/'+name for name in COMPONENTS})
        else:
            print('BACKUP_VALIDATED=' + str(capture('/source', '/backup', sys.argv[1])))
    except Exception as error:
        if len(sys.argv)>1 and sys.argv[1]=='restore':
            print('RESTORE_ERROR='+type(error).__name__,file=sys.stderr,flush=True)
            raise SystemExit(2) from None
        raise SystemExit('Capture failed; no completed bundle was published.') from None


