"""Testes de persistência de tema via sessão, segurança da rota e fonte Inter local."""
import hashlib
import re
from pathlib import Path

from test_web import client, sign_in
from test_individual_auth import auth, login as individual_login


STATIC_FONTS = Path(__file__).resolve().parents[1] / "src/integracao_bd_dominio/static/fonts"


def _extract_theme_csrf(html: str) -> str:
    match = re.search(
        r'action="/preferences/theme"[^>]*>\s*<input type="hidden" name="csrf" value="([^"]+)"',
        html,
    )
    assert match is not None
    return match.group(1)


def test_theme_persists_from_login_through_authenticated_navigation(client):
    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert 'data-theme="light"' in login_page.text
    assert "script-src 'none'" in login_page.headers["content-security-policy"]

    csrf = _extract_theme_csrf(login_page.text)
    toggle = client.post(
        "/preferences/theme",
        data={"csrf": csrf, "theme": "dark", "next": "/vacations"},
        follow_redirects=False,
    )
    assert toggle.status_code == 303
    # Unauthenticated toggle always returns to /login (never leaks protected routes).
    assert toggle.headers["location"] == "/login"
    assert 'data-theme="dark"' in client.get("/login").text

    # Sign in preserves dark theme preference across all authenticated pages.
    assert sign_in(client).status_code == 303
    for path in ("/", "/vacations", "/asos?company=1"):
        page = client.get(path)
        assert page.status_code == 200
        assert 'data-theme="dark"' in page.text

    # Toggle back to light while authenticated, preserving safe path + query.
    asos_html = client.get("/asos?company=1").text
    auth_csrf = _extract_theme_csrf(asos_html)
    back_to_light = client.post(
        "/preferences/theme",
        data={"csrf": auth_csrf, "theme": "light", "next": "/asos?company=1"},
        follow_redirects=False,
    )
    assert back_to_light.status_code == 303
    assert back_to_light.headers["location"] == "/asos?company=1"
    assert 'data-theme="light"' in client.get("/").text


def test_theme_route_security_csrf_origin_validation_and_safe_redirects(client):
    assert client.get("/preferences/theme", follow_redirects=False).status_code == 405

    login_html = client.get("/login").text
    csrf = _extract_theme_csrf(login_html)

    # Bad or missing CSRF rejected with 403.
    assert client.post(
        "/preferences/theme",
        data={"csrf": "invalido", "theme": "dark"},
        follow_redirects=False,
    ).status_code == 403
    assert client.post(
        "/preferences/theme",
        data={"theme": "dark"},
        follow_redirects=False,
    ).status_code == 403

    # Cross-origin rejected with 403.
    assert client.post(
        "/preferences/theme",
        data={"csrf": csrf, "theme": "dark"},
        headers={"origin": "https://evil.example"},
        follow_redirects=False,
    ).status_code == 403

    # Invalid theme values and unexpected fields rejected with 400.
    for bad_theme in ("", "blue", "dark;color:red", "DARK"):
        assert client.post(
            "/preferences/theme",
            data={"csrf": csrf, "theme": bad_theme},
            follow_redirects=False,
        ).status_code == 400
    assert client.post(
        "/preferences/theme",
        data={"csrf": csrf, "theme": "dark", "extra": "1"},
        follow_redirects=False,
    ).status_code == 400

    # Open redirects / unsafe paths fall back to "/" when authenticated.
    assert sign_in(client).status_code == 303
    auth_csrf = _extract_theme_csrf(client.get("/").text)
    for unsafe_next in (
        "https://evil.example/phish",
        "//evil.example/phish",
        "/logout",
        "/vacations.pdf",
        "/\\evil",
    ):
        resp = client.post(
            "/preferences/theme",
            data={"csrf": auth_csrf, "theme": "dark", "next": unsafe_next},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"


def test_theme_does_not_interfere_with_individual_session_invalidation(auth):
    store, admin, user, client = auth
    assert individual_login(client, "admin", "synthetic-admin").status_code == 303
    csrf = _extract_theme_csrf(client.get("/admin/users").text)
    resp = client.post(
        "/preferences/theme",
        data={"csrf": csrf, "theme": "dark", "next": "/admin/users"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/users"
    assert 'data-theme="dark"' in client.get("/admin/users").text

    # Invalidate admin session via password change; protected route must still redirect to /login.
    store.replace_password(admin.id, admin.id, "nova-senha-sintetica")
    blocked = client.get("/admin/users", follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"] == "/login"


def test_local_inter_font_and_license_served_offline(client):
    font_path = STATIC_FONTS / "InterVariable.woff2"
    license_path = STATIC_FONTS / "OFL.txt"
    assert font_path.is_file() and font_path.stat().st_size > 100_000
    assert license_path.is_file() and "SIL Open Font License" in license_path.read_text(encoding="utf-8")
    assert hashlib.sha256(font_path.read_bytes()).hexdigest() == (
        "693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3"
    )
    font_resp = client.get("/static/fonts/InterVariable.woff2")
    assert font_resp.status_code == 200
    assert len(font_resp.content) == font_path.stat().st_size
    lic_resp = client.get("/static/fonts/OFL.txt")
    assert lic_resp.status_code == 200
    assert "Inter Project Authors" in lic_resp.text
