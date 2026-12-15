"""Permissões sintéticas individuais para páginas, PDFs e dashboard."""

import sqlite3
from io import BytesIO

import pytest
from pypdf import PdfReader

from integracao_bd_dominio.demo_data import DemoSource
from test_individual_auth import auth, login


@pytest.mark.parametrize("modules", [(), ("vacations",), ("asos",), ("vacations", "asos")])
def test_modules_dashboard_pages_and_pdf(auth, modules):
    store, admin, user, client = auth
    for module in modules:
        store.change_permission(admin.id, user.id, module=module, grant=True)
    store.change_permission(admin.id, user.id, company=1, grant=True)
    assert login(client).status_code == 303
    dashboard = client.get("/").text
    for module in ("vacations", "asos"):
        permitted = module in modules
        assert (f'href="/{module}' in dashboard) == permitted
        for suffix in ("", ".pdf"):
            response = client.get(f"/{module}{suffix}?company=1")
            assert response.status_code == (200 if permitted else 403)
            if permitted:
                text = (" ".join(p.extract_text() for p in PdfReader(BytesIO(response.content)).pages)
                        if suffix else response.text)
                assert "Pessoa Fictícia A" in text
                assert "Pessoa Fictícia B" not in text
                denied = client.get(f"/{module}{suffix}?company=2")
                assert denied.status_code == 200
                denied_text = (" ".join(p.extract_text() for p in PdfReader(BytesIO(denied.content)).pages)
                               if suffix else denied.text)
                assert "Pessoa Fictícia B" not in denied_text
    assert ("Férias próximas do prazo" in dashboard) == ("vacations" in modules)
    assert ("ASOs vencidos" in dashboard) == ("asos" in modules)
    assert "Empresa Exemplo B" not in dashboard


@pytest.mark.parametrize("kind", ["module", "company"])
def test_revocation_effect_next_request(auth, kind):
    store, admin, user, client = auth
    store.change_permission(admin.id, user.id, module="vacations", grant=True)
    store.change_permission(admin.id, user.id, company=1, grant=True)
    assert login(client).status_code == 303
    assert "Pessoa Fictícia A" in client.get("/vacations?company=1").text
    if kind == "module":
        store.change_permission(admin.id, user.id, module="vacations", grant=False)
    else:
        store.change_permission(admin.id, user.id, company=1, grant=False)
    assert client.get("/vacations?company=1", follow_redirects=False).status_code == 303
    assert login(client).status_code == 303
    response = client.get("/vacations?company=1")
    assert response.status_code == (403 if kind == "module" else 200)
    assert "Pessoa Fictícia A" not in response.text


def test_permission_read_failure_denies(auth, monkeypatch):
    store, admin, user, client = auth
    store.change_permission(admin.id, user.id, module="vacations", grant=True)
    store.change_permission(admin.id, user.id, company=1, grant=True)
    assert login(client).status_code == 303
    def failure(*args):
        raise sqlite3.OperationalError("synthetic failure")
    monkeypatch.setattr(type(store), "session_authorization", failure)
    for path in ("/", "/vacations", "/vacations.pdf"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert "Pessoa Fictícia A" not in response.text


@pytest.mark.parametrize("allowed,forbidden_method", [
    ("vacations", "certificates"), ("asos", "vacations"), (None, "vacations"),
])
def test_dashboard_does_not_query_unpermitted_module(auth, monkeypatch, allowed, forbidden_method):
    store, admin, user, client = auth
    store.change_permission(admin.id, user.id, company=1, grant=True)
    if allowed:
        store.change_permission(admin.id, user.id, module=allowed, grant=True)
    def forbidden(*args):
        raise AssertionError("módulo não autorizado foi consultado")
    monkeypatch.setattr(DemoSource, forbidden_method, forbidden)
    assert login(client).status_code == 303
    assert client.get("/").status_code == 200
