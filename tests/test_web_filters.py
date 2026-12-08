"""Optional filters exercised through HTML forms and their real PDF links."""

import re
from datetime import date, timedelta
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from integracao_bd_dominio.aso_types import type_key
from integracao_bd_dominio.web import create_app


class FilterForm(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.fields = {}
        self.current_select = None
        self.export_url = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select":
            self.current_select = attrs["name"]
            self.fields[self.current_select] = ""
        elif tag == "option" and "selected" in attrs:
            self.fields[self.current_select] = attrs["value"]
        elif tag == "input" and attrs.get("type") == "date":
            self.fields[attrs["name"]] = attrs.get("value", "")
        elif tag == "a" and ".pdf?" in attrs.get("href", ""):
            self.export_url = attrs["href"]

    def handle_endtag(self, tag):
        if tag == "select":
            self.current_select = None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    monkeypatch.setenv("IBD_WEB_USER", "filter-test")
    monkeypatch.setenv("IBD_WEB_COMPANY_AUTHORIZATION", '{"filter-test":[1,2]}')
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-password")
    monkeypatch.setenv(
        "IBD_WEB_SESSION_SECRET", "synthetic-filter-session-secret-over-32"
    )
    with TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    ) as result:
        token = re.search(
            r'name="csrf" value="([^"]+)"', result.get("/login").text
        ).group(1)
        assert (
            result.post(
                "/login",
                data={
                    "user": "filter-test",
                    "password": "synthetic-password",
                    "csrf": token,
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        yield result


def pdf_text(response):
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    return "\n".join(
        page.extract_text() for page in PdfReader(BytesIO(response.content)).pages
    )


def assert_people(text, expected):
    actual = {letter for letter in "ABCD" if f"Pessoa Fictícia {letter}" in text}
    assert actual == set(expected)


@pytest.mark.parametrize("kind,people", [("vacations", "AB"), ("asos", "AC")])
@pytest.mark.parametrize("empty_form", [False, True])
def test_absent_and_empty_filters_match_unfiltered_html_and_pdf(
    client, kind, people, empty_form
):
    if kind == "asos":
        people = ""
    params = {"company": "", "status": ""} if empty_form else {}
    if kind == "asos" and empty_form:
        params.update(type_key="", expiration_from="", expiration_to="")
    response = client.get(f"/{kind}", params=params)
    assert response.status_code == 200
    assert_people(response.text, people)
    form = FilterForm(response.text)
    assert all(
        value == ("historico" if key == "view" else "")
        for key, value in form.fields.items()
    )
    assert parse_qs(urlsplit(form.export_url).query, keep_blank_values=True) == {
        key: [value]
        for key, value in (
            {**params, "type_key": ""} if kind == "asos" else params
        ).items()
    }
    assert_people(pdf_text(client.get(form.export_url)), people)


@pytest.mark.parametrize(
    "kind,filters,people",
    [
        ("vacations", {"company": "1"}, "A"),
        ("vacations", {"status": "no prazo"}, "B"),
        ("vacations", {"company": "1", "status": "próximas do prazo"}, "A"),
        ("vacations", {"company": "1", "status": "no prazo"}, ""),
        ("asos", {"company": "1"}, "AC"),
        ("asos", {"company": "1", "type": "Tipo fictício Y"}, "C"),
        ("asos", {"company": "1", "status": "vencido"}, "A"),
        ("asos", {"company": "1", "expiration_from": "today"}, "C"),
        ("asos", {"company": "1", "expiration_to": "today"}, "A"),
        ("asos", {"company": "1", "expiration_from": "today", "expiration_to": "in_30_days"}, "C"),
        (
            "asos",
            {
                "company": "1",
                "type": "Tipo fictício Y",
                "status": "próximo do vencimento",
                "expiration_from": "today",
                "expiration_to": "in_30_days",
            },
            "C",
        ),
    ],
)
def test_individual_and_combined_filters_preserve_form_and_pdf(
    client, kind, filters, people
):
    dates = {
        "today": date.today().isoformat(),
        "in_30_days": (date.today() + timedelta(days=30)).isoformat(),
    }
    filters = {
        ("type_key" if key == "type" else key): (
            type_key(value) if key == "type" else dates.get(value, value)
        )
        for key, value in filters.items()
    }
    params = {"company": "", "status": ""}
    if kind == "vacations":
        params.update(reference_date="")
    if kind == "asos":
        params.update(
            type_key="", expiration_from="", expiration_to="", view="historico"
        )
    params.update(filters)
    response = client.get(f"/{kind}", params=params)
    assert response.status_code == 200
    assert_people(response.text, people)
    form = FilterForm(response.text)
    assert form.fields == {**params, "branch": ""}
    assert_people(pdf_text(client.get(form.export_url)), people)


@pytest.mark.parametrize("kind", ["vacations", "asos"])
def test_zero_company_is_not_treated_as_an_absent_filter(client, kind):
    response = client.get(f"/{kind}", params={"company": "0"})
    assert response.status_code == 200
    assert_people(response.text, "")
    export_url = FilterForm(response.text).export_url
    assert parse_qs(urlsplit(export_url).query) == {"company": ["0"]}
    assert_people(pdf_text(client.get(export_url)), "")


@pytest.mark.parametrize("path", ["/vacations", "/asos", "/vacations.pdf", "/asos.pdf"])
@pytest.mark.parametrize("value", ["abc", "1.5", " "])
def test_invalid_company_remains_422(client, path, value):
    response = client.get(path, params={"company": value})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "company"]


@pytest.mark.parametrize("path", ["/asos", "/asos.pdf"])
@pytest.mark.parametrize("field", ["expiration_from", "expiration_to"])
@pytest.mark.parametrize("value", ["not-a-date", "2026-02-30", " "])
def test_invalid_date_remains_422(client, path, field, value):
    response = client.get(path, params={field: value, "company": ""})
    assert response.status_code == 422
    assert any(error["loc"] == ["query", field] for error in response.json()["detail"])


@pytest.mark.parametrize(
    "kind,field", [("vacations", "status"), ("asos", "status"), ("asos", "type")]
)
def test_unknown_text_filter_still_has_no_matches(client, kind, field):
    params = {field: "unknown-text-filter"}
    assert_people(client.get(f"/{kind}", params=params).text, "")
    assert_people(pdf_text(client.get(f"/{kind}.pdf", params=params)), "")
