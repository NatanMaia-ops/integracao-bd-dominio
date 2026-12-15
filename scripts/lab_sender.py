"""Executor sintético para uma rede de laboratório isolada, sem ODBC."""

import argparse
import ctypes
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
from pathlib import Path, PureWindowsPath
from uuid import UUID, uuid4

from integracao_bd_dominio.limits import data_limits
from integracao_bd_dominio.snapshots import (
    VERSION,
    validate_snapshot,
)
from integracao_bd_dominio.sync import (
    SFTPTransport,
    _local_pair,
    _sender_status,
    _status,
    run_daily_sender,
)

# Endpoints literais allowlisted; não resolve nomes nem altera o destino.
LAB_DESTINATIONS = {
    "192.168.253.20": (2222, "ibd-sftp-lab", "/inbox"),
    "127.0.0.1": (2222, "ibd-sftp-lab", "/inbox"),
}
_PROJECT = Path(__file__).resolve().parents[1]
_REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT
_WINDOWS_SERVICING_SIDS = {
    "S-1-5-18",  # SYSTEM
    "S-1-5-32-544",  # Administradores
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
}
# Direitos que permitem modificar conteúdo, substituir entradas ou assumir controle.
_MUTATING_ACCESS = 0x530D0156
_OPENSSH_COMPONENT = re.compile(
    r"(?:amd64|arm64)_openssh-client-components(?:-onecore)?_31bf3856ad364e35_"
    r"(?:[0-9]+\.){3}[0-9]+_none_[0-9a-f]{16}",
    re.IGNORECASE,
)


def _win_api(name, result, *arguments):
    return _system_api("kernel32", name, result, *arguments)


def _system_api(library, name, result, *arguments):
    function = getattr(ctypes.WinDLL(library, use_last_error=True, winmode=0x800), name)
    function.argtypes = arguments
    function.restype = result
    return function


def _windows_fixed_volume(drive):
    device = ctypes.create_unicode_buffer(32768)
    query = _win_api(
        "QueryDosDeviceW",
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
    )
    # Consulte o mapeamento antes de qualquer operação sobre o volume.
    if not query(drive, device, len(device)) or not re.fullmatch(
        r"\\Device\\HarddiskVolume[0-9]+", device.value, re.IGNORECASE
    ):
        return False
    drive_type = _win_api("GetDriveTypeW", wintypes.UINT, wintypes.LPCWSTR)
    return drive_type(drive + "\\") == 3  # DRIVE_FIXED


def _windows_attributes(path):
    attributes = _win_api("GetFileAttributesW", wintypes.DWORD, wintypes.LPCWSTR)(
        str(path)
    )
    if attributes == 0xFFFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())
    return attributes


def _windows_local_path(value):
    raw = str(value).replace("/", "\\")
    path = PureWindowsPath(raw)
    if (
        not re.fullmatch(r"[A-Za-z]:", path.drive)
        or not path.is_absolute()
        or any(
            part.endswith((" ", "."))
            or ":" in part
            or PureWindowsPath(part).is_reserved()
            for part in raw[3:].split("\\")
        )
    ):
        raise ValueError("Caminho local absoluto do Windows obrigatório")
    if not _windows_fixed_volume(path.drive):
        raise ValueError("Volume fixo local não comprovado")
    for ancestor in (*reversed(path.parents), path):
        if _windows_attributes(ancestor) & _REPARSE:
            raise ValueError("Redirecionamento no caminho local")
    return Path(path)


def _check_entry(path, *, directory=False):
    if os.name == "nt" and _windows_attributes(path) & _REPARSE:
        raise ValueError("Entrada do laboratório redirecionada")
    info = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected_type(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or (not directory and info.st_nlink != 1)
    ):
        raise ValueError("Entrada do laboratório inválida")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Entrada do laboratório requer acesso privado")
    return info


def _lab_paths(root):
    root = _windows_local_path(root) if os.name == "nt" else Path(root)
    if not root.is_absolute():
        raise ValueError("Informe um diretório absoluto de laboratório")
    _check_entry(root, directory=True)
    resolved = root.resolve(strict=True)
    if os.name == "nt" and resolved != root:
        raise ValueError("Alias de caminho do Windows não permitido")
    root = resolved
    if root == _PROJECT or root.is_relative_to(_PROJECT):
        raise ValueError("Diretório de laboratório deve ficar fora do repositório")
    if any(character in str(root) for character in '"\r\n%$`*?[]'):
        raise ValueError("Caminho de laboratório incompatível com OpenSSH")
    for name in ("out", "ssh", "evidence"):
        _check_entry(root / name, directory=True)
    return root


def _windows_system_directory():
    system = _win_api(
        "GetSystemDirectoryW", wintypes.UINT, wintypes.LPWSTR, wintypes.UINT
    )
    path = ctypes.create_unicode_buffer(32768)
    if ctypes.sizeof(ctypes.c_void_p) != 8 or not 0 < system(path, len(path)) < len(
        path
    ):
        raise ValueError("Diretório nativo do Windows não comprovado")
    return Path(path.value)


def _require_windows_acl(reviewed):
    if os.name == "nt" and not reviewed:
        raise ValueError("Revisão das ACLs do laboratório obrigatória")


def _windows_acl(path):
    """Retorna proprietário e ACEs efetivas para o próprio objeto."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True, winmode=0x800)
    pointer = ctypes.c_void_p
    out = ctypes.POINTER(pointer)
    security = advapi.GetNamedSecurityInfoW
    security.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        out,
        out,
        out,
        out,
        out,
    )
    security.restype = wintypes.DWORD
    get_ace = advapi.GetAce
    get_ace.argtypes = (pointer, wintypes.DWORD, out)
    get_ace.restype = wintypes.BOOL
    convert_sid = advapi.ConvertSidToStringSidW
    convert_sid.argtypes = (pointer, out)
    convert_sid.restype = wintypes.BOOL
    local_free = _win_api("LocalFree", wintypes.HLOCAL, wintypes.HLOCAL)

    def sid_text(sid):
        converted = pointer()
        if not convert_sid(sid, ctypes.byref(converted)):
            raise ValueError("SID do OpenSSH não comprovado")
        try:
            return ctypes.wstring_at(converted)
        finally:
            local_free(converted)

    owner, dacl, descriptor = pointer(), pointer(), pointer()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION.
    error = security(
        str(path),
        1,
        5,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    try:
        if error or not owner.value or not dacl.value:
            raise ValueError("ACL do OpenSSH não comprovada")
        # ACL: revisão/reservado, tamanho, quantidade de ACEs, reservado.
        count = (ctypes.c_ushort * 4).from_address(dacl.value)[2]
        grants = []
        for index in range(count):
            ace = pointer()
            if not get_ace(dacl, index, ctypes.byref(ace)):
                raise ValueError("ACE do OpenSSH não comprovada")
            kind, flags = (ctypes.c_ubyte * 2).from_address(ace.value)
            if flags & 0x08 or kind == 1:  # INHERIT_ONLY_ACE ou ACCESS_DENIED_ACE
                continue
            if kind != 0 or ctypes.c_ushort.from_address(ace.value + 2).value < 16:
                raise ValueError("Tipo de ACE do OpenSSH não reconhecido")
            mask = wintypes.DWORD.from_address(ace.value + 4).value
            grants.append((sid_text(ace.value + 8), mask))
        return sid_text(owner), grants
    finally:
        if descriptor.value:
            local_free(descriptor)


def _verify_windows_system_acl(path):
    owner, grants = _windows_acl(path)
    if owner not in _WINDOWS_SERVICING_SIDS:
        raise ValueError("Proprietário do OpenSSH não confiável")
    # Na raiz do volume, criar outro diretório não permite substituir um já existente.
    forbidden = (
        _MUTATING_ACCESS & ~0x04 if path == Path(path.anchor) else _MUTATING_ACCESS
    )
    if any(
        mask & forbidden and sid not in _WINDOWS_SERVICING_SIDS for sid, mask in grants
    ):
        raise ValueError(
            "ACL do OpenSSH permite alteração por identidade não confiável"
        )


def _windows_hard_links(path):
    args = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR)
    first = _win_api("FindFirstFileNameW", wintypes.HANDLE, wintypes.LPCWSTR, *args)
    next_name = _win_api("FindNextFileNameW", wintypes.BOOL, wintypes.HANDLE, *args[1:])
    close = _win_api("FindClose", wintypes.BOOL, wintypes.HANDLE)
    buffer = ctypes.create_unicode_buffer(32768)
    length = wintypes.DWORD(len(buffer))
    handle = first(str(path), 0, ctypes.byref(length), buffer)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        while True:
            link = PureWindowsPath(buffer.value)
            if link.anchor != "\\":
                raise ValueError("Nome de hard link do OpenSSH inválido")
            yield path.drive + str(link)
            length.value = len(buffer)
            if not next_name(handle, ctypes.byref(length), buffer):
                error = ctypes.get_last_error()
                if error != 38:  # ERROR_HANDLE_EOF
                    raise ctypes.WinError(error)
                break
    finally:
        close(handle)


def _canonical_windows_system_path(path):
    checked = _windows_local_path(path)
    if checked != path or checked.resolve(strict=True) != path:
        raise ValueError("OpenSSH fora do caminho canônico do Windows")
    return checked


def _verify_windows_catalog(path, stream):
    """Comprova procedência via catálogo registrado, sem recuperação de URLs."""
    import msvcrt

    pointer = ctypes.c_void_p
    byte_pointer = ctypes.POINTER(ctypes.c_ubyte)
    handle_out = ctypes.POINTER(wintypes.HANDLE)

    def catalog_api(name, result, *arguments):
        return _system_api("wintrust", name, result, *arguments)

    class CatalogPath(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("path", wintypes.WCHAR * 260)]

    class CatalogMember(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("version", wintypes.DWORD),
            ("catalog", wintypes.LPCWSTR),
            ("tag", wintypes.LPCWSTR),
            ("member", wintypes.LPCWSTR),
            ("file", wintypes.HANDLE),
            ("digest", byte_pointer),
            ("digest_size", wintypes.DWORD),
            ("context", pointer),
            ("admin", wintypes.HANDLE),
        ]

    class TrustRequest(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("policy", pointer),
            ("sip", pointer),
            ("ui", wintypes.DWORD),
            ("revocation", wintypes.DWORD),
            ("choice", wintypes.DWORD),
            ("member", ctypes.POINTER(CatalogMember)),
            ("action", wintypes.DWORD),
            ("state", wintypes.HANDLE),
            ("url", wintypes.LPCWSTR),
            ("flags", wintypes.DWORD),
            ("ui_context", wintypes.DWORD),
            ("signature_settings", pointer),
        ]

    acquire = catalog_api(
        "CryptCATAdminAcquireContext2",
        wintypes.BOOL,
        handle_out,
        pointer,
        wintypes.LPCWSTR,
        pointer,
        wintypes.DWORD,
    )
    hash_file = catalog_api(
        "CryptCATAdminCalcHashFromFileHandle2",
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
        byte_pointer,
        wintypes.DWORD,
    )
    enumerate_catalog = catalog_api(
        "CryptCATAdminEnumCatalogFromHash",
        wintypes.HANDLE,
        wintypes.HANDLE,
        byte_pointer,
        wintypes.DWORD,
        wintypes.DWORD,
        handle_out,
    )
    catalog_info = catalog_api(
        "CryptCATCatalogInfoFromContext",
        wintypes.BOOL,
        wintypes.HANDLE,
        ctypes.POINTER(CatalogPath),
        wintypes.DWORD,
    )
    release = catalog_api(
        "CryptCATAdminReleaseContext", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD
    )
    release_catalog = catalog_api(
        "CryptCATAdminReleaseCatalogContext",
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.DWORD,
    )
    verify = catalog_api(
        "WinVerifyTrust",
        wintypes.LONG,
        wintypes.HWND,
        pointer,
        ctypes.POINTER(TrustRequest),
    )

    admin = wintypes.HANDLE()
    if not acquire(ctypes.byref(admin), None, "SHA256", None, 0):
        raise ValueError("Contexto de catálogo do OpenSSH indisponível")
    try:
        stream.seek(0)
        native = msvcrt.get_osfhandle(stream.fileno())
        digest = (ctypes.c_ubyte * 32)()
        size = wintypes.DWORD(len(digest))
        if not hash_file(
            admin, native, ctypes.byref(size), digest, 0
        ) or size.value != len(digest):
            raise ValueError("Identidade de catálogo do OpenSSH indisponível")
        catalog = enumerate_catalog(admin, digest, size, 0, None)
        if not catalog:
            raise ValueError("Catálogo registrado do OpenSSH não encontrado")
        try:
            location = CatalogPath(size=ctypes.sizeof(CatalogPath))
            if not catalog_info(catalog, ctypes.byref(location), 0):
                raise ValueError("Catálogo registrado do OpenSSH não identificado")
            member = CatalogMember(
                size=ctypes.sizeof(CatalogMember),
                catalog=location.path,
                tag=bytes(digest).hex().upper(),
                member=str(path),
                file=native,
                digest=digest,
                digest_size=size,
                admin=admin,
            )
            # WTD_UI_NONE, WTD_CHOICE_CATALOG, CACHE_ONLY_URL_RETRIEVAL e REVOCATION_CHECK_NONE.
            request = TrustRequest(
                size=ctypes.sizeof(TrustRequest),
                ui=2,
                choice=2,
                member=ctypes.pointer(member),
                flags=0x1010,
            )
            action = ctypes.create_string_buffer(
                UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le
            )
            if (
                verify(wintypes.HWND(-1), ctypes.byref(action), ctypes.byref(request))
                != 0
            ):
                raise ValueError("Catálogo do OpenSSH não validado offline")
        finally:
            release_catalog(admin, catalog, 0)
    finally:
        release(admin, 0)


def _verify_windows_binary(path, windows_directory, expected):
    primary = _canonical_windows_system_path(path)
    info = primary.lstat()
    identity = (info.st_dev, info.st_ino)
    if (
        not stat.S_ISREG(info.st_mode)
        or not info.st_ino
        or getattr(info, "st_file_attributes", 0) & _REPARSE
    ):
        raise ValueError("Identidade do binário OpenSSH não comprovada")
    links = set()
    for name in _windows_hard_links(primary):
        link = Path(name)
        if link != primary and (
            link.parent.parent != windows_directory / "WinSxS"
            or link.name.casefold() != primary.name.casefold()
            or not _OPENSSH_COMPONENT.fullmatch(link.parent.name)
        ):
            raise ValueError("Hard link do OpenSSH fora do componente oficial")
        _canonical_windows_system_path(link)
        target = link.lstat()
        if (
            (target.st_dev, target.st_ino) != identity
            or not stat.S_ISREG(target.st_mode)
            or getattr(target, "st_file_attributes", 0) & _REPARSE
        ):
            raise ValueError("Identidade do hard link do OpenSSH divergente")
        links.add(link)
    if primary not in links or len(links) != info.st_nlink:
        raise ValueError("Inventário de hard links do OpenSSH inconclusivo")
    for location in {item for link in links for item in (*link.parents, link)}:
        _verify_windows_system_acl(location)

    with primary.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if (before.st_dev, before.st_ino, before.st_nlink) != (*identity, len(links)):
            raise ValueError("Binário OpenSSH substituído durante a verificação")
        if file_digest(stream, "sha256").hexdigest() != expected.lower():
            raise ValueError("Binário OpenSSH diverge da versão aprovada")
        _verify_windows_catalog(primary, stream)
        after = os.fstat(stream.fileno())
        if (after.st_nlink, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            before.st_nlink,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ):
            raise ValueError("Binário OpenSSH alterado durante a verificação")


def _windows_openssh_client(ssh_sha256, sftp_sha256):
    if any(
        not re.fullmatch(r"[0-9a-fA-F]{64}", digest or "")
        for digest in (ssh_sha256, sftp_sha256)
    ):
        raise ValueError("Hashes aprovados do OpenSSH são obrigatórios no Windows")
    system = _windows_system_directory()
    if system.name.casefold() != "system32":
        raise ValueError("Diretório nativo do OpenSSH inválido")
    directory = system / "OpenSSH"
    _verify_windows_binary(directory / "ssh.exe", system.parent, ssh_sha256)
    _verify_windows_binary(directory / "sftp.exe", system.parent, sftp_sha256)
    return str(directory / "sftp.exe")


def _openssh_client(ssh_sha256=None, sftp_sha256=None):
    if os.name == "nt":
        return _windows_openssh_client(ssh_sha256, sftp_sha256)
    client = Path("/usr/bin/sftp")
    if not client.is_file() or not client.with_name("ssh").is_file():
        raise ValueError("Instalação OpenSSH de laboratório indisponível")
    return str(client)


@contextmanager
def _protect_upload(path):
    if os.name != "nt":
        yield
        return
    create = _win_api(
        "CreateFileW",
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    close = _win_api("CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    invalid_handle = ctypes.c_void_p(-1).value
    # Diretório aberto sem FILE_SHARE_DELETE, impedindo a troca da pasta preparada.
    directory = create(str(path.parent), 0x80, 3, None, 3, 0x02200000, None)
    if directory == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
        handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
        if handle == invalid_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            close(handle)
    finally:
        close(directory)


def _synthetic_snapshot(cycle, *, now=None, snapshot_id=None):
    company = {"A": 91001, "B": 91002}[cycle]
    now = now if now is not None else datetime.now(UTC)
    today = now.date()
    identity = {"codi_emp": company, "i_empregados": 1}
    return validate_snapshot(
        {
            "snapshot_id": snapshot_id if snapshot_id is not None else str(uuid4()),
            "version": VERSION,
            "generated_at": now.isoformat(),
            "companies": [
                {"codi_emp": company, "nome_emp": f"EMPRESA FICTICIA {cycle}"}
            ],
            "employees": [
                {
                    **identity,
                    "i_filiais": 1,
                    "nome": f"PESSOA FICTICIA {cycle}",
                    "situacao_funcional": "ativo" if cycle == "A" else "afastado",
                }
            ],
            "vacations": [
                {
                    **identity,
                    "i_ferias_aquisitivos": 1,
                    "data_inicio": (today - timedelta(days=365)).isoformat(),
                    "data_fim": (today - timedelta(days=1)).isoformat(),
                    "limite_para_gozo": (today + timedelta(days=20)).isoformat(),
                }
            ],
            "certificates": [
                {
                    **identity,
                    "i_atestado_ocupacional": 1,
                    "data": (today - timedelta(days=30)).isoformat(),
                    "tipo": "SINTETICO",
                    "data_vencimento": (
                        today + timedelta(days=7 if cycle == "A" else -1)
                    ).isoformat(),
                }
            ],
        }
    )


def _publish_evidence(target, record):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Chamado sob o lock do sender. Nunca substitui uma evidência anterior.
        if os.name == "nt":
            temporary.rename(target)
        else:
            os.link(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_private(path, limit):
    _check_entry(path)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Arquivo de laboratório excede o limite")
    return data


def _read_pending(path):
    return validate_snapshot(
        json.loads(_read_private(path, data_limits().snapshot_bytes))
    )


class ReconciliationRequired(RuntimeError):
    pass


class _LabTransport:
    def __init__(
        self, transport, evidence, cycle, emit, retry_absent, confirm_delivered
    ):
        self.transport = transport
        self.evidence = evidence
        self.requested_cycle = cycle
        self.emit = emit
        self.generated = None
        self.sent = None
        self.pending_path = evidence / "transfer.pending.json"
        self.retry_absent = retry_absent
        self.confirm_delivered = confirm_delivered
        self.pending = None
        self.reconciled = None

    @contextmanager
    def state_guard(self, directory):
        status_path = directory / "sender.status.json"
        try:
            _check_entry(status_path)
        except FileNotFoundError:
            if (
                any(self.evidence.iterdir())
                or any(directory.glob("*.snapshot.json"))
                or any(directory.glob(".upload-*"))
            ):
                raise ReconciliationRequired("Histórico local sem status") from None
        previous = _sender_status(directory)
        try:
            self.pending = json.loads(_read_private(self.pending_path, 1024))
        except FileNotFoundError:
            if (
                self.retry_absent
                or self.confirm_delivered
                or (
                    previous
                    and previous[0]["status"] == "failed"
                    and previous[0]["snapshot_id"]
                )
            ):
                raise ReconciliationRequired(
                    "Tentativa pendente não encontrada"
                ) from None
        else:
            snapshot_id = previous[0]["snapshot_id"] if previous else None
            if (
                not isinstance(self.pending, dict)
                or not snapshot_id
                or self.pending.get("snapshot_id") != snapshot_id
                or snapshot_id not in (self.retry_absent, self.confirm_delivered)
            ):
                raise ReconciliationRequired("Tentativa anterior exige inspeção")
            if self.confirm_delivered:
                path = directory / f"{snapshot_id}.snapshot.json"
                _, record = self._validated_payload(path, snapshot_id)
                self.reconciled = record
                _status(directory, "sender", "sent", snapshot_id)
                self.pending_path.unlink()
            elif previous[0]["status"] != "failed":
                raise ReconciliationRequired("Status incompatível com o reenvio")
        yield self.reconciled is None
        if self.sent is not None:
            self.pending_path.unlink()

    def extract(self, _connection):
        self.generated = _synthetic_snapshot(self.requested_cycle)
        return self.generated

    def _validated_payload(self, path, snapshot_id):
        payload = _read_private(path, data_limits().snapshot_bytes)
        data = validate_snapshot(json.loads(payload))
        if data["snapshot_id"] != snapshot_id:
            raise ValueError("Snapshot sintético divergente")
        entry = self.evidence / f"{snapshot_id}.json"
        if self.generated is not None:
            expected = self.generated
            cycle = self.requested_cycle
        else:
            original = json.loads(_read_private(entry, 1024))
            if not isinstance(original, dict) or original.get("cycle") not in (
                "A",
                "B",
            ):
                raise ValueError("Evidência inválida para reenvio")
            cycle = original["cycle"]
            expected = _synthetic_snapshot(
                cycle,
                now=datetime.fromisoformat(data["generated_at"]),
                snapshot_id=snapshot_id,
            )

        if payload != json.dumps(expected, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        ):
            raise ValueError("O arquivo pendente não corresponde à carga sintética")

        record = {
            "cycle": cycle,
            "snapshot_id": snapshot_id,
            "sha256": sha256(payload).hexdigest(),
            "generated_at": data["generated_at"],
        }
        if self.generated is None and original != record:
            raise ValueError("Bytes do reenvio divergem da evidência original")
        if self.pending is not None and self.pending != record:
            raise ReconciliationRequired("Evidência da tentativa anterior divergente")
        return payload, record

    def send(self, path, snapshot_id):
        payload, record = self._validated_payload(path, snapshot_id)
        retry = self.generated is None
        if not retry:
            _publish_evidence(self.evidence / f"{snapshot_id}.json", record)
            _status(path.parent, "sender", "failed", snapshot_id)
        # Grave a intenção antes do subprocesso. Só remova após persistir o sucesso.
        if self.pending is None:
            _publish_evidence(self.pending_path, record)
        with tempfile.TemporaryDirectory(prefix=".upload-", dir=path.parent) as work:
            staged = Path(work) / path.name
            staged.write_bytes(payload)
            _local_pair(staged, snapshot_id, create=True)
            if os.name != "nt":
                staged.chmod(0o400)
            with _protect_upload(staged):
                if _read_private(staged, len(payload)) != payload:
                    raise ValueError("Bytes preparados para transferência divergentes")
                self.emit({"event": "attempt", **record, "retry": retry})
                self.transport.send(staged, snapshot_id)
        self.sent = record


def run_lab(
    root,
    host,
    cycle,
    *,
    transport_factory=SFTPTransport,
    emit=lambda event: None,
    windows_acls_reviewed=False,
    ssh_sha256=None,
    sftp_sha256=None,
    retry_absent=None,
    confirm_delivered=None,
):
    if host not in LAB_DESTINATIONS or cycle not in ("A", "B"):
        raise ValueError("Destino ou ciclo fora da configuração de laboratório")
    # Inspeciona apenas nomes, nunca os valores das variáveis ODBC.
    if any(name.upper().startswith("IBD_DB_") for name in os.environ):
        raise ValueError("Execute o laboratório sem variáveis IBD_DB_*")
    if retry_absent and confirm_delivered:
        raise ValueError("Escolha uma única ação de recuperação")
    _require_windows_acl(windows_acls_reviewed)
    root = _lab_paths(root)
    key = root / "ssh" / "id_ed25519"
    known_hosts = root / "ssh" / "known_hosts"
    _check_entry(key)
    _check_entry(known_hosts)
    port, user, remote_directory = LAB_DESTINATIONS[host]
    transport = _LabTransport(
        transport_factory(
            host=host,
            user=user,
            port=port,
            key_file=key,
            known_hosts=known_hosts,
            remote_directory=remote_directory,
            executable=_openssh_client(ssh_sha256, sftp_sha256),
            isolated_ssh=True,
        ),
        root / "evidence",
        cycle,
        emit,
        retry_absent,
        confirm_delivered,
    )
    path = run_daily_sender(
        nullcontext,
        transport,
        root / "out",
        extract=transport.extract,
        state_guard=transport.state_guard,
        read_pending=_read_pending,
        recover_stale=False,
    )
    if transport.reconciled is not None:
        emit({"event": "reconciled", **transport.reconciled})
    elif path is not None:
        emit({"event": "sent", "requested_cycle": cycle, **transport.sent})
    else:
        emit({"event": "already_sent", "requested_cycle": cycle})
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-root", required=True)
    parser.add_argument("--host", required=True, metavar="IP_DE_LABORATORIO")
    parser.add_argument("--cycle", required=True, choices=("A", "B"))
    parser.add_argument("--windows-acls-reviewed", action="store_true")
    parser.add_argument("--ssh-sha256")
    parser.add_argument("--sftp-sha256")
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--retry-confirmed-absent", metavar="UUID")
    recovery.add_argument("--confirm-delivered", metavar="UUID")
    args = parser.parse_args()

    def emit(event):
        print(json.dumps({"at": datetime.now(UTC).isoformat(), **event}), flush=True)

    try:
        run_lab(
            args.lab_root,
            args.host,
            args.cycle,
            emit=emit,
            windows_acls_reviewed=args.windows_acls_reviewed,
            ssh_sha256=args.ssh_sha256,
            sftp_sha256=args.sftp_sha256,
            retry_absent=args.retry_confirmed_absent,
            confirm_delivered=args.confirm_delivered,
        )
    except ReconciliationRequired:
        emit({"event": "inspection_required", "requested_cycle": args.cycle})
        return 1
    except Exception:  # noqa: BLE001 - mensagens externas podem conter dados privados
        emit({"event": "failed", "requested_cycle": args.cycle})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
