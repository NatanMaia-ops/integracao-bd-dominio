"""Fail-closed launcher for a reviewed, protected lab sender release.

This module uses only the Python standard library and is staged at
``<release>/code/scripts/lab_sender_protected.py``. The release also contains
the reviewed project source, a bundled Python base, a venv, and its manifest.
"""

import hashlib
import importlib.util
import json
import os
import runpy
import stat
import sys
from pathlib import Path

MANIFEST_NAME = "runtime-manifest.json"
MANIFEST_PIN_NAME = "runtime-manifest.sha256"
PACKAGE_NAME = "integracao_bd_dominio"
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

# Prevent bytecode writes from changing the read-only release after verification.
sys.dont_write_bytecode = True


class ProtectedReleaseError(RuntimeError):
    """The release is incomplete, modified, or resolved from an unsafe path."""


def _within(path, parent):
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _entry(path, *, directory=False):
    try:
        info = path.lstat()
    except OSError as error:
        raise ProtectedReleaseError("Arquivo da distribuição indisponível") from error
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    ):
        raise ProtectedReleaseError("Redirecionamento na distribuição")
    return info


def validate_import_origin(origin, site_roots, runtime_prefix, base_prefix):
    """Require project imports to resolve from this release's isolated venv."""
    runtime = Path(runtime_prefix).resolve(strict=True)
    base = Path(base_prefix).resolve(strict=True)
    if runtime == base:
        raise ProtectedReleaseError("Ambiente Python isolado obrigatório")
    source = Path(origin).resolve(strict=True)
    roots = tuple(Path(item).resolve(strict=True) for item in site_roots)
    if not _within(source, runtime) or not any(_within(source, item) for item in roots):
        raise ProtectedReleaseError("Módulo do projeto fora da distribuição revisada")
    if not source.is_file():
        raise ProtectedReleaseError("Origem do módulo do projeto inválida")
    return source


def _release_files(root):
    """Return every release file while rejecting redirects and walk failures."""
    root = Path(root)
    _entry(root, directory=True)
    root = root.resolve(strict=True)
    files = []

    def abort_walk(error):
        raise ProtectedReleaseError("Inventário incompleto da distribuição") from error

    for name in ("code", "python-base", "runtime"):
        base = root / name
        _entry(base, directory=True)
        for current, directories, filenames in os.walk(
            base, followlinks=False, onerror=abort_walk
        ):
            current_path = Path(current)
            for directory in directories:
                _entry(current_path / directory, directory=True)
            for filename in filenames:
                path = current_path / filename
                _entry(path)
                files.append(path)
    return root, tuple(
        sorted(files, key=lambda item: item.relative_to(root).as_posix())
    )


def build_manifest(root):
    """Build deterministic JSON bytes for an already staged release."""
    root, files = _release_files(root)
    records = []
    for path in files:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        records.append({"path": path.relative_to(root).as_posix(), "sha256": digest})
    return (
        json.dumps(
            {"schema": 1, "files": records}, sort_keys=True, separators=(",", ":")
        )
        + "\n"
    ).encode("utf-8")


def write_manifest(root):
    """Create the release manifest once; never overwrite an existing one."""
    root = Path(root).resolve(strict=True)
    destination = root / MANIFEST_NAME
    payload = build_manifest(root)
    try:
        with destination.open("xb") as stream:
            stream.write(payload)
    except FileExistsError as error:
        raise ProtectedReleaseError("Manifest existente; revisão necessária") from error
    return hashlib.sha256(payload).hexdigest()


def _verify_startup_paths(paths, runtime, python_base):
    """Reject cwd, profile, and other paths injected before release verification."""
    allowed_roots = (
        Path(runtime).resolve(strict=True),
        Path(python_base).resolve(strict=True),
    )
    for item in paths:
        if not isinstance(item, str) or not item:
            raise ProtectedReleaseError("Initial Python path is empty or relative")
        path = Path(item)
        if not path.is_absolute():
            raise ProtectedReleaseError("Initial Python path is empty or relative")
        try:
            resolved = path.resolve(strict=True)
        except OSError as error:
            raise ProtectedReleaseError("Initial Python path is unavailable") from error
        if not any(_within(resolved, root) for root in allowed_roots):
            raise ProtectedReleaseError("Initial Python path outside release")


def verify_release(root):
    """Verify venv origin and all staged code/runtime files before sender import."""
    root = Path(root).resolve(strict=True)
    runtime = root / "runtime"
    python_base = root / "python-base"
    code = root / "code"
    if not sys.flags.no_site:
        raise ProtectedReleaseError(
            "Python must start with -S; .pth processing is forbidden"
        )
    base_prefix = Path(sys.base_prefix).resolve(strict=True)
    if not _within(base_prefix, python_base.resolve(strict=True)):
        raise ProtectedReleaseError("Python base fora do runtime protegido")
    executable = Path(sys.executable).absolute()
    if not _within(executable, runtime) or not _entry(executable):
        raise ProtectedReleaseError("Executável Python fora da distribuição")

    sender = code / "scripts" / "lab_sender.py"
    _entry(sender)
    manifest = root / MANIFEST_NAME
    manifest_pin = root / MANIFEST_PIN_NAME
    _entry(manifest)
    _entry(manifest_pin)
    payload = manifest.read_bytes()
    manifest_digest = hashlib.sha256(payload).hexdigest()
    try:
        expected_manifest_sha256 = manifest_pin.read_text(encoding="ascii").strip()
    except UnicodeError as error:
        raise ProtectedReleaseError("Pin do manifesto inválido") from error
    if (
        len(expected_manifest_sha256) != 64
        or any(
            character not in "0123456789abcdefABCDEF"
            for character in expected_manifest_sha256
        )
        or manifest_digest != expected_manifest_sha256.lower()
    ):
        raise ProtectedReleaseError("Hash do manifesto não corresponde à aprovação")
    if payload != build_manifest(root):
        raise ProtectedReleaseError("Arquivos da distribuição divergem do manifesto")
    _verify_startup_paths(sys.path, runtime, python_base)
    # -S avoids executing .pth files. Add only the already hashed venv directory.
    site_root = runtime / "Lib" / "site-packages"
    _entry(site_root, directory=True)
    sys.path.insert(0, str(site_root))
    spec = importlib.util.find_spec(PACKAGE_NAME)
    if spec is None or spec.origin is None:
        raise ProtectedReleaseError("Project package not found in reviewed runtime")
    origin = validate_import_origin(spec.origin, (site_root,), runtime, python_base)
    if not _within(origin, root):
        raise ProtectedReleaseError("Project package origin is outside release")
    if spec.submodule_search_locations:
        for location in spec.submodule_search_locations:
            if not _within(Path(location).resolve(strict=True), origin.parent):
                raise ProtectedReleaseError("Project package locations diverge")
    return sender


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 1 or args[0] != "--":
        print(
            "Uso: launcher -- ARGUMENTOS_DO_SENDER",
            file=sys.stderr,
        )
        return 2
    sender_args = args[1:]
    try:
        release = Path(__file__).resolve(strict=True).parents[2]
        sender = verify_release(release)
    except (OSError, UnicodeError, ProtectedReleaseError):
        print("Pré-verificação da distribuição protegida falhou", file=sys.stderr)
        return 1
    sys.argv = [str(sender), *sender_args]
    runpy.run_path(str(sender), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
