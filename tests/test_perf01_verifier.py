"""Verificador de staging: o escopo declarado do usuário tem de coincidir com o escopo real (PERF-01)."""

import inspect
import io
import secrets
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from integracao_bd_dominio.identity_store import IdentityStore
from integracao_bd_dominio.snapshots import import_company_snapshot
from integracao_bd_dominio.web import create_app
from scripts.devops import a1_common, verify_deployed_staging

PASSWORD = "synthetic-pass-123"


def published_snapshot():
    """Mesmo conteúdo que HTTPS_SEND_SCRIPT publica: empresas 1 e 2, férias só na 1, ASOs nas duas."""
    return {
        "snapshot_id": str(uuid4()), "version": 3, "generated_at": datetime.now(UTC).isoformat(),
        "fonte_aso": "monitoramento_saude",
        "companies": [{"codi_emp": 1, "nome_emp": "Empresa Sintetica Um", "cnpj": "11222333000181"},
                      {"codi_emp": 2, "nome_emp": "Empresa Sintetica Dois", "cnpj": "11444777000161"}],
        "employees": [
            {"codi_emp": 1, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa Sintetica Um", "situacao_funcional": "ativo"},
            {"codi_emp": 2, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa Sintetica Dois", "situacao_funcional": "ativo"},
            {"codi_emp": 1, "i_empregados": 6, "i_filiais": 1, "nome": "Pessoa Sintetica Ferias", "situacao_funcional": "ferias"}],
        "vacations": [{"codi_emp": 1, "i_empregados": 5, "i_ferias_aquisitivos": 1, "data_inicio": None,
                       "data_fim": None, "limite_para_gozo": None}],
        "certificates": [{"codi_emp": c, "i_empregados": 5, "id_aso_origem": 1, "fonte_aso": "monitoramento_saude",
                          "data": None, "tipo": None, "data_vencimento": None} for c in (1, 2)] + [
            {"codi_emp": 1, "i_empregados": 6, "id_aso_origem": 2, "fonte_aso": "monitoramento_saude",
             "data": "2025-01-10", "tipo": "Periodico", "data_vencimento": "2025-02-10"}],
    }


@pytest.fixture
def web(monkeypatch, tmp_path):
    db = tmp_path / "panel.sqlite3"
    import_company_snapshot(db, published_snapshot(), authorized_companies=(1, 2, 3), verified_sha256=uuid4().hex * 2, allow_v3=True)
    store = IdentityStore.initialize(tmp_path / "identity.sqlite3")
    admin = store.bootstrap_admin("staging-admin", PASSWORD)
    for module in ("vacations", "asos"):
        store.change_permission(admin.id, admin.id, module=module, grant=True)
    for company in (1, 2, 3):
        store.change_permission(admin.id, admin.id, company=company, grant=True)
    only_one = store.create_user(admin.id, "admin-one", PASSWORD)
    for module in ("vacations", "asos"):
        store.change_permission(admin.id, only_one.id, module=module, grant=True)
    store.change_permission(admin.id, only_one.id, company=1, grant=True)
    for key, value in {"IBD_WEB_ENV": "development", "IBD_WEB_DATA_MODE": "persistent", "IBD_SQLITE_PATH": str(db),
                       "IBD_WEB_AUTH_MODE": "individual", "IBD_IDENTITY_SQLITE_PATH": str(store.path),
                       "IBD_WEB_USER": "legacy", "IBD_WEB_PASSWORD": secrets.token_urlsafe(16),
                       "IBD_WEB_SESSION_SECRET": secrets.token_urlsafe(48), "IBD_ALLOW_SNAPSHOT_V3": "yes",
                       "IBD_WEB_COMPANY_AUTHORIZATION": '{"staging-admin":[1]}'}.items():
        monkeypatch.setenv(key, value)
    app = create_app()

    class Response:
        def __init__(self, raw):
            self.status, self._raw = raw.status_code, raw
        def read(self):
            return self._raw.content
        def getheaders(self):
            return [(k, v) for k, v in self._raw.headers.multi_items()]

    class Connection:  # substitui http.client.HTTPConnection: roteia as chamadas do script para o app em processo
        def __init__(self, host, port, timeout=None):
            self.client = TestClient(app, base_url="https://localhost:8000", client=("127.0.0.1", 50000))
        def request(self, method, path, body=None, headers=None):
            self.raw = self.client.request(method, path, content=body, headers=headers, follow_redirects=False)
        def getresponse(self):
            return Response(self.raw)
        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPConnection", Connection)


def run_web_script(monkeypatch, user, companies=None):
    monkeypatch.setenv("IBD_A1_WEB_USER", user)
    monkeypatch.setenv("IBD_A1_WEB_PASS", PASSWORD)
    if companies is None:
        monkeypatch.delenv("IBD_A1_WEB_COMPANIES", raising=False)
    else:
        monkeypatch.setenv("IBD_A1_WEB_COMPANIES", companies)
    out = io.StringIO()
    import contextlib
    with contextlib.redirect_stdout(out):
        exec(compile(a1_common.WEB_VALIDATE_SCRIPT, "web_validate", "exec"), {"__name__": "web_validate"})  # noqa: S102
    return out.getvalue()


def test_multicompany_admin_passes_with_its_real_scope(web, monkeypatch):
    output = run_web_script(monkeypatch, "staging-admin", "1,2,3")
    assert "WEB_PERSISTENT_A1_SMOKE=PASS" in output and "WEB_UX03_COMPANY_IDENTITY=PASS" in output


def test_single_company_user_passes_with_default_scope_as_in_the_a1_smoke(web, monkeypatch):
    assert "WEB_PERSISTENT_A1_SMOKE=PASS" in run_web_script(monkeypatch, "admin-one")
    output = run_web_script(monkeypatch, "admin-one", "1")      # a empresa 2 não aparece nem por busca de CNPJ
    assert "WEB_PERSISTENT_A1_SMOKE=PASS" in output and "WEB_UX03_COMPANY_IDENTITY=PASS" in output


def test_original_assumption_would_fail_for_the_multicompany_admin(web, monkeypatch):
    with pytest.raises(AssertionError, match=r"scope isolation failed \(company 2\)"):
        run_web_script(monkeypatch, "staging-admin")          # escopo declarado padrão = só a empresa 1


def test_isolation_is_not_relaxed_when_declared_scope_is_wider_than_real(web, monkeypatch):
    with pytest.raises(AssertionError, match="authorized data missing"):
        run_web_script(monkeypatch, "admin-one", "1,2")        # empresa 2 declarada, mas o usuário não a vê


def test_company_one_is_mandatory_in_the_declared_scope(web, monkeypatch):
    with pytest.raises(AssertionError, match="empresa 1"):
        run_web_script(monkeypatch, "staging-admin", "2,3")


def test_verifier_passes_admin_scope_to_the_web_validation_container_and_validates_it():
    source = inspect.getsource(verify_deployed_staging)
    assert 'f"IBD_A1_WEB_COMPANIES={args.admin_companies}"' in source
    assert '"--admin-companies"' in source and 'default="1,2,3"' in source
    for bad in ("2,3", "1,,2", "abc", "1;2", ""):
        with pytest.raises(RuntimeError, match="--admin-companies"):
            verify_deployed_staging.main(["--network", "ibd-staging-proxy", "--admin-companies", bad])
