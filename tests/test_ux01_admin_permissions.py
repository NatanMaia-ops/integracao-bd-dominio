"""UX-01: listagem compacta e permissões em lote (identidades e dados exclusivamente sintéticos)."""

import re
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_individual_auth import login
from test_me02_sync_import import company_part, make_snapshot

from integracao_bd_dominio import admin_permissions
from integracao_bd_dominio.identity_store import IdentityStore, StateConflictError
from integracao_bd_dominio.snapshots import import_company_snapshot
from integracao_bd_dominio.web import create_app

ALL = tuple(range(1, 132))


def seed(db, codes):
    parts = [company_part(code, employees=1, name=f"Empresa Sintetica {code}") for code in codes]
    import_company_snapshot(db, make_snapshot(parts, at=datetime.now(UTC) - timedelta(minutes=5)),
                            authorized_companies=tuple(codes), verified_sha256=uuid4().hex * 2)


@pytest.fixture
def env(monkeypatch, tmp_path):
    db = tmp_path / "panel.sqlite3"
    seed(db, ALL)
    store = IdentityStore.initialize(tmp_path / "identity.sqlite3")
    admin = store.bootstrap_admin("admin", "synthetic-admin")
    for code in ALL:
        store.change_permission(admin.id, admin.id, company=code, grant=True)
    alice = store.create_user(admin.id, "alice", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "individual")
    monkeypatch.setenv("IBD_IDENTITY_SQLITE_PATH", str(store.path))
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(db))
    monkeypatch.setenv("IBD_WEB_USER", "legacy")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "legacy-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", "{}")
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    app = create_app()

    def client(user="admin", password="synthetic-admin"):
        c = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        assert login(c, user, password).status_code == 303
        return c

    return store, admin, alice, client, db


class Page:
    def __init__(self, client, user_id, response):
        self.client, self.user_id, self.response = client, user_id, response
        self.text = response.text

    @property
    def status_code(self):
        return self.response.status_code

    @property
    def csrf(self):
        return re.search(r'name="csrf" value="([^"]+)"', self.text).group(1)

    @property
    def token(self):
        return re.search(r'name="token" value="([0-9a-f]{32})"', self.text).group(1)

    @property
    def checked(self):
        return {int(m) for m in re.findall(r'name="sel" value="(\d+)" checked', self.text)}

    @property
    def hidden(self):
        return {int(m) for m in re.findall(r'<input type="hidden" name="sel" value="(\d+)">', self.text)}

    @property
    def selected(self):
        return self.checked | self.hidden

    @property
    def shown(self):
        return {int(m) for m in re.findall(r'type="checkbox" name="sel" value="(\d+)"', self.text)}


def open_page(client, user_id, q=""):
    return Page(client, user_id, client.get(f"/admin/users/{user_id}/permissions", params={"q": q} if q else None))


def raw_post(client, user_id, pairs, **kwargs):
    headers = {"content-type": "application/x-www-form-urlencoded", **kwargs.pop("headers", {})}
    return client.post(f"/admin/users/{user_id}/permissions", content=urlencode(pairs).encode(),
                       headers=headers, follow_redirects=False)


def step(page, name, *, selected=None, modules=(), q="", **extra):
    selected = page.selected if selected is None else selected
    pairs = [("csrf", page.csrf), ("token", page.token), ("step", name), ("q", q)]
    pairs += [("sel", str(c)) for c in sorted(selected)] + [("mod", m) for m in modules] + list(extra.items())
    response = raw_post(page.client, page.user_id, pairs)
    return Page(page.client, page.user_id, response) if response.status_code == 200 else response


def mods_of(page):
    return sorted(re.findall(r'name="mod" value="(\w+)" checked', page.text))


def apply(page, selected, modules=(), token=None):
    pairs = [("csrf", page.csrf), ("token", token or page.token), ("step", "apply"), ("confirm", "yes")]
    pairs += [("sel", str(c)) for c in sorted(selected)] + [("mod", m) for m in modules]
    return raw_post(page.client, page.user_id, pairs)


# --- UX-01A -----------------------------------------------------------------------------------

def test_listing_is_compact_with_131_companies_and_searchable(env):
    store, admin, alice, client, _ = env
    for code in (1, 2, 3):
        store.change_permission(admin.id, alice.id, company=code, grant=True)
    store.change_permission(admin.id, alice.id, module="asos", grant=True)
    page = client("admin", "synthetic-admin").get("/admin/users").text
    assert "<strong>131</strong> empresas" in page and "<strong>3</strong> empresas" in page
    assert 'class="scope-pill">1 ' not in page and page.count("scope-pill") < 6   # só módulos; nenhuma etiqueta de empresa
    assert "Ativo" in page and "Administrador" in page and "ASOs" in page
    assert "Gerenciar permissões em lote" in page and "Selecione uma empresa" not in page
    assert len(page) < 120_000
    found = client("admin", "synthetic-admin").get("/admin/users", params={"q": "sintetica 130"}).text
    assert "admin" in found and 'class="cell-strong">alice' not in found
    by_code = client("admin", "synthetic-admin").get("/admin/users", params={"q": "2"}).text
    assert 'class="cell-strong">alice' in by_code and "company-match" in by_code
    assert client("admin", "synthetic-admin").get("/admin/users", params={"q": "x" * 101}).status_code == 400


def test_page_keeps_strict_csp_without_script(env):
    store, admin, alice, client, _ = env
    response = client().get(f"/admin/users/{alice.id}/permissions")
    assert "script-src 'none'" in response.headers["content-security-policy"]
    assert "<script" not in response.text.lower() and "onclick" not in response.text.lower()


# --- UX-01B / UX-01C: fluxo, seleção e aplicação -----------------------------------------------

def test_initial_state_and_batch_grant_revoke_preserve_unchanged(env):
    store, admin, alice, client, _ = env
    for code in (1, 2, 3, 4):
        store.change_permission(admin.id, alice.id, company=code, grant=True)
    store.change_permission(admin.id, alice.id, module="vacations", grant=True)
    c = client()
    page = open_page(c, alice.id)
    assert page.selected == {1, 2, 3, 4} and len(page.shown) == 131 and mods_of(page) == ["vacations"]
    before = store.get_user(alice.id).session_version
    wanted = {3, 4, 5, 6, 7}
    preview = step(page, "preview", selected=wanted, modules=("vacations", "asos"))
    assert "Concessões (4)" in preview.text and "Revogações (2)" in preview.text   # 5,6,7 + módulo ASOs; 1,2
    assert store.permissions(alice.id) == (frozenset({"vacations"}), frozenset({1, 2, 3, 4}))
    response = apply(page, wanted, ("vacations", "asos"))
    assert response.status_code == 303 and response.headers["location"] == "/admin/users?updated=1"
    assert store.permissions(alice.id) == (frozenset({"vacations", "asos"}), frozenset(wanted))
    assert store.get_user(alice.id).session_version == before + 1       # uma única invalidação


def test_grant_only_does_not_invalidate_sessions(env):
    store, admin, alice, client, _ = env
    page = open_page(client(), alice.id)
    before = store.get_user(alice.id).session_version
    assert apply(page, {5, 6}, ("asos",)).status_code == 303
    assert store.get_user(alice.id).session_version == before


def test_select_all_current_companies_131_and_no_future_grant(env):
    store, admin, alice, client, db = env
    page = open_page(client(), alice.id)
    page = step(page, "select_all")
    assert page.selected == set(ALL) and "131</strong>&nbsp;selecionadas de 131" in page.text
    preview = step(page, "preview")
    assert "Concessões (131)" in preview.text
    assert apply(page, set(ALL)).status_code == 303
    assert store.permissions(alice.id)[1] == frozenset(ALL)
    seed(db, tuple(ALL) + (132,))
    assert 132 not in store.permissions(alice.id)[1]
    assert 132 not in open_page(client(), alice.id).selected


def test_search_filtered_selection_and_persistence_across_filters(env):
    store, admin, alice, client, _ = env
    for code in (90, 100):
        store.change_permission(admin.id, alice.id, company=code, grant=True)
    page = open_page(client(), alice.id)
    filtered = step(page, "filter", q="Sintetica 13")                       # 13, 130, 131
    assert filtered.shown == {13, 130, 131} and filtered.selected == {90, 100} and filtered.hidden == {90, 100}
    assert "Selecionar os 3 resultados filtrados" in filtered.text
    picked = step(filtered, "select_filtered", q="Sintetica 13")
    assert picked.selected == {13, 130, 131, 90, 100}
    other = step(picked, "select_filtered", q="Sintetica 7")              # 7, 70..79 acumulam
    assert other.selected == {13, 130, 131, 90, 100, 7, *range(70, 80)}
    assert step(other, "filter", q="").shown == set(ALL) and step(other, "filter", q="").selected == other.selected
    by_code = step(page, "select_filtered", q="12", selected=set())
    assert by_code.selected == {c for c in ALL if "12" in str(c) or "12" in f"empresa sintetica {c}"}
    cleared = step(other, "clear")
    assert cleared.selected == set() and "0</strong>&nbsp;selecionadas" in cleared.text
    assert step(page, "filter", q="nada-corresponde").shown == set()


def test_intermediate_steps_never_persist_anything(env):
    store, admin, alice, client, db = env
    store.change_permission(admin.id, alice.id, company=1, grant=True)
    page = open_page(client(), alice.id)
    snapshot = lambda: (store.permissions(alice.id), store.get_user(alice.id).session_version)  # noqa: E731
    initial = snapshot()
    for name in ("filter", "select_filtered", "select_all", "clear", "preview"):
        assert step(page, name, selected={9, 10}, modules=("asos",), q="Sintetica 9").status_code == 200
        assert snapshot() == initial
    dump = sqlite3.connect(store.path).execute("SELECT count(*) FROM user_company_permissions").fetchone()[0]
    assert dump == 131 + 1                                                    # admin + alice


def test_batch_without_effective_changes(env):
    store, admin, alice, client, _ = env
    store.change_permission(admin.id, alice.id, company=1, grant=True)
    page = open_page(client(), alice.id)
    preview = step(page, "preview")
    assert "Nenhuma alteração efetiva" in preview.text and 'name="confirm"' not in preview.text
    before = store.get_user(alice.id).session_version
    response = apply(page, {1})
    assert response.status_code == 303 and response.headers["location"] == "/admin/users?updated=none"
    assert store.get_user(alice.id).session_version == before
    assert "Nenhuma alteração efetiva" in client().get("/admin/users?updated=none").text


def test_confirmation_is_required(env):
    store, admin, alice, client, _ = env
    page = open_page(client(), alice.id)
    pairs = [("csrf", page.csrf), ("token", page.token), ("step", "apply"), ("sel", "5")]
    assert raw_post(page.client, alice.id, pairs).status_code == 400
    assert raw_post(page.client, alice.id, pairs + [("confirm", "no")]).status_code == 400
    assert store.permissions(alice.id) == (frozenset(), frozenset())


# --- Escopo do ator, permissões invisíveis e autorização ----------------------------------------

def make_scoped_admin(store, admin, scope, name="admin2"):
    other = store.create_user(admin.id, name, "synthetic-admin-2")
    store.set_administrator(admin.id, other.id, True)
    for code in scope:
        store.change_permission(admin.id, other.id, company=code, grant=True)
    return other


def test_invisible_permissions_are_preserved_and_not_revealed(env):
    store, admin, alice, client, _ = env
    admin2 = make_scoped_admin(store, admin, (1, 2, 3))
    for code in (1, 2, 50, 60):
        store.change_permission(admin.id, alice.id, company=code, grant=True)
    c = client("admin2", "synthetic-admin-2")
    page = open_page(c, alice.id)
    assert page.selected == {1, 2} and page.shown == {1, 2, 3}
    assert "Sintetica 50" not in page.text and "Sintetica 60" not in page.text and "value=\"50\"" not in page.text
    assert apply(page, {3}).status_code == 303
    assert store.permissions(alice.id)[1] == frozenset({3, 50, 60})
    assert apply(open_page(c, alice.id), set()).status_code == 303
    assert store.permissions(alice.id)[1] == frozenset({50, 60})
    # ID fora do escopo do ator (existe no snapshot) é rejeitado sem efeito
    fresh = open_page(c, alice.id)
    assert raw_post(c, alice.id, [("csrf", fresh.csrf), ("token", fresh.token), ("step", "apply"),
                                  ("confirm", "yes"), ("sel", "50")]).status_code == 400
    assert store.permissions(alice.id)[1] == frozenset({50, 60})
    assert admin2.id  # silencia lint


def test_ids_are_validated_against_pinned_snapshot_catalog(env):
    store, admin, alice, client, _ = env
    store.change_permission(admin.id, admin.id, company=999, grant=True)    # ator autorizado, mas inexistente no snapshot
    page = open_page(client(), alice.id)
    bad = raw_post(page.client, alice.id, [("csrf", page.csrf), ("token", page.token), ("step", "apply"),
                                           ("confirm", "yes"), ("sel", "999"), ("sel", "5")])
    assert bad.status_code == 400 and store.permissions(alice.id)[1] == frozenset()
    token = store.permission_state(admin.id, alice.id).token
    with pytest.raises(ValueError):
        store.apply_permission_batch(admin.id, alice.id, companies={999, 5}, modules=set(), token=token,
                                     catalog=set(ALL), actor_version=store.get_user(admin.id).session_version)
    assert store.permissions(alice.id)[1] == frozenset()


def test_unauthorized_users_and_invalid_requests(env):
    store, admin, alice, client, _ = env
    common = client("alice", "synthetic-password")
    assert common.get(f"/admin/users/{alice.id}/permissions").status_code == 403
    assert common.post(f"/admin/users/{alice.id}/permissions", content=b"step=apply").status_code == 403
    assert TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
                      ).get(f"/admin/users/{alice.id}/permissions", follow_redirects=False).status_code == 303
    page = open_page(client(), alice.id)
    pairs = [("csrf", "bad"), ("token", page.token), ("step", "apply"), ("confirm", "yes"), ("sel", "5")]
    assert raw_post(page.client, alice.id, pairs).status_code == 403
    good = [("csrf", page.csrf), ("token", page.token), ("step", "apply"), ("confirm", "yes"), ("sel", "5")]
    assert raw_post(page.client, alice.id, good, headers={"origin": "http://evil.example"}).status_code == 403
    assert raw_post(page.client, "no-such-user", good).status_code == 404
    assert page.client.get("/admin/users/no-such-user/permissions").status_code == 404
    assert store.permissions(alice.id) == (frozenset(), frozenset())


def test_demoted_actor_is_rejected(env):
    store, admin, alice, client, _ = env
    admin2 = make_scoped_admin(store, admin, (1, 2))
    c = client("admin2", "synthetic-admin-2")
    page = open_page(c, alice.id)
    store.set_administrator(admin.id, admin2.id, False)
    response = apply(page, {1})                       # sessão do ator invalidada: nada é aplicado
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert store.permissions(alice.id)[1] == frozenset()
    with pytest.raises(PermissionError):              # e o store também recusa por si só
        store.apply_permission_batch(admin2.id, alice.id, companies={1}, modules=set(), token=page.token,
                                     catalog=set(ALL), actor_version=store.get_user(admin2.id).session_version)


BAD_FORMS = [
    ("campo inesperado", [("extra", "1")]),
    ("csrf duplicado", [("csrf", "x")]),
    ("token duplicado", [("token", "0" * 32)]),
    ("empresa duplicada", [("sel", "5"), ("sel", "5")]),
    ("empresa inválida", [("sel", "abc")]),
    ("empresa negativa", [("sel", "-1")]),
    ("empresa enorme", [("sel", "9" * 20)]),
    ("módulo desconhecido", [("mod", "admin")]),
    ("módulo duplicado", [("mod", "asos"), ("mod", "asos")]),
    ("confirm fora do apply", [("confirm", "yes")]),
    ("busca longa", [("q", "x" * 101)]),
    ("busca com controle", [("q", "a\x00b")]),
]


@pytest.mark.parametrize("label,extra", BAD_FORMS, ids=[label for label, _ in BAD_FORMS])
def test_rejects_unexpected_duplicate_and_invalid_fields(env, label, extra):
    store, admin, alice, client, _ = env
    page = open_page(client(), alice.id)
    base = [("csrf", page.csrf), ("token", page.token), ("step", "preview"), ("q", "")]
    if label == "busca longa":
        base = [item for item in base if item[0] != "q"]
    assert raw_post(page.client, alice.id, base + extra).status_code == 400
    assert store.permissions(alice.id) == (frozenset(), frozenset())


def test_rejects_malformed_and_oversized_forms(env):
    store, admin, alice, client, _ = env
    page = open_page(client(), alice.id)
    ok = [("csrf", page.csrf), ("token", page.token), ("step", "preview")]
    assert raw_post(page.client, alice.id, ok).status_code == 200
    assert raw_post(page.client, alice.id, [("csrf", page.csrf), ("token", "short"), ("step", "preview")]).status_code == 400
    assert raw_post(page.client, alice.id, [("csrf", page.csrf), ("token", page.token), ("step", "delete")]).status_code == 400
    assert raw_post(page.client, alice.id, [("csrf", page.csrf), ("step", "preview")]).status_code == 400
    assert page.client.post(f"/admin/users/{alice.id}/permissions", content=b"", headers={
        "content-type": "application/x-www-form-urlencoded"}).status_code == 400
    assert page.client.post(f"/admin/users/{alice.id}/permissions", data={"csrf": page.csrf},
                            files={"f": ("f", b"x")}).status_code == 400
    huge = ok + [("sel", str(n)) for n in range(admin_permissions.MAX_SELECTION + 1)]
    assert raw_post(page.client, alice.id, huge).status_code in (400, 413)
    over_body = ok + [("pad", "y" * admin_permissions.MAX_BODY_BYTES)]
    assert raw_post(page.client, alice.id, over_body).status_code == 400
    many = ok + [("sel", "1")] * (admin_permissions.MAX_FORM_FIELDS + 1)
    assert raw_post(page.client, alice.id, many).status_code == 400
    assert store.permissions(alice.id) == (frozenset(), frozenset())


# --- Estado concorrente, atomicidade -------------------------------------------------------------

def test_stale_token_after_another_admin_change_is_rejected(env):
    store, admin, alice, client, _ = env
    admin2 = make_scoped_admin(store, admin, ALL)
    page = open_page(client(), alice.id)
    store.change_permission(admin2.id, alice.id, company=9, grant=True)
    assert step(page, "preview", selected={5}).status_code == 409
    response = apply(page, {5})
    assert response.status_code == 409 and "Nada foi aplicado" in response.text
    assert store.permissions(alice.id)[1] == frozenset({9})


def test_actor_scope_change_between_preview_and_confirmation(env):
    store, admin, alice, client, _ = env
    admin2 = make_scoped_admin(store, admin, (1, 2))
    c = client("admin2", "synthetic-admin-2")
    page = open_page(c, alice.id)
    assert step(page, "preview", selected={1, 2}).status_code == 200
    store.change_permission(admin.id, admin2.id, company=3, grant=True)       # escopo cresce: token diverge
    assert apply(page, {1, 2}).status_code == 409
    assert store.permissions(alice.id)[1] == frozenset()
    page = open_page(c, alice.id)
    store.change_permission(admin.id, admin2.id, company=2, grant=False)      # escopo encolhe: sessão invalidada
    response = apply(page, {1, 2})
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert store.permissions(alice.id)[1] == frozenset()
    token = page.token
    with pytest.raises(StateConflictError):                                   # e, direto no store, o token diverge
        store.apply_permission_batch(admin2.id, alice.id, companies={1, 2}, modules=set(), token=token,
                                     catalog=set(ALL), actor_version=store.get_user(admin2.id).session_version)
    assert store.permissions(alice.id)[1] == frozenset()


def test_two_admins_racing_with_same_baseline_only_one_wins(env):
    store, admin, alice, client, _ = env
    admin2 = make_scoped_admin(store, admin, ALL)
    versions = {admin.id: store.get_user(admin.id).session_version, admin2.id: store.get_user(admin2.id).session_version}
    token = store.permission_state(admin.id, alice.id).token
    barrier = Barrier(2)

    def run(job):
        actor, companies = job
        barrier.wait()
        try:
            store.apply_permission_batch(actor, alice.id, companies=companies, modules=set(), token=token,
                                         catalog=set(ALL), actor_version=versions[actor])
            return "ok"
        except StateConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [(admin.id, {1, 2}), (admin2.id, {3, 4})]))
    assert sorted(results) == ["conflict", "ok"]
    assert store.permissions(alice.id)[1] in (frozenset({1, 2}), frozenset({3, 4}))


def test_store_batch_is_atomic_on_midway_failure(env):
    store, admin, alice, client, _ = env
    for code in (7, 8):
        store.change_permission(admin.id, alice.id, company=code, grant=True)
    with sqlite3.connect(store.path) as db:
        db.execute("CREATE TRIGGER boom BEFORE DELETE ON user_company_permissions WHEN old.company_id=8 "
                   "BEGIN SELECT RAISE(ABORT,'boom'); END")
    state = store.permission_state(admin.id, alice.id)
    before = store.get_user(alice.id).session_version
    with pytest.raises(sqlite3.Error):
        store.apply_permission_batch(admin.id, alice.id, companies={7, 20, 21}, modules={"asos"}, token=state.token,
                                     catalog=set(ALL), actor_version=store.get_user(admin.id).session_version)
    assert store.permissions(alice.id) == (frozenset(), frozenset({7, 8}))
    assert store.get_user(alice.id).session_version == before


def test_store_rejects_invalid_ids_without_partial_changes(env):
    store, admin, alice, client, _ = env
    state = store.permission_state(admin.id, alice.id)
    version = store.get_user(admin.id).session_version
    for bad in ({5, -1}, {5, "6"}, {5, True}, {5, 2**63}):
        with pytest.raises((ValueError, TypeError)):
            store.apply_permission_batch(admin.id, alice.id, companies=bad, modules=set(), token=state.token,
                                         catalog=set(ALL), actor_version=version)
    with pytest.raises(ValueError):
        store.apply_permission_batch(admin.id, alice.id, companies={5}, modules={"bogus"}, token=state.token,
                                     catalog=set(ALL), actor_version=version)
    with pytest.raises(PermissionError):
        store.apply_permission_batch(admin.id, alice.id, companies={5}, modules=set(), token=state.token,
                                     catalog=set(ALL), actor_version=None)
    with pytest.raises(PermissionError):
        store.apply_permission_batch(alice.id, alice.id, companies={5}, modules=set(), token=state.token,
                                     catalog=set(ALL), actor_version=1)
    with pytest.raises(ValueError):
        store.apply_permission_batch(admin.id, "ghost", companies={5}, modules=set(), token=state.token,
                                     catalog=set(ALL), actor_version=version)
    assert store.permissions(alice.id) == (frozenset(), frozenset())


# --- Compatibilidade --------------------------------------------------------------------------

def test_individual_endpoints_remain_available(env):
    store, admin, alice, client, _ = env
    c = client()
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/admin/users").text).group(1)
    for data in ({"action": "company", "company": "5", "value": "grant"}, {"action": "module", "module": "asos", "value": "grant"}):
        response = c.post("/admin/users", data={"csrf": csrf, "user_id": alice.id, **data}, follow_redirects=False)
        assert response.status_code == 303
    assert store.permissions(alice.id) == (frozenset({"asos"}), frozenset({5}))
