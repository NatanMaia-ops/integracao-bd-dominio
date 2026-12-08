"""Testes direcionados da rotina operacional Windows (DPAPI, migração, edição, supervisor e envio único)."""
from __future__ import annotations

from datetime import date
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from test_ntfs_private_snapshot import private_dir

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_operacional_windows.py"
spec = importlib.util.spec_from_file_location("sync_operacional_windows", SCRIPT)
sync_win = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_win)


def _sample_bundle(tmp_path: Path, destino: Path | None = None) -> dict[str, str]:
    ca_file = tmp_path / "ca.pem"
    if not ca_file.exists():
        ca_file.write_bytes(b"synthetic-ca")
    return {
        "server": "SRV_DOMINIO",
        "database": "CONTABIL",
        "file_identity": r"C:\Dados\contabil.db",
        "uid": "EXTERNO",
        "pwd": "SENHA_DPAPI_SINTETICA",
        "destino": str(destino or (tmp_path / "destino")),
        "https_url": "https://ibd.example.invalid/api/v1/snapshots",
        "https_sender_id": "sender-win",
        "https_key_id": "key-2026",
        "https_ca_file": str(ca_file),
        "hmac_secret": "ab" * 32,
    }


@pytest.mark.skipif(os.name != "nt", reason="DPAPI exige Windows")
def test_dpapi_split_roundtrip_and_plaintext_rejection(tmp_path):
    cred_file = tmp_path / "priv" / "creds.dpapi"
    bundle = _sample_bundle(tmp_path)
    cfg_file, saved = sync_win.save_split_configuration(cred_file, bundle)
    raw = saved.read_bytes()
    assert b"SENHA_DPAPI_SINTETICA" not in raw
    assert not raw.lstrip().startswith(b"{")
    cfg_json = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "pwd" not in cfg_json and "hmac_secret" not in cfg_json
    assert sync_win.load_dpapi_credentials(saved) == bundle

    plaintext = tmp_path / "plain.json"
    plaintext.write_text(json.dumps(bundle), encoding="utf-8")
    with pytest.raises(ValueError, match="texto claro"):
        sync_win.load_dpapi_credentials(plaintext)


@pytest.mark.skipif(os.name != "nt", reason="DPAPI exige Windows")
def test_dpapi_legacy_11_fields_migrates_atomically_and_preserves_on_failure(tmp_path, monkeypatch):
    cred_file = tmp_path / "priv" / "legacy.dpapi"
    bundle = _sample_bundle(tmp_path)
    legacy_bytes = sync_win._dpapi_protect(json.dumps(bundle, ensure_ascii=True).encode("utf-8"))
    sync_win._atomic_write_bytes(cred_file, legacy_bytes)
    cfg_file = sync_win.config_path_for(cred_file)
    assert not cfg_file.exists()

    # Falha simulada na escrita preserva o .dpapi legado intacto.
    original_replace = sync_win.os.replace
    monkeypatch.setattr(sync_win.os, "replace", MagicMock(side_effect=OSError("falha_simulada")))
    with pytest.raises(OSError, match="falha_simulada"):
        sync_win.load_dpapi_credentials(cred_file)
    assert cred_file.read_bytes() == legacy_bytes
    assert not cfg_file.exists()
    monkeypatch.setattr(sync_win.os, "replace", original_replace)

    # Migração automática bem-sucedida.
    loaded = sync_win.load_dpapi_credentials(cred_file)
    assert loaded == bundle
    assert cfg_file.is_file()
    cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "pwd" not in cfg_data and "hmac_secret" not in cfg_data
    migrated_secrets = json.loads(sync_win._dpapi_unprotect(cred_file.read_bytes()).decode("utf-8"))
    assert set(migrated_secrets) == {"pwd", "hmac_secret"}
    assert sync_win.load_dpapi_credentials(cred_file) == bundle


@pytest.mark.skipif(os.name != "nt", reason="DPAPI e ACL NTFS exigem Windows")
def test_cli_mostrar_editar_e_validar_configuracao(private_dir, tmp_path, capsys):
    dest_dir, _sid = private_dir
    cred_file = tmp_path / "priv" / "creds.dpapi"
    bundle = _sample_bundle(tmp_path, destino=dest_dir)
    sync_win.save_split_configuration(cred_file, bundle)

    assert sync_win.main(["--mostrar-configuracao", "--credenciais", str(cred_file)]) == 0
    shown = capsys.readouterr().out
    assert "SRV_DOMINIO" in shown
    assert "pwd: configurada" in shown
    assert "hmac_secret: configurada (32 bytes)" in shown
    assert "SENHA_DPAPI_SINTETICA" not in shown
    assert bundle["hmac_secret"] not in shown

    assert sync_win.main(["--validar-configuracao", "--credenciais", str(cred_file)]) == 0
    assert "CONCLUIDO: configuracao_valida" in capsys.readouterr().out

    # Edição individual sem reprencher os demais campos
    assert sync_win.main(["--editar-campo", "server", "--valor", "SRV_NOVO", "--credenciais", str(cred_file)]) == 0
    assert "CONCLUIDO: campo_atualizado (server)" in capsys.readouterr().out
    updated = sync_win.load_dpapi_credentials(cred_file)
    assert updated["server"] == "SRV_NOVO"
    assert updated["pwd"] == bundle["pwd"]
    assert updated["hmac_secret"] == bundle["hmac_secret"]

    # Recusa segredo em argumento de linha de comando
    assert sync_win.main(["--editar-campo", "pwd", "--valor", "segredo", "--credenciais", str(cred_file)]) == 2
    assert "segredo_em_linha_de_comando_recusado" in capsys.readouterr().out

    # Diagnóstico específico quando CA está ausente
    Path(bundle["https_ca_file"]).unlink()
    assert sync_win.main(["--validar-configuracao", "--credenciais", str(cred_file)]) == 2
    assert "INCONCLUSIVO: ca_file_ausente" in capsys.readouterr().out


def test_scope_restrictions_and_current_date(tmp_path):
    cred_file = tmp_path / "creds.dpapi"
    with pytest.raises(ValueError, match="empresa 6"):
        sync_win.run_sync(credentials_path=cred_file, company=7)
    with pytest.raises(ValueError, match="monitoramento_saude"):
        sync_win.run_sync(credentials_path=cred_file, fonte_aso="atestados_ocupacionais")


def test_non_interactive_sync_reuses_supervisor_and_sends_once(private_dir, tmp_path, capsys):
    dest_dir, sid = private_dir
    cred_file = tmp_path / "creds.dpapi"
    bundle = _sample_bundle(tmp_path, destino=dest_dir)
    sync_win.save_split_configuration(cred_file, bundle, protect_fn=lambda b: b[::-1])

    snap_id = str(uuid4())
    lock_cls = MagicMock()
    supervise_mock = MagicMock(
        return_value={
            "motivo": "concluido",
            "exit_code": 0,
            "output": json.dumps({"status": "CONCLUIDO", "codigo": "snapshot_v3_gravado", "snapshot_id": snap_id}).encode("utf-8"),
        }
    )
    sup_mod = SimpleNamespace(
        SingleExecutionLock=lock_cls,
        supervise=supervise_mock,
        SUPERVISOR_FAILURES={"timeout"},
        ISOLATED_FAILURES={"divergencia_dupla_leitura"},
        _operational_directories=lambda: [tmp_path / "op"],
    )
    snd_mod = SimpleNamespace(
        send_private=MagicMock(),
        is_allowed_diagnostic_code=lambda c: c == "envio_https_falhou",
    )
    prv_mod = sync_win._load_script("ntfs_private_snapshot")
    log_file = tmp_path / "logs" / "sync.log"

    rc = sync_win.run_sync(
        credentials_path=cred_file,
        log_path=log_file,
        unprotect_fn=lambda b: b[::-1],
        protect_fn=lambda b: b[::-1],
        supervisor_mod=sup_mod,
        sender_mod=snd_mod,
        private_mod=prv_mod,
    )
    assert rc == 0
    lock_cls.return_value.__enter__.assert_called_once()
    lock_cls.return_value.__exit__.assert_called_once()

    cmd, payload, timeout = supervise_mock.call_args.args[:3]
    assert "-I" in cmd and "-B" in cmd
    assert timeout == 30
    assert supervise_mock.call_args.kwargs["memory_limit_bytes"] == 256 * 1024 * 1024
    parsed_payload = json.loads(payload.decode("ascii"))
    assert parsed_payload["empresas"] == "[6]"
    assert parsed_payload["fonte_aso"] == "monitoramento_saude"
    assert parsed_payload["snapshot_version"] == "3"
    assert parsed_payload["data_base"] == date.today().isoformat()

    snd_mod.send_private.assert_called_once()
    assert snd_mod.send_private.call_args.kwargs["companies"] == [6]
    assert snd_mod.send_private.call_args.kwargs["fonte_aso"] == "monitoramento_saude"
    assert snd_mod.send_private.call_args.kwargs["snapshot_version"] == 3

    out = capsys.readouterr().out
    log_text = log_file.read_text(encoding="utf-8")
    assert snap_id in out and snap_id in log_text
    assert "SENHA_DPAPI_SINTETICA" not in out + log_text
    assert bundle["hmac_secret"] not in out + log_text


def test_https_failure_does_not_retry_and_sanitizes_output(private_dir, tmp_path, capsys):
    dest_dir, _sid = private_dir
    cred_file = tmp_path / "creds.dpapi"
    bundle = _sample_bundle(tmp_path, destino=dest_dir)
    sync_win.save_split_configuration(cred_file, bundle, protect_fn=lambda b: b[::-1])

    snap_id = str(uuid4())
    lock_cls = MagicMock()
    sup_mod = SimpleNamespace(
        SingleExecutionLock=lock_cls,
        supervise=MagicMock(
            return_value={
                "motivo": "concluido",
                "exit_code": 0,
                "output": json.dumps({"status": "CONCLUIDO", "codigo": "snapshot_v3_gravado", "snapshot_id": snap_id}).encode("utf-8"),
            }
        ),
        SUPERVISOR_FAILURES={"timeout"},
        ISOLATED_FAILURES={"divergencia_dupla_leitura"},
        _operational_directories=lambda: [tmp_path / "op"],
    )
    snd_mod = SimpleNamespace(
        send_private=MagicMock(side_effect=RuntimeError("segredo_rede_https")),
        is_allowed_diagnostic_code=lambda _c: False,
    )
    prv_mod = sync_win._load_script("ntfs_private_snapshot")

    rc = sync_win.run_sync(
        credentials_path=cred_file,
        unprotect_fn=lambda b: b[::-1],
        protect_fn=lambda b: b[::-1],
        supervisor_mod=sup_mod,
        sender_mod=snd_mod,
        private_mod=prv_mod,
    )
    assert rc == 2
    snd_mod.send_private.assert_called_once()
    lock_cls.return_value.__enter__.assert_called_once()
    lock_cls.return_value.__exit__.assert_called_once()
    out = capsys.readouterr().out
    assert "INCONCLUSIVO: envio_https_falhou" in out
    assert "segredo_rede_https" not in out
    assert "SENHA_DPAPI_SINTETICA" not in out


def test_default_lock_name_passes_real_supervisor_validator_and_blocks_reentry(tmp_path):
    """Regressão: valida DEFAULT_LOCK_NAME com o validador real do supervisor, sem mock."""
    sup = sync_win._load_script("supervise_sqlanywhere17_metadata")
    assert sup._validate_lock_name(sync_win.DEFAULT_LOCK_NAME) == sync_win.DEFAULT_LOCK_NAME

    cred_file = tmp_path / "creds.dpapi"
    with sup.SingleExecutionLock(sync_win.DEFAULT_LOCK_NAME):
        with pytest.raises(sup.ConcurrentExecutionError):
            sync_win.run_sync(credentials_path=cred_file, supervisor_mod=sup)

    assert sync_win.run_sync(credentials_path=cred_file, supervisor_mod=sup) == 2


def test_cross_session_file_lock_blocks_concurrent_execution(tmp_path):
    """Garante exclusão mútua entre sessões Windows distintas via trava de arquivo."""
    cred_file = tmp_path / "priv" / "creds.dpapi"
    lock_file = cred_file.parent / ".ibd-sync-operacional.lock"
    sup = sync_win._load_script("supervise_sqlanywhere17_metadata")
    with sync_win._CrossSessionFileLock(lock_file):
        with pytest.raises(RuntimeError, match="execucao_concorrente_entre_sessoes"):
            sync_win.run_sync(credentials_path=cred_file, supervisor_mod=sup)


@pytest.mark.skipif(os.name != "nt", reason="Job Object, DPAPI e ACL NTFS exigem Windows")
def test_real_supervisor_worker_subprocess_accepts_sync_payload(private_dir, tmp_path, capsys):
    """Integração real sem mock do protocolo entre sync_operacional_windows e worker --worker."""
    dest_dir, _sid = private_dir
    cred_file = tmp_path / "priv" / "creds.dpapi"
    bundle = _sample_bundle(tmp_path, destino=dest_dir)
    sync_win.save_split_configuration(cred_file, bundle)

    rc = sync_win.run_sync(credentials_path=cred_file)
    assert rc == 2
    out = capsys.readouterr().out
    assert "entrada_invalida" not in out
    assert ("INCONCLUSIVO: tentativa_de_conexao" in out) or ("INCONCLUSIVO: dependencia_indisponivel" in out)
    assert "SENHA_DPAPI_SINTETICA" not in out
