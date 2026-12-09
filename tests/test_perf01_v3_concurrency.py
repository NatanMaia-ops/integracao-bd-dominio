"""PERF-01: snapshot v3 sintético com importações concorrentes (consistência por requisição)."""

import re
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_me02_sync_import import company_part, make_snapshot

from integracao_bd_dominio.snapshots import import_company_snapshot, load_snapshot
from integracao_bd_dominio.web import create_app

CODES = (1, 2, 3, 4, 5)
GENERATIONS = 12
BASE = datetime.now(UTC) - timedelta(hours=2)


def v3_snapshot(generation):
    mark = f" g{generation:03d}"
    parts = []
    for code in CODES:
        rows = company_part(code, employees=3, name=f"Empresa Sintetica {code}{mark}", mark=mark)
        for emp in rows["employees"]:
            emp["situacao_funcional"] = "ativo"
        parts.append(rows)
    snapshot = make_snapshot(parts, at=BASE + timedelta(seconds=generation))
    snapshot["version"], snapshot["fonte_aso"] = 3, "monitoramento_saude"
    for row in snapshot["certificates"]:
        row["id_aso_origem"] = row.pop("i_atestado_ocupacional")
        row["fonte_aso"] = "monitoramento_saude"
    return snapshot


def do_import(db, generation):
    return import_company_snapshot(db, v3_snapshot(generation), authorized_companies=CODES,
                                   verified_sha256=uuid4().hex * 2, allow_v3=True)


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    db = tmp_path / "v3.sqlite3"
    do_import(db, 0)
    for key, value in {"IBD_WEB_ENV": "development", "IBD_WEB_DATA_MODE": "persistent", "IBD_SQLITE_PATH": str(db),
                       "IBD_WEB_USER": "synthetic", "IBD_WEB_PASSWORD": "synthetic-password",
                       "IBD_WEB_SESSION_SECRET": secrets.token_urlsafe(48), "IBD_ALLOW_SNAPSHOT_V3": "yes",
                       "IBD_WEB_COMPANY_AUTHORIZATION": '{"synthetic":%s}' % list(CODES)}.items():
        monkeypatch.setenv(key, value)

    def make():
        client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/login").text).group(1)
        assert client.post("/login", data={"user": "synthetic", "password": "synthetic-password", "csrf": token},
                           follow_redirects=False).status_code == 303
        return client

    make.db = db
    return make


def generations_in(text):
    return set(re.findall(r"\bg(\d{3})\b", text))


def test_v3_snapshot_is_served_and_refreshed_by_each_new_import(make_client):
    client = make_client()
    assert load_snapshot(make_client.db, allow_v3=True)["version"] == 3
    for generation in (0, 1, 2):
        if generation:
            assert do_import(make_client.db, generation) is True
        for path in ("/", "/vacations", "/asos?company=3", "/vacations.pdf"):
            assert client.get(path).status_code == 200
        assert generations_in(client.get("/vacations?company=2").text) == {f"{generation:03d}"}
        assert f"Empresa Sintetica 4 g{generation:03d}" in client.get("/").text


def test_each_response_is_consistent_with_a_single_snapshot_during_concurrent_imports(make_client):
    done = threading.Event()
    failures, observed = [], {}

    def reader(index):
        client, seen = make_client(), []
        try:
            while not done.is_set():
                for path in ("/vacations?company=1", "/vacations", "/"):
                    response = client.get(path)
                    found = generations_in(response.text)
                    if response.status_code != 200 or len(found) != 1:
                        failures.append((path, response.status_code, sorted(found)))
                    elif path == "/vacations?company=1":
                        seen.append(int(next(iter(found))))
            final = generations_in(client.get("/vacations?company=1").text)
            seen.append(int(next(iter(final))))
        except Exception as error:  # noqa: BLE001 - qualquer falha de leitura é falha do teste
            failures.append(repr(error))
        observed[index] = seen

    threads = [threading.Thread(target=reader, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    try:
        for generation in range(1, GENERATIONS + 1):
            assert do_import(make_client.db, generation) is True
            time.sleep(0.05)
    finally:
        done.set()
        for thread in threads:
            thread.join(60)
    assert failures == []
    for seen in observed.values():
        assert seen == sorted(seen), "leitor viu um snapshot mais antigo depois de um mais novo"
        assert seen[-1] == GENERATIONS  # após o último import, a próxima requisição já vê os dados novos
    assert max(len(set(seen)) for seen in observed.values()) > 2  # as leituras de fato atravessaram importações
