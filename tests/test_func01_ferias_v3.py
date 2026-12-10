"""FUNC-01: projeção `ferias` (código 9) no snapshot v3, com dados sintéticos."""
import re
import sqlite3
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_f2_branch_projection import snapshot

from integracao_bd_dominio import extractor
from integracao_bd_dominio.employee_status import snapshot_status
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot, validate_snapshot


def row(code, count=1):
    return {"current_status_count": count, "current_status_code": code}


def v3_snapshot(*, ferias=True):
    value = snapshot()
    value["version"] = 3
    value["fonte_aso"] = "atestados_ocupacionais"
    value["generated_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    for item in value["certificates"]:
        item["id_aso_origem"] = item.pop("i_atestado_ocupacional")
        item["fonte_aso"] = value["fonte_aso"]
        item["tipo"] = "Periódico"
        item["data"] = "2026-01-10"
        item["data_vencimento"] = "2026-02-01"  # vencido
    value["employees"][0]["situacao_funcional"] = "ferias" if ferias else "desconhecida"
    value["employees"][1]["situacao_funcional"] = "ativo"
    return value


@pytest.mark.parametrize("version,expected", [(1, "desconhecida"), (2, "ferias"), (3, "ferias")])
def test_code_9_projection_by_version(version, expected):
    assert snapshot_status(row(9), version=version) == expected


@pytest.mark.parametrize("version", [1, 2, 3])
def test_other_projections_are_identical_in_all_versions(version):
    assert snapshot_status(row(1), version=version) == "ativo"
    assert snapshot_status(row(8), version=version) == "desligado"
    assert all(snapshot_status(row(code), version=version) == "afastado" for code in (5, 6, 7, 18, 32, 59))
    for unknown in (row(77), row(None), row(9, 0), row(9, 2), row(1, 0), {}):
        assert snapshot_status(unknown, version=version) == "desconhecida"
    with pytest.raises(ValueError):
        snapshot_status(row(9), version=4)


def test_extractor_accepts_ferias_only_from_v2_on():
    assert extractor._employee_status({}, lambda _: "ferias", 3) == "ferias"
    assert extractor._employee_status({}, lambda _: "ferias", 2) == "ferias"
    with pytest.raises(ValueError):
        extractor._employee_status({}, lambda _: "ferias", 1)


def test_contract_v1_rejects_ferias_and_v3_accepts_old_and_new(tmp_path):
    v1 = snapshot()
    v1["employees"][0]["situacao_funcional"] = "ferias"
    with pytest.raises(ValueError):
        validate_snapshot(v1)
    v2 = deepcopy(v1)
    v2["version"] = 2
    assert validate_snapshot(v2) is v2
    assert validate_snapshot(v3_snapshot(), allow_v3=True)
    assert validate_snapshot(v3_snapshot(ferias=False), allow_v3=True)  # snapshots v3 anteriores
    with pytest.raises(ValueError):
        validate_snapshot(v3_snapshot(), allow_v3=False)


def test_v3_ferias_survives_import_and_reload_and_old_v3_still_imports(tmp_path):
    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, v3_snapshot(ferias=False), allow_v3=True)
    newer = v3_snapshot()
    newer["snapshot_id"] = "22345678-1234-4234-8234-123456789abc"
    newer["generated_at"] = datetime.now(UTC).isoformat()
    assert import_snapshot(db, newer, allow_v3=True)
    stored = load_snapshot(db, allow_v3=True)
    assert stored["employees"][0]["situacao_funcional"] == "ferias"
    assert stored["version"] == 3


def _client(tmp_path, monkeypatch, companies='[1,2]'):
    from integracao_bd_dominio.stored_data import StoredSource
    from integracao_bd_dominio.web import create_app

    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, v3_snapshot(), allow_v3=True)
    for key, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic",
                       "IBD_WEB_PASSWORD": "synthetic-password",
                       "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes",
                       "IBD_ALLOW_SNAPSHOT_V3": "yes",
                       "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":%s}' % companies}.items():
        monkeypatch.setenv(key, value)
    client = TestClient(create_app(StoredSource(db, allow_v3=True)), base_url="http://127.0.0.1",
                        client=("127.0.0.1", 50000))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                       follow_redirects=False).status_code == 303
    return client


def _pdf(response):
    return " ".join("\n".join(p.extract_text() for p in PdfReader(BytesIO(response.content)).pages).split())


def test_web_includes_vacation_employee_in_operational_aso_and_pdfs(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    page = client.get("/asos", params={"company": 1, "status": "vencido"}).text
    assert "ferias" in page and "Classificação funcional pendente" not in page  # vínculo incluído, sem aviso
    assert "1 registro" in page
    pdf = _pdf(client.get("/asos.pdf", params={"company": 1, "status": "vencido"}))
    assert "ferias" in pdf and "Classificação funcional pendente" not in pdf
    dashboard = client.get("/", params={"company": 1}).text
    assert "Classificação funcional pendente" not in dashboard
    assert re.search(r"ASOs vencidos.*?<strong[^>]*>1</strong>", dashboard, re.DOTALL)
    vacations = client.get("/vacations", params={"company": 1}).text
    assert "Situação funcional não confirmada" not in vacations
    assert "Situação funcional não confirmada" not in _pdf(client.get("/vacations.pdf", params={"company": 1}))


def test_before_fix_projection_would_have_hidden_the_vinculo(tmp_path, monkeypatch):
    """Controle: o mesmo vínculo como `desconhecida` fica fora do relatório e gera o aviso."""
    from integracao_bd_dominio.stored_data import StoredSource
    from integracao_bd_dominio.web import create_app

    db = tmp_path / "panel.sqlite3"
    assert import_snapshot(db, v3_snapshot(ferias=False), allow_v3=True)
    for key, value in {"IBD_WEB_ENV": "development", "IBD_WEB_USER": "synthetic",
                       "IBD_WEB_PASSWORD": "synthetic-password",
                       "IBD_WEB_SESSION_SECRET": "synthetic-secret-at-least-32-bytes",
                       "IBD_ALLOW_SNAPSHOT_V3": "yes",
                       "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":[1,2]}'}.items():
        monkeypatch.setenv(key, value)
    client = TestClient(create_app(StoredSource(db, allow_v3=True)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token})
    page = client.get("/asos", params={"company": 1, "status": "vencido"}).text
    assert "Classificação funcional pendente para 1" in page and "1 registro" not in page


def test_company_isolation_is_preserved(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, companies="[2]")
    page = client.get("/asos", params={"company": 1, "status": "vencido"}).text
    assert "ferias" not in page
    assert "ferias" not in _pdf(client.get("/asos.pdf", params={"company": 1}))
    own = client.get("/asos", params={"company": 2}).text
    assert "ativo" in own and "ferias" not in own
