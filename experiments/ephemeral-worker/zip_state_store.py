"""Experimental POSIX state storage for synthetic D215-08; not integrated."""

import contextlib
import os
import secrets
import stat

import zip_state


class StateError(Exception):
    pass


def _check(info, directory=False):
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (not expected or info.st_uid != os.getuid() or
            (not directory and info.st_nlink != 1) or stat.S_IMODE(info.st_mode) & 0o077):
        raise StateError('invalid state storage')


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        count = os.write(fd, view)
        if count <= 0:
            raise StateError('state write failed')
        view = view[count:]


def initialize_synthetic(root):
    """Initialize a caller-created, private empty synthetic directory once."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open(root, flags)
    try:
        _check(os.fstat(directory), directory=True)
        if os.listdir(directory):
            raise StateError('directory not empty')
        for name, data in (('state.lock', b''),
                           ('state.json', zip_state.encode({'version': 1, 'status': 'idle', 'run_id': None}))):
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=directory)
            try:
                _write_all(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
        os.fsync(directory)
    finally:
        os.close(directory)


class Store:
    def __init__(self, root):
        self.root = root
        self.directory = None
        self.lock = None

    def __enter__(self):
        import fcntl
        try:
            self.directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            _check(os.fstat(self.directory), directory=True)
            self.lock = os.open('state.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self.directory)
            _check(os.fstat(self.lock))
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self
        except (OSError, StateError) as exc:
            self.__exit__(None, None, None)
            raise StateError('state unavailable') from exc

    def __exit__(self, *args):
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None
        if self.directory is not None:
            os.close(self.directory)
            self.directory = None

    def read(self):
        try:
            fd = os.open('state.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self.directory)
            try:
                _check(os.fstat(fd))
                return zip_state.decode(os.read(fd, 1025))
            finally:
                os.close(fd)
        except (OSError, ValueError) as exc:
            raise StateError('state unavailable') from exc

    def _publish(self, state):
        name = '.state-' + secrets.token_hex(16)
        fd = None
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=self.directory)
            _write_all(fd, zip_state.encode(state))
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(name, 'state.json', src_dir_fd=self.directory, dst_dir_fd=self.directory)
            os.fsync(self.directory)
        except (OSError, ValueError) as exc:
            raise StateError('state publication failed') from exc
        finally:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(name, dir_fd=self.directory)
            except FileNotFoundError:
                pass

    def start(self, run_id):
        try:
            self._publish(zip_state.begin(self.read(), run_id))
        except ValueError as exc:
            raise StateError('state blocked') from exc

    def finish(self, run_id):
        try:
            self._publish(zip_state.finish(self.read(), run_id))
        except ValueError as exc:
            raise StateError('state blocked') from exc
