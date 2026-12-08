"""Testes sintéticos direcionados da recuperação administrativa de senha (IBD)."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import i263_prepare_fresh as prepare_fresh
import i263_recover_admin_password as recover

PREFIX = "ibd-prod-"
PROJECT = "ibd-prod"
IMAGE = "ibd-i255d-final:20261204-r02-offline"
IMAGE_ID = "sha256:cba0cb4095c7befd37767fb1c0f7cbaffd2555eff3e2458f51ad99f0bac53d31"
LOGIN = "admin"


def _setup_runtime(tmp_path: Path):
    runtime = tmp_path / "artifacts" / f"{PROJECT}-runtime"
    runtime.mkdir(parents=True)
    _, _, names = prepare_fresh.operational_names(PREFIX, PREFIX)
    return tmp_path, runtime, names


class _FakeDocker:
    def __init__(self, names):
        self.names = names
        self.helper_calls: list[dict] = []

    def image_check(self, *, image, image_id):
        assert image == IMAGE and image_id == IMAGE_ID

    def run(self, *args, terminal=False):
        if args[:2] == ("volume", "ls"):
            return "\n".join(self.names.values()) + "\n"
        if args[:2] == ("volume", "inspect"):
            name = args[2]
            comp = next(k for k, v in self.names.items() if v == name)
            return json.dumps([{
                "Name": name,
                "Driver": "local",
                "Labels": {
                    "ibd.environment": "operational",
                    "ibd.installation": PROJECT,
                    "ibd.component": comp,
                },
            }])
        raise AssertionError(f"Comando docker inesperado: {args}")

    def helper(self, names, code, **kwargs):
        self.helper_calls.append({"names": dict(names), "code": code, "kwargs": dict(kwargs)})
        if "PASSWORD_RECOVERY_PREFLIGHT=PASS" in code:
            return "PASSWORD_RECOVERY_PREFLIGHT=PASS\n"
        return "PASSWORD_RECOVERY=PASS; SESSION_VERSION_INCREMENTED=PASS; AUTH_VERIFIED=PASS\n"


def test_controller_enforces_explicit_authorization_tty_and_volume_isolation(tmp_path, capsys):
    root, runtime, names = _setup_runtime(tmp_path)
    docker = _FakeDocker(names)
    kwargs = dict(
        operational_prefix=PREFIX,
        authorized_operational_prefix=PREFIX,
        login=LOGIN,
        image=IMAGE,
        image_id=IMAGE_ID,
        runtime_dir=runtime,
    )

    # Preflight (sem --apply): exit code 2, monta somente identity e identity-backups em modo readonly
    code = recover.execute(docker, root, apply=False, **kwargs)
    assert code == 2
    assert "PASSWORD_RECOVERY=NOT_EXECUTED" in capsys.readouterr().out
    assert len(docker.helper_calls) == 1
    assert set(docker.helper_calls[0]["names"]) == {"identity", "identity-backups"}
    assert "panel" not in docker.helper_calls[0]["names"]
    assert docker.helper_calls[0]["kwargs"]["readonly"] is True
    assert docker.helper_calls[0]["kwargs"]["user"] == "10001:10001"
    assert docker.helper_calls[0]["kwargs"]["image_id"] == IMAGE_ID

    # --apply sem --confirm-password-recovery falha fechado
    with pytest.raises(ValueError, match="EXPLICIT_PASSWORD_RECOVERY_CONFIRMATION_REQUIRED"):
        recover.execute(docker, root, apply=True, confirm_recovery=False, **kwargs)

    # --apply com confirmação mas sem TTY falha fechado
    with patch.object(recover.sys.stdin, "isatty", return_value=False):
        with pytest.raises(ValueError, match="INTERACTIVE_TERMINAL_REQUIRED"):
            recover.execute(docker, root, apply=True, confirm_recovery=True, **kwargs)

    # --apply com confirmação + TTY executa helper interativo montando APENAS identity e identity-backups
    with patch.object(recover.sys.stdin, "isatty", return_value=True), \
         patch.object(recover.sys.stdout, "isatty", return_value=True), \
         patch.object(recover.sys.stderr, "isatty", return_value=True):
        assert recover.execute(docker, root, apply=True, confirm_recovery=True, **kwargs) == 0

    apply_call = docker.helper_calls[-1]
    assert set(apply_call["names"]) == {"identity", "identity-backups"}
    assert "panel" not in apply_call["names"]
    assert apply_call["kwargs"]["terminal"] is True
    assert apply_call["kwargs"]["readonly"] is False
    assert apply_call["kwargs"]["user"] == "10001:10001"
    assert apply_call["kwargs"]["image_id"] == IMAGE_ID


def test_controller_rejects_mismatched_prefix_or_invalid_login(tmp_path):
    root, runtime, names = _setup_runtime(tmp_path)
    docker = _FakeDocker(names)
    with pytest.raises(ValueError, match="EXPLICIT_OPERATIONAL_PREFIX_AUTHORIZATION_REQUIRED"):
        recover.execute(
            docker, root,
            operational_prefix=PREFIX, authorized_operational_prefix="ibd-outro-",
            login=LOGIN, image=IMAGE, image_id=IMAGE_ID, runtime_dir=runtime,
        )
    with pytest.raises(ValueError, match="INVALID_ADMIN_LOGIN"):
        recover.execute(
            docker, root,
            operational_prefix=PREFIX, authorized_operational_prefix=PREFIX,
            login="Admin Com Espaco!", image=IMAGE, image_id=IMAGE_ID, runtime_dir=runtime,
        )


def test_embedded_scripts_compile_and_reject_mismatched_confirmation_in_order(tmp_path):
    """Valida sintaxe dos scripts embarcados e a ordem backup -> getpass -> replace_password."""
    pre = recover.preflight_code("admin")
    rec = recover.recovery_code("admin")
    compile(pre, "<preflight>", "exec")
    compile(rec, "<recovery>", "exec")
    assert rec.index("backup_identity(") < rec.index("getpass.getpass(") < rec.index("store.replace_password(") < rec.index("store.authenticate(")
    assert "PASSWORD_CONFIRMATION_INVALID" in rec
    assert "SESSION_VERSION_NOT_INCREMENTED" in rec
    assert "PREVIOUS_SESSION_STILL_VALID" in rec
    assert "USER_OR_PERMISSIONS_MUTATED" in rec


def test_recovery_code_executes_backup_replaces_password_invalidates_sessions_and_preserves_users(tmp_path):
    """Executa o código real de recuperação contra um banco IdentityStore sintético."""
    pytest.importorskip("argon2")
    from integracao_bd_dominio.identity_store import IdentityStore

    id_dir = tmp_path / "identity"
    bk_dir = tmp_path / "identity-backups"
    id_dir.mkdir(mode=0o700)
    bk_dir.mkdir(mode=0o700)
    db_path = id_dir / "identity.sqlite3"

    store = IdentityStore.initialize(db_path)
    admin = store.bootstrap_admin("admin", "SenhaAntiga!123")
    other = store.create_user(admin.id, "operador", "SenhaOperador!456", actor_version=admin.session_version)
    store.change_permission(admin.id, other.id, module="asos", grant=True, actor_version=admin.session_version)
    store.change_permission(admin.id, other.id, company=6, grant=True, actor_version=admin.session_version)

    old_session_version = admin.session_version
    assert store.is_session_valid(admin.id, old_session_version) is True

    new_secret = "NovaSenhaForte!987654"
    code = recover.recovery_code("admin")
    code = code.replace("Path('/v/identity/identity.sqlite3')", f"Path({str(db_path)!r})")
    code = code.replace("Path('/v/identity-backups')", f"Path({str(bk_dir)!r})")
    code = code.replace("mounted(p.parent)", "pass").replace("mounted(b)", "pass")
    code = code.replace("perms(p.parent, 10001, 10001, 0o700)", "pass")
    code = code.replace("perms(b, 10001, 10001, 0o700)", "pass")

    buf = io.StringIO()
    with patch("getpass.getpass", side_effect=[new_secret, new_secret]), redirect_stdout(buf):
        ns = {}
        exec(code, ns, ns)

    output = buf.getvalue()
    assert "IDENTITY_BACKUP=PASS" in output
    assert "PASSWORD_RECOVERY=PASS; SESSION_VERSION_INCREMENTED=PASS; AUTH_VERIFIED=PASS" in output
    # Nunca vaza senha nem hash Argon2id nos logs
    assert new_secret not in output
    assert "SenhaAntiga" not in output
    assert "$argon2" not in output

    # Backup consistente foi criado em identity-backups
    backups = list(bk_dir.glob("identity-*.sqlite3"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]

    # Nova senha autentica; senha antiga falha; sessão anterior invalidada
    assert store.authenticate("admin", "SenhaAntiga!123") is None
    authed = store.authenticate("admin", new_secret)
    assert authed is not None
    assert authed.id == admin.id
    assert authed.login == "admin"
    assert authed.administrator is True
    assert authed.active is True
    assert authed.session_version == old_session_version + 1
    assert store.is_session_valid(admin.id, old_session_version) is False

    # Demais usuários e permissões 100% preservados
    assert store.authenticate("operador", "SenhaOperador!456") is not None
    assert store.permissions(other.id) == (frozenset({"asos"}), frozenset({6}))
    assert store.permissions(admin.id) == (frozenset(), frozenset())
