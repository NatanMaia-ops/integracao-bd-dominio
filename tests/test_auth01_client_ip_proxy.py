"""AUTH-01: origem do LoginLimiter através de Traefik -> Nginx -> Uvicorn -> FastAPI."""

from __future__ import annotations

import re
import secrets
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from integracao_bd_dominio.web import create_app

ROOT = Path(__file__).resolve().parents[1]
NGINX_HEADERS_CONFIG = ROOT / "deploy" / "prod" / "nginx" / "ibd-proxy-headers.conf"

NGINX_PEER = "172.30.78.20"
USER = "usuario_sintetico"
PASSWORD = "senha_sintetica_apenas_para_teste"


def nginx_proxy_headers():
    """Lê as diretivas proxy_set_header versionadas para o Nginx de produção."""
    directives = []
    for raw_line in NGINX_HEADERS_CONFIG.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r'proxy_set_header\s+(\S+)\s+(""|\S+);', line)
        assert match is not None, f"diretiva Nginx não reconhecida: {line}"
        value = "" if match.group(2) == '""' else match.group(2)
        directives.append((match.group(1).lower(), value))
    return directives


def _remove_header(headers, name):
    target = name.lower().encode("latin1")
    return [(key, value) for key, value in headers if key.lower() != target]


def _set_header(headers, name, value):
    headers = _remove_header(headers, name)
    if value is not None:
        headers.append((name.lower().encode("latin1"), value.encode("latin1")))
    return headers


def _header_values(headers, name):
    target = name.lower().encode("latin1")
    return [value.decode("latin1") for key, value in headers if key.lower() == target]


def traefik_forward(headers, *, client_ip, browser_scheme, insecure=True):
    """Emula o Traefik 3.7.13: ForwardedHeaders + ReverseProxy anexando RemoteAddr."""
    if not insecure:
        for name in (
            "x-forwarded-for",
            "x-forwarded-proto",
            "x-forwarded-host",
            "x-forwarded-port",
            "x-forwarded-server",
            "x-real-ip",
        ):
            headers = _remove_header(headers, name)
    # Rewrite do middleware Traefik: dobra múltiplos XFF em um único valor.
    xff_values = _header_values(headers, "x-forwarded-for")
    if xff_values:
        headers = _set_header(headers, "X-Forwarded-For", ", ".join(xff_values))
    if not _header_values(headers, "x-real-ip"):
        headers = _set_header(headers, "X-Real-IP", client_ip)
    if not _header_values(headers, "x-forwarded-proto"):
        headers = _set_header(
            headers,
            "X-Forwarded-Proto",
            "https" if browser_scheme == "https" else "http",
        )
    # ReverseProxy do Traefik: preserva a cadeia existente e anexa RemoteAddr.
    prior = _header_values(headers, "x-forwarded-for")
    forwarded_for = ", ".join(prior) + ", " + client_ip if prior else client_ip
    headers = _set_header(headers, "X-Forwarded-For", forwarded_for)
    return headers


def nginx_forward(headers):
    """Aplica as diretivas versionadas do Nginx sobre a requisição recebida."""
    outgoing = list(headers)
    source = {
        "host": _header_values(headers, "host"),
        "x-forwarded-for": _header_values(headers, "x-forwarded-for"),
    }
    for name, value in nginx_proxy_headers():
        if value == "$http_x_forwarded_for":
            rewritten = ", ".join(source["x-forwarded-for"])
        elif value == "$http_host":
            rewritten = ", ".join(source["host"])
        else:
            rewritten = value
        # Nginx omite o cabeçalho quando o valor resultante é vazio.
        outgoing = _set_header(outgoing, name, rewritten or None)
    return outgoing


def production_app(monkeypatch, clock=None):
    monkeypatch.setenv("IBD_WEB_ENV", "production")
    monkeypatch.setenv("IBD_WEB_USER", USER)
    monkeypatch.setenv("IBD_WEB_PASSWORD", PASSWORD)
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    if clock is not None:
        monkeypatch.setattr(
            "integracao_bd_dominio.web.time.monotonic", lambda: clock[0]
        )
    return create_app()


def chain_client(
    app,
    *,
    client_ip,
    insecure_traefik=True,
    drop_forwarded_for=False,
):
    """Liga FastAPI atrás do ProxyHeadersMiddleware real do Uvicorn (peer=Nginx)."""
    observations = []

    async def observe(scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope)
            observations.append(
                {
                    "scheme": request.url.scheme,
                    "client": request.client.host if request.client else None,
                }
            )
        await app(scope, receive, send)

    uvicorn = ProxyHeadersMiddleware(observe, trusted_hosts=NGINX_PEER)

    async def transport(scope, receive, send):
        if scope["type"] != "http":
            await uvicorn(scope, receive, send)
            return
        # Browser -> Traefik.
        headers = traefik_forward(
            list(scope["headers"]),
            client_ip=client_ip,
            browser_scheme=scope.get("scheme", "https"),
            insecure=insecure_traefik,
        )
        if drop_forwarded_for:
            headers = _remove_header(headers, "x-forwarded-for")
        # Traefik -> Nginx -> Uvicorn (HTTP interno, peer imediato é o Nginx).
        headers = nginx_forward(headers)
        internal_scope = {
            **scope,
            "scheme": "http",
            "client": (NGINX_PEER, 50000),
            "headers": headers,
        }
        await uvicorn(internal_scope, receive, send)

    client = TestClient(
        transport, base_url="https://painel.example.test", client=(client_ip, 50000)
    )
    return client, observations


def login_token(client, headers=None):
    response = client.get("/login", headers=headers)
    assert response.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)


def sign_in(client, *, password=PASSWORD, headers=None):
    token = login_token(client, headers=headers)
    return client.post(
        "/login",
        data={"user": USER, "password": password, "csrf": token},
        headers=headers,
        follow_redirects=False,
    )


def test_versioned_nginx_config_preserves_chain_and_removes_spoofable_headers():
    directives = nginx_proxy_headers()
    by_name = dict(directives)
    assert by_name["x-forwarded-for"] == "$http_x_forwarded_for"
    assert by_name["x-forwarded-proto"] == "https"
    assert by_name["x-real-ip"] == ""
    assert by_name["forwarded"] == ""
    assert all(value != "$proxy_add_x_forwarded_for" for _, value in directives)


def test_different_client_ips_have_independent_counters(monkeypatch):
    clock = [1000.0]
    app = production_app(monkeypatch, clock)
    first, first_obs = chain_client(app, client_ip="198.51.100.10")
    second, second_obs = chain_client(app, client_ip="203.0.113.20")

    for _ in range(4):
        assert sign_in(first, password="incorreta").status_code == 401
        assert sign_in(second, password="incorreta").status_code == 401
    assert sign_in(first, password="incorreta").status_code == 401
    assert sign_in(first).status_code == 429
    assert sign_in(second, password="incorreta").status_code == 401
    assert sign_in(second).status_code == 429

    assert first_obs[-1] == {"scheme": "https", "client": "198.51.100.10"}
    assert second_obs[-1] == {"scheme": "https", "client": "203.0.113.20"}


def test_five_failures_of_one_ip_do_not_block_another(monkeypatch):
    app = production_app(monkeypatch, [1000.0])
    blocked, _ = chain_client(app, client_ip="198.51.100.11")
    other, other_obs = chain_client(app, client_ip="203.0.113.21")

    for _ in range(5):
        assert sign_in(blocked, password="incorreta").status_code == 401
    assert sign_in(blocked).status_code == 429
    assert sign_in(other).status_code == 303
    assert other_obs[-1] == {"scheme": "https", "client": "203.0.113.21"}


def test_same_ip_remains_limited_and_recovers_after_window(monkeypatch):
    clock = [1000.0]
    app = production_app(monkeypatch, clock)
    client, observations = chain_client(app, client_ip="198.51.100.12")

    for _ in range(5):
        assert sign_in(client, password="incorreta").status_code == 401
    assert sign_in(client).status_code == 429
    assert observations[-1] == {"scheme": "https", "client": "198.51.100.12"}

    clock[0] += 15 * 60 + 1
    assert sign_in(client).status_code == 303


def test_forged_forwarded_headers_do_not_bypass_limit_or_block_victim(monkeypatch):
    app = production_app(monkeypatch, [1000.0])
    attacker, observations = chain_client(app, client_ip="198.51.100.50")
    victim, victim_obs = chain_client(app, client_ip="203.0.113.99")

    for attempt in range(5):
        forged = {
            "X-Forwarded-For": f"203.0.113.99, 192.0.2.{attempt + 1}",
            "X-Real-IP": "203.0.113.99",
            "Forwarded": "for=203.0.113.99;proto=http",
            "X-Forwarded-Proto": "http",
        }
        assert (
            sign_in(attacker, password="incorreta", headers=forged).status_code == 401
        )
    assert (
        sign_in(
            attacker,
            headers={
                "X-Forwarded-For": "192.0.2.200",
                "X-Real-IP": "192.0.2.200",
                "Forwarded": "for=192.0.2.200;proto=http",
                "X-Forwarded-Proto": "http",
            },
        ).status_code
        == 429
    )
    assert observations[-1] == {"scheme": "https", "client": "198.51.100.50"}

    assert sign_in(victim).status_code == 303
    assert victim_obs[-1] == {"scheme": "https", "client": "203.0.113.99"}


def test_secure_traefik_mode_also_identifies_client_and_rejects_spoof(monkeypatch):
    app = production_app(monkeypatch, [1000.0])
    client, observations = chain_client(
        app, client_ip="198.51.100.60", insecure_traefik=False
    )

    for attempt in range(5):
        forged = {
            "X-Forwarded-For": f"192.0.2.{attempt + 1}",
            "X-Real-IP": "203.0.113.60",
            "X-Forwarded-Proto": "http",
        }
        assert sign_in(client, password="incorreta", headers=forged).status_code == 401
    assert sign_in(client, headers=forged).status_code == 429
    assert observations[-1] == {"scheme": "https", "client": "198.51.100.60"}


def test_missing_forwarded_ip_keeps_safe_fallback_without_bypass(monkeypatch):
    app = production_app(monkeypatch, [1000.0])
    client, observations = chain_client(
        app, client_ip="198.51.100.70", drop_forwarded_for=True
    )

    for attempt in range(5):
        forged = {
            "X-Real-IP": f"203.0.113.{attempt + 1}",
            "Forwarded": f"for=203.0.113.{attempt + 1};proto=https",
            "X-Forwarded-Proto": "http",
        }
        assert sign_in(client, password="incorreta", headers=forged).status_code == 401
    assert sign_in(client, headers=forged).status_code == 429
    # Sem XFF, o Uvicorn mantém o peer confiável (Nginx); nenhum cabeçalho
    # falsificado altera a chave e o limite continua aplicado.
    assert observations[-1] == {"scheme": "https", "client": NGINX_PEER}
