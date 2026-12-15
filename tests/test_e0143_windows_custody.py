"""Custódia experimental somente com fixtures temporárias sintéticas."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.experimental_e0143_windows_custody import protect_pair
from scripts import experimental_e0143_windows_custody as custody
from integracao_bd_dominio.sync import _manifest
from test_f2_branch_projection import snapshot

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Somente Windows")


@pytest.fixture
def pair(tmp_path):
    data = snapshot()
    content = json.dumps(data, ensure_ascii=False).encode("utf-8")
    target = tmp_path / f"{data['snapshot_id']}.snapshot.json"
    manifest = target.with_name(target.name + ".manifest.json")
    raw = json.dumps(_manifest(content, data, target.name)).encode("utf-8")
    target.write_bytes(content)
    manifest.write_bytes(raw)
    return target, manifest, content, raw


def protected(pair):
    target, manifest, content, raw = pair
    return protect_pair(target, manifest, expected_snapshot=content, expected_manifest=raw)


def test_both_files_readable_but_not_modifiable_or_replaceable(pair):
    target, manifest, content, raw = pair
    alternate = target.parent / "alternate"
    alternate.write_bytes(b"other")
    with protected(pair):
        assert target.read_bytes() == content and manifest.read_bytes() == raw
        for path in (target, manifest):
            with pytest.raises(PermissionError):
                path.write_bytes(b"modified")
            with pytest.raises(PermissionError):
                path.unlink()
            with pytest.raises(PermissionError):
                path.rename(path.with_name(path.name + ".moved"))
            with pytest.raises(PermissionError):
                os.replace(alternate, path)
        with pytest.raises(PermissionError):
            target.parent.rename(target.parent.with_name(target.parent.name + "-moved"))
        child = subprocess.run([sys.executable, "-c", "import pathlib,sys;sys.stdout.buffer.write(pathlib.Path(sys.argv[1]).read_bytes()+pathlib.Path(sys.argv[2]).read_bytes())", str(target), str(manifest)], capture_output=True, check=True)
        assert child.stdout == content + raw
    target.write_bytes(content)
    manifest.write_bytes(raw)


@pytest.mark.parametrize("which", [0, 1])
def test_preexisting_writer_blocks_acquisition(pair, which):
    with pair[which].open("r+b"):
        with pytest.raises(OSError):
            with protected(pair):
                pytest.fail("proteção não deveria ter sido adquirida")
    # Falha parcial também deve liberar o handle adquirido primeiro.
    pair[0].write_bytes(pair[2])
    pair[1].write_bytes(pair[3])


@pytest.mark.parametrize("which", [0, 1])
def test_changed_bytes_rejected_and_handles_released(pair, which):
    pair[which].write_bytes(b"changed")
    with pytest.raises(ValueError):
        with protected(pair):
            pass
    pair[which].write_bytes(pair[2 + which])


def test_exception_releases_handles(pair):
    with pytest.raises(RuntimeError):
        with protected(pair):
            raise RuntimeError("synthetic")
    pair[0].write_bytes(pair[2])
    pair[1].write_bytes(pair[3])


def test_missing_manifest_and_invalid_manifest_rejected(pair):
    pair[1].unlink()
    with pytest.raises(OSError):
        with protected(pair):
            pass
    pair[0].write_bytes(pair[2])
    pair[1].write_bytes(b"{}")
    with pytest.raises(ValueError):
        with protect_pair(pair[0], pair[1], expected_snapshot=pair[2], expected_manifest=b"{}"):
            pass


def test_symlink_ancestor_rejected_when_available(pair, tmp_path):
    link = tmp_path / "link"
    try:
        link.symlink_to(pair[0].parent, target_is_directory=True)
    except OSError:
        pytest.skip("Criação de symlink indisponível para a identidade local")
    with pytest.raises(ValueError):
        with protect_pair(link / pair[0].name, link / pair[1].name,
                          expected_snapshot=pair[2], expected_manifest=pair[3]):
            pass


def test_simulated_reparse_attribute_rejected_and_handles_released(pair, monkeypatch):
    original = custody._information
    def redirected(api, handle):
        info = original(api, handle)
        info.attributes |= 0x400
        return info
    monkeypatch.setattr(custody, "_information", redirected)
    with pytest.raises(ValueError, match="redirecionado"):
        with protected(pair):
            pass
    pair[0].write_bytes(pair[2])
    pair[1].write_bytes(pair[3])
