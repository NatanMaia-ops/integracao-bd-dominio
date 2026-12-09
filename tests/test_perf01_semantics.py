"""PERF-01: semântica de login/health com snapshot ilegível e isolamento de falhas das contagens."""

import re
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_me02_sync_import import company_part, make_snapshot

from integracao_bd_dominio import stored_data
from integracao_bd_dominio.company_access import AuthorizedSource
from integracao_bd_dominio.identity_store import IdentityStore
from integracao_bd_dominio.report_rules import functional_status
from integracao_bd_dominio.snapshots import import_company_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app

CODES = (1, 2, 3)
LOGIN, PASSWORD = "alice", "synthetic-password"


@pytest.fixture(scope="module")
def good_db(tmp_path_factory):
    db = tmp_path_factory.mktemp("sem") / "good.sqlite3"
    parts = []
    for code in CODES:
        rows = company_part(code, employees=2, name=f"Empresa Sintetica {code}")
        for emp in rows["employees"]:
            emp["situacao_funcional"] = "ativo"
        parts.append(rows)
    import_company_snapshot(db, make_snapshot(parts, at=datetime.now(UTC) - timedelta(minutes=5)),
                            authorized_companies=CODES, verified_sha256=uuid4().hex * 2)
    return db


def damage(kind, db):
    if kind == "garbage":
        db.write_bytes(b"isto nao e um banco sqlite" * 100)
        return
    with sqlite3.connect(db) as c:
        if kind == "incompatible_version":
            c.execute("UPDATE snapshot_meta SET version = 3")  # v3 desabilitado no ambiente
        elif kind == "corrupt_row":
            c.execute("UPDATE snapshot_rows SET payload = '{' WHERE rowid = (SELECT MIN(rowid) FROM snapshot_rows WHERE kind='employees')")
        elif kind == "missing_meta":
            c.execute("DROP TABLE snapshot_meta")
    sqlite3.connect(db).close()


@pytest.fixture
def env(monkeypatch, tmp_path, good_db):
    store = IdentityStore.initialize(tmp_path / "identity.sqlite3")
    admin = store.bootstrap_admin("admin", "synthetic-admin")
    alice = store.create_user(admin.id, LOGIN, PASSWORD)
    for module in ("vacations", "asos"):
        store.change_permission(admin.id, alice.id, module=module, grant=True)
    store.change_permission(admin.id, admin.id, company=1, grant=True)
    store.change_permission(admin.id, alice.id, company=1, grant=True)
    bob = store.create_user(admin.id, "bob", PASSWORD)  # sem módulos
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "individual")
    monkeypatch.setenv("IBD_IDENTITY_SQLITE_PATH", str(store.path))
    monkeypatch.setenv("IBD_WEB_USER", "legacy")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "legacy-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "synthetic-session-secret-0123456789abcdef")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"alice":[1]}')
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.delenv("IBD_ALLOW_SNAPSHOT_V3", raising=False)

    def build(kind=None):
        db = tmp_path / "panel.sqlite3"
        shutil.copy(good_db, db)
        if kind:
            damage(kind, db)
        monkeypatch.setenv("IBD_SQLITE_PATH", str(db))
        return TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
                          raise_server_exceptions=False)

    build.store, build.alice, build.bob = store, alice, bob
    return build


def sign_in(client, user=LOGIN):
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    return client.post("/login", data={"user": user, "password": PASSWORD, "csrf": token}, follow_redirects=False)


DATA_PATHS = ("/", "/vacations", "/asos?company=1", "/vacations.pdf", "/asos.pdf?company=1")
DAMAGE = ("garbage", "incompatible_version", "corrupt_row", "missing_meta")


@pytest.mark.parametrize("kind", DAMAGE)
def test_unreadable_snapshot_keeps_data_pages_and_health_failing_closed(env, kind):
    client = env(kind)
    # login e autenticação independem do snapshot (identidade vem de outro banco)
    assert client.get("/login").status_code == 200
    assert sign_in(client).status_code == 303
    for path in DATA_PATHS:
        response = client.get(path)
        assert response.status_code == 500, (kind, path)
        assert "Empresa Sintetica" not in response.text and "Pessoa" not in response.text
    # monitoramento: /health continua refletindo a leitura do snapshot (healthcheck do contêiner)
    assert client.get("/health").status_code == 500


def test_health_contract_is_unchanged_on_a_readable_snapshot(env):
    client = env()
    response = client.get("/health")
    assert response.status_code == 200 and response.json() == {"status": "ok", "mode": "persistent"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("kind", DAMAGE)
def test_authentication_and_authorization_are_independent_of_the_snapshot(env, kind):
    client = env(kind)
    assert sign_in(client, "alice").status_code == 303
    wrong = TestClient(client.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), raise_server_exceptions=False)
    token = re.search(r'name="csrf" value="([^"]+)"', wrong.get("/login").text).group(1)
    bad = wrong.post("/login", data={"user": LOGIN, "password": "errada-errada", "csrf": token})
    assert bad.status_code == 401 and "Credenciais inválidas" in bad.text
    assert wrong.get("/vacations", follow_redirects=False).status_code == 303   # anônimo: login, sem tocar nos dados
    # sem módulo: 403 decidido antes de qualquer leitura do snapshot
    other = TestClient(client.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), raise_server_exceptions=False)
    assert sign_in(other, "bob").status_code == 303
    assert other.get("/vacations").status_code == 403 and other.get("/asos.pdf").status_code == 403
    # usuário desativado perde a sessão mesmo com o snapshot ilegível
    admin = env.store.get_by_login("admin")
    env.store.set_active(admin.id, env.alice.id, False, actor_version=admin.session_version)
    assert client.get("/vacations", follow_redirects=False).status_code == 303


# --- Isolamento de falhas das contagens (ValueError confinado à empresa) ---------------------

def poisoned(db, company, scope):
    pinned = StoredSource(db).for_request()
    for row in pinned._pinned_snapshot["employees"]:
        if row["codi_emp"] == company:
            row["situacao_funcional"] = "invalida"
            break
    return pinned, AuthorizedSource(pinned, frozenset(scope))


def oracle(snapshot, scope, company):
    """Comportamento anterior: varredura por empresa permitida; falha só se ela tiver valor inválido."""
    permitted = set(scope) & {r["codi_emp"] for r in snapshot["companies"]}
    if company is not None:
        permitted &= {company}
    try:
        return sum(sum((r["codi_emp"] == key) and functional_status(r["situacao_funcional"]) == "desconhecida"
                       for r in snapshot["employees"]) for key in permitted)
    except ValueError:
        return "falha"


@pytest.mark.parametrize("bad", CODES)
@pytest.mark.parametrize("scope", [(), (1,), (2,), (1, 3), CODES])
@pytest.mark.parametrize("company", [None, 1, 2, 3, 99])
def test_invalid_status_failure_is_confined_to_the_company_scanned_like_before(good_db, bad, scope, company):
    pinned, authorized = poisoned(good_db, bad, scope)
    expected = oracle(pinned._pinned_snapshot, scope, company)
    try:
        got = authorized.unknown_employee_count(company=company)
    except ValueError:
        got = "falha"
    assert got == expected
    assert (expected == "falha") == (bad in scope and company in (None, bad))


def test_company_status_rows_are_not_affected_by_an_invalid_status(good_db):
    pinned, _ = poisoned(good_db, 2, CODES)
    assert {row["id"]: row["employees"] for row in pinned.company_status_rows(CODES)} == {1: 2, 2: 2, 3: 2}


def test_unauthorized_company_with_invalid_status_does_not_break_authorized_counts(good_db):
    _, authorized = poisoned(good_db, 2, (1,))
    assert authorized.unknown_employee_count() == 0 and authorized.unknown_employee_count(company=1) == 0
    _, own = poisoned(good_db, 1, (1,))
    with pytest.raises(ValueError):
        own.unknown_employee_count()  # empresa própria inválida: continua falhando fechado


def test_import_is_the_gate_for_invalid_functional_status(tmp_path):
    from integracao_bd_dominio.snapshots import SnapshotRejected
    rows = company_part(1, employees=1)
    rows["employees"][0]["situacao_funcional"] = "invalida"
    with pytest.raises(SnapshotRejected):
        import_company_snapshot(tmp_path / "p.sqlite3", make_snapshot([rows], at=datetime.now(UTC) - timedelta(minutes=5)),
                                authorized_companies=(1,), verified_sha256=uuid4().hex * 2)
    assert not (tmp_path / "p.sqlite3").exists() or not stored_data.load_snapshot(tmp_path / "p.sqlite3")
