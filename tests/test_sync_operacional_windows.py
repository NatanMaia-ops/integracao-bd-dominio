"""Testes direcionados da rotina operacional Windows (DPAPI, supervisor, escopo e envio único)."""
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

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_operacional_windows.py"
spec = importlib.util.spec_from_file_location("sync_operacional_windows", SCRIPT)
sync_win = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_win)


def _sample_bundle(tmp_path: Path) -> dict[str, str]:
    return {
        "server": "SRV_DOMINIO",
        "database": "CONTABIL",
        "file_identity": r"C:\Dados\contabil.db",
        "uid": "EXTERNO",
        "pwd": "SENHA_DPAPI_SINTETICA",
        "destino": str(tmp_path / "destino"),
        "https_url": "https://ibd.example.invalid/api/v1/snapshots",
        "https_sender_id": "sender-win",
        "https_key_id": "key-2026",
        "https_ca_file": str(tmp_path / "ca.pem"),
        "hmac_secret": "ab" * 32,
    }


@pytest.mark.skipif(os.name != "nt", reason="DPAPI exige Windows")
def test_dpapi_roundtrip_and_plaintext_rejection(tmp_path):
    cred_file = tmp_path / "priv" / "creds.dpapi"
    bundle = _sample_bundle(tmp_path)
    saved = sync_win.save_dpapi_credentials(cred_file, bundle)
    raw = saved.read_bytes()
    assert b"SENHA_DPAPI_SINTETICA" not in raw
    assert not raw.lstrip().startswith(b"{")
    assert sync_win.load_dpapi_credentials(saved) == bundle

    plaintext = tmp_path / "plain.json"
    plaintext.write_text(json.dumps(bundle), encoding="utf-8")
    with pytest.raises(ValueError, match="texto claro"):
        sync_win.load_dpapi_credentials(plaintext)


def test_scope_restrictions_and_current_date(tmp_path):
    cred_file = tmp_path / "creds.dpapi"
    with pytest.raises(ValueError, match="empresa 6"):
        sync_win.run_sync(credentials_path=cred_file, company=7)
    with pytest.raises(ValueError, match="monitoramento_saude"):
        sync_win.run_sync(credentials_path=cred_file, fonte_aso="atestados_ocupacionais")


def test_non_interactive_sync_reuses_supervisor_and_sends_once(tmp_path, capsys):
    cred_file = tmp_path / "creds.dpapi"
    bundle = _sample_bundle(tmp_path)
    sync_win.save_dpapi_credentials(cred_file, bundle, protect_fn=lambda b: b[::-1])

    snap_id = str(uuid4())
    lock_instance = MagicMock()
    lock_cls = MagicMock()
    lock_cls.return_value.acquire.return_value = lock_instance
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
    prv_mod = SimpleNamespace(_api=lambda: (), _current_sid=lambda: "S-1-5-21-0")
    log_file = tmp_path / "logs" / "sync.log"

    rc = sync_win.run_sync(
        credentials_path=cred_file,
        log_path=log_file,
        unprotect_fn=lambda b: b[::-1],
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


def test_https_failure_does_not_retry_and_sanitizes_output(tmp_path, capsys):
    cred_file = tmp_path / "creds.dpapi"
    bundle = _sample_bundle(tmp_path)
    sync_win.save_dpapi_credentials(cred_file, bundle, protect_fn=lambda b: b[::-1])

    snap_id = str(uuid4())
    lock_instance = MagicMock()
    lock_cls = MagicMock()
    lock_cls.return_value.acquire.return_value = lock_instance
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
    prv_mod = SimpleNamespace(_api=lambda: (), _current_sid=lambda: "S-1-5-21-0")

    rc = sync_win.run_sync(
        credentials_path=cred_file,
        unprotect_fn=lambda b: b[::-1],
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

    # Após liberação, uma nova execução consegue adquirir e liberar a trava real.
    assert sync_win.run_sync(credentials_path=cred_file, supervisor_mod=sup) == 2


def test_cross_session_file_lock_blocks_concurrent_execution(tmp_path):
    """Garante exclusão mútua entre sessões Windows distintas via trava de arquivo."""
    cred_file = tmp_path / "priv" / "creds.dpapi"
    lock_file = cred_file.parent / ".ibd-sync-operacional.lock"
    sup = sync_win._load_script("supervise_sqlanywhere17_metadata")
    with sync_win._CrossSessionFileLock(lock_file):
        with pytest.raises(RuntimeError, match="execucao_concorrente_entre_sessoes"):
            sync_win.run_sync(credentials_path=cred_file, supervisor_mod=sup)

