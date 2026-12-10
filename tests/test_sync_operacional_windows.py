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


@pytest.mark.skipif(os.name != "nt", reason="Job Object, DPAPI, ACL NTFS e HTTPS exigem Windows")
def test_full_integrated_windows_dpapi_worker_ntfs_v3_and_https_receiver(private_dir, tmp_path, capsys):
    """Fluxo integrado completo: DPAPI real -> -I -B -> extração v3 -> NTFS SQLite -> HTTPS receiver."""
    import shutil
    import socket
    import threading
    import time
    import uvicorn
    from integracao_bd_dominio import https_receiver
    from tls_ephemeral_fixture import generate_loopback_tls_pair

    dest_dir, sid = private_dir
    pkg_scripts = tmp_path / "pkg" / "scripts"
    pkg_scripts.mkdir(parents=True)
    real_scripts = Path(__file__).resolve().parents[1] / "scripts"
    for name in ("sync_operacional_windows.py", *sync_win.REQUIRED_OPERATIONAL_SCRIPTS):
        shutil.copy2(real_scripts / name, pkg_scripts / name)

    # Sob -I -B, o diretório do script não entra em sys.path; ajusta apenas a cópia temporária
    # para que `import pyodbc` resolva o driver sintético em memória dentro de tmp_path.
    sup_copy = pkg_scripts / "supervise_sqlanywhere17_metadata.py"
    sup_copy.write_text(
        f"import sys; sys.path.insert(0, {str(pkg_scripts)!r})\n"
        + sup_copy.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    # Driver pyodbc sintético em memória exclusivamente dentro da pasta isolada de teste.
    (pkg_scripts / "pyodbc.py").write_text(
        '''
import sqlite3
from datetime import date, timedelta

class Error(Exception):
    pass

class _Cursor:
    def __init__(self, db):
        self._db = db
        self._cur = db.cursor()
        self._override = None
        self.description = None

    def execute(self, sql, params=()):
        self._override = None
        if "PROPERTY('Name')" in sql:
            self._override = [("SRV_DOMINIO", "CONTABIL", r"C:\\Dados\\contabil.db", "EXTERNO", "SharedMemory")]
            self.description = [("a",), ("b",), ("c",), ("d",), ("e",)]
            return self
        if "CONNECTION_PROPERTY('isolation_level')" in sql:
            self._override = [("snapshot",)]
            self.description = [("isolation_level",)]
            return self
        translated = sql.replace("CAST(? AS DATE)", "?")
        self._cur.execute(translated, params)
        self.description = self._cur.description
        return self

    def fetchone(self):
        if self._override is not None:
            return self._override[0] if self._override else None
        return self._cur.fetchone()

    def fetchmany(self, size):
        if self._override is not None:
            return self._override[:size]
        return self._cur.fetchmany(size)

    def fetchall(self):
        if self._override is not None:
            return list(self._override)
        return self._cur.fetchall()

    def close(self):
        self._cur.close()

class _Connection:
    def __init__(self):
        self.autocommit = False
        self._db = sqlite3.connect(":memory:")
        self._db.execute("ATTACH DATABASE ':memory:' AS bethadba")
        self._db.execute("CREATE TABLE bethadba.geempre (codi_emp INTEGER, nome_emp TEXT, cgce_emp TEXT)")
        self._db.execute("CREATE TABLE bethadba.fofiliais (codi_emp INTEGER, i_filiais INTEGER, nome TEXT)")
        self._db.execute("CREATE TABLE bethadba.foempregados (codi_emp INTEGER, i_filiais INTEGER, i_empregados INTEGER, nome TEXT, matricula TEXT, admissao TEXT)")
        self._db.execute("CREATE TABLE bethadba.FOAFASTAMENTOS (codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT)")
        self._db.execute("CREATE TABLE bethadba.FOFERIAS_AQUISITIVOS (codi_emp INTEGER, i_empregados INTEGER, i_ferias_aquisitivos INTEGER, data_inicio TEXT, data_fim TEXT, limite_para_gozo TEXT, dias_direito REAL, dias_gozados REAL, dias_abono REAL, situacao INTEGER)")
        self._db.execute("CREATE TABLE bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR (codi_emp INTEGER, i_empregados INTEGER, sequencial INTEGER, data_aso TEXT, tipo_aso INTEGER, vencimento_aso TEXT)")
        self._db.execute("INSERT INTO bethadba.geempre (codi_emp, nome_emp) VALUES (6, 'Empresa Piloto 6')")
        self._db.execute("INSERT INTO bethadba.fofiliais VALUES (6, 1, 'Matriz')")
        self._db.execute("INSERT INTO bethadba.foempregados VALUES (6, 1, 1, 'Empregado Sintetico 1', 'MAT001', '2024-01-10')")
        self._db.execute("INSERT INTO bethadba.FOAFASTAMENTOS VALUES (6, 1, 1, '2024-01-10', NULL)")
        today = date.today()
        self._db.execute("INSERT INTO bethadba.FOFERIAS_AQUISITIVOS VALUES (6, 1, 10, '2026-03-01', '2027-02-28', ?, 30, 0, 0, 1)", ((today + timedelta(days=30)).isoformat(),))
        self._db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (6, 1, 1, '2026-02-15', 2, ?)", ((today + timedelta(days=90)).isoformat(),))
        self._db.commit()

    def cursor(self):
        return _Cursor(self._db)

    def rollback(self):
        self._db.rollback()

    def close(self):
        self._db.close()

def connect(*_args, **_kwargs):
    return _Connection()
''',
        encoding="utf-8",
    )

    delivered = []

    async def delivery(payload, sender_id, nonce):
        delivered.append((payload, sender_id, nonce))
        return "published"

    secret_hex = "ab" * 32
    app = https_receiver._create_app(
        credentials={("sender-win", "key-2026"): (bytes.fromhex(secret_hex), {6})},
        allow_v3=True,
        delivery=delivery,
    )
    cert, key = generate_loopback_tls_pair(tmp_path / "tls")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            ssl_certfile=str(cert),
            ssl_keyfile=str(key),
            log_level="critical",
            access_log=False,
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started

        pkg_spec = importlib.util.spec_from_file_location("pkg_sync_win", pkg_scripts / "sync_operacional_windows.py")
        pkg_sync = importlib.util.module_from_spec(pkg_spec)
        pkg_spec.loader.exec_module(pkg_sync)

        cred_file = tmp_path / "priv" / "creds.dpapi"
        bundle = _sample_bundle(tmp_path, destino=dest_dir)
        bundle["https_url"] = f"https://localhost:{port}/ingest"
        bundle["https_ca_file"] = str(cert)
        bundle["hmac_secret"] = secret_hex
        pkg_sync.save_split_configuration(cred_file, bundle)

        log_file = tmp_path / "logs" / "sync.log"
        rc = pkg_sync.run_sync(credentials_path=cred_file, log_path=log_file)
        out = capsys.readouterr().out
        assert rc == 0, out
        assert "CONCLUIDO: sincronizacao_enviada" in out
        assert len(delivered) == 1

        received_payload, sender_id, _nonce = delivered[0]
        assert sender_id == "sender-win"
        received_snap = json.loads(received_payload.snapshot)
        assert received_snap["version"] == 3
        assert received_snap["fonte_aso"] == "monitoramento_saude"
        assert [c["codi_emp"] for c in received_snap["companies"]] == [6]
        assert len(received_snap["vacations"]) == 1
        assert len(received_snap["certificates"]) == 1

        sqlite_mod = pkg_sync._load_script("ntfs_private_sqlite")
        persisted = sqlite_mod.read_private_snapshot(
            str(dest_dir),
            received_snap["snapshot_id"],
            operator_sid=sid,
            operational_dirs=pkg_sync._load_script("supervise_sqlanywhere17_metadata")._operational_directories(),
            allow_v3=True,
        )
        assert persisted["snapshot_id"] == received_snap["snapshot_id"]
        assert "SENHA_DPAPI_SINTETICA" not in out
        assert secret_hex not in out
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=2)
        listener.close()
