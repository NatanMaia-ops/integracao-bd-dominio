import sys
from types import SimpleNamespace

import pytest

from scripts import lab_sender_protected as protected


class _FlagsProxy:
    def __init__(self, flags, no_site):
        self._flags = flags
        self.no_site = no_site

    def __getattr__(self, name):
        return getattr(self._flags, name)


@pytest.fixture
def release(tmp_path, monkeypatch):
    root = tmp_path / "release"
    code = root / "code"
    runtime = root / "runtime"
    package = runtime / "Lib" / "site-packages" / "integracao_bd_dominio"
    scripts = code / "scripts"
    scripts.mkdir(parents=True)
    package.mkdir(parents=True)
    (runtime / "Scripts").mkdir()
    base_python = root / "python-base"
    base_python.mkdir()
    (base_python / "Lib").mkdir()
    sender = scripts / "lab_sender.py"
    sender.write_text("# synthetic sender\n", encoding="utf-8")
    launcher = scripts / "lab_sender_protected.py"
    launcher.write_text("# synthetic launcher\n", encoding="utf-8")
    python = runtime / "Scripts" / "python.exe"
    python.write_bytes(b"synthetic executable")
    init = package / "__init__.py"
    init.write_text("# synthetic installed package\n", encoding="utf-8")
    digest = protected.write_manifest(root)
    (root / protected.MANIFEST_PIN_NAME).write_text(digest + "\n", encoding="ascii")

    monkeypatch.setattr(sys, "base_prefix", str(base_python))
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(sys, "flags", _FlagsProxy(sys.flags, no_site=1))
    monkeypatch.setattr(sys, "path", [str(base_python / "Lib")])
    monkeypatch.delitem(sys.modules, protected.PACKAGE_NAME, raising=False)
    return root, digest, sender


def test_protected_release_accepts_manifest_and_installed_import_origin(release):
    root, _, sender = release

    assert protected.verify_release(root) == sender


def test_protected_release_rejects_changed_file(release):
    root, _, sender = release
    sender.write_text("# changed after approval\n", encoding="utf-8")

    with pytest.raises(protected.ProtectedReleaseError, match="divergem"):
        protected.verify_release(root)


def test_protected_release_rejects_unlisted_file(release):
    root, _, _ = release
    (root / "runtime" / "Lib" / "site-packages" / "unexpected.py").write_text(
        "# unlisted synthetic module\n", encoding="utf-8"
    )

    with pytest.raises(protected.ProtectedReleaseError, match="divergem"):
        protected.verify_release(root)


def test_protected_release_rejects_manifest_digest_mismatch(release):
    root, _, _ = release

    (root / protected.MANIFEST_PIN_NAME).write_text("0" * 64 + "\n", encoding="ascii")

    with pytest.raises(protected.ProtectedReleaseError, match="Hash do manifesto"):
        protected.verify_release(root)


def test_protected_release_rejects_python_base_outside_release(release, monkeypatch):
    root, _, _ = release
    external_base = root.parent / "user-profile-python"
    external_base.mkdir()
    monkeypatch.setattr(sys, "base_prefix", str(external_base))

    with pytest.raises(protected.ProtectedReleaseError, match="Python base fora"):
        protected.verify_release(root)


@pytest.mark.parametrize("startup_path", ["", "."])
def test_protected_release_rejects_relative_startup_paths(
    release, monkeypatch, startup_path
):
    root, _, _ = release
    monkeypatch.setattr(sys, "path", [startup_path])

    with pytest.raises(protected.ProtectedReleaseError, match="relative"):
        protected.verify_release(root)


def test_protected_release_rejects_checkout_in_startup_paths(
    release, monkeypatch, tmp_path
):
    root, _, _ = release
    checkout = tmp_path / "mutable-checkout"
    checkout.mkdir()
    monkeypatch.setattr(sys, "path", [str(checkout)])

    with pytest.raises(protected.ProtectedReleaseError, match="outside release"):
        protected.verify_release(root)


def test_protected_release_requires_python_without_site_processing(
    release, monkeypatch
):
    root, _, _ = release
    monkeypatch.setattr(sys, "flags", SimpleNamespace(no_site=0))

    with pytest.raises(protected.ProtectedReleaseError, match=".pth"):
        protected.verify_release(root)


def test_manifest_inventory_failure_is_not_treated_as_empty(release, monkeypatch):
    root, _, _ = release

    def denied(path, *, followlinks, onerror):
        onerror(PermissionError("synthetic access denied"))
        return iter(())

    monkeypatch.setattr(protected.os, "walk", denied)

    with pytest.raises(protected.ProtectedReleaseError, match="Inventário incompleto"):
        protected.build_manifest(root)


def test_import_origin_rejects_checkout_even_when_it_exists(release, tmp_path):
    root, _, _ = release
    checkout = tmp_path / "checkout" / "src" / "integracao_bd_dominio.py"
    checkout.parent.mkdir(parents=True)
    checkout.write_text("# mutable checkout\n", encoding="utf-8")

    with pytest.raises(protected.ProtectedReleaseError, match="fora da distribuição"):
        protected.validate_import_origin(
            checkout,
            [root / "runtime" / "Lib" / "site-packages"],
            root / "runtime",
            root / "python-base",
        )


def test_import_origin_requires_site_packages(release):
    root, _, _sender = release
    origin = root / "runtime" / "other-module.py"
    origin.write_text("# synthetic out-of-site module\n", encoding="utf-8")

    with pytest.raises(protected.ProtectedReleaseError, match="fora da distribui"):
        protected.validate_import_origin(
            origin,
            [root / "runtime" / "Lib" / "site-packages"],
            root / "runtime",
            root / "python-base",
        )


def test_manifest_creation_never_overwrites_existing_manifest(release):
    root, _digest, _ = release

    with pytest.raises(protected.ProtectedReleaseError, match="Manifest existente"):
        protected.write_manifest(root)

    assert protected.verify_release(root).is_file()
