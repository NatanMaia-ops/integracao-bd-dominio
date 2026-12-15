"""Testes Windows com conteúdo inteiramente sintético."""
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from test_f2_branch_projection import snapshot
from test_ntfs_homologation_directory import module as provision

path = Path(__file__).resolve().parents[1] / "scripts" / "ntfs_private_snapshot.py"
spec = importlib.util.spec_from_file_location("private_snapshot", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def private_dir(tmp_path):
    if os.name != "nt":
        pytest.skip("Custódia NTFS privada requer Windows (whoami.exe e DACLs NTFS)")
    result = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    match = re.search(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", result.stdout)
    assert match
    sid = match.group()
    folder = tmp_path / "IBD-HOMOLOGACAO-sintetica"
    provision.create_empty_directory(folder, sid)
    return folder, sid


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_real_private_write_and_existing_file(private_dir, tmp_path, capsys, monkeypatch):
    folder, sid = private_dir
    data = snapshot()
    payload = json.dumps(data).encode()
    final = module.write_private_snapshot(folder, payload, operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
    assert json.loads(final.read_bytes()) == data
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    before = final.read_bytes()
    with pytest.raises(OSError):
        module.write_private_snapshot(folder, payload, operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
    assert final.read_bytes() == before and sorted(p.name for p in folder.iterdir()) == [final.name]


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_real_denies_wrong_identity_and_unprotected_directory(private_dir, tmp_path):
    folder, sid = private_dir
    payload = json.dumps(snapshot()).encode()
    with pytest.raises(ValueError):
        module.write_private_snapshot(folder, payload, operator_sid="S-1-5-21-1-2-3-4", operational_dirs=[tmp_path / "operacional"])
    unprotected = tmp_path / "IBD-HOMOLOGACAO-insegura"
    unprotected.mkdir()
    with pytest.raises(ValueError):
        module.write_private_snapshot(unprotected, payload, operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
    assert not list(folder.iterdir()) and not list(unprotected.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_flush_failure_cleans_temporary_and_preserves_previous(private_dir, tmp_path, monkeypatch):
    folder, sid = private_dir
    previous = folder / "previous.snapshot.json"
    previous.write_bytes(b"synthetic previous")
    monkeypatch.setattr(module.os, "fsync", lambda *_a: (_ for _ in ()).throw(OSError("synthetic")))
    with pytest.raises(OSError):
        module.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
    assert previous.read_bytes() == b"synthetic previous"
    assert sorted(p.name for p in folder.iterdir()) == [previous.name]


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_directory_rename_is_blocked_during_write_and_allowed_after_close(private_dir, tmp_path, monkeypatch):
    folder, sid = private_dir
    original_fsync = module.os.fsync
    attempts = []
    def fsync_with_rename_attempt(fd):
        with pytest.raises(OSError):
            folder.rename(tmp_path / "substituida")
        with pytest.raises(OSError):
            tmp_path.rename(tmp_path.with_name(tmp_path.name + "-substituida"))
        attempts.append(True)
        return original_fsync(fd)
    monkeypatch.setattr(module.os, "fsync", fsync_with_rename_attempt)
    result = module.write_private_snapshot(folder, json.dumps(snapshot()).encode(), operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
    assert attempts == [True]
    assert result.exists() and result.parent == folder
    moved = folder.rename(tmp_path / "substituida")
    assert moved.is_dir()
    moved.rename(folder)


@pytest.mark.skipif(os.name != "nt", reason="Somente Windows")
def test_rejects_operational_relative_and_symlink(private_dir, tmp_path):
    folder, sid = private_dir
    payload = json.dumps(snapshot()).encode()
    with pytest.raises(ValueError):
        module.write_private_snapshot(folder, payload, operator_sid=sid, operational_dirs=[folder])
    with pytest.raises(ValueError):
        module.write_private_snapshot("relative", payload, operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
    link = tmp_path / "IBD-HOMOLOGACAO-link"
    link_kind = None
    try:
        link.symlink_to(folder, target_is_directory=True)
        link_kind = "symlink"
    except OSError:
        # Junction é reparse point e não exige habilitar Developer Mode nem
        # conceder privilégios adicionais. Só o link sintético é criado.
        link_arg = str(link).replace("'", "''")
        folder_arg = str(folder).replace("'", "''")
        command = f"New-Item -ItemType Junction -Path '{link_arg}' -Target '{folder_arg}' -ErrorAction Stop | Out-Null"
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            pytest.skip("Windows não permitiu criar symlink nem junction sintéticos")
        link_kind = "junction"
    try:
        if link_kind == "junction":
            assert link.is_junction()
        with pytest.raises(ValueError):
            module.write_private_snapshot(link, payload, operator_sid=sid, operational_dirs=[tmp_path / "operacional"])
        assert list(folder.iterdir()) == []
    finally:
        if link_kind == "symlink":
            link.unlink()
        elif link_kind == "junction":
            link.rmdir()
