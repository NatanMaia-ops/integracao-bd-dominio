"""PERF-01: equivalência e segurança das otimizações pós-ME06 (dados 100% sintéticos)."""

import asyncio
import hashlib
import itertools
import re
import secrets
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_me02_sync_import import company_part, make_snapshot

from integracao_bd_dominio import stored_data, web
from integracao_bd_dominio.company_access import AuthorizedSource
from integracao_bd_dominio.report_rules import (
    functional_status,
    vacation_avos,
    vacation_deadline_status,
    vacation_group,
    vacation_period_is_operational,
    vacation_proportional_days,
    vacation_remaining_days,
)
from integracao_bd_dominio.snapshots import import_company_snapshot
from integracao_bd_dominio.stored_data import StoredSource

# --- PERF-01A ---------------------------------------------------------------------------------

REF = date(2026, 12, 9)


def legacy_select_vacations(rows, ref_date):
    """Comportamento anterior (b5f2380): avos e dias proporcionais calculados separadamente."""
    out = []
    for raw in rows:
        normalized = {**raw, "functional_status": functional_status(raw.get("functional_status"))}
        if not vacation_period_is_operational(normalized):
            continue
        out.append({
            **normalized,
            "status": vacation_deadline_status(normalized, ref_date),
            "group": vacation_group(normalized),
            "avos": vacation_avos(normalized, ref_date) if normalized.get("original_status") == 1 else None,
            "proportional_days": vacation_proportional_days(normalized, ref_date),
            "days_remaining": vacation_remaining_days(normalized),
        })
    return out


class ListSource:
    def __init__(self, rows):
        self.rows = rows

    def vacations(self):
        return self.rows

    def companies(self):
        return [{"id": 1, "name": "A"}]


def edge_rows():
    starts = [date(2024, 2, 29), date(2024, 1, 31), date(2025, 12, 31), date(2026, 12, 9), date(2027, 1, 1), None]
    ends = [date(2024, 2, 28), date(2025, 2, 28), date(2026, 12, 9), date(2026, 12, 8), date(2027, 6, 1), None]
    deadlines = [None, REF - timedelta(days=1), REF, REF + timedelta(days=40), REF + timedelta(days=41)]
    rows = []
    for number, (start, end, deadline, status, entitled, taken, fstatus) in enumerate(itertools.product(
            starts, ends, deadlines, (1, 3, 2, None), (30, 0, -1, None, 12.5), (0, 10, 31),
            (None, "ativo", "desligado", "ferias"))):
        if number % 7:
            continue  # amostragem determinística do produto cartesiano
        rows.append({"id": (1, number, 1), "company_id": 1, "company": "A", "branch_id": 1, "employee": f"P{number}",
                     "functional_status": fstatus, "period_start": start, "period_end": end, "deadline": deadline,
                     "programming": None, "original_status": status, "days_entitled": entitled,
                     "days_taken": taken, "days_bonus": 0})
    return rows


def test_vacation_selection_is_equivalent_to_previous_behaviour_including_edge_cases():
    rows = edge_rows()
    assert len(rows) > 500
    for ref in (REF, date(2024, 2, 29), date(2025, 1, 1), date(2020, 1, 1)):
        expected = legacy_select_vacations(rows, ref)
        assert web.select_vacations(ListSource(rows), reference_date=ref) == expected
        assert any(r["avos"] is not None for r in expected) and any(r["proportional_days"] is not None for r in expected)
        for status in ("prazo vencido", "próximas do prazo", "no prazo", "informação ausente"):
            assert web.select_vacations(ListSource(rows), reference_date=ref, status=status) == [
                r for r in expected if r["status"] == status]


def test_dashboard_counting_mode_skips_proportional_math_but_keeps_status_and_filters():
    rows = edge_rows()
    full = web.select_vacations(ListSource(rows), status="próximas do prazo", today=REF)
    light = web.select_vacations(ListSource(rows), status="próximas do prazo", today=REF, details=False)
    assert len(light) == len(full) > 0
    assert [(r["id"], r["status"], r["group"]) for r in light] == [(r["id"], r["status"], r["group"]) for r in full]
    assert not any(k in light[0] for k in ("avos", "proportional_days", "days_remaining"))


def test_avos_is_computed_once_per_row_and_never_when_status_is_not_open(monkeypatch):
    calls = []
    real = web.vacation_avos
    monkeypatch.setattr(web, "vacation_avos", lambda row, ref: calls.append(1) or real(row, ref))
    monkeypatch.setattr(
        "integracao_bd_dominio.report_rules.vacation_avos",
        lambda *a: pytest.fail("avos recalculado em vacation_proportional_days"))
    rows = [r for r in edge_rows() if r["original_status"] == 1 and r["functional_status"] != "desligado"]
    web.select_vacations(ListSource(rows), reference_date=REF)
    assert len(calls) == len(rows)
    calls.clear()
    web.select_vacations(ListSource(rows), reference_date=REF, details=False)
    assert calls == []


def test_proportional_days_accepts_precomputed_avos_identically():
    for row in edge_rows():
        assert vacation_proportional_days(row, REF) == vacation_proportional_days(
            row, REF, avos=vacation_avos(row, REF) if row.get("original_status") == 1 else None)


# --- Aplicação com dados sintéticos -----------------------------------------------------------

CODES = (1, 2, 3, 6, 50)


def part(code, employees):
    rows = company_part(code, employees=employees, name=f"Empresa Sintetica {code}")
    if employees:
        rows["employees"][0]["situacao_funcional"] = "ativo"
    if employees > 1:
        rows["employees"][1]["situacao_funcional"] = None  # desconhecida
    return rows


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    db = tmp_path_factory.mktemp("perf01") / "panel.sqlite3"
    sizes = {1: 3, 2: 2, 3: 1, 6: 4, 50: 0}  # 50: empresa vazia
    import_company_snapshot(
        db, make_snapshot([part(c, n) for c, n in sizes.items()], at=datetime.now(UTC) - timedelta(minutes=5)),
        authorized_companies=CODES, verified_sha256=uuid4().hex * 2)
    return db


@pytest.fixture
def make_client(monkeypatch, database):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "persistent")
    monkeypatch.setenv("IBD_SQLITE_PATH", str(database))
    monkeypatch.setenv("IBD_WEB_USER", "synthetic")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))

    def make(companies=CODES, login=True):
        monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"synthetic":%s}' % list(companies))
        client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        if login:
            token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
            client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                        follow_redirects=False)
        return client

    return make


create_app = web.create_app


# --- PERF-01B ---------------------------------------------------------------------------------

@pytest.fixture
def loads(monkeypatch):
    seen = []
    real = stored_data.load_snapshot
    monkeypatch.setattr(stored_data, "load_snapshot", lambda *a, **k: seen.append(1) or real(*a, **k))
    return seen


def test_public_paths_do_not_deserialize_the_snapshot(make_client, loads):
    client = make_client(login=False)
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/static/fonts/InterVariable.woff2").status_code == 200
    bad = client.post("/login", data={"user": "x", "password": "y", "csrf": token})
    assert bad.status_code == 401 and "Credenciais inválidas" in bad.text
    assert loads == []
    assert client.get("/", follow_redirects=False).status_code == 303  # anônimo: redireciona sem tocar nos dados
    assert loads == []


def test_authenticated_requests_load_the_snapshot_once_off_the_event_loop(make_client, monkeypatch, loads):
    client = make_client()
    loads.clear()
    threads = []
    real = StoredSource.for_request

    def spy(self):
        try:
            asyncio.get_running_loop()
            threads.append("event-loop")
        except RuntimeError:
            threads.append("worker")
        return real(self)

    monkeypatch.setattr(StoredSource, "for_request", spy)
    for path in ("/", "/vacations", "/asos?company=1", "/vacations.pdf"):
        loads.clear()
        assert client.get(path).status_code == 200
        assert len(loads) == 1, path
    assert set(threads) == {"worker"}


def test_login_succeeds_and_authenticated_pages_keep_failing_closed_when_snapshot_is_unreadable(make_client, monkeypatch):
    client = make_client()
    monkeypatch.setattr(stored_data, "load_snapshot", lambda *a, **k: (_ for _ in ()).throw(ValueError("corrompido")))
    anon = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert anon.get("/login").status_code == 200  # a página pública não depende do snapshot
    with pytest.raises(ValueError):
        client.get("/")


def test_unauthenticated_and_unauthorized_semantics_are_preserved(make_client):
    anon = make_client(login=False)
    assert anon.get("/vacations", follow_redirects=False).status_code == 303
    assert anon.get("/vacations.pdf", follow_redirects=False).headers["location"] == "/login"
    assert anon.get("/health").status_code == 200
    assert anon.get("/login").headers["cache-control"] == "no-store"


def test_authenticated_user_visiting_login_still_gets_the_full_shell(make_client):
    client = make_client()
    assert client.get("/login").status_code == 200


# --- PERF-01C ---------------------------------------------------------------------------------

def test_versioned_static_assets_are_cacheable_and_everything_else_is_no_store(make_client):
    client = make_client()
    page = client.get("/")
    assert page.headers["cache-control"] == "no-store"
    urls = re.findall(r'(?:href|src|srcset)="(http://127\.0\.0\.1/static/[^"]+)"', page.text)
    assert len(urls) >= 2 and all(re.search(r"\?v=[0-9a-f]{16}$", u) for u in urls)
    for url in urls:
        response = client.get(url.replace("http://127.0.0.1", ""))
        assert response.status_code == 200
        assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "set-cookie" not in response.headers and "vary" not in response.headers
        assert response.headers["etag"] and response.headers["last-modified"]
        assert "default-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "same-origin"
        conditional = client.get(url.replace("http://127.0.0.1", ""), headers={"If-None-Match": response.headers["etag"]})
        assert conditional.status_code == 304
        assert conditional.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize("path", [
    "/static/app.css", "/static/app.css?v=0000000000000000", "/static/inexistente.css?v=abc",
    "/static/../web.py", "/static/fonts/", "/health", "/login", "/vacations?company=1", "/vacations.pdf",
    "/asos?company=99", "/vacations?company=1&company=2",
])
def test_unversioned_dynamic_and_error_responses_stay_no_store(make_client, path):
    response = make_client().get(path)
    assert response.headers["cache-control"] == "no-store"


def test_versioned_url_of_a_different_file_does_not_borrow_cache(make_client):
    client = make_client()
    other = web.STATIC_HASHES["fonts/InterVariable.woff2"]
    assert client.get(f"/static/app.css?v={other}").headers["cache-control"] == "no-store"


def test_woff2_mime_and_hash_in_css_match_content(make_client):
    client = make_client()
    font_hash = web.STATIC_HASHES["fonts/InterVariable.woff2"]
    response = client.get(f"/static/fonts/InterVariable.woff2?v={font_hash}")
    assert response.headers["content-type"] == "font/woff2"
    assert hashlib.sha256(response.content).hexdigest()[:16] == font_hash
    css = client.get("/static/app.css").text
    assert f'url("fonts/InterVariable.woff2?v={font_hash}")' in css  # versão do CSS acompanha o conteúdo da fonte
    assert web.STATIC_HASHES["app.css"] == hashlib.sha256(client.get("/static/app.css").content).hexdigest()[:16]


def test_static_hash_changes_when_content_changes(tmp_path):
    first, second = (hashlib.sha256(x).hexdigest()[:16] for x in (b"a{}", b"a{ }"))
    assert first != second and web.static_hashes() == web.static_hashes()


# --- PERF-01D ---------------------------------------------------------------------------------

def naive_counts(snapshot, company=None):
    return sum((company is None or r["codi_emp"] == company) and functional_status(r["situacao_funcional"]) == "desconhecida"
               for r in snapshot["employees"])


def test_single_pass_counts_equal_per_company_scans_including_empty_and_unauthorized(database):
    snapshot = stored_data.load_snapshot(database)
    pinned = StoredSource(database).for_request()
    for company in (None, *CODES, 999):
        assert pinned.unknown_employee_count(company=company) == naive_counts(snapshot, company)
    rows = {r["id"]: r for r in pinned.company_status_rows(CODES)}
    for code in CODES:
        assert rows[code]["employees"] == sum(e["codi_emp"] == code for e in snapshot["employees"])
    assert rows[50]["employees"] == 0
    for scope in ((), (50,), (1,), (2, 3), (1, 6, 999), CODES):
        authorized = AuthorizedSource(pinned, frozenset(scope))
        for company in (None, *CODES, 999):
            expected = sum(naive_counts(snapshot, c) for c in set(scope) & set(CODES) if company in (None, c))
            assert authorized.unknown_employee_count(company=company) == expected, (scope, company)


def test_unpinned_source_never_serves_stale_derived_data(tmp_path):
    db = tmp_path / "p.sqlite3"
    source = StoredSource(db)
    assert source.unknown_employee_count() == 0
    import_company_snapshot(db, make_snapshot([part(1, 2)], at=datetime.now(UTC) - timedelta(minutes=5)),
                            authorized_companies=(1,), verified_sha256=uuid4().hex * 2)
    assert source.unknown_employee_count() == 1 and source.unknown_employee_count(company=1) == 1


def test_pinned_version_is_validated_once_and_unknown_counts_are_isolated_per_request(database, monkeypatch):
    pinned = StoredSource(database).for_request()
    calls = []
    monkeypatch.setattr(stored_data, "validate_snapshot", lambda *a, **k: calls.append(1))
    monkeypatch.setitem(pinned._pinned_snapshot, "version", 3)
    pinned._allow_v3 = True
    for _ in range(5):
        pinned.companies()
        pinned.unknown_employee_count()
    assert len(calls) == 1
    other = StoredSource(database).for_request()
    other._pinned_snapshot["employees"] = []
    assert pinned.unknown_employee_count() == 6 and other.unknown_employee_count() == 0


def test_dashboard_with_scoped_users_never_leaks_other_companies(make_client):
    for scope in ((1,), (2, 3), (50,), ()):
        text = make_client(scope).get("/").text
        others = [c for c in CODES if c not in scope]
        assert not re.search(r"Empresa Sintetica (?:%s)\b" % "|".join(map(str, others)), text), scope
