"""Characterize proxy trust boundaries; these tests do not emulate Traefik/TLS."""

import re
import secrets

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from integracao_bd_dominio.web import create_app

CURRENT_TRUST = "10.11.0.11,10.11.0.15"


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("IBD_WEB_ENV", "production")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    monkeypatch.setenv("IBD_WEB_USER", "proxy-test")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "synthetic-proxy-password")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    return create_app()


def connection(
    app,
    *,
    peer,
    trusted=CURRENT_TRUST,
    scheme="http",
    headers_enabled=True,
    browser_scheme="https",
):
    observations = []

    async def observe(scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope)
            observations.append(
                {
                    "scheme": request.url.scheme,
                    "client": request.client.host,
                    "host": request.url.hostname,
                }
            )
        await app(scope, receive, send)

    backend = (
        ProxyHeadersMiddleware(observe, trusted_hosts=trusted)
        if headers_enabled
        else observe
    )

    async def transport(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "scheme": scheme, "client": (peer, 50000)}
        await backend(scope, receive, send)

    return TestClient(
        transport, base_url=f"{browser_scheme}://painel.example.test"
    ), observations


@pytest.mark.parametrize("peer", ["10.11.0.11", "10.11.0.15", "10.11.0.99"])
@pytest.mark.parametrize(
    "proto,trusted_status",
    [
        (None, 403),
        ("http", 403),
        ("https", 200),
        (" https ", 200),
        ("https,http", 403),
        ("HTTPS", 403),
    ],
)
def test_forwarded_scheme_is_an_assertion_from_the_trusted_peer(
    app, peer, proto, trusted_status
):
    client, _ = connection(app, peer=peer)
    with client:
        response = client.get(
            "/health", headers={} if proto is None else {"X-Forwarded-Proto": proto}
        )
    assert response.status_code == (
        trusted_status if peer in {"10.11.0.11", "10.11.0.15"} else 403
    )


def test_legitimate_and_forged_proto_from_same_peer_are_indistinguishable(app):
    results = []
    for browser_scheme in ("https", "http"):
        # Both requests have the same observable HTTP hop to Uvicorn. No claim
        # is made here that the real edge exposes the HTTP route to the app.
        client, observations = connection(
            app, peer="10.11.0.11", browser_scheme=browser_scheme
        )
        with client:
            response = client.get("/health", headers={"X-Forwarded-Proto": "https"})
            assert response.status_code == 200
            assert response.json() == {"status": "ok", "mode": "demo"}
            protected = client.get(
                "/vacations",
                headers={"X-Forwarded-Proto": "https"},
                follow_redirects=False,
            )
            assert protected.status_code == 303  # Scheme spoofing is not login.
        results.append(observations[0])
    assert results[0] == results[1]


@pytest.mark.parametrize(
    "peer,expected", [("10.11.0.11", 403), ("10.11.0.15", 200), ("10.11.0.99", 403)]
)
def test_removing_shared_peer_limits_sources_but_does_not_authenticate_proto(
    app, peer, expected
):
    client, _ = connection(app, peer=peer, trusted="10.11.0.15")
    with client:
        assert (
            client.get("/health", headers={"X-Forwarded-Proto": "https"}).status_code
            == expected
        )


def test_shared_cidr_reintroduces_unrelated_peers(app):
    client, _ = connection(app, peer="10.11.0.99", trusted="10.11.0.0/24")
    with client:
        assert (
            client.get("/health", headers={"X-Forwarded-Proto": "https"}).status_code
            == 200
        )


@pytest.mark.parametrize(
    "values,expected", [(["http", "https"], 200), (["https", "http"], 403)]
)
def test_duplicate_proto_uses_last_header_in_installed_uvicorn(app, values, expected):
    client, _ = connection(app, peer="10.11.0.15")
    with client:
        response = client.get(
            "/health", headers=[("X-Forwarded-Proto", value) for value in values]
        )
    assert response.status_code == expected


def test_forwarded_real_ip_host_and_port_are_not_independent_https_proof(app):
    client, observations = connection(app, peer="10.11.0.15")
    headers = {
        "Forwarded": 'for=198.51.100.10;proto=https;host="other.example.test"',
        "X-Real-IP": "198.51.100.10",
        "X-Forwarded-Host": "other.example.test",
        "X-Forwarded-Port": "443",
    }
    with client:
        assert client.get("/health", headers=headers).status_code == 403
        assert (
            client.get(
                "/health", headers={**headers, "X-Forwarded-Proto": "https"}
            ).status_code
            == 200
        )
    assert observations[-1] == {
        "scheme": "https",
        "client": "10.11.0.15",
        "host": "painel.example.test",
    }


@pytest.mark.parametrize("scheme,expected", [("http", 403), ("https", 200)])
def test_no_proxy_headers_uses_transport_scheme_without_header_override(
    app, scheme, expected
):
    client, observations = connection(
        app, peer="10.11.0.15", scheme=scheme, headers_enabled=False
    )
    with client:
        response = client.get(
            "/login",
            headers={
                "X-Forwarded-Proto": "https" if scheme == "http" else "http",
                "X-Forwarded-For": "198.51.100.1",
            },
        )
    assert response.status_code == expected
    assert observations[-1]["scheme"] == scheme
    assert observations[-1]["client"] == "10.11.0.15"
    if scheme == "https":
        assert "secure" in response.headers["set-cookie"].lower()


@pytest.mark.parametrize("mode", ["same_ip", "forged_ip", "appended_real_ip"])
def test_login_limiter_depends_on_the_provenance_of_forwarded_for(app, mode):
    client, observations = connection(app, peer="10.11.0.11")
    with client:
        statuses = []
        for attempt in range(6):
            claimed = (
                f"198.51.100.{attempt + 1}" if mode != "same_ip" else "198.51.100.1"
            )
            if mode == "appended_real_ip":
                claimed += ", 203.0.113.40"
            headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": claimed}
            page = client.get("/login", headers=headers)
            token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
            response = client.post(
                "/login",
                headers=headers,
                data={"user": "proxy-test", "password": "wrong", "csrf": token},
            )
            statuses.append(response.status_code)
    if mode == "forged_ip":
        # Demonstrates risk when a trusted shared hop passes arbitrary XFF.
        # This does not assert that Traefik omits appending the real remote IP.
        assert statuses == [401] * 6
        assert observations[-1]["client"] == "198.51.100.6"
    else:
        assert statuses == [401] * 5 + [429]
        if mode == "appended_real_ip":
            assert observations[-1]["client"] == "203.0.113.40"
