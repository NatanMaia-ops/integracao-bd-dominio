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
