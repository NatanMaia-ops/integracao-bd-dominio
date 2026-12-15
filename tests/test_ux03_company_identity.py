"""UX-03: identificação das empresas pelo CNPJ (extração, contrato, persistência, interface e PDFs)."""

import json
import re
import secrets
import sqlite3
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio import extractor
from integracao_bd_dominio.company_identity import (
    company_label,
    filter_companies,
    format_cnpj,
    is_valid_cnpj,
    matches_company,
    normalize_cnpj,
)
from integracao_bd_dominio.consistent import canonical_business_sha256
from integracao_bd_dominio.pdf_reports import render_report
from integracao_bd_dominio.snapshots import (
    import_company_snapshot,
    import_snapshot,
    load_snapshot,
    validate_snapshot,
)
from integracao_bd_dominio.stored_data import StoredSource
from integracao_bd_dominio.web import create_app

NOW = datetime.now(UTC)
A = "11222333000181"   # numérico válido (sintético)
B = "11444777000161"   # numérico válido (sintético)
ALNUM = "12ABC34501DE35"  # alfanumérico válido (exemplo público do formato)
CPF = "52998224725"


# --- Normalização e validação ------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    (A, A), ("11.222.333/0001-81", A), (" 11.222.333/0001-81 ", A), (ALNUM, ALNUM),
    ("12.abc.345/01de-35", ALNUM),
    ("11222333000182", None),            # DV numérico inválido
    ("12ABC34501DE36", None),            # DV alfanumérico inválido
    ("00000000000000", None), ("11111111111111", None),
    (CPF, None), ("529.982.247-25", None),   # CPF nunca é aceito
    ("", None), ("   ", None), (None, None), (123, None), (b"11222333000181", None),
    ("1122233300018", None), ("112223330001811", None), ("12ABC34501DE3A", None), ("ÁÁABC34501DE35", None),
])
def test_normalize_cnpj(raw, expected):
    assert normalize_cnpj(raw) == expected


def test_format_and_label_and_validity():
    assert format_cnpj(A) == "11.222.333/0001-81" and format_cnpj(ALNUM) == "12.ABC.345/01DE-35"
    assert format_cnpj("11222333000182") is None and format_cnpj(None) is None and format_cnpj(CPF) is None
    assert is_valid_cnpj(A) and not is_valid_cnpj("11.222.333/0001-81") and not is_valid_cnpj(ALNUM.lower())
    assert company_label({"id": 8, "name": "Alfa", "cnpj": A}) == "Alfa · 11.222.333/0001-81 · Domínio 8"
    assert company_label({"id": 8, "name": "Alfa"}) == "Alfa · Domínio 8"
    assert company_label({"id": 8, "name": "Alfa", "cnpj": "11222333000182"}) == "Alfa · Domínio 8"


def test_search_by_name_formatted_cnpj_plain_cnpj_and_code():
    items = [{"id": 8, "name": "Alfa Serviços", "cnpj": A}, {"id": 18, "name": "alfa serviços", "cnpj": B},
             {"id": 3, "name": "Beta"}, {"id": 5, "name": "Delta", "cnpj": ALNUM}]
    def ids(query):
        return [item["id"] for item in filter_companies(items, query)]

    assert ids("") == [8, 18, 3, 5][:2] + [3, 5]                    # alfa(8), alfa(18), Beta, Delta
    assert ids("alfa") == [8, 18]                                   # homônimas: desempate pelo código
    assert ids("11.222.333/0001-81") == [8] and ids("11222333000181") == [8] and ids("11222333") == [8]
    assert ids("12abc345") == [5] and ids("12.ABC.345") == [5]
    assert ids("18") == [18] and ids("Beta") == [3] and ids("3") == [3]
    assert ids("zzz") == []
    assert not matches_company({"id": 1, "name": "X", "cnpj": A}, "112")      # < 4 posições não casa CNPJ
    assert matches_company({"id": 1, "name": "X", "cnpj": A}, "1122")


def test_sort_by_name_then_code():
    items = [{"id": 9, "name": "beta"}, {"id": 2, "name": "Alfa"}, {"id": 1, "name": "alfa"}, {"id": 4, "name": "Beta"}]
    assert [i["id"] for i in filter_companies(items, "")] == [1, 2, 4, 9]


# --- Contrato do snapshot ----------------------------------------------------------------------

def snapshot(version=3, companies=None, **extra):
    companies = companies if companies is not None else [{"codi_emp": 1, "nome_emp": "Alfa", "cnpj": A}]
    value = {"snapshot_id": str(uuid4()), "version": version, "generated_at": NOW.isoformat(),
             "companies": companies,
             "employees": [{"codi_emp": c["codi_emp"], "i_empregados": 1, "i_filiais": 1, "nome": f"Pessoa {c['codi_emp']}",
                            "situacao_funcional": "ativo"} for c in companies],
             "vacations": [{"codi_emp": c["codi_emp"], "i_empregados": 1, "i_ferias_aquisitivos": 1,
                            "data_inicio": "2025-01-01", "data_fim": "2025-12-31",
                            "limite_para_gozo": (date.today() + timedelta(days=10)).isoformat()} for c in companies],
             "certificates": [{"codi_emp": c["codi_emp"], "i_empregados": 1,
                               **({"fonte_aso": "monitoramento_saude", "id_aso_origem": 1} if version == 3
                                  else {"i_atestado_ocupacional": 1}),
                               "data": "2025-01-10", "tipo": "Periodico",
                               "data_vencimento": (date.today() - timedelta(days=3)).isoformat()} for c in companies]}
    if version == 3:
        value["fonte_aso"] = "monitoramento_saude"
    value.update(extra)
    return value


def test_v3_accepts_valid_cnpj_numeric_and_alphanumeric_and_absence():
    validate_snapshot(snapshot(), allow_v3=True)
    validate_snapshot(snapshot(companies=[{"codi_emp": 1, "nome_emp": "A", "cnpj": ALNUM}]), allow_v3=True)
    validate_snapshot(snapshot(companies=[{"codi_emp": 1, "nome_emp": "Sem CNPJ"}]), allow_v3=True)   # v3 anterior


@pytest.mark.parametrize("value", ["11222333000182", "12ABC34501DE36", CPF, "11.222.333/0001-81", "12abc34501de35",
                                   "", None, 11222333000181, ["x"]])
def test_v3_rejects_invalid_cnpj_values(value):
    with pytest.raises(ValueError):
        validate_snapshot(snapshot(companies=[{"codi_emp": 1, "nome_emp": "A", "cnpj": value}]), allow_v3=True)


@pytest.mark.parametrize("version", [1, 2])
def test_cnpj_is_not_part_of_v1_and_v2(version):
    with pytest.raises(ValueError):
        validate_snapshot(snapshot(version, companies=[{"codi_emp": 1, "nome_emp": "A", "cnpj": A}]))
    validate_snapshot(snapshot(version, companies=[{"codi_emp": 1, "nome_emp": "A"}]))


def test_canonical_hash_covers_cnpj_and_is_order_independent():
    base = snapshot(companies=[{"codi_emp": 1, "nome_emp": "A", "cnpj": A}, {"codi_emp": 2, "nome_emp": "B", "cnpj": B}])
    other = {**base, "snapshot_id": str(uuid4()), "companies": list(reversed(base["companies"]))}
    changed = {**base, "companies": [{**base["companies"][0], "cnpj": ALNUM}, base["companies"][1]]}
    assert canonical_business_sha256(base) == canonical_business_sha256(other)
    assert canonical_business_sha256(base) != canonical_business_sha256(changed)


# --- Extração ----------------------------------------------------------------------------------

@pytest.fixture
def source():
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE ':memory:' AS bethadba")
    for ddl in (
        "CREATE TABLE bethadba.geempre (codi_emp INTEGER, nome_emp TEXT, cgce_emp TEXT)",
        "CREATE TABLE bethadba.fofiliais (codi_emp INTEGER, i_filiais INTEGER, nome TEXT)",
        "CREATE TABLE bethadba.foempregados (codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, nome TEXT, matricula TEXT, admissao TEXT)",
        "CREATE TABLE bethadba.foafastamentos (codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT)",
        "CREATE TABLE bethadba.FOFERIAS_AQUISITIVOS (codi_emp INTEGER, i_empregados INTEGER, i_ferias_aquisitivos INTEGER, data_inicio TEXT, data_fim TEXT, limite_para_gozo TEXT, dias_direito INTEGER, dias_gozados INTEGER, dias_abono INTEGER, situacao TEXT)",
        "CREATE TABLE bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS (codi_emp INTEGER, i_empregados INTEGER, i_atestado_ocupacional INTEGER, data TEXT, tipo TEXT, data_vencimento TEXT)",
        "CREATE TABLE bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR (codi_emp INTEGER, i_empregados INTEGER, sequencial INTEGER, data_aso TEXT, tipo_aso INTEGER, vencimento_aso TEXT)",
    ):
        db.execute(ddl)
    rows = [(1, "Alfa", " 11.222.333/0001-81 "), (2, "Alfa", B), (3, "Sem inscrição", None), (4, "Por CPF", CPF),
            (5, "DV inválido", "11222333000182"), (6, "Alfanumérica", ALNUM), (7, "Formato estranho", "ABC"), (8, "Vazia", "   ")]
    db.executemany("INSERT INTO bethadba.geempre VALUES (?, ?, ?)", rows)
    for code, *_ in rows:
        db.execute("INSERT INTO bethadba.fofiliais VALUES (?, 1, 'M')", (code,))
    return db


def extract(db, version=3, companies=(1, 2, 3, 4, 5, 6, 7, 8)):
    options = {"snapshot_version": version, "reference_date": date(2026, 11, 30)}
    if version == 3:
        options["fonte_aso"] = "monitoramento_saude"
    return extractor.extract_snapshot(db, approved_companies=companies, **options)


def test_v3_extraction_publishes_only_valid_cnpj_and_never_cpf_or_raw_values(source):
    result = extract(source)
    published = {row["codi_emp"]: row.get("cnpj") for row in result["companies"]}
    assert published == {1: A, 2: B, 3: None, 4: None, 5: None, 6: ALNUM, 7: None, 8: None}
    assert all(set(row) <= {"codi_emp", "nome_emp", "cnpj"} for row in result["companies"])
    assert all("cnpj" not in row for row in result["companies"] if row["codi_emp"] in {3, 4, 5, 7, 8})
    text = json.dumps(result)
    assert CPF not in text and "11222333000182" not in text and "cgce" not in text
    validate_snapshot(result, allow_v3=True)


def test_isolated_extraction_does_not_break_on_unexpected_inscription(source):
    result = extractor.extract_snapshot(source, approved_companies=(3, 4, 5, 7, 8), snapshot_version=3,
                                        fonte_aso="monitoramento_saude", reference_date=date(2026, 11, 30),
                                        isolate_company_failures=True)
    assert {row["codi_emp"] for row in result["companies"]} == {3, 4, 5, 7, 8}


@pytest.mark.parametrize("version", [1, 2])
def test_v1_v2_extraction_does_not_read_or_publish_inscription(source, version):
    statements = []
    source.set_trace_callback(statements.append)
    result = extract(source, version)
    assert all(set(row) == {"codi_emp", "nome_emp"} for row in result["companies"])
    assert not any("cgce_emp" in statement for statement in statements)


# --- Persistência, importação, interface e PDFs ------------------------------------------------

COMPANIES = [
    {"codi_emp": 1, "nome_emp": "Alfa Serviços", "cnpj": A},
    {"codi_emp": 2, "nome_emp": "Alfa Serviços", "cnpj": B},          # homônima
    {"codi_emp": 3, "nome_emp": "Beta Comércio"},                      # sem CNPJ
    {"codi_emp": 4, "nome_emp": "Gama Matriz", "cnpj": A},             # CNPJ duplicado de outra empresa
    {"codi_emp": 5, "nome_emp": "Delta Alfanumérica", "cnpj": ALNUM},
]


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "panel.sqlite3"
    import_company_snapshot(path, snapshot(companies=COMPANIES), authorized_companies=(1, 2, 3, 4, 5),
                            verified_sha256=uuid4().hex * 2)
    return path


@pytest.fixture
def make_client(monkeypatch, database):
    monkeypatch.setenv("IBD_ALLOW_SNAPSHOT_V3", "yes")
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(database))
    monkeypatch.setenv("IBD_WEB_USER", "synthetic")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))

    def make(policy):
        monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", policy)
        client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                    follow_redirects=False)
        return client
    return make


def options(html):
    return re.findall(r'<option value="(\d+)"[^>]*>([^<]+)</option>', html)


def pdf_text(response):
    return " ".join(" ".join(page.extract_text().split()) for page in PdfReader(BytesIO(response.content)).pages)


def test_persistence_roundtrip_and_stored_source_exposes_cnpj_sorted(database):
    stored = load_snapshot(database, allow_v3=True)
    assert {row["codi_emp"]: row.get("cnpj") for row in stored["companies"]} == {1: A, 2: B, 3: None, 4: A, 5: ALNUM}
    companies = StoredSource(database, allow_v3=True).companies()
    assert [c["id"] for c in companies] == [1, 2, 3, 5, 4]            # Alfa, Alfa, Beta, Delta, Gama
    assert "cnpj" not in companies[2]       # Beta: sem CNPJ, sem inventar valor
    row = StoredSource(database, allow_v3=True).certificates()[0]
    assert "company_cnpj" in row


def test_full_snapshot_import_also_accepts_cnpj(tmp_path):
    path = tmp_path / "full.sqlite3"
    assert import_snapshot(path, snapshot(), allow_v3=True)
    assert StoredSource(path, allow_v3=True).companies()[0]["cnpj"] == A


def test_previous_v3_without_cnpj_still_imports_and_displays(tmp_path):
    path = tmp_path / "old.sqlite3"
    import_snapshot(path, snapshot(companies=[{"codi_emp": 1, "nome_emp": "Antiga"}]), allow_v3=True)
    assert StoredSource(path, allow_v3=True).companies() == [{"id": 1, "name": "Antiga"}]


def test_selectors_show_name_cnpj_and_code_sorted_by_name_then_code(make_client):
    client = make_client('{"synthetic":[1,2,3,4,5]}')
    for path in ("/asos", "/vacations", "/"):
        shown = [label for _, label in options(client.get(path).text) if "Domínio" in label]
        assert shown == [
            "Alfa Serviços · 11.222.333/0001-81 · Domínio 1",
            "Alfa Serviços · 11.444.777/0001-61 · Domínio 2",
            "Beta Comércio · Domínio 3",
            "Delta Alfanumérica · 12.ABC.345/01DE-35 · Domínio 5",
            "Gama Matriz · 11.222.333/0001-81 · Domínio 4",
        ], path


def test_tables_have_separate_columns_for_cnpj_and_code(make_client):
    client = make_client('{"synthetic":[1,2,3,4,5]}')
    page = client.get("/asos?company=1").text
    assert "<th>CNPJ</th>" in page and "<th>Domínio</th>" in page
    assert re.search(r'cell-strong">Alfa Serviços</span></td>\s*<td class="cell-nowrap">11\.222\.333/0001-81</td>\s*<td class="cell-nowrap">1</td>', page)
    assert "Não informado" in client.get("/asos?company=3").text
    dashboard = client.get("/?company=2").text
    assert "Empresa selecionada: <strong>Alfa Serviços · 11.444.777/0001-61 · Domínio 2</strong>" in dashboard


@pytest.mark.parametrize("path", ["/", "/vacations", "/asos"])
@pytest.mark.parametrize("query,expected", [
    ("Alfa", {"1", "2", "5"}), ("alfa servi", {"1", "2"}), ("11.222.333/0001-81", {"1", "4"}), ("11222333000181", {"1", "4"}),
    ("11444777", {"2"}), ("12abc345", {"5"}), ("12.ABC.345/01DE-35", {"5"}), ("Beta", {"3"}), ("5", {"5"}),
    ("inexistente", set()),
])
def test_search_by_name_cnpj_and_code(make_client, path, query, expected):
    client = make_client('{"synthetic":[1,2,3,4,5]}')
    response = client.get(path, params={"busca": query})
    assert response.status_code == 200
    ids = {value for value, label in options(response.text) if "Domínio" in label}
    assert ids == expected
    if query == "inexistente":
        assert ids == set() and "0 de 5 empresas" in response.text


def test_search_preserves_other_filters_and_selected_company(make_client):
    client = make_client('{"synthetic":[1,2,3,4,5]}')
    page = client.get("/asos", params={"busca": "Delta", "company": "1", "status": "vencido", "view": "controle"}).text
    ids = {value for value, label in options(page) if "Domínio" in label}
    assert ids == {"1", "5"}                         # a empresa selecionada permanece; o resultado entra
    assert re.search(r'<option value="1"\s+selected>', page)
    assert 'name="busca" value="Delta"' in page and "1 de 5 empresas" in page.replace("\n", " ")


def test_search_never_reveals_companies_outside_the_users_scope(make_client):
    client = make_client('{"synthetic":[1,2]}')
    for path in ("/", "/vacations", "/asos"):
        page = client.get(path, params={"busca": "12.ABC.345/01DE-35"}).text
        assert not options(page) or all("Domínio" not in label for _, label in options(page))
        assert "Delta Alfanum" not in page and "Domínio 5" not in page
        assert "0 de 2 empresas" in page.replace("\n", " ")        # a contagem se refere só ao escopo autorizado
        page = client.get(path, params={"busca": "Gama"}).text
        assert "Gama Matriz" not in page and "0 de 2 empresas" in page.replace("\n", " ")
        page = client.get(path, params={"busca": "4"}).text
        assert "Gama Matriz" not in page and "Domínio 4" not in page
    assert "Gama" not in client.get("/asos", params={"company": "4"}).text


def test_invalid_search_is_rejected(make_client):
    client = make_client('{"synthetic":[1,2,3,4,5]}')
    assert client.get("/asos", params={"busca": "x" * 101}).status_code == 422
    assert client.get("/asos", params={"busca": "a\x01"}).status_code == 422
    assert client.get("/asos?busca=a&busca=b").status_code == 422


def test_pdfs_show_name_cnpj_code_and_labelled_company_filter(make_client):
    client = make_client('{"synthetic":[1,2,3,4,5]}')
    for kind, path in (("asos", "/asos.pdf?company=1"), ("vacations", "/vacations.pdf?company=1")):
        response = client.get(path)
        assert response.status_code == 200
        text = pdf_text(response)
        assert "Alfa Serviços" in text and "CNPJ 11.222.333/0001-81" in text and "Domínio 1" in text, kind
        assert "Empresa: Alfa Serviços · 11.222.333/0001-81 · Domínio 1" in text, kind
        assert "Alfa Serviços CNPJ 11.444.777" not in text
    text = pdf_text(client.get("/asos.pdf?company=3"))
    assert "CNPJ não informado" in text and "Domínio 3" in text


def test_pdf_long_names_and_pagination_keep_identity_columns():
    rows = []
    for index in range(80):
        rows.append({"company": "Empresa de Nome Extremamente Longo " * 3 + str(index % 3), "company_id": index % 3 + 1,
                     "company_cnpj": A if index % 2 == 0 else None, "employee": f"Pessoa {index:03d}",
                     "type": "Periodico", "exam_date": date(2025, 1, 10), "expiration": date(2025, 2, 10),
                     "status": "vencido", "functional_status": "ativo"})
    pdf = render_report("asos", rows, generated_at=NOW, last_sync=None, update_state="Demonstração", demo=True)
    reader = PdfReader(BytesIO(pdf))
    assert len(reader.pages) > 1
    text = " ".join(" ".join(page.extract_text().split()) for page in reader.pages)
    assert text.count("CNPJ 11.222.333/0001-81") == 40 and text.count("CNPJ não informado") == 40
    assert all(f"Pessoa {index:03d}" in text for index in range(80))
    assert all("Empresa" in page.extract_text() for page in reader.pages[1:])


# --- Administração -----------------------------------------------------------------------------

@pytest.fixture
def admin_env(monkeypatch, tmp_path, database):
    import secrets

    from test_individual_auth import login

    from integracao_bd_dominio.identity_store import IdentityStore

    store = IdentityStore.initialize(tmp_path / "identity.sqlite3")
    admin = store.bootstrap_admin("admin", "synthetic-admin")
    for code in (1, 2, 3, 4):                       # a empresa 5 fica fora do escopo do administrador
        store.change_permission(admin.id, admin.id, company=code, grant=True)
    alice = store.create_user(admin.id, "alice", "synthetic-password")
    for code in (1, 3):
        store.change_permission(admin.id, alice.id, company=code, grant=True)
    monkeypatch.setenv("IBD_ALLOW_SNAPSHOT_V3", "yes")
    monkeypatch.setenv("IBD_WEB_AUTH_MODE", "individual")
    monkeypatch.setenv("IBD_IDENTITY_SQLITE_PATH", str(store.path))
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(database))
    monkeypatch.setenv("IBD_WEB_USER", "legacy")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "legacy-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", "{}")
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert login(client, "admin", "synthetic-admin").status_code == 303
    return store, admin, alice, client


def test_admin_user_listing_shows_cnpj_and_searches_by_name_cnpj_and_code(admin_env):
    _, _, _, client = admin_env
    page = client.get("/admin/users").text
    assert "Alfa Serviços · 11.222.333/0001-81" in page and "Beta Comércio" in page
    for query in ("11.222.333/0001-81", "11222333000181", "Alfa Serv", "1"):
        found = client.get("/admin/users", params={"q": query}).text
        assert 'class="cell-strong">alice' in found and "company-match" in found, query
    assert 'class="cell-strong">alice' not in client.get("/admin/users", params={"q": "ALFANUM"}).text
    assert 'class="cell-strong">alice' not in client.get("/admin/users", params={"q": "11444777"}).text


def test_admin_permission_page_lists_by_name_with_cnpj_and_searches(admin_env):
    from test_ux01_admin_permissions import open_page

    _, _, alice, client = admin_env
    page = open_page(client, alice.id)
    assert page.status_code == 200
    labels = re.findall(r'<span class="perm-code">(\d+)</span> <span>([^<]+)</span>', page.text)
    assert labels == [("1", "Alfa Serviços · 11.222.333/0001-81"), ("2", "Alfa Serviços · 11.444.777/0001-61"),
                      ("3", "Beta Comércio"), ("4", "Gama Matriz · 11.222.333/0001-81")]
    for query, expected in (("11.222.333/0001-81", {1, 4}), ("11222333000181", {1, 4}), ("11444777", {2}),
                            ("alfa", {1, 2}), ("Beta", {3}), ("4", {4})):
        assert open_page(client, alice.id, query).shown == expected, query


def test_admin_search_does_not_reveal_company_outside_the_actors_scope(admin_env):
    from test_ux01_admin_permissions import open_page

    _, _, alice, client = admin_env
    for query in ("12.ABC.345/01DE-35", "12ABC345", "Delta", "5"):
        page = open_page(client, alice.id, query)
        assert page.shown == set()
        assert "Delta Alfanum" not in page.text and 'name="sel" value="5"' not in page.text
    assert "Delta Alfanum" not in client.get("/admin/users", params={"q": "Delta"}).text
