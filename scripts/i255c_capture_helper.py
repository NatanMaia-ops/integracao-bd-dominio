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


MAINTENANCE_OWNER = (10002, 10002)
ALLOWED_DELEGATED_OWNERS = frozenset({MAINTENANCE_OWNER})
RESERVED_IDENTIFIER_PREFIXES = ('incidents-',)


def _validate_identifier(identifier):
    if (
        not isinstance(identifier, str)
        or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identifier)
        or identifier.startswith(RESERVED_IDENTIFIER_PREFIXES)
    ):
        raise ValueError('Invalid backup identifier')


def _parse_owner_spec(spec):
    if spec is None or spec == '':
        return None
    if isinstance(spec, tuple) and len(spec) == 2 and all(type(v) is int and v >= 0 for v in spec):
        owner = spec
    elif isinstance(spec, str) and re.fullmatch(r'[0-9]+:[0-9]+', spec):
        uid_text, gid_text = spec.split(':', 1)
        owner = (int(uid_text), int(gid_text))
    else:
        raise ValueError('Invalid allowed backup owner')
    if owner not in ALLOWED_DELEGATED_OWNERS:
        raise ValueError('Unauthorized delegated backup owner')
    return owner


def _validate_backup_dir_stat(info, *, euid, egid, allowed_owner=None):
    del egid
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('Invalid backup directory')
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Backup directory must be private')
    if euid == 0:
        allowed = {(0, 0)}
        if allowed_owner is not None:
            allowed.add(allowed_owner)
        if (info.st_uid, info.st_gid) not in allowed:
            raise ValueError('Backup directory owner not authorized')
    elif info.st_uid != euid:
        raise ValueError('Backup directory owner not authorized')


def _open_backup_dir(destination, *, allowed_owner=None):
    owner = _parse_owner_spec(allowed_owner)
    if os.name != 'posix':
        if destination.is_symlink() or not destination.is_dir():
            raise ValueError('Invalid backup directory')
        return None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        dir_fd = os.open(destination, flags)
    except OSError:
        raise ValueError('Invalid backup directory') from None
    try:
        info = os.fstat(dir_fd)
        _validate_backup_dir_stat(
            info, euid=os.geteuid(), egid=os.getegid(), allowed_owner=owner
        )
    except BaseException:
        os.close(dir_fd)
        raise
    return dir_fd


def _has_entry(dir_fd, name, fallback_parent):
    if dir_fd is not None:
        try:
            os.lstat(name, dir_fd=dir_fd)
            return True
        except FileNotFoundError:
            return False
    return os.path.lexists(fallback_parent / name)


def _validate_bundle_ownership(dir_fd, backup_id, *, euid):
    bundle_fd = None
    try:
        bundle_fd = os.open(
            backup_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd
        )
        bundle_info = os.fstat(bundle_fd)
    except OSError:
        raise ValueError('Invalid backup bundle') from None
    try:
        if stat.S_IMODE(bundle_info.st_mode) != 0o700 or bundle_info.st_uid != euid:
            raise ValueError('Bundle directory permissions or owner invalid')
        if euid == 0 and bundle_info.st_gid != 0:
            raise ValueError('Bundle directory group invalid')
        try:
            receiver_info = os.lstat('receiver', dir_fd=bundle_fd)
        except OSError:
            raise ValueError('Invalid backup bundle') from None
        if not stat.S_ISDIR(receiver_info.st_mode):
            raise ValueError('Invalid backup bundle')
        for required_rel in ('manifest.json', 'receiver/.ibd-backup-metadata.json'):
            try:
                entry_info = os.lstat(required_rel, dir_fd=bundle_fd)
            except OSError:
                raise ValueError('Invalid backup bundle') from None
            if not stat.S_ISREG(entry_info.st_mode) or entry_info.st_uid != euid:
                raise ValueError('Bundle metadata owner invalid')
    finally:
        os.close(bundle_fd)


def capture(source, destination, identifier, *, allowed_owner=None):
    source, destination = Path(source), Path(destination)
    _validate_identifier(identifier)
    dir_fd = _open_backup_dir(destination, allowed_owner=allowed_owner)
    try:
        if _has_entry(dir_fd, '.backup.lock', destination):
            raise RuntimeError('Maintenance lock is active on backup directory')
        final = destination / identifier
        if _has_entry(dir_fd, identifier, destination):
            raise FileExistsError('Backup already exists')
        stage_name = '.partial-' + uuid4().hex
        stage = destination / stage_name
        if dir_fd is not None:
            os.mkdir(stage_name, 0o700, dir_fd=dir_fd)
            stage_fd = os.open(
                stage_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd
            )
            try:
                if os.geteuid() == 0:
                    os.fchown(stage_fd, 0, 0)
                os.fchmod(stage_fd, 0o700)
                stage_identity = os.fstat(stage_fd)
            finally:
                os.close(stage_fd)
        else:
            stage.mkdir(mode=0o700)
            stage_identity = None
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
            if os.name == 'posix':
                os.chmod(metadata_path, 0o600)
            files = {}
            for path in stage.rglob('*'):
                if path.is_file():
                    with path.open('rb') as stream:
                        files[path.relative_to(stage).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
            manifest_path = stage / 'manifest.json'
            manifest_path.write_text(json.dumps({'version': 1, 'files': files}, sort_keys=True), encoding='utf-8')
            if os.name == 'posix':
                os.chmod(manifest_path, 0o600)
            validate_bundle(stage)
            if dir_fd is not None:
                if _has_entry(dir_fd, '.backup.lock', destination):
                    raise RuntimeError('Maintenance lock is active on backup directory')
                current_stage = os.lstat(stage_name, dir_fd=dir_fd)
                if (
                    not stat.S_ISDIR(current_stage.st_mode)
                    or (current_stage.st_dev, current_stage.st_ino)
                    != (stage_identity.st_dev, stage_identity.st_ino)
                    or current_stage.st_uid != os.geteuid()
                    or stat.S_IMODE(current_stage.st_mode) != 0o700
                ):
                    raise RuntimeError('Stage directory changed before publication')
                libc = ctypes.CDLL(None, use_errno=True)
                if libc.renameat2(dir_fd, os.fsencode(stage_name), dir_fd, os.fsencode(identifier), 1) != 0:
                    error = ctypes.get_errno()
                    raise OSError(error, os.strerror(error))
                os.fsync(dir_fd)
            else:
                os.rename(stage, final)
            return final
        except BaseException:
            # Partial directories are private and retained for inspection.
            raise
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def restore(backup, backup_id, destinations, *, allowed_owner=None):
    phase = 'manifest_validation'
    copy_started = False
    try:
        _validate_identifier(backup_id)
        backup_root = Path(backup)
        dir_fd = _open_backup_dir(backup_root, allowed_owner=allowed_owner)
        try:
            if dir_fd is not None:
                _validate_bundle_ownership(dir_fd, backup_id, euid=os.geteuid())
        finally:
            if dir_fd is not None:
                os.close(dir_fd)
        backup = backup_root / backup_id
        validate_bundle(backup)
        phase = 'component_verification'
        metadata = json.loads((backup / 'receiver' / '.ibd-backup-metadata.json').read_text(encoding='utf-8'))
        if set(destinations) != set(COMPONENTS):
            raise ValueError('Invalid inventory')
        for name in COMPONENTS:
            target = Path(destinations[name])
            if target.is_symlink() or not target.is_dir() or any(target.iterdir()):
                raise ValueError('Destination not empty')
        phase = 'file_copy'
        copy_started = True
        copied_count = 0
        fail_after = int(os.environ.get('IBD_RESTORE_FAIL_AFTER', '0'))
        for name in COMPONENTS:
            source = backup / name
            target = Path(destinations[name])
            for entry in sorted(source.rglob('*')):
                rel = entry.relative_to(source)
                relative = (Path(name) / rel).as_posix()
                if relative == 'receiver/.ibd-backup-metadata.json':
                    continue
                info = entry.lstat()
                out = target / rel
                if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    raise ValueError('Unsupported entry')
                if stat.S_ISDIR(info.st_mode):
                    out.mkdir()
                else:
                    shutil.copyfile(entry, out)
                copied_count += 1
                if fail_after and copied_count >= fail_after:
                    raise OSError('Injected restore failure')
        phase = 'ownership_and_mode'
        for relative, info in metadata.items():
            path = Path(destinations[relative.split('/')[0]])
            if '/' in relative:
                path = path.joinpath(*Path(relative).parts[1:])
            os.chown(path, info['uid'], info['gid'])
            os.chmod(path, info['mode'])
        phase = 'hash_verification'
        for relative, digest in json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))['files'].items():
            if relative == 'receiver/.ibd-backup-metadata.json':
                continue  # Bundle metadata was already validated and is not operational state.
            path = Path(destinations[relative.split('/')[0]]).joinpath(*Path(relative).parts[1:])
            with path.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                    raise ValueError('Hash mismatch')
        phase = 'sqlite_integrity'
        for relative in DATABASES:
            path = Path(destinations[relative.split('/')[0]]) / Path(relative).name
            with sqlite3.connect(path) as db:
                if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise ValueError('SQLite invalid')
        phase = 'completion'
        for name in COMPONENTS:
            Path(destinations[name], 'RESTORE_VALIDATED').write_text(backup_id, encoding='ascii')
        print('RESTORE_VALIDATED=' + backup_id, flush=True)
    except Exception:
        if copy_started:
            for name in COMPONENTS:
                target = Path(destinations[name])
                (target / 'RESTORE_VALIDATED').unlink(missing_ok=True)
                try:
                    (target / 'RESTORE_INCOMPLETE').write_text(phase, encoding='ascii')
                except OSError:
                    pass
        print('RESTORE_FAILED_PHASE=' + phase, file=__import__('sys').stderr, flush=True)
        raise


if __name__ == '__main__':
    import sys
    allowed_owner = os.environ.get('IBD_BACKUP_ALLOWED_OWNER') or None
    try:
        if len(sys.argv) > 1 and sys.argv[1] == 'restore':
            restore(
                '/backup',
                sys.argv[2],
                {name: '/restore/' + name for name in COMPONENTS},
                allowed_owner=allowed_owner,
            )
        else:
            print(
                'BACKUP_VALIDATED='
                + str(capture('/source', '/backup', sys.argv[1], allowed_owner=allowed_owner))
            )
    except Exception as error:
        if len(sys.argv) > 1 and sys.argv[1] == 'restore':
            print('RESTORE_ERROR=' + type(error).__name__, file=sys.stderr, flush=True)
            raise SystemExit(2) from None
        raise SystemExit('Capture failed; no completed bundle was published.') from None
