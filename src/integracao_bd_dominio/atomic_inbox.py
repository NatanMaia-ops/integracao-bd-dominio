"""Publicação experimental em diretório sintético; não conectada ao receptor."""
import os
import ctypes
import shutil
import stat
import tempfile
import re
from pathlib import Path
from uuid import uuid4

from integracao_bd_dominio.sftp_payload import ValidatedPayload, validate_payload


def _write(path, content):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(content)
        if os.name != 'nt':
            os.fchmod(stream.fileno(), 0o640)
        stream.flush()
        os.fsync(stream.fileno())


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish_no_replace(source, target):
    if os.name == 'nt':
        os.rename(source, target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        rename = libc.renameat2
    except AttributeError:
        raise RuntimeError('renameat2 indisponível') from None
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def publish(inbox, payload, *, allow_v3=False, attempt=None):
    """Publica uma tentativa completa em uma inbox previamente provisionada.

    O chamador é responsável pela custódia e pelas ACLs da inbox. A rotina não
    implementa reconciliação, replay ou integração operacional com o receptor.
    """
    directory = Path(inbox)
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise ValueError('Inbox inválida')
    if type(payload) is not ValidatedPayload:
        raise ValueError('Carga inválida')
    payload = validate_payload(payload.snapshot, payload.manifest, payload.snapshot_id, allow_v3=allow_v3)
    if os.name != 'nt':
        info = directory.stat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) not in (0o3770, 0o3730)
                or info.st_uid == os.getuid() or info.st_gid not in (os.getegid(), *os.getgroups())):
            raise ValueError('Permissões da inbox inválidas')
    if attempt is None:
        attempt = 'attempt-' + uuid4().hex
    if type(attempt) is not str or not re.fullmatch(r'attempt-[0-9a-f]{32}', attempt):
        raise ValueError('Tentativa inválida')
    temporary = Path(tempfile.mkdtemp(prefix='.incoming-', dir=directory))
    destination = directory / attempt
    try:
        filename = payload.snapshot_id + '.snapshot.json'
        _write(temporary / filename, payload.snapshot)
        _write(temporary / (filename + '.manifest.json'), payload.manifest)
        _write(temporary / 'ready', payload.manifest)
        if os.name != 'nt':
            os.chmod(temporary, 0o750)
            _fsync_dir(temporary)
        _publish_no_replace(temporary, destination)
        if os.name != 'nt':
            _fsync_dir(directory)
        return destination
    finally:
        if temporary.is_dir() and not temporary.is_symlink():
            shutil.rmtree(temporary)
