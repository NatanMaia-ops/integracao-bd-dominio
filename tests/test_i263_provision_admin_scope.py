"""Testes funcionais direcionados do provisionamento inicial de escopo administrativo."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import i263_prepare_fresh as prepare_fresh
import i263_provision_admin_scope as provision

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
        if "SCOPE_PROVISIONING_PREFLIGHT=PASS" in code:
            return "SCOPE_PROVISIONING_PREFLIGHT=PASS\n"
        return (
            "IDENTITY_BACKUP=PASS arquivo=identity-20261208T140000Z-test.sqlite3 "
            "horario_utc=2026-12-08T14:00:00+00:00 sha256=" + ("a" * 64) + "\n"
            "SCOPE_PROVISIONING=PASS login=admin companies=[6] modules=['asos', 'vacations']\n"
        )


def test_controller_enforces_authorization_preflight_and_readonly_panel(tmp_path, capsys):
    root, runtime, names = _setup_runtime(tmp_path)
    docker = _FakeDocker(names)
    kwargs = dict(
        operational_prefix=PREFIX,
        authorized_operational_prefix=PREFIX,
        login=LOGIN,
        companies=(6,),
        modules=("vacations", "asos"),
        image=IMAGE,
        image_id=IMAGE_ID,
        runtime_dir=runtime,
    )

    # Preflight sem --apply -> exit code 2, tudo readonly
    code = provision.execute(docker, root, apply=False, **kwargs)
    assert code == 2
    assert "SCOPE_PROVISIONING=NOT_EXECUTED" in capsys.readouterr().out
    assert set(docker.helper_calls[0]["names"]) == {"identity", "identity-backups", "panel"}
    assert docker.helper_calls[0]["kwargs"]["readonly"] is True
    assert docker.helper_calls[0]["kwargs"]["user"] == "10001:10001"
    assert docker.helper_calls[0]["kwargs"]["image_id"] == IMAGE_ID

    # --apply sem --confirm-scope-provisioning falha fechado
    with pytest.raises(ValueError, match="EXPLICIT_SCOPE_PROVISIONING_CONFIRMATION_REQUIRED"):
        provision.execute(docker, root, apply=True, confirm_provisioning=False, **kwargs)

    # --apply com confirmação monta panel em readonly_components=("panel",)
    assert provision.execute(docker, root, apply=True, confirm_provisioning=True, **kwargs) == 0
    apply_call = docker.helper_calls[-1]
    assert set(apply_call["names"]) == {"identity", "identity-backups", "panel"}
    assert apply_call["kwargs"]["readonly"] is False
    assert apply_call["kwargs"]["readonly_components"] == ("panel",)
    assert apply_call["kwargs"]["user"] == "10001:10001"


def test_controller_rejects_invalid_params(tmp_path):
    root, runtime, names = _setup_runtime(tmp_path)
    docker = _FakeDocker(names)
    base = dict(
        operational_prefix=PREFIX,
        authorized_operational_prefix=PREFIX,
        login=LOGIN,
        companies=(6,),
        modules=("vacations", "asos"),
        image=IMAGE,
        image_id=IMAGE_ID,
        runtime_dir=runtime,
    )
    with pytest.raises(ValueError, match="EXPLICIT_OPERATIONAL_PREFIX_AUTHORIZATION_REQUIRED"):
        provision.execute(docker, root, **{**base, "authorized_operational_prefix": "ibd-outro-"})
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_MODULES"):
        provision.execute(docker, root, **{**base, "modules": ("admin",)})
    with pytest.raises(ValueError, match="INVALID_OPERATIONAL_COMPANIES"):
        provision.execute(docker, root, **{**base, "companies": (0,)})


def _sample_v3_snapshot(company_id: int = 6):
    return {
        "snapshot_id": str(uuid4()),
        "version": 3,
        "generated_at": "2026-12-08T10:00:00+00:00",
        "fonte_aso": "monitoramento_saude",
        "companies": [{"codi_emp": company_id, "nome_emp": f"Empresa Piloto {company_id}"}],
        "employees": [{
            "codi_emp": company_id,
            "i_empregados": 1,
            "i_filiais": 1,
            "nome": "Colaborador Piloto",
            "situacao_funcional": "ativo",
        }],
        "vacations": [{
            "codi_emp": company_id,
            "i_empregados": 1,
            "i_ferias_aquisitivos": 1,
            "data_inicio": "2025-01-01",
            "data_fim": "2025-12-31",
            "limite_para_gozo": "2026-12-31",
            "situacao": "A",
            "dias_direito": 30,
            "dias_gozados": 0,
            "dias_abono": 0,
        }],
        "certificates": [{
            "codi_emp": company_id,
            "i_empregados": 1,
            "fonte_aso": "monitoramento_saude",
            "id_aso_origem": 1,
            "data": "2026-01-10",
            "tipo": "periodico",
            "data_vencimento": "2027-01-10",
        }],
    }


def test_functional_scope_provisioning_backup_idempotency_and_web_restrictions(tmp_path):
    """Executa o provisionamento real com IdentityStore (Argon2id), backup_identity e snapshot v3."""
    pytest.importorskip("argon2")
    from integracao_bd_dominio.identity_store import IdentityStore
    from integracao_bd_dominio.snapshots import import_snapshot

    id_dir = tmp_path / "identity"
    bk_dir = tmp_path / "identity-backups"
    panel_dir = tmp_path / "panel"
    id_dir.mkdir(mode=0o700)
    bk_dir.mkdir(mode=0o700)
    panel_dir.mkdir(mode=0o750)
    id_db = id_dir / "identity.sqlite3"
    panel_db = panel_dir / "painel.sqlite3"

    import_snapshot(panel_db, _sample_v3_snapshot(6), allow_v3=True)
    panel_sha_before = hashlib.sha256(panel_db.read_bytes()).hexdigest()

    store = IdentityStore.initialize(id_db)
    admin = store.bootstrap_admin("admin", "SenhaAdmin!123")
    other = store.create_user(admin.id, "operador", "SenhaOp!456", actor_version=admin.session_version)
    store.change_permission(admin.id, other.id, module="asos", grant=True, actor_version=admin.session_version)
    assert store.permissions(admin.id) == (frozenset(), frozenset())

    # Restrição da interface web (require_actor_company=True) continua bloqueando admin sem escopo
    with pytest.raises(PermissionError):
        store.change_permission(
            admin.id, admin.id, company=6, grant=True,
            actor_version=admin.session_version, require_actor_company=True,
        )

    def _run(code: str) -> str:
        adapted = code.replace("Path('/v/identity/identity.sqlite3')", f"Path({str(id_db)!r})")
        adapted = adapted.replace("Path('/v/identity-backups')", f"Path({str(bk_dir)!r})")
        adapted = adapted.replace("Path('/v/panel/painel.sqlite3')", f"Path({str(panel_db)!r})")
        adapted = adapted.replace("mounted(id_db.parent)", "pass").replace("mounted(bk_dir)", "pass").replace("mounted(panel_db.parent)", "pass")
        adapted = adapted.replace("perms(id_db.parent, 10001, 10001, 0o700)", "pass")
        adapted = adapted.replace("perms(bk_dir, 10001, 10001, 0o700)", "pass")
        adapted = adapted.replace(
            "require(os.access(panel_db, os.R_OK) and not os.access(panel_db, os.W_OK)\n        and not os.access(panel_db.parent, os.W_OK), 'PANEL_NOT_READONLY')",
            "pass",
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            ns = {}
            exec(adapted, ns, ns)
        return buf.getvalue()

    # 1) Empresa inexistente no snapshot importado -> recusada antes de backup/mutação
    with pytest.raises(RuntimeError, match="COMPANY_NOT_IN_IMPORTED_SNAPSHOT"):
        _run(provision.provision_code("admin", (99,), ("vacations", "asos")))
    assert list(bk_dir.glob("identity-*.sqlite3")) == []
    assert store.permissions(admin.id) == (frozenset(), frozenset())

    # 2) Usuário não-admin -> recusado antes de backup/mutação
    with pytest.raises(RuntimeError, match="ADMIN_USER_NOT_FOUND_OR_INACTIVE"):
        _run(provision.provision_code("operador", (6,), ("vacations", "asos")))
    assert list(bk_dir.glob("identity-*.sqlite3")) == []

    # 3) Provisionamento autorizado para admin (empresa 6, vacations e asos) -> PASS
    out1 = _run(provision.provision_code("admin", (6,), ("vacations", "asos")))
    assert "IDENTITY_BACKUP=PASS" in out1
    assert "SCOPE_PROVISIONING=PASS login=admin companies=[6] modules=['asos', 'vacations']" in out1
    assert store.permissions(admin.id) == (frozenset({"asos", "vacations"}), frozenset({6}))
    assert store.permissions(other.id) == (frozenset({"asos"}), frozenset())
    assert len(list(bk_dir.glob("identity-*.sqlite3"))) == 1
    with sqlite3.connect(next(bk_dir.glob("identity-*.sqlite3"))) as bconn:
        assert bconn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]

    # 4) Segunda execução (idempotência) -> PASS com escopo idêntico e painel intocado
    out2 = _run(provision.provision_code("admin", (6,), ("vacations", "asos")))
    assert "SCOPE_PROVISIONING=PASS login=admin companies=[6] modules=['asos', 'vacations']" in out2
    assert store.permissions(admin.id) == (frozenset({"asos", "vacations"}), frozenset({6}))
    assert store.permissions(other.id) == (frozenset({"asos"}), frozenset())
    assert hashlib.sha256(panel_db.read_bytes()).hexdigest() == panel_sha_before
