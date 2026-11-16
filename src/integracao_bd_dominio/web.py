"""Painel local de demonstração; não abre conexão ODBC."""

import logging
import os
import secrets
import time
from collections import deque
from datetime import date, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from threading import Lock
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BeforeValidator
from starlette.middleware.sessions import SessionMiddleware

from integracao_bd_dominio.demo_data import DemoSource, ReportSource
from integracao_bd_dominio.limits import ReportLimitError
from integracao_bd_dominio.pdf_reports import render_report
from integracao_bd_dominio.report_rules import (
    UNKNOWN_EXPIRED_STATUS,
    aso_status,
    vacation_group,
)
from integracao_bd_dominio.snapshots import database_path
from integracao_bd_dominio.stored_data import StoredSource

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
logger = logging.getLogger(__name__)
SESSION_COOKIE_NAME = "ibd5_session"
LOGIN_CSRF_TOKEN_LIMIT = 4

LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'none'; "
    "style-src 'self' https://cdn.jsdelivr.net; "
    "img-src 'self' data:; font-src 'self' data:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


def _empty_filter_as_none(value):
    """HTML GET forms send empty controls; validate every nonempty value normally."""
    return None if value == "" else value


OptionalCompanyFilter = Annotated[int | None, BeforeValidator(_empty_filter_as_none)]
OptionalDateFilter = Annotated[date | None, BeforeValidator(_empty_filter_as_none)]
OptionalTextFilter = Annotated[str | None, BeforeValidator(_empty_filter_as_none)]


class LoginLimiter:
    """Limita falhas por endereço do cliente neste processo."""

    def __init__(self):
        self.failures = {}
        self.lock = Lock()

    def _recent(self, origin, now):
        failures = self.failures.setdefault(origin, deque())
        while failures and now - failures[0] >= LOGIN_FAILURE_WINDOW_SECONDS:
            failures.popleft()
        if not failures:
            self.failures.pop(origin, None)
        return failures

    def blocked(self, origin):
        with self.lock:
            return len(self._recent(origin, time.monotonic())) >= LOGIN_FAILURE_LIMIT

    def failed(self, origin):
        with self.lock:
            now = time.monotonic()
            failures = self._recent(origin, now)
            failures.append(now)
            self.failures[origin] = failures

    def succeeded(self, origin):
        with self.lock:
            self.failures.pop(origin, None)


def _loopback(value):
    if value == "localhost":
        return True
    try:
        return ip_address(value).is_loopback
    except ValueError:
        return False


def _same_origin(request: Request, value: str) -> bool:
    """Compare scheme, host and effective port without trusting forwarded headers."""
    try:
        supplied = urlsplit(value)
        expected = request.url
        if supplied.scheme not in {"http", "https"} or supplied.hostname is None:
            return False
        if supplied.username is not None or supplied.password is not None:
            return False
        supplied_port = supplied.port or (443 if supplied.scheme == "https" else 80)
        expected_port = expected.port or (443 if expected.scheme == "https" else 80)
        return (
            supplied.scheme == expected.scheme
            and supplied.hostname == expected.hostname
            and supplied_port == expected_port
        )
    except ValueError:
        return False


def _request_origin_valid(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is not None:
        return _same_origin(request, origin)
    referer = request.headers.get("referer")
    return referer is None or _same_origin(request, referer)


def _issue_login_csrf(request: Request) -> str:
    """Keep a small set of form tokens so another login tab cannot invalidate one."""
    existing = request.session.get("login_csrf_tokens", [])
    if not isinstance(existing, list):
        existing = []
    token = secrets.token_urlsafe(24)
    request.session["login_csrf_tokens"] = [
        value for value in existing if isinstance(value, str)
    ][-(LOGIN_CSRF_TOKEN_LIMIT - 1) :] + [token]
    return token


def _consume_login_csrf(request: Request, supplied: str) -> bool:
    existing = request.session.get("login_csrf_tokens", [])
    if not isinstance(existing, list):
        return False
    for index, value in enumerate(existing):
        if isinstance(value, str) and secrets.compare_digest(supplied, value):
            request.session["login_csrf_tokens"] = (
                existing[:index] + existing[index + 1 :]
            )
            return True
    return False


def _web_settings():
    environment = os.environ.get("IBD_WEB_ENV", "development")
    if environment not in {"development", "production"}:
        raise RuntimeError("IBD_WEB_ENV deve ser development ou production")
    raw_age = os.environ.get("IBD_WEB_SESSION_MAX_AGE_SECONDS", "28800")
    try:
        max_age = int(raw_age)
    except ValueError as error:
        raise RuntimeError("Expiração da sessão inválida") from error
    if not 60 <= max_age <= 86400:
        raise RuntimeError("Expiração da sessão deve estar entre 60 e 86400 segundos")
    return environment, max_age


def vacation_status(row, today):
    deadline = row.get("deadline")
    if deadline is None:
        return "informação ausente"
    if deadline < today:
        return "prazo vencido"
    if deadline <= today + timedelta(days=40):
        return "próximas do prazo"
    return "no prazo"


def select_vacations(source, *, company=None, status=None, today=None):
    today = today or date.today()
    rows = [
        {**row, "status": vacation_status(row, today), "group": vacation_group(row)}
        for row in source.vacations()
    ]
    return [
        row
        for row in rows
        if (company is None or row["company_id"] == company)
        and (status is None or row["status"] == status)
    ]


def select_asos(
    source,
    *,
    company=None,
    type=None,
    status=None,
    expiration_from=None,
    expiration_to=None,
    today=None,
):
    today = today or date.today()
    rows = [{**row, "status": aso_status(row, today)} for row in source.certificates()]
    return [
        row
        for row in rows
        if (company is None or row["company_id"] == company)
        and (type is None or row["type"] == type)
        and (status is None or row["status"] == status)
        and (
            expiration_from is None
            or (row["expiration"] is not None and row["expiration"] >= expiration_from)
        )
        and (
            expiration_to is None
            or (row["expiration"] is not None and row["expiration"] <= expiration_to)
        )
    ]


def create_app(source: ReportSource | None = None) -> FastAPI:
    environment, max_age = _web_settings()
    username = os.environ.get("IBD_WEB_USER", "")
    password = os.environ.get("IBD_WEB_PASSWORD", "")
    secret = os.environ.get("IBD_WEB_SESSION_SECRET", "")
    if not username or not password or len(secret) < 32:
        raise RuntimeError(
            "Configure IBD_WEB_USER, IBD_WEB_PASSWORD e IBD_WEB_SESSION_SECRET (mínimo 32 caracteres)."
        )
    if environment == "production" and (
        len(secret) < 43 or len(set(secret)) < 16 or secret in {username, password}
    ):
        raise RuntimeError(
            "IBD_WEB_SESSION_SECRET de produção deve ser aleatório e forte"
        )
    if source is None:
        mode = os.environ.get("IBD_WEB_DATA_MODE", "demo")
        if mode == "demo":
            source = DemoSource()
        elif mode == "persistent":
            path = os.environ.get("IBD_SQLITE_PATH")
            if not path:
                raise RuntimeError("Configure IBD_SQLITE_PATH para o modo persistente.")
            source = StoredSource(database_path(path))
        else:
            raise RuntimeError("IBD_WEB_DATA_MODE inválido")
    app = FastAPI(title="IBD-5 Demonstração")
    app.state.data_mode = "persistent" if isinstance(source, StoredSource) else "demo"
    login_limiter = LoginLimiter()
    app.mount(
        "/static",
        StaticFiles(directory=str(Path(__file__).parent / "static")),
        name="static",
    )

    def report_source(request):
        return request.state.report_source

    def page_meta(request):
        current = report_source(request)
        return {
            "mode": app.state.data_mode,
            "last_sync": current.last_sync() or "Nunca",
            "update_state": current.update_state()
            if isinstance(current, StoredSource)
            else "Demonstração",
            "unknown_employees": current.unknown_employee_count()
            if isinstance(current, StoredSource)
            else 0,
        }

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if environment == "development" and (
            not _loopback(request.url.hostname)
            or request.client is None
            or not _loopback(request.client.host)
        ):
            if request.url.path == "/login":
                logger.info("login_rejected reason=non_loopback_request")
            response = HTMLResponse("Origem não permitida", status_code=403)
        elif environment == "production" and request.url.scheme != "https":
            if request.url.path == "/login":
                logger.info("login_rejected reason=https_required")
            response = HTMLResponse("HTTPS obrigatório", status_code=403)
        elif (
            request.url.path not in {"/login", "/health"}
            and not request.url.path.startswith("/static/")
            and not request.session.get("authenticated")
        ):
            response = RedirectResponse("/login", status_code=303)
        else:
            request.state.report_source = (
                source.for_request() if isinstance(source, StoredSource) else source
            )
            response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["Cache-Control"] = "no-store"
        if environment == "production" and request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "mode": "persistent" if isinstance(source, StoredSource) else "demo",
        }

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        token = _issue_login_csrf(request)
        return templates.TemplateResponse(
            request, "login.html", {"csrf": token, "meta": page_meta(request)}
        )

    @app.post("/login")
    def login(
        request: Request,
        user: str = Form(),
        password_input: str = Form(alias="password"),
        csrf: str = Form(),
    ):
        origin = request.client.host if request.client else "unknown"
        if login_limiter.blocked(origin):
            return HTMLResponse(
                "Não foi possível entrar agora. Tente mais tarde.", status_code=429
            )
        if not _request_origin_valid(request):
            logger.info("login_rejected reason=origin_mismatch")
            return HTMLResponse("Requisição inválida", status_code=403)
        if not request.session.get("login_csrf_tokens"):
            reason = (
                "csrf_session_missing_with_cookie"
                if SESSION_COOKIE_NAME in request.cookies
                else "csrf_session_missing_without_cookie"
            )
            logger.info("login_rejected reason=%s", reason)
            return HTMLResponse("Requisição inválida", status_code=403)
        if not _consume_login_csrf(request, csrf):
            logger.info("login_rejected reason=csrf_token_mismatch")
            return HTMLResponse("Requisição inválida", status_code=403)
        if not (
            secrets.compare_digest(user, username)
            and secrets.compare_digest(password_input, password)
        ):
            login_limiter.failed(origin)
            token = _issue_login_csrf(request)
            return templates.TemplateResponse(
                request,
                "login.html",
                {
                    "csrf": token,
                    "error": "Credenciais inválidas",
                    "meta": page_meta(request),
                },
                status_code=401,
            )
        login_limiter.succeeded(origin)
        request.session.clear()
        request.session["authenticated"] = True
        request.session["logout_csrf"] = secrets.token_urlsafe(24)
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form()):
        expected = request.session.get("logout_csrf", "")
        if not expected or not secrets.compare_digest(csrf, expected):
            return HTMLResponse("Requisição inválida", status_code=403)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        current = report_source(request)
        today = date.today()
        vacations = current.vacations()
        certificates = current.certificates()
        metrics = {
            "companies": len(current.companies()),
            "vacations": sum(
                vacation_status(r, today) == "próximas do prazo" for r in vacations
            ),
            "overdue": sum(aso_status(r, today) == "vencido" for r in certificates),
            "upcoming": sum(
                aso_status(r, today) == "próximo do vencimento" for r in certificates
            ),
            "unclassified_overdue": sum(
                aso_status(r, today) == UNKNOWN_EXPIRED_STATUS for r in certificates
            ),
            "last_sync": current.last_sync() or "Nunca",
            "update_state": current.update_state()
            if isinstance(current, StoredSource)
            else "Demonstração",
        }
        return templates.TemplateResponse(
            request, "dashboard.html", {"metrics": metrics, "meta": page_meta(request)}
        )

    @app.get("/vacations", response_class=HTMLResponse)
    def vacations_page(
        request: Request,
        company: OptionalCompanyFilter = None,
        status: OptionalTextFilter = None,
    ):
        current = report_source(request)
        rows = select_vacations(current, company=company, status=status)
        return templates.TemplateResponse(
            request,
            "vacations.html",
            {
                "rows": rows,
                "companies": current.companies(),
                "company": company,
                "status": status,
                "meta": page_meta(request),
            },
        )

    @app.get("/asos", response_class=HTMLResponse)
    def asos_page(
        request: Request,
        company: OptionalCompanyFilter = None,
        type: OptionalTextFilter = None,
        status: OptionalTextFilter = None,
        expiration_from: OptionalDateFilter = None,
        expiration_to: OptionalDateFilter = None,
    ):
        current = report_source(request)
        rows = select_asos(
            current,
            company=company,
            type=type,
            status=status,
            expiration_from=expiration_from,
            expiration_to=expiration_to,
        )
        return templates.TemplateResponse(
            request,
            "asos.html",
            {
                "rows": rows,
                "companies": current.companies(),
                "types": sorted({r["type"] for r in current.certificates()}),
                "company": company,
                "type_filter": type,
                "status": status,
                "expiration_from": expiration_from,
                "expiration_to": expiration_to,
                "meta": page_meta(request),
            },
        )

    def pdf_response(request, kind, rows, *, company=None):
        current = report_source(request)
        try:
            data = render_report(
                kind,
                rows,
                generated_at=datetime.now(),
                last_sync=current.last_sync(),
                update_state=current.update_state()
                if isinstance(current, StoredSource)
                else "Demonstração",
                demo=not isinstance(current, StoredSource),
                unknown_employee_count=current.unknown_employee_count(company=company)
                if isinstance(current, StoredSource)
                else 0,
            )
        except ReportLimitError:
            return Response("Relatório excede o limite de registros", status_code=413)
        return Response(
            data,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="relatorio-{kind}.pdf"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/vacations.pdf")
    def vacations_pdf(
        request: Request,
        company: OptionalCompanyFilter = None,
        status: OptionalTextFilter = None,
    ):
        return pdf_response(
            request,
            "vacations",
            select_vacations(report_source(request), company=company, status=status),
            company=company,
        )

    @app.get("/asos.pdf")
    def asos_pdf(
        request: Request,
        company: OptionalCompanyFilter = None,
        type: OptionalTextFilter = None,
        status: OptionalTextFilter = None,
        expiration_from: OptionalDateFilter = None,
        expiration_to: OptionalDateFilter = None,
    ):
        return pdf_response(
            request,
            "asos",
            select_asos(
                report_source(request),
                company=company,
                type=type,
                status=status,
                expiration_from=expiration_from,
                expiration_to=expiration_to,
            ),
            company=company,
        )

    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie=SESSION_COOKIE_NAME,
        same_site="strict",
        https_only=environment == "production",
        max_age=max_age,
    )
    return app


def get_app() -> FastAPI:
    return create_app()
