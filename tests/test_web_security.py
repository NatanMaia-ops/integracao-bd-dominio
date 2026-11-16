"""Controles HTTP exercitados somente com credenciais sintéticas."""

import logging
import re
import secrets

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from integracao_bd_dominio.web import create_app


def configured(monkeypatch, *, environment="development"):
    monkeypatch.setenv("IBD_WEB_ENV", environment)
    monkeypatch.setenv("IBD_WEB_USER", "usuario_sintetico")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica_apenas_para_teste")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")


def client_for(app, *, scheme="http", origin="127.0.0.1"):
    return TestClient(app, base_url=f"{scheme}://127.0.0.1", client=(origin, 50000))


def login_token(client):
    response = client.get("/login")
    assert response.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)


def sign_in(client, *, password="senha_sintetica_apenas_para_teste", headers=None):
    token = login_token(client)
    return client.post(
        "/login",
        data={"user": "usuario_sintetico", "password": password, "csrf": token},
        headers=headers,
        follow_redirects=False,
    )


def test_production_cookie_https_and_headers(monkeypatch):
    configured(monkeypatch, environment="production")
    monkeypatch.setenv("IBD_WEB_SESSION_MAX_AGE_SECONDS", "3600")
    app = create_app()
    insecure = client_for(app)
    assert insecure.get("/login").status_code == 403
    assert "strict-transport-security" not in insecure.get("/login").headers
    client = client_for(app, scheme="https")
    login_page = client.get("/login")
    assert login_page.headers["referrer-policy"] == "same-origin"
    cookie = login_page.headers["set-cookie"].lower()
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "max-age=3600" in cookie
    assert login_page.headers["strict-transport-security"] == "max-age=31536000"
    assert sign_in(client).status_code == 303
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "same-origin"
    assert "script-src 'none'" in response.headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in response.headers["content-security-policy"]


def test_development_http_only_on_localhost(monkeypatch):
    configured(monkeypatch)
    app = create_app()
    local = client_for(app)
    assert local.get("/login").status_code == 200
    assert "secure" not in local.get("/login").headers["set-cookie"].lower()
    assert sign_in(local).status_code == 303
    assert client_for(app, origin="203.0.113.4").get("/login").status_code == 403
    remote_host = TestClient(
        app, base_url="http://example.test", client=("127.0.0.1", 50000)
    )
    assert remote_host.get("/login").status_code == 403
    assert "strict-transport-security" not in local.get("/").headers


@pytest.mark.parametrize(
    "trusted,peer,expected",
    [
        ("", "172.30.0.2", 403),
        ("172.30.0.2", "172.30.0.2", 200),
        ("172.30.0.2", "172.30.0.3", 403),
    ],
)
def test_demo_behind_proxy_requires_explicit_trust(
    monkeypatch, trusted, peer, expected
):
    configured(monkeypatch, environment="production")
    app = create_app()
    proxy = ProxyHeadersMiddleware(app, trusted_hosts=trusted)

    async def internal_http(scope, receive, send):
        # TLS ends at the proxy; Uvicorn receives plain HTTP on the overlay.
        if scope["type"] == "http":
            scope = {**scope, "scheme": "http"}
        await proxy(scope, receive, send)

    with TestClient(
        internal_http,
        base_url="https://ibd.example.test",
        client=(peer, 50000),
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.4"},
    ) as client:
        response = client.get("/health")
        assert response.status_code == expected
        if expected == 200:
            assert response.json() == {"status": "ok", "mode": "demo"}
            assert sign_in(client).status_code == 303
            assert client.get("/").status_code == 200
            assert "secure" in client.get("/login").headers["set-cookie"].lower()
            assert (
                client.get("/health", headers={"X-Forwarded-Proto": "http"}).status_code
                == 403
            )


@pytest.mark.parametrize(
    "missing", ["IBD_WEB_USER", "IBD_WEB_PASSWORD", "IBD_WEB_SESSION_SECRET"]
)
def test_missing_credentials_fail_closed(monkeypatch, missing):
    configured(monkeypatch, environment="production")
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError):
        create_app()


def test_production_rejects_weak_secret_and_invalid_expiration(monkeypatch):
    configured(monkeypatch, environment="production")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", "a" * 80)
    with pytest.raises(RuntimeError):
        create_app()
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_SESSION_MAX_AGE_SECONDS", "86401")
    with pytest.raises(RuntimeError):
        create_app()


def test_repeated_login_recovers_and_ignores_untrusted_forwarded_header(monkeypatch):
    configured(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr("integracao_bd_dominio.web.time.monotonic", lambda: clock[0])
    app = create_app()
    client = client_for(app)
    for attempt in range(5):
        response = sign_in(
            client,
            password="incorreta",
            headers={"X-Forwarded-For": f"198.51.100.{attempt + 1}"},
        )
        assert response.status_code == 401
        assert "Credenciais inválidas" in response.text
        assert "usuario_sintetico" not in response.text
    blocked = sign_in(client, headers={"X-Forwarded-For": "198.51.100.99"})
    assert blocked.status_code == 429
    assert "senha_sintetica" not in blocked.text
    clock[0] += 901
    assert sign_in(client).status_code == 303
    assert client.get("/").status_code == 200


def test_login_limit_is_per_origin(monkeypatch):
    configured(monkeypatch)
    app = create_app()
    first = client_for(app, origin="127.0.0.1")
    second = client_for(app, origin="127.0.0.2")
    for _ in range(5):
        assert sign_in(first, password="incorreta").status_code == 401
    assert sign_in(first).status_code == 429
    assert sign_in(second).status_code == 303


def test_pdf_headers_and_logout_csrf(monkeypatch):
    configured(monkeypatch)
    client = client_for(create_app())
    assert sign_in(client).status_code == 303
    for path in ("/vacations.pdf", "/asos.pdf"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.content.startswith(b"%PDF-")
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "same-origin"
        assert "script-src 'none'" in response.headers["content-security-policy"]
    assert client.get("/logout", follow_redirects=False).status_code == 405
    assert client.post("/logout", data={"csrf": "errado"}).status_code == 403
    assert client.get("/").status_code == 200
    page = client.get("/").text
    token = re.search(
        r'action="/logout"><input type="hidden" name="csrf" value="([^"]+)"', page
    ).group(1)
    assert (
        client.post("/logout", data={"csrf": token}, follow_redirects=False).status_code
        == 303
    )
    assert client.get("/", follow_redirects=False).status_code == 303


def test_login_csrf_cookie_and_origin_failure_matrix(monkeypatch, caplog):
    configured(monkeypatch)
    caplog.set_level(logging.INFO, logger="integracao_bd_dominio.web")
    app = create_app()

    client = client_for(app)
    token = login_token(client)
    response = client.post(
        "/login",
        data={
            "user": "usuario_sintetico",
            "password": "senha_sintetica_apenas_para_teste",
        },
        follow_redirects=False,
    )
    assert response.status_code == 422  # Required form field is absent; fails closed.

    client = client_for(app)
    token = login_token(client)
    assert (
        client.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica_apenas_para_teste",
                "csrf": "wrong",
            },
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert "reason=csrf_token_mismatch" in caplog.text

    client = client_for(app)
    token = login_token(client)
    client.cookies.clear()
    assert (
        client.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica_apenas_para_teste",
                "csrf": token,
            },
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert "reason=csrf_session_missing_without_cookie" in caplog.text

    client = client_for(app)
    token = login_token(client)
    client.cookies.set("ibd5_session", "invalid")
    assert (
        client.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica_apenas_para_teste",
                "csrf": token,
            },
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert "reason=csrf_session_missing_with_cookie" in caplog.text

    client = client_for(app)
    token = login_token(client)
    for headers in (
        {"Origin": "null"},
        {"Origin": "null", "Referer": "http://127.0.0.1/login"},
        {"Origin": "http://example.invalid"},
        {"Referer": "http://example.invalid/login"},
    ):
        assert (
            client.post(
                "/login",
                data={
                    "user": "usuario_sintetico",
                    "password": "senha_sintetica_apenas_para_teste",
                    "csrf": token,
                },
                headers=headers,
                follow_redirects=False,
            ).status_code
            == 403
        )
    assert "reason=origin_mismatch" in caplog.text

    # Origin is checked first: a null origin cannot be rescued by a valid CSRF token.
    assert client.cookies.get("ibd5_session")

    client = client_for(app)
    token = login_token(client)
    assert (
        client.post(
            "/login",
            data={"user": "usuario_sintetico", "password": "wrong", "csrf": token},
            follow_redirects=False,
        ).status_code
        == 401
    )

    client = client_for(app)
    token = login_token(client)
    assert (
        client.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica_apenas_para_teste",
                "csrf": token,
            },
            headers={"Origin": "http://127.0.0.1"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert "senha_sintetica_apenas_para_teste" not in caplog.text
    assert token not in caplog.text


def test_session_cookie_is_namespaced_and_cross_instance_secret_mismatch(
    monkeypatch, caplog
):
    configured(monkeypatch)
    caplog.set_level(logging.INFO, logger="integracao_bd_dominio.web")
    first = client_for(create_app())
    token = login_token(first)
    cookie = first.cookies.get("ibd5_session")
    assert cookie
    assert "ibd5_session=" in first.get("/login").headers["set-cookie"]

    # Another localhost application's generic cookie cannot shadow this session.
    same_app = client_for(first.app)
    assert (
        same_app.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica_apenas_para_teste",
                "csrf": token,
            },
            headers={"Cookie": f"session=invalid; ibd5_session={cookie}"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    second = client_for(create_app())
    assert (
        second.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica_apenas_para_teste",
                "csrf": token,
            },
            headers={"Cookie": f"ibd5_session={cookie}"},
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert "reason=csrf_session_missing_with_cookie" in caplog.text
    assert cookie not in caplog.text


def test_login_remains_valid_after_another_tab_opens(monkeypatch):
    configured(monkeypatch)
    client = client_for(create_app())
    first_tab_token = login_token(client)
    assert login_token(client) != first_tab_token

    response = client.post(
        "/login",
        data={
            "user": "usuario_sintetico",
            "password": "senha_sintetica_apenas_para_teste",
            "csrf": first_tab_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_legacy_session_cookie_does_not_supply_login_csrf(monkeypatch, caplog):
    configured(monkeypatch)
    caplog.set_level(logging.INFO, logger="integracao_bd_dominio.web")
    client = client_for(create_app())
    token = login_token(client)
    signed_session = client.cookies.get("ibd5_session")
    client.cookies.clear()
    client.cookies.set("session", signed_session)

    response = client.post(
        "/login",
        data={
            "user": "usuario_sintetico",
            "password": "senha_sintetica_apenas_para_teste",
            "csrf": token,
        },
        headers={"Origin": "http://127.0.0.1"},
        follow_redirects=False,
    )
    assert response.status_code == 403
    assert "reason=csrf_session_missing_without_cookie" in caplog.text
