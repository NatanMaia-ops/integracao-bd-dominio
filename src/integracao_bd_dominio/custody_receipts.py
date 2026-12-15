"""Comprovantes POSIX de custódia; diretório deve ser provisionado separadamente."""
import json
import os
import re
import stat
from pathlib import Path
from uuid import uuid4


def _directory(path, owner, *, writer):
    if os.name != 'posix' or type(owner) is not int or owner <= 0:
        raise ValueError('Custódia de comprovantes indisponível')
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Diretório inválido')
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if (info.st_uid != owner or stat.S_IMODE(info.st_mode) != 0o2750
            or (writer and os.getuid() != owner)
            or (not writer and (os.getuid() == owner or info.st_gid not in (os.getegid(), *os.getgroups())))):
        os.close(fd)
        raise ValueError('Permissões de comprovantes inválidas')
    return fd


def _record(attempt, snapshot_id, snapshot_hash, manifest_hash):
    from uuid import UUID
    if (type(attempt) is not str or not re.fullmatch(r'attempt-[0-9a-f]{32}', attempt)
            or type(snapshot_id) is not str or str(UUID(snapshot_id)) != snapshot_id
            or any(type(x) is not str or not re.fullmatch(r'[0-9a-f]{64}', x) for x in (snapshot_hash, manifest_hash))):
        raise ValueError('Comprovante inválido')
    return {'version': 1, 'attempt': attempt, 'snapshot_id': snapshot_id,
            'snapshot_sha256': snapshot_hash, 'manifest_sha256': manifest_hash}


def _read(fd, name, owner):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        info = os.fstat(handle)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_gid != os.fstat(fd).st_gid or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o640 or info.st_size > 2048):
            raise ValueError('Comprovante inválido')
        data = os.read(handle, 2049)
        if len(data) != info.st_size:
            raise ValueError('Comprovante inválido')
        return data
    finally:
        os.close(handle)


def publish(path, attempt, snapshot_id, snapshot_hash, manifest_hash):
    owner = os.getuid()
    record = _record(attempt, snapshot_id, snapshot_hash, manifest_hash)
    data = (json.dumps(record, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
    directory = _directory(path, owner, writer=True)
    temporary = '.receipt-' + uuid4().hex
    final = attempt + '.json'
    try:
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            os.fchmod(handle, 0o640)
            with os.fdopen(handle, 'wb', closefd=False) as stream:
                stream.write(data); stream.flush(); os.fsync(handle)
        finally:
            os.close(handle)
        try:
            os.link(temporary, final, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            if _read(directory, final, owner) != data:
                raise ValueError('Comprovante divergente') from None
        os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
        os.close(directory)


def verify(path, owner, attempt, snapshot_id, snapshot_hash, manifest_hash):
    expected = _record(attempt, snapshot_id, snapshot_hash, manifest_hash)
    directory = _directory(path, owner, writer=False)
    try:
        raw = _read(directory, attempt + '.json', owner)
        return raw == (json.dumps(expected, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
    finally:
        os.close(directory)
