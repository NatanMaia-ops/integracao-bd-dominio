"""Checks for the official Continus vector assets and their template integration."""

import re
import secrets
from pathlib import Path
from xml.etree import ElementTree

from fastapi.testclient import TestClient

from integracao_bd_dominio.web import create_app

STATIC = Path(__file__).resolve().parents[1] / "src/integracao_bd_dominio/static"
BRAND = STATIC / "brand"
SVG = "{http://www.w3.org/2000/svg}"


def test_official_vector_assets_have_original_geometry_and_colors():
    expected = {
        "continus-horizontal-light.svg": (25, 841.0975, 202.161),
        "continus-horizontal-dark.svg": (25, 841.0975, 202.161),
        "continus-stacked-light.svg": (25, 585.2485, 405.2758),
        "continus-stacked-dark.svg": (25, 585.2485, 405.2758),
        "continus-symbol.svg": (2, 317.3714, 326.185),
    }
    for name, (count, width, height) in expected.items():
        document = ElementTree.parse(BRAND / name)
        root = document.getroot()
        paths = root.findall(f"{SVG}path")
        assert len(paths) == count
        view_box = [float(value) for value in root.attrib["viewBox"].split()]
        assert abs(view_box[2] - width) < 0.0001
        assert abs(view_box[3] - height) < 0.0001
        assert all(
            path.attrib["d"] and path.attrib["fill"].startswith("rgb(")
            for path in paths
        )
        assert len(list(root)) == count  # No scripts, external images or fonts.
    light = (BRAND / "continus-horizontal-light.svg").read_text(encoding="utf-8")
    dark = (BRAND / "continus-horizontal-dark.svg").read_text(encoding="utf-8")
    assert "19.6% 22.7% 27.8%" in light
    assert "96.1% 96.1% 96.1%" in dark
    assert "0% 81.2% 100%" in light and "19.2% 56.1% 100%" in dark


def test_palette_and_branded_login_dashboard_routes(monkeypatch):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    monkeypatch.setenv("IBD_WEB_USER", "usuario_sintetico")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    for name, value in {
        "breu": "#070A14",
        "marinho": "#031C4D",
        "cobalto": "#004ABF",
        "azul-eletrico": "#0A72F7",
        "horizonte": "#318FFF",
        "ceu": "#7FB7FD",
        "ciano": "#00CFFF",
        "gelo": "#F4F9FF",
        "chama": "#FF5A1F",
        "tangerina": "#FF7631",
        "brasa": "#FF8A40",
        "mata": "#064E3B",
        "esmeralda": "#14C77E",
        "grafite": "#323A47",
    }.items():
        assert f"--{name}: {value};" in css
    assert "@media(max-width:900px)" in css
    assert "@media(max-width:380px)" in css

    client = TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )
    login = client.get("/login")
    assert "brand/continus-stacked-dark.svg" in login.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', login.text).group(1)
    assert (
        client.post(
            "/login",
            data={
                "user": "usuario_sintetico",
                "password": "senha_sintetica",
                "csrf": csrf,
            },
            follow_redirects=False,
        ).status_code
        == 303
    )
    for route in ("/", "/vacations", "/asos"):
        page = client.get(route)
        assert page.status_code == 200
        assert "brand/continus-horizontal-dark.svg" in page.text
        assert "brand/continus-horizontal-light.svg" in page.text
        assert "brand/continus-symbol.svg" in page.text
    asset = client.get("/static/brand/continus-horizontal-dark.svg")
    assert asset.status_code == 200
    assert asset.headers["content-type"].startswith("image/svg+xml")


def test_favicon_assets_and_ico_endpoint(monkeypatch):
    import struct
    import tomllib

    ico_path = STATIC / "favicon.ico"
    ico_bytes = ico_path.read_bytes()
    reserved, img_type, count = struct.unpack("<HHH", ico_bytes[:6])
    assert (reserved, img_type, count) == (0, 1, 3)
    dimensions = set()
    for index in range(count):
        width, height = struct.unpack("<BB", ico_bytes[6 + index * 16 : 8 + index * 16])
        dimensions.add((width or 256, height or 256))
    assert dimensions == {(16, 16), (32, 32), (48, 48)}

    for name, expected_size in (("favicon-32x32.png", (32, 32)), ("apple-touch-icon.png", (180, 180))):
        png_bytes = (STATIC / name).read_bytes()
        assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack(">II", png_bytes[16:24])
        assert (width, height) == expected_size

    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    monkeypatch.setenv("IBD_WEB_USER", "usuario_sintetico")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    ico_response = client.get("/favicon.ico")
    assert ico_response.status_code == 200
    assert ico_response.headers["content-type"] in {"image/x-icon", "image/vnd.microsoft.icon"}
    assert ico_response.content == ico_bytes
    assert ico_response.headers["x-content-type-options"] == "nosniff"
    assert ico_response.headers["referrer-policy"] == "same-origin"
    assert "script-src 'none'" in ico_response.headers["content-security-policy"]

    for static_png in ("/static/favicon-32x32.png", "/static/apple-touch-icon.png"):
        png_response = client.get(static_png)
        assert png_response.status_code == 200
        assert png_response.headers["content-type"] == "image/png"

    root = Path(__file__).resolve().parents[1]
    license_text = (root / "LICENSE").read_text(encoding="utf-8")
    assert "Copyright (c) 2026 Continus Contabilidade (continuscontabilidade.com.br)." in license_text
    assert "Todos os direitos reservados." in license_text
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert any("Continus Contabilidade" in author.get("name", "") for author in pyproject["project"]["authors"])
    assert "Continus Contabilidade" in pyproject["project"]["license"]["text"]


def test_favicon_links_and_license_footer_on_all_pages(monkeypatch):
    monkeypatch.setenv("IBD_WEB_ENV", "development")
    monkeypatch.setenv("IBD_WEB_DATA_MODE", "demo")
    monkeypatch.setenv("IBD_WEB_USER", "usuario_sintetico")
    monkeypatch.setenv("IBD_WEB_PASSWORD", "senha_sintetica")
    monkeypatch.setenv("IBD_WEB_SESSION_SECRET", secrets.token_urlsafe(48))
    client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    login = client.get("/login")
    assert login.status_code == 200
    assert '<link rel="icon" href="/favicon.ico" sizes="any">' in login.text
    assert re.search(r'<link rel="icon" type="image/png" sizes="32x32" href="[^"]*/static/favicon-32x32\.png\?v=[0-9a-f]{16}">', login.text)
    assert re.search(r'<link rel="apple-touch-icon" sizes="180x180" href="[^"]*/static/apple-touch-icon\.png\?v=[0-9a-f]{16}">', login.text)
    assert "© 2026 Continus Contabilidade · Sistema licenciado" in login.text

    csrf = re.search(r'name="csrf" value="([^"]+)"', login.text).group(1)
    assert client.post("/login", data={"user": "usuario_sintetico", "password": "senha_sintetica", "csrf": csrf}, follow_redirects=False).status_code == 303

    for route in ("/", "/vacations", "/asos"):
        page = client.get(route)
        assert page.status_code == 200
        assert '<link rel="icon" href="/favicon.ico" sizes="any">' in page.text
        assert re.search(r'<link rel="icon" type="image/png" sizes="32x32" href="[^"]*/static/favicon-32x32\.png\?v=[0-9a-f]{16}">', page.text)
        assert re.search(r'<link rel="apple-touch-icon" sizes="180x180" href="[^"]*/static/apple-touch-icon\.png\?v=[0-9a-f]{16}">', page.text)
        assert "© 2026 Continus Contabilidade · Sistema licenciado" in page.text

    theme_csrf = re.search(r'action="/preferences/theme".*?name="csrf" value="([^"]+)"', client.get("/").text, re.DOTALL).group(1)
    assert client.post("/preferences/theme", data={"csrf": theme_csrf, "theme": "dark", "next": "/"}, follow_redirects=False).status_code == 303
    dark_page = client.get("/")
    assert 'data-theme="dark"' in dark_page.text
    assert "© 2026 Continus Contabilidade · Sistema licenciado" in dark_page.text


def _dockerignore_ignored(rules: list[str], rel_path: str) -> bool:
    """Evaluate Docker .dockerignore rules sequentially for rel_path and its parents."""
    import fnmatch

    parts = rel_path.strip("/").split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]

    def _matches(pattern: str, candidate: str) -> bool:
        clean = pattern.strip("/")
        if clean == "**":
            return True
        if clean.startswith("**/"):
            suffix = clean[3:]
            return fnmatch.fnmatch(candidate, suffix) or any(
                fnmatch.fnmatch("/".join(candidate.split("/")[idx:]), suffix)
                for idx in range(len(candidate.split("/")))
            )
        return fnmatch.fnmatch(candidate, clean)

    for prefix in prefixes:
        ignored = False
        for raw in rules:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            pattern = line[1:] if negated else line
            if _matches(pattern, prefix):
                ignored = not negated
        if ignored:
            return True
    return False


def test_dockerignore_and_package_allow_static_icons():
    import tomllib

    root = Path(__file__).resolve().parents[1]
    rules = (root / ".dockerignore").read_text(encoding="utf-8").splitlines()

    for included in (
        "src/integracao_bd_dominio/static/favicon.ico",
        "src/integracao_bd_dominio/static/favicon-32x32.png",
        "src/integracao_bd_dominio/static/apple-touch-icon.png",
        "src/integracao_bd_dominio/static/app.css",
    ):
        assert not _dockerignore_ignored(rules, included), f"{included} está bloqueado no .dockerignore"

    for excluded in (
        "tests/test_brand.py",
        "docs/projeto/ESTADO-ATUAL.md",
        "artifacts/anything.json",
        ".env",
        "src/integracao_bd_dominio/static/.env",
        "src/integracao_bd_dominio/static/temp.tmp",
    ):
        assert _dockerignore_ignored(rules, excluded), f"{excluded} deveria estar bloqueado no .dockerignore"

    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["build-system"]["build-backend"] == "uv_build"
    uv_cfg = pyproject.get("tool", {}).get("uv", {}).get("build-backend", {})
    assert not uv_cfg.get("wheel-exclude") and not uv_cfg.get("source-exclude")
