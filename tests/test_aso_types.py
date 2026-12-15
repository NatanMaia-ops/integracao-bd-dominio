"""Contrato A2 usando valores artificiais, SQLite temporário e ASGI em memória."""

import json
import re
import sys
from collections import Counter
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio import aso_types, web
from integracao_bd_dominio.aso_types import (
    ASOTypeFilterError,
    parse_type_key,
    resolve_type_filter,
    type_identity,
    type_key,
    type_label,
    type_options,
)
from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot
from integracao_bd_dominio.stored_data import StoredSource

VALUES = [
    0,
    7,
    "7",
    "07",
    None,
    "",
    " ",
    "Código não informado",
    'Á & <x> " / + % \\',
    "é",
    "e\u0301",
]
INVALID = [
    "[]",
    "{}",
    "null",
    "true",
    "7",
    '"text"',
    '["v2","missing"]',
    '["v1","other","7"]',
    '["v1","missing",null]',
    '["v1","text"]',
    '["v1","text",null]',
    '["v1","text",true]',
    '["v1","text",7]',
    '["v1","text",7.0]',
    '["v1","text",[]]',
    '["v1","int",7]',
    '["v1","int",true]',
    '["v1","int","+7"]',
    '["v1","int","07"]',
    '["v1","int","-0"]',
    '["v1","int"," 7"]',
    '["v1","int","7.0"]',
    '["v1","int","７"]',
    '["v1","int","1e3"]',
    '["v1","int","7",0]',
    '["v1", "text", "7"]',
    ' ["v1","missing"]',
    '["v1","missing"]\n',
    '["v1","text","\\u0037"]',
    '["v1","text","x"',
    "%5B%22v1%22%2C%22missing%22%5D",
]


@pytest.mark.parametrize("value", VALUES + [-7])
def test_exact_identity_and_canonical_round_trip(value):
    identity = type_identity(value)
    assert parse_type_key(type_key(value)) == identity
    assert type(identity[1]) is type(value)


def test_identities_keys_and_labels_do_not_collapse():
    assert len({type_identity(value) for value in VALUES}) == len(VALUES)
    assert len({type_key(value) for value in VALUES}) == len(VALUES)
    assert len({type_label(value) for value in VALUES}) == len(VALUES)
    assert type_label(0) == "Código numérico: 0"
    assert type_label("7") == 'Texto: "7"'
    assert type_label("") == "Texto vazio"
    assert type_label(None) == "Código não informado (ausente)"


@pytest.mark.parametrize("value", [True, False, 7.0, [], {}])
def test_source_identity_rejects_unsupported_types(value):
    with pytest.raises(ValueError):
        type_identity(value)


@pytest.mark.parametrize("key", INVALID)
def test_invalid_keys_never_fall_back(key):
    with pytest.raises(ASOTypeFilterError):
        parse_type_key(key)


def test_bounds_are_checked_before_json_parsing(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Chave excessiva chegou ao parser")

    monkeypatch.setattr(aso_types.json, "loads", forbidden)
    with pytest.raises(ASOTypeFilterError):
        parse_type_key("x" * 30000)


def test_text_limits_and_noncanonical_unicode(monkeypatch):
    monkeypatch.setenv("IBD_MAX_TEXT_CHARS", "32")
    value = "á" * 32
    assert parse_type_key(type_key(value)) == ("text", value)
    with pytest.raises(ASOTypeFilterError):
        parse_type_key(type_key(value + "á"))
    with pytest.raises(ASOTypeFilterError):
        parse_type_key(json.dumps(["v1", "text", value], separators=(",", ":")))


def test_integer_limit_matches_existing_json_parser():
    digits = sys.get_int_max_str_digits()
    if not digits:
        pytest.skip("Interpretador sem limite decimal configurado")
    maximum = "9" * digits
    assert parse_type_key('["v1","int","' + maximum + '"]') == ("int", int(maximum))
    with pytest.raises(ValueError):
        json.loads(maximum + "9")
    with pytest.raises(ASOTypeFilterError):
        parse_type_key('["v1","int","' + maximum + '9"]')


def test_total_order_does_not_depend_on_input_order():
    values = [None, "7", 7, "07", 0, -7, "", " "]
    expected = [-7, 0, 7, "", " ", "07", "7", None]
    options = type_options([{"type": value} for value in values])
    assert [parse_type_key(item["key"])[1] for item in options] == expected
    assert type_options([{"type": value} for value in reversed(values)]) == options


@pytest.mark.parametrize("value", [None, ""])
def test_empty_filters_mean_all(value):
    assert parse_type_key(value) is None
    assert resolve_type_filter([], legacy=value) is None


@pytest.mark.parametrize(
    "values,legacy",
    [
        ([7], "7"),
        ([0], "0"),
        ([7, "7"], "7"),
        ([None], "Código não informado"),
        ([""], "Código não informado"),
        ([None, "Código não informado"], "Código não informado"),
    ],
)
def test_legacy_ambiguity_requires_migration(values, legacy):
    with pytest.raises(ASOTypeFilterError):
        resolve_type_filter([{"type": value} for value in values], legacy=legacy)


def test_unambiguous_legacy_text_and_unknown_literal():
    assert resolve_type_filter([{"type": "07"}], legacy="07") == ("text", "07")
    assert resolve_type_filter([], legacy="missing-literal") == (
        "text",
        "missing-literal",
    )


class TableReader(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.rows, self.cells, self.cell = [], [], None
        self.export = None
        self.options = []
        self.hidden_keys = []
        self.type_disabled = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "type_key":
            self.hidden_keys.append(attrs.get("value"))
        if tag == "select" and attrs.get("name") == "type_key":
            self.type_disabled = "disabled" in attrs
        if tag == "option":
            self.options.append(attrs.get("value"))
        if tag == "td":
            self.cell = []
        if tag == "a" and attrs.get("href", "").startswith("/asos.pdf?"):
            self.export = attrs["href"]

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "td":
            self.cells.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr":
            if len(self.cells) == 9:  # Empresa, CNPJ, Domínio, Funcionário, ... (UX-03)
                self.rows.append((self.cells[0], *self.cells[3:]))
            self.cells = []


@pytest.fixture
def typed_client(tmp_path, monkeypatch):
    class LocalDate(date):
        @classmethod
        def today(cls):
            return date(2026, 3, 1)

    monkeypatch.setattr(web, "date", LocalDate)
    snapshot = {
        "snapshot_id": str(uuid4()),
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "companies": [{"codi_emp": 1, "nome_emp": "EmpresaA2"}],
        "employees": [],
        "vacations": [],
        "certificates": [],
    }
    for index, value in enumerate(
        VALUES + ["EXCLUSIVO_DESLIGADO", "EXCLUSIVO_INCERTO", "EXCLUSIVO_NULO"], 1
    ):
        state = "ativo" if index % 2 else "afastado"
        if index > len(VALUES):
            state = ["desligado", "desconhecida", None][index - len(VALUES) - 1]
        snapshot["employees"].append(
            {
                "codi_emp": 1,
                "i_empregados": index,
                "i_filiais": 1,
                "nome": f"PessoaA2_{index:02d}",
                "situacao_funcional": state,
            }
        )
        snapshot["certificates"].append(
            {
                "codi_emp": 1,
                "i_empregados": index,
                "i_atestado_ocupacional": 1,
                "data": None,
                "tipo": value,
                "data_vencimento": "2026-02-01",
            }
        )
    # Dois ASOs distintos com apresentação idêntica: multiplicidade importa.
    snapshot["certificates"].append(
        {**snapshot["certificates"][0], "i_atestado_ocupacional": 2}
    )
    path = tmp_path / "a2.sqlite3"
    import_snapshot(path, snapshot)
    source = StoredSource(path)
    before = load_snapshot(path)
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_USER", "a2-synthetic")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"a2-synthetic":[1,2]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "a2-synthetic-password")
    monkeypatch.setenv(
        "IBD_WEB_SESSION_SECRET", "a2-synthetic-session-secret-longer-than-32"
    )
    with TestClient(
        web.create_app(source), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    ) as client:
        token = re.search(
            r'name="csrf" value="([^"]+)"', client.get("/login").text
        ).group(1)
        assert (
            client.post(
                "/login",
                data={
                    "user": "a2-synthetic",
                    "password": "a2-synthetic-password",
                    "csrf": token,
                },
            ).status_code
            == 200
        )
        yield client, source
    assert load_snapshot(path) == before


def test_adapter_preserves_original_values(typed_client):
    _, source = typed_client
    actual = {
        row["id"][1]: type_identity(row["type"])
        for row in source.certificates()
        if row["id"][1] <= len(VALUES) and row["id"][2] == 1
    }
    assert actual == {
        index: type_identity(value) for index, value in enumerate(VALUES, 1)
    }


def test_typed_key_is_parsed_once_per_request(typed_client, monkeypatch):
    client, _ = typed_client
    key = type_key(7)
    original = aso_types.json.loads
    calls = []

    def observed(value, *args, **kwargs):
        if value == key:
            calls.append(value)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(aso_types.json, "loads", observed)
    for route in ("/asos", "/asos.pdf"):
        calls.clear()
        assert client.get(route, params={"type_key": key}).status_code == 200
        assert calls == [key]


@pytest.mark.parametrize("value", VALUES + ["SEM_CORRESPONDENCIA"])
def test_html_pdf_complete_rows_multiplicity_and_canonical_links(typed_client, value):
    client, source = typed_client
    filters = {
        "type_key": type_key(value),
        "company": "1",
        "status": "vencido",
        "expiration_to": "2026-02-01",
    }
    html = client.get("/asos", params=filters)
    assert html.status_code == 200
    parsed = TableReader(html.text)
    assert parse_qs(urlsplit(parsed.export).query) == {
        key: [value] for key, value in filters.items()
    }
    pdf = client.get(parsed.export)
    assert pdf.status_code == 200
    assert pdf.headers["cache-control"] == "no-store"
    text = "".join(
        "".join(page.extract_text().split())
        for page in PdfReader(BytesIO(pdf.content)).pages
    )
    expected = [
        row
        for row in source.certificates()
        if row["functional_status"] in {"ativo", "afastado"}
        and type_identity(row["type"]) == type_identity(value)
    ]
    cells = [
        (
            row["company"],
            row["employee"],
            type_label(row["type"]),
            "Informação ausente",
            row["expiration"].isoformat(),
            row["functional_status"],
            "vencido",
        )
        for row in expected
    ]
    displayed_cells = [
        (*row[:4], date.fromisoformat(row[4]).strftime("%d/%m/%Y"), *row[5:])
        for row in cells
    ]
    assert Counter(parsed.rows) == Counter(displayed_cells)
    blocks = Counter(
        "".join(
            (
                company
                + "CNPJ não informado"
                + f"Domínio {company_id}"
                + employee
                + label
                + exam_date
                + date.fromisoformat(expiration).strftime("%d/%m/%Y")
                + status
                + functional
            ).split()
        )
        for (company, employee, label, exam_date, expiration, functional, status), company_id
        in zip(cells, [row["company_id"] for row in expected], strict=True)
    )
    for block, count in blocks.items():
        assert text.count(block) == count
    assert text.count("PessoaA2_") == len(expected)
    assert "pode estar incompleto até a classificação ser concluída" in " ".join(
        page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages
    ).replace("\n", " ")
    assert "EXCLUSIVO_" not in html.text


@pytest.mark.parametrize(
    "key",
    INVALID
    + [
        '["v1","text","' + "x" * 513 + '"]',
        "x" * 30000,
        '["v1","int","' + "9" * 5000 + '"]',
    ],
)
@pytest.mark.parametrize("route", ["/asos", "/asos.pdf"])
def test_http_rejects_invalid_keys_without_echo(typed_client, key, route):
    client, _ = typed_client
    response = client.get(route, params={"type_key": key})
    assert response.status_code == 422
    assert response.json() == {
        "detail": "Filtro de tipo inválido ou ambíguo; selecione pelo painel"
    }


@pytest.mark.parametrize(
    "params",
    [
        [("type_key", ""), ("type_key", "")],
        [("type", "07"), ("type", "7")],
        [("type", ""), ("type_key", "")],
        [("company", "1"), ("company", "1")],
        [("status", "vencido"), ("status", "no prazo")],
    ],
)
@pytest.mark.parametrize("route", ["/asos", "/asos.pdf"])
def test_repeated_or_conflicting_parameters_fail(typed_client, params, route):
    client, _ = typed_client
    assert client.get(route, params=params).status_code == 422


@pytest.mark.parametrize(
    "legacy,code",
    [
        ("7", 422),
        ("0", 422),
        ("Código não informado", 422),
        ("07", 200),
        ("SEM_CORRESPONDENCIA", 200),
        ("", 200),
    ],
)
def test_legacy_policy_and_new_export_links(typed_client, legacy, code):
    client, _ = typed_client
    response = client.get("/asos", params={"company": "1", "type": legacy})
    assert response.status_code == code
    assert client.get("/asos.pdf", params={"company": "1", "type": legacy}).status_code == code
    if code == 200:
        query = parse_qs(
            urlsplit(TableReader(response.text).export).query, keep_blank_values=True
        )
        assert "type" not in query
        assert query["type_key"] == [type_key(legacy) if legacy else ""]


@pytest.mark.parametrize(
    "value", ["EXCLUSIVO_DESLIGADO", "EXCLUSIVO_INCERTO", "EXCLUSIVO_NULO"]
)
def test_new_and_legacy_keys_cannot_bypass_a1(typed_client, value):
    client, _ = typed_client
    for params in ({"type": value}, {"type_key": type_key(value)}):
        response = client.get("/asos", params=params)
        assert response.status_code == 200
        parsed = TableReader(response.text)
        assert parsed.rows == []
        assert type_key(value) not in parsed.options


def test_options_order_and_blank_typed_filter(typed_client):
    client, source = typed_client
    full = client.get("/asos").text
    empty = client.get("/asos", params={"type_key": ""}).text
    assert Counter(TableReader(full).rows) == Counter(TableReader(empty).rows)
    eligible = web.select_asos(source)
    options = type_options(eligible)
    actual = [
        value for value in TableReader(full).options if value.startswith('["v1",')
    ]
    assert actual == [option["key"] for option in options]


def test_unmatched_key_is_preserved_without_offering_ineligible_type(typed_client):
    client, _ = typed_client
    key = type_key("EXCLUSIVO_DESLIGADO")
    response = client.get("/asos", params={"type_key": key})
    form = TableReader(response.text)
    assert form.hidden_keys == [key]
    assert form.type_disabled
    assert key not in form.options
    again = client.get("/asos", params={"type_key": form.hidden_keys[0], "company": 1})
    assert again.status_code == 200
    assert TableReader(again.text).rows == []
    pdf = client.get(form.export)
    assert pdf.status_code == 200
    text = "\n".join(
        page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages
    )
    assert "PessoaA2_" not in text
    assert "Nenhum registro" in text
