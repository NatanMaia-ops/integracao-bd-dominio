"""ME-05 (preparação local): extração simulada -> dupla leitura por empresa -> importação -> interface.

Fixtures sintéticas em SQLite em memória; sem SQL Anywhere, HTTPS, Docker ou VPS.
Cobre AC-02/03/04/05/07/14/15 encadeando os componentes reais do IBD.
"""

import re
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient
from test_me01_multi_company import _build_multi_company_db
from scripts import extract_sqlanywhere17_isolated as core

from integracao_bd_dominio import snapshots
from integracao_bd_dominio.snapshots import import_company_snapshot, load_snapshot
from integracao_bd_dominio.web import create_app

SCOPE = (1, 2, 3)


class FakeVerifier:
    class ShmemFailure(Exception):
        def __init__(self, code, cleanup="none"):
            super().__init__(code)
            self.code, self.cleanup = code, cleanup

    @staticmethod
    def run_shmem(connect, *, server, database, file_identity, uid, pwd, _collector):
        conn = connect()
        try:
            return _collector(conn)
        finally:
            conn.close()


def extract_round(monkeypatch, builders):
    """Uma rodada completa do produtor: duas passadas (uma fonte por passada) e codificação."""
    monkeypatch.setattr(core, "observe_connection_state", lambda conn: {"autocommit": False, "isolation": 1})
    sources = iter(builders)
    snapshot = core.extract_after_guard(
        FakeVerifier(), lambda *a, **k: next(sources)(), companies=SCOPE, server="S", database="D",
        file_identity="F", uid="U", pwd="P", reference_date=date(2026, 12, 9), snapshot_version=3,
        fonte_aso="monitoramento_saude", pass_interval_seconds=0.0, isolate_company_failures=True)
    return snapshot, core.encode_snapshot(snapshot, snapshot_version=3)


def source(*, without=(), rename=None):
    def build():
        db = _build_multi_company_db(include_company_2=True)
        for code in without:
            for table in ("geempre", "foempregados", "FOFERIAS_AQUISITIVOS",
                          "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS", "FOMONITORAMENTO_SAUDE_TRABALHADOR", "fofiliais"):
                db.execute(f"DELETE FROM bethadba.{table} WHERE codi_emp = ?", (code,))
        if rename:
            db.execute("UPDATE bethadba.foempregados SET nome = ? WHERE codi_emp = ?", (rename[1], rename[0]))
        return db
    return build


def publish(db, snapshot, sha):
    return import_company_snapshot(db, snapshot, authorized_companies=SCOPE, verified_sha256=sha, allow_v3=True)


def test_end_to_end_partial_failure_recovery_and_ui(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    # Rodada 1: três empresas íntegras.
    snap1, payload = extract_round(monkeypatch, [source(), source()])
    assert payload and publish(db, snap1, "1" * 64)
    assert {r["codi_emp"] for r in load_snapshot(db, allow_v3=True)["employees"]} == {1, 2, 3}

    # Rodada 2: empresa 2 ausente nas duas leituras (falha isolada) e empresa 3 divergente entre leituras.
    snap2, _ = extract_round(monkeypatch, [source(without=(2,)), source(without=(2,), rename=(3, "Outro Nome"))])
    assert [c["codi_emp"] for c in snap2["companies"]] == [1]       # AC-03/07: só a empresa 1 é válida
    assert publish(db, snap2, "2" * 64)
    data = load_snapshot(db, allow_v3=True)
    assert {c["codi_emp"] for c in data["companies"]} == {1, 2, 3}  # 2 e 3 preservadas
    state = {r["codi_emp"]: r["snapshot_id"] for r in data["company_state"]}
    assert state[1] == snap2["snapshot_id"] and state[2] == snap1["snapshot_id"] == state[3]   # AC-14

    # Rodada 3: recuperação da empresa 2 e 3; reprocessar a mesma entrada não altera nada (AC-04/15).
    snap3, _ = extract_round(monkeypatch, [source(), source()])
    assert publish(db, snap3, "3" * 64)
    before = load_snapshot(db, allow_v3=True)
    assert not publish(db, snap3, "3" * 64)
    assert load_snapshot(db, allow_v3=True) == before
    assert {r["snapshot_id"] for r in before["company_state"]} == {snap3["snapshot_id"]}

    # Interface autenticada sobre o SQLite persistente resultante.
    for name, value in {"IBD_WEB_ENV": "development", "IBD_WEB_DATA_MODE": "persistent", "IBD_SQLITE_PATH": str(db),
                        "IBD_ALLOW_SNAPSHOT_V3": "yes", "IBD_WEB_USER": "u", "IBD_WEB_PASSWORD": "synthetic-password",
                        "IBD_WEB_SESSION_SECRET": "synthetic-secret-for-tests-at-least-32",
                        "IBD_WEB_COMPANY_AUTHORIZATION": '{"u":[1,2]}'}.items():
        monkeypatch.setenv(name, value)
    client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
    client.post("/login", data={"user": "u", "password": "synthetic-password", "csrf": token}, follow_redirects=False)
    page = client.get("/vacations").text
    assert "Pessoa 1" in page and "Pessoa 2" in page and "Pessoa 3" not in page
    assert "Atualização por empresa" in client.get("/").text
