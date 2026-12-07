"""Inicialização local de um banco de identidade novo em diretório aprovado."""
import argparse
import ctypes
from ctypes import wintypes
import getpass
import os
from pathlib import Path
import stat
import sys
import warnings

from integracao_bd_dominio.identity_store import IdentityStore, normalize_login


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's usual message echoes unknown arguments, which may be secrets.
        self.exit(2, "Argumentos inválidos. Consulte --help.\n")


def _console_safe():
    if (sys.stdin is not sys.__stdin__ or sys.stderr is not sys.__stderr__
            or not sys.stdin.isatty() or not sys.stderr.isatty()):
        return False
    if os.name != "nt":
        return os.name == "posix"
    try:
        api = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x00000800)
        api.GetStdHandle.argtypes = [wintypes.DWORD]
        api.GetStdHandle.restype = wintypes.HANDLE
        api.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        api.GetConsoleMode.restype = wintypes.BOOL
        for index in (-10, -12):
            handle = api.GetStdHandle(index & 0xffffffff)
            mode = wintypes.DWORD()
            if not handle or handle == ctypes.c_void_p(-1).value or not api.GetConsoleMode(handle, ctypes.byref(mode)):
                return False
        return True
    except (OSError, AttributeError):
        return False


def _validate_path(database, approved_directory):
    target, parent = Path(database), Path(approved_directory)
    if (not target.is_absolute() or not parent.is_absolute() or ".." in target.parts
            or ".." in parent.parts or target.parent != parent
            or not target.name or target.anchor.startswith("\\\\")):
        raise ValueError("Caminho inválido")
    if os.name == "nt" and (":" in target.name or target.name.endswith((".", " "))):
        raise ValueError("Nome de arquivo inválido")
    # lstat every existing ancestor without resolving links or junctions.
    for entry in (parent, *parent.parents):
        info = entry.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise ValueError("Diretório redirecionado ou inválido")
    if os.name == "posix":
        info = parent.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Diretório deve ser privado e pertencer ao executor")
    elif os.name != "nt":
        raise ValueError("Sistema não suportado")
    for candidate in (target, *(Path(str(target) + suffix) for suffix in ("-journal", "-wal", "-shm"))):
        if os.path.lexists(candidate):
            raise FileExistsError("Arquivo existente")
    return target


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--approved-directory", required=True)
    parser.add_argument("--login", required=True)
    parser.add_argument("--confirm-custody-reviewed", action="store_true", required=True,
                        help="confirma aprovação independente da custódia e dos direitos efetivos")
    args = parser.parse_args(argv)
    try:
        target = _validate_path(args.database, args.approved_directory)
        login = normalize_login(args.login)
        if not _console_safe():
            raise ValueError("Terminal seguro indisponível")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            first = getpass.getpass("Senha do administrador: ")
            second = getpass.getpass("Confirme a senha: ")
        if first != second or not first or len(first.encode("utf-8")) > 1024:
            raise ValueError("Confirmação de senha inválida")
        _validate_path(args.database, args.approved_directory)
        store = IdentityStore.initialize(target)
        store.bootstrap_admin(login, first)
    except (Exception, KeyboardInterrupt):
        # Preserve any partially created files and never echo exception messages.
        print("Provisionamento não concluído. Preserve o estado para análise.", file=sys.stderr)
        return 1
    print("Administrador inicial criado; nenhuma permissão de dados foi concedida.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
