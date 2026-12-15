"""Painel local de demonstração; não abre conexão ODBC."""

import hashlib
import logging
import mimetypes
import os
import secrets
import sqlite3
import stat
import time
from collections import deque
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from datetime import date as DateValue
from ipaddress import ip_address
from pathlib import Path
from threading import Lock
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BeforeValidator
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool

from integracao_bd_dominio.aso_types import (
    ASOTypeFilterError,
    resolve_type_filter,
    type_identity,
    type_label,
    type_options,
)
from integracao_bd_dominio.aso_types import (
    type_key as encode_type_key,
)
from integracao_bd_dominio.demo_data import DemoSource, ReportSource
from integracao_bd_dominio.company_access import AuthorizedSource, parse_company_access
from integracao_bd_dominio.company_identity import company_label, company_short, company_sort_key, filter_companies, format_cnpj
from integracao_bd_dominio.admin_permissions import FormError, clean_query, matches, parse_permission_form, read_body
from integracao_bd_dominio.identity_store import IdentityStore, StateConflictError
from integracao_bd_dominio.limits import ReportLimitError, data_limits
from integracao_bd_dominio.pdf_reports import render_report
from integracao_bd_dominio.provenance import (
    aso_readiness_text,
    Provenance,
    SourceKind,
    Freshness,
    freshness_text,
    parse_declaration,
    provenance_text,
    format_brasilia,
    freshness_alert,
    freshness_indicator,
    sync_text,
    resolve_metadata,
    source_text,
)
from integracao_bd_dominio.report_rules import (
    aso_status,
    eligible_for_operational_aso,
    functional_status,
    normalize_aso_scope,
    normalize_aso_view,
    select_latest_aso_per_type,
    vacation_avos,
    vacation_deadline_status,
    vacation_group,
    vacation_period_is_operational,
    vacation_proportional_days,
    vacation_remaining_days,
    validate_full_aso_mode,
)
from integracao_bd_dominio.snapshots import database_path
from integracao_bd_dominio.stored_data import StoredSource

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
STATIC_DIR = Path(__file__).parent / "static"
FAVICON_BYTES = (STATIC_DIR / "favicon.ico").read_bytes()
STATIC_CACHE_CONTROL = "public, max-age=31536000, immutable"
mimetypes.add_type("font/woff2", ".woff2")  # o mimetypes do Python 3.12 não conhece WOFF2
mimetypes.add_type("image/x-icon", ".ico")


def static_hashes() -> dict[str, str]:
    """Versão determinística (SHA-256 truncado) de cada recurso público de /static."""
    return {
        path.relative_to(STATIC_DIR).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        for path in sorted(STATIC_DIR.rglob("*")) if path.is_file()
    }


STATIC_HASHES = static_hashes()


def _static_url(request: Request, path: str):
    """URL do recurso com ?v=<hash do conteúdo>; só essa forma recebe cache HTTP."""
    url = request.url_for("static", path=path)
    version = STATIC_HASHES.get(path)
    return url.include_query_params(v=version) if version else url


templates.env.globals["static_url"] = _static_url
templates.env.globals["company_label"] = company_label
templates.env.globals["company_short"] = company_short
templates.env.globals["format_cnpj"] = format_cnpj
logger = logging.getLogger(__name__)


def _company_search(request):
    """Termo de busca de empresas (nome, CNPJ ou código); processado no servidor, sem JavaScript."""
    values = request.query_params.getlist("busca")
    if len(values) > 1:
        raise HTTPException(422, "Parâmetros de filtro conflitantes")
    try:
        return clean_query(values[0]) if values else ""
    except FormError:
        raise HTTPException(422, "Busca inválida") from None


def _company_choices(companies, query, selected=None):
    """Opções do seletor: só empresas já autorizadas à identidade; a empresa selecionada é mantida."""
    shown = filter_companies(companies, query)
    matched = len(shown)
    if selected is not None and all(item["id"] != selected for item in shown):
        shown = sorted(shown + [item for item in companies if item["id"] == selected], key=company_sort_key)
    return shown, matched
SESSION_COOKIE_NAME = "ibd5_session"
LOGIN_CSRF_TOKEN_LIMIT = 4

LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
ALLOWED_THEMES = frozenset({"light", "dark"})
SAFE_THEME_REDIRECT_PATHS = frozenset({"/", "/vacations", "/asos", "/admin/users"})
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


def _session_theme(request: Request) -> str:
    value = request.session.get("theme")
    return value if isinstance(value, str) and value in ALLOWED_THEMES else "light"


def _theme_csrf(request: Request) -> str:
    if request.session.get("authenticated"):
        existing = request.session.get("logout_csrf")
        if isinstance(existing, str) and existing:
            return existing
    existing = request.session.get("theme_csrf")
    if isinstance(existing, str) and existing:
        return existing
    token = secrets.token_urlsafe(24)
    request.session["theme_csrf"] = token
    return token


def _safe_theme_redirect(target: str | None, *, authenticated: bool) -> str:
    if not authenticated:
        return "/login"
    if (
        not isinstance(target, str)
        or not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or "\r" in target
        or "\n" in target
    ):
        return "/"
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or parts.path not in SAFE_THEME_REDIRECT_PATHS:
        return "/"
    return target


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
    return vacation_deadline_status(row, today)


def _branch_ids(source, company):
    if type(company) is not int or company not in {item["id"] for item in source.companies()}:
        return set()
    if hasattr(source, "branch_ids"):
        return source.branch_ids(company)
    return {row["branch_id"] for row in source.vacations() + source.certificates()
            if row["company_id"] == company and type(row.get("branch_id")) is int}


def select_vacations(source, *, company=None, branch=None, status=None, today=None, reference_date=None,
                     details=True):
    """`details=False` omite avos, dias e saldo (só prazo e grupo), para quem apenas conta por status."""
    ref_date = reference_date or today or date.today()
    if branch is not None and (type(branch) is not int or branch not in _branch_ids(source, company)):
        return []
    rows = []
    for raw in source.vacations():
        normalized = {**raw, "functional_status": functional_status(raw.get("functional_status"))}
        if not vacation_period_is_operational(normalized):
            continue
        row = {
            **normalized,
            "status": vacation_deadline_status(normalized, ref_date),
            "group": vacation_group(normalized),
        }
        if details:
            avos = vacation_avos(normalized, ref_date) if normalized.get("original_status") == 1 else None
            row["avos"] = avos
            row["proportional_days"] = vacation_proportional_days(normalized, ref_date, avos=avos)
            row["days_remaining"] = vacation_remaining_days(normalized)
        rows.append(row)
    return [
        row
        for row in rows
        if (company is None or row["company_id"] == company)
        and (branch is None or row.get("branch_id") == branch)
        and (status is None or row["status"] == status)
    ]


def _consolidated_aso_sort_key(row, companies_by_id):
    company_item = companies_by_id.get(
        row["company_id"],
        {"id": row["company_id"], "name": row.get("company", "")},
    )
    exp = row.get("expiration")
    has_exp = isinstance(exp, DateValue) and not isinstance(exp, datetime)
    exam = row.get("exam_date")
    has_exam = isinstance(exam, DateValue) and not isinstance(exam, datetime)
    return (
        company_sort_key(company_item),
        0 if has_exp else 1,
        exp if has_exp else DateValue.max,
        str(row.get("employee", "")).casefold(),
        str(row.get("employee", "")),
        str(type_label(row.get("type"))).casefold(),
        exam if has_exam else DateValue.max,
        str(row.get("id", "")),
    )


def _aso_selection(
    source,
    *,
    company=None,
    branch=None,
    type=None,
    type_key=None,
    status=None,
    expiration_from=None,
    expiration_to=None,
    view=None,
    scope=None,
    today=None,
):
    today = today or date.today()
    resolved_view = normalize_aso_view(view)
    resolved_scope = normalize_aso_scope(scope)
    companies_by_id = {item["id"]: item for item in source.companies()}
    if resolved_scope == "all":
        if not companies_by_id:
            return [], resolve_type_filter([], key=type_key, legacy=type)
        if branch is not None:
            if branch.__class__ is not int:
                return [], resolve_type_filter([], key=type_key, legacy=type)
            branch_ids_by_company = {cid: _branch_ids(source, cid) for cid in companies_by_id}
            rows = [
                {**row, "status": aso_status(row, today)}
                for row in source.certificates()
                if row["company_id"] in companies_by_id
                and row.get("branch_id") == branch
                and branch in branch_ids_by_company[row["company_id"]]
                and eligible_for_operational_aso(row.get("functional_status"))
            ]
        else:
            rows = [
                {**row, "status": aso_status(row, today)}
                for row in source.certificates()
                if row["company_id"] in companies_by_id
                and eligible_for_operational_aso(row.get("functional_status"))
            ]
    else:
        if company is None or company not in companies_by_id:
            return [], resolve_type_filter([], key=type_key, legacy=type)
        if branch is not None and (branch.__class__ is not int or branch not in _branch_ids(source, company)):
            return [], resolve_type_filter([], key=type_key, legacy=type)
        rows = [
            {**row, "status": aso_status(row, today)}
            for row in source.certificates()
            if row["company_id"] == company
            and (branch is None or row.get("branch_id") == branch)
            and eligible_for_operational_aso(row.get("functional_status"))
        ]
    if resolved_view == "controle":
        rows = select_latest_aso_per_type(rows, type_identity_fn=type_identity)
    selected_type = resolve_type_filter(rows, key=type_key, legacy=type)
    filtered = [
        row
        for row in rows
        if (resolved_scope == "all" or company is None or row["company_id"] == company)
        and (selected_type is None or type_identity(row["type"]) == selected_type)
        and (status is None or row["status"] == status)
        and (
            expiration_from is None
            or (isinstance(row["expiration"], DateValue) and not isinstance(row["expiration"], datetime) and row["expiration"] >= expiration_from)
        )
        and (
            expiration_to is None
            or (isinstance(row["expiration"], DateValue) and not isinstance(row["expiration"], datetime) and row["expiration"] <= expiration_to)
        )
    ]
    if resolved_scope == "all":
        filtered.sort(key=lambda row: _consolidated_aso_sort_key(row, companies_by_id))
    return filtered, selected_type


def select_asos(
    source,
    *,
    company=None,
    branch=None,
    type=None,
    type_key=None,
    status=None,
    expiration_from=None,
    expiration_to=None,
    view=None,
    scope=None,
    today=None,
):
    return _aso_selection(
        source,
        company=company,
        branch=branch,
        type=type,
        type_key=type_key,
        status=status,
        expiration_from=expiration_from,
        expiration_to=expiration_to,
        view=view,
        scope=scope,
        today=today,
    )[0]


def _request_asos(request, source, **filters):
    query = request.query_params
    if any(len(query.getlist(name)) != 1 for name in query) or (
        "type" in query and "type_key" in query
    ):
        raise HTTPException(422, "Parâmetros de filtro de ASO conflitantes")
    try:
        rows, identity = _aso_selection(source, **filters)
    except ASOTypeFilterError:
        raise HTTPException(
            422, "Filtro de tipo inválido ou ambíguo; selecione pelo painel"
        ) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    canonical_key = encode_type_key(identity[1]) if identity is not None else ""
    selected_type_label = type_label(identity[1]) if identity is not None else None
    return rows, canonical_key, selected_type_label


def _unknown_employee_count(source, *, company=None):
    if isinstance(source, AuthorizedSource):
        return source.unknown_employee_count(company=company)
    if isinstance(source, StoredSource):
        return source.unknown_employee_count(company=company)
    # As identidades compostas evitam contar vários ASOs do mesmo vínculo.
    return len(
        {
            row["id"][:2]
            for row in source.certificates()
            if (company is None or row["company_id"] == company)
            and functional_status(row.get("functional_status")) == "desconhecida"
        }
    )


def authenticated_actor_id(request: Request) -> str:
    """Identidade individual revalidada pelo middleware, nunca por parâmetros."""
    actor = getattr(request.state, "authenticated_actor_id", None)
    if not isinstance(actor, str) or not actor:
        raise HTTPException(401, "Autenticação individual necessária")
    return actor


def _session_secret() -> str:
    """Resolve one configured source once; never expose the file or its contents."""
    value_set = "IBD_WEB_SESSION_SECRET" in os.environ
    file_set = "IBD_WEB_SESSION_SECRET_FILE" in os.environ
    if value_set and file_set:
        raise RuntimeError("Configure apenas uma fonte de segredo de sessão")
    if not file_set:
        return os.environ.get("IBD_WEB_SESSION_SECRET", "")
    try:
        path = os.environ["IBD_WEB_SESSION_SECRET_FILE"]
        if not path:
            raise ValueError("caminho vazio")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("arquivo inválido")
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError("arquivo excessivo")
        secret = raw.decode("utf-8")
        if secret.endswith("\r\n"):
            secret = secret[:-2]
        elif secret.endswith("\n"):
            secret = secret[:-1]
        if not secret.strip() or not secret.isprintable():
            raise ValueError("conteúdo inválido")
        return secret
    except (OSError, ValueError, UnicodeError):
        raise RuntimeError("Não foi possível carregar o segredo de sessão por arquivo") from None


def create_app(source: ReportSource | None = None) -> FastAPI:
    validate_full_aso_mode(os.environ.get("IBD_ASO_FULL_OPERATIONAL"))
    environment, max_age = _web_settings()
    company_policy = parse_company_access(os.environ.get("IBD_WEB_COMPANY_AUTHORIZATION"))
    username = os.environ.get("IBD_WEB_USER", "")
    password = os.environ.get("IBD_WEB_PASSWORD", "")
    secret = _session_secret()
    auth_mode = os.environ.get("IBD_WEB_AUTH_MODE", "legacy")
    if auth_mode not in {"legacy", "individual"}:
        raise RuntimeError("IBD_WEB_AUTH_MODE inválido")
    identity_store = None
    if auth_mode == "individual":
        identity_path = os.environ.get("IBD_IDENTITY_SQLITE_PATH", "")
        if not identity_path or not Path(identity_path).is_absolute():
            raise RuntimeError("Configure IBD_IDENTITY_SQLITE_PATH absoluto")
        identity_store = IdentityStore(identity_path)
    if (auth_mode == "legacy" and (not username or not password)) or len(secret) < 32:
        raise RuntimeError(
            "Configure IBD_WEB_USER, IBD_WEB_PASSWORD e IBD_WEB_SESSION_SECRET (mínimo 32 caracteres)."
        )
    if environment == "production" and (
        len(secret) < 43 or len(set(secret)) < 16 or secret in {username, password}
    ):
        raise RuntimeError(
            "IBD_WEB_SESSION_SECRET de produção deve ser aleatório e forte"
        )
    builtin_demo = False
    if source is None:
        mode = os.environ.get("IBD_WEB_DATA_MODE", "demo")
        if mode == "demo":
            source = DemoSource()
            builtin_demo = True
        elif mode == "persistent":
            path = os.environ.get("IBD_SQLITE_PATH")
            if not path:
                raise RuntimeError("Configure IBD_SQLITE_PATH para o modo persistente.")
            from integracao_bd_dominio.config import snapshot_v3_enabled
            source = StoredSource(database_path(path), allow_v3=snapshot_v3_enabled())
        else:
            raise RuntimeError("IBD_WEB_DATA_MODE inválido")
    source_kind = (
        SourceKind.BUILTIN_DEMO if builtin_demo else
        SourceKind.SQLITE if isinstance(source, StoredSource) else SourceKind.CUSTOM
    )
    declaration = parse_declaration(
        os.environ.get("IBD_WEB_PROVENANCE"),
        os.environ.get("IBD_WEB_PROVENANCE_SNAPSHOT_ID"),
        os.environ.get("IBD_WEB_PROVENANCE_VERSION"),
        os.environ.get("IBD_WEB_PROVENANCE_GENERATED_AT"),
    )
    if source_kind is SourceKind.BUILTIN_DEMO and declaration is not None:
        raise ValueError("Declaração incompatível com demonstração incorporada")
    future_seconds = data_limits().future_seconds
    raw_age = os.environ.get("IBD_UPDATE_MAX_AGE_HOURS", "48")
    if not raw_age.isascii() or not raw_age.isdecimal() or not 1 <= int(raw_age) <= 720:
        raise ValueError("IBD_UPDATE_MAX_AGE_HOURS inválido")
    update_age = int(raw_age)
    app = FastAPI(title="IBD-5 Demonstração")
    app.state.data_mode = "persistent" if isinstance(source, StoredSource) else "demo"
    login_limiter = LoginLimiter()
    app.mount(
        "/static",
        StaticFiles(directory=str(Path(__file__).parent / "static")),
        name="static",
    )

    snapshot_gate = Lock()

    def load_pinned():
        """Fixa o snapshot fora do event loop; um carregamento por vez evita disputa de GIL entre cargas."""
        with snapshot_gate:
            return source.for_request()

    def report_source(request):
        return request.state.report_source

    def metadata_for(request, company=None):
        """Recência da empresa selecionada (ou da menos atualizada das autorizadas)."""
        metadata = request.state.report_metadata
        pinned = getattr(request.state, "admin_company_source", None)
        if not isinstance(pinned, StoredSource):
            return metadata
        allowed = getattr(request.state, "allowed_company_ids", None)
        if allowed is None:  # uma resolução por requisição (a fonte fixada é imutável)
            allowed = request.state.allowed_company_ids = [
                item["id"] for item in request.state.report_source.companies()]
        scoped = pinned.company_metadata([company] if company in allowed else allowed)
        if scoped is None:
            return metadata
        failure = metadata.snapshot.local_import_failure_at if metadata.snapshot else None
        scoped = replace(scoped, local_import_failure_at=failure)
        return resolve_metadata(source_kind, scoped, declaration, now=metadata.evaluated_at,
                                future_seconds=future_seconds, max_age_hours=update_age)

    def public_meta(request):
        """Metadados da página de login (sem snapshot); com snapshot fixado, os completos."""
        if getattr(request.state, "report_metadata", None) is not None:
            return page_meta(request)
        return {"mode": app.state.data_mode, "theme": _session_theme(request), "theme_csrf": _theme_csrf(request)}

    def page_meta(request, company=None, *, classification=False):
        """`classification=True` somente nas páginas com indicadores de ASO da empresa selecionada."""
        current = report_source(request)
        metadata = metadata_for(request, company)
        snapshot = metadata.snapshot
        display_timestamp = format_brasilia
        indicator_state, indicator_label = freshness_indicator(metadata.freshness)
        imported_text = display_timestamp(snapshot.imported_at if snapshot else None)
        alerts = []
        alert_text = freshness_alert(metadata, imported_text)
        if alert_text:
            alerts.append(alert_text)
        if metadata.generation_stale:
            alerts.append("A geração do conjunto de dados está fora da janela de atualização; as informações podem estar desatualizadas.")
        return {
            "indicator_state": indicator_state,
            "indicator_label": indicator_label,
            "alerts": alerts,
            "synthetic_notice": provenance_text(metadata)
            if metadata.source is SourceKind.BUILTIN_DEMO or metadata.provenance is Provenance.SYNTHETIC_DECLARED
            else "",
            "about_origin": provenance_text(metadata),
            "about_sync": sync_text(metadata),
            "mode": app.state.data_mode,
            "source_label": source_text(metadata.source),
            "provenance_notice": provenance_text(metadata),
            "last_import": display_timestamp(snapshot.imported_at if snapshot else None),
            "last_import_iso": snapshot.imported_at.isoformat() if snapshot and snapshot.imported_at else "",
            "snapshot_generated": display_timestamp(snapshot.generated_at if snapshot else None),
            "generation_stale": metadata.generation_stale,
            "generation_notice": "Geração informada do snapshot está fora da janela de recência."
            if metadata.generation_stale else "",
            "update_state": freshness_text(metadata.freshness),
            "no_data": metadata.freshness.value == "no_data",
            "sync_notice": sync_text(metadata),
            "unknown_employees": _unknown_employee_count(current, company=company)
            if classification and "asos" in request.state.allowed_modules else 0,
            "unknown_scope": "da empresa selecionada" if company is not None else "no conjunto de empresas consultado",
            "theme": _session_theme(request),
            "theme_csrf": _theme_csrf(request),
        }

    @app.middleware("http")
    async def protect(request: Request, call_next):
        principal = None
        actor_id = None
        is_admin = False
        allowed_modules = frozenset()
        allowed_companies = frozenset()
        path = request.url.path
        # Recursos estáticos públicos não dependem de sessão nem de snapshot. /health continua
        # exigindo snapshot legível: é o sinal de saúde do contêiner (deploy/*/compose).
        public_asset = path.startswith("/static/") or path == "/favicon.ico"
        if not public_asset and request.session.get("authenticated"):
            if auth_mode == "individual" and request.session.get("auth_mode") == "individual":
                user_id = request.session.get("user_id")
                version = request.session.get("session_version")
                if isinstance(user_id, str) and type(version) is int:
                    try:
                        authorization = await run_in_threadpool(identity_store.session_authorization, user_id, version)
                    except (sqlite3.Error, OSError, ValueError, TypeError):
                        authorization = None
                    if authorization is not None:
                        current_user, allowed_modules, allowed_companies = authorization
                        principal, actor_id = current_user.login, current_user.id
                        is_admin = current_user.administrator
            elif auth_mode == "legacy" and request.session.get("auth_mode") in (None, "legacy"):
                principal = request.session.get("principal")
                if not isinstance(principal, str) or principal != username:
                    principal = None
                else:
                    allowed_modules = frozenset({"vacations", "asos"})
                    allowed_companies = company_policy.get(principal, frozenset())
            if principal is None:
                request.session.clear()
        request.state.authenticated_actor_id = actor_id
        request.state.is_admin = is_admin
        request.state.allowed_modules = allowed_modules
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
            request.url.path not in {"/login", "/health", "/preferences/theme"}
            and not public_asset
            and principal is None
        ):
            response = RedirectResponse("/login", status_code=303)
        elif principal is not None and (
            (request.url.path in {"/vacations", "/vacations.pdf"} and "vacations" not in allowed_modules)
            or (request.url.path in {"/asos", "/asos.pdf"} and "asos" not in allowed_modules)
        ):
            response = HTMLResponse("Acesso não autorizado", status_code=403)
        elif public_asset or path == "/preferences/theme" or (path == "/login" and principal is None):
            # Nenhum desses caminhos lê o snapshot: evita a desserialização e o I/O no event loop.
            response = await call_next(request)
        else:
            pinned = await run_in_threadpool(load_pinned) if isinstance(source, StoredSource) else source
            request.state.admin_company_source = pinned
            request.state.report_source = AuthorizedSource(
                pinned, allowed_companies
            )
            snapshot = pinned.snapshot_metadata() if isinstance(pinned, StoredSource) else None
            request.state.report_metadata = resolve_metadata(
                source_kind, snapshot, declaration, now=datetime.now(UTC),
                future_seconds=future_seconds,
                max_age_hours=update_age,
            )
            response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["Cache-Control"] = (
            STATIC_CACHE_CONTROL
            if path.startswith("/static/") and response.status_code in (200, 304)
            and STATIC_HASHES.get(path[len("/static/"):]) is not None
            and request.query_params.get("v") == STATIC_HASHES[path[len("/static/"):]]
            else "no-store"
        )
        if environment == "production" and request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "mode": "persistent" if isinstance(source, StoredSource) else "demo",
        }

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(FAVICON_BYTES, media_type="image/x-icon")

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        token = _issue_login_csrf(request)
        return templates.TemplateResponse(
            request, "login.html", {"csrf": token, "meta": public_meta(request)}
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
        individual_user = identity_store.authenticate(user, password_input) if identity_store is not None else None
        valid = individual_user is not None if auth_mode == "individual" else (
            secrets.compare_digest(user, username) and secrets.compare_digest(password_input, password)
        )
        if not valid:
            login_limiter.failed(origin)
            token = _issue_login_csrf(request)
            return templates.TemplateResponse(
                request,
                "login.html",
                {
                    "csrf": token,
                    "error": "Credenciais inválidas",
                    "meta": public_meta(request),
                },
                status_code=401,
            )
        login_limiter.succeeded(origin)
        saved_theme = _session_theme(request)
        request.session.clear()
        request.session["authenticated"] = True
        request.session["auth_mode"] = auth_mode
        if saved_theme in ALLOWED_THEMES and saved_theme != "light":
            request.session["theme"] = saved_theme
        if auth_mode == "individual":
            request.session["user_id"] = individual_user.id
            request.session["session_version"] = individual_user.session_version
        else:
            request.session["principal"] = username
        request.session["logout_csrf"] = secrets.token_urlsafe(24)
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form()):
        expected = request.session.get("logout_csrf", "")
        if not expected or not secrets.compare_digest(csrf, expected):
            return HTMLResponse("Requisição inválida", status_code=403)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.post("/preferences/theme")
    async def set_theme_preference(request: Request):
        if not _request_origin_valid(request):
            return HTMLResponse("Requisição inválida", status_code=403)
        form = await request.form()
        if any(len(form.getlist(key)) != 1 for key in form):
            return HTMLResponse("Solicitação inválida", status_code=400)
        if not set(form).issubset({"csrf", "theme", "next"}) or any(
            not isinstance(value, str) for value in form.values()
        ):
            return HTMLResponse("Solicitação inválida", status_code=400)
        csrf = form.get("csrf", "")
        authenticated = bool(request.session.get("authenticated"))
        expected = (
            request.session.get("logout_csrf", "")
            if authenticated
            else request.session.get("theme_csrf", "")
        )
        if (
            not isinstance(expected, str)
            or not expected
            or not secrets.compare_digest(csrf, expected)
        ):
            return HTMLResponse("Requisição inválida", status_code=403)
        theme = form.get("theme", "")
        if theme not in ALLOWED_THEMES:
            return HTMLResponse("Preferência de tema inválida", status_code=400)
        request.session["theme"] = theme
        target = _safe_theme_redirect(form.get("next"), authenticated=authenticated)
        return RedirectResponse(target, status_code=303)

    if auth_mode == "individual":
        @app.get("/admin/users", response_class=HTMLResponse)
        def admin_users(request: Request):
            actor = authenticated_actor_id(request)
            if not request.state.is_admin:
                return HTMLResponse("Acesso não autorizado", status_code=403)
            try:
                users = identity_store.list_user_access(actor, request.session.get("session_version"))
                actor_companies = next((set(assigned) for user, _, assigned in users if user.id == actor), set())
                users = [(user, modules, [company for company in assigned if company in actor_companies])
                         for user, modules, assigned in users]
                companies = [item for item in request.state.admin_company_source.companies()
                             if type(item.get("id")) is int and item["id"] in actor_companies]
                query = clean_query(request.query_params.get("q", ""))
            except FormError:
                return HTMLResponse("Busca inválida", status_code=400)
            except PermissionError:
                return HTMLResponse("Acesso não autorizado", status_code=403)
            except (sqlite3.Error, OSError, ValueError, TypeError):
                return HTMLResponse("Não foi possível consultar usuários", status_code=503)
            items = {item["id"]: item for item in companies}
            matching = {}
            if query:
                for user, _, assigned in users:
                    matching[user.id] = {cid for cid in assigned
                                         if matches(items.get(cid, {"id": cid, "name": ""}), query)}
                users = [row for row in users if matching[row[0].id] or query.casefold() in row[0].login]
            return templates.TemplateResponse(request, "admin_users.html", {
                "users": users, "companies": sorted(companies, key=company_sort_key), "query": query, "matching": matching,
                "actor_id": actor,
                "csrf": request.session.get("logout_csrf", ""),
                "meta": page_meta(request),
            })

        @app.post("/admin/users")
        async def admin_users_update(request: Request):
            actor = authenticated_actor_id(request)
            if not request.state.is_admin or not _request_origin_valid(request):
                return HTMLResponse("Acesso não autorizado", status_code=403)
            form = await request.form()
            if any(len(form.getlist(key)) != 1 for key in form):
                return HTMLResponse("Solicitação inválida", status_code=400)
            csrf = form.get("csrf")
            expected = request.session.get("logout_csrf", "")
            if not isinstance(csrf, str) or not expected or not secrets.compare_digest(csrf, expected):
                return HTMLResponse("Solicitação inválida", status_code=403)
            action = form.get("action")
            fields = {
                "create": {"csrf", "action", "login", "password"},
                "active": {"csrf", "action", "user_id", "value"},
                "administrator": {"csrf", "action", "user_id", "value"},
                "password": {"csrf", "action", "user_id", "password"},
                "module": {"csrf", "action", "user_id", "module", "value"},
                "company": {"csrf", "action", "user_id", "company", "value"},
            }
            if not isinstance(action, str) or action not in fields or set(form) != fields[action] or any(not isinstance(value, str) for value in form.values()):
                return HTMLResponse("Solicitação inválida", status_code=400)
            version = request.session.get("session_version")
            try:
                if action == "create":
                    await run_in_threadpool(identity_store.create_user, actor, form["login"], form["password"], actor_version=version)
                elif action == "password":
                    await run_in_threadpool(identity_store.replace_password, actor, form["user_id"], form["password"], actor_version=version, require_actor_company_scope=True)
                else:
                    if form["value"] not in {"grant", "revoke"}:
                        raise ValueError("Valor inválido")
                    granted = form["value"] == "grant"
                    if action == "active":
                        await run_in_threadpool(identity_store.set_active, actor, form["user_id"], granted, actor_version=version)
                    elif action == "administrator":
                        if type(version) is not int:
                            raise PermissionError("Sessão inválida")
                        if form["user_id"] == actor:
                            raise ValueError("Alteração própria não permitida")
                        await run_in_threadpool(identity_store.set_administrator, actor, form["user_id"], granted, actor_version=version)
                    elif action == "module":
                        await run_in_threadpool(identity_store.change_permission, actor, form["user_id"], module=form["module"], grant=granted, actor_version=version)
                    else:
                        raw = form["company"]
                        if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
                            raise ValueError("Empresa inválida")
                        await run_in_threadpool(identity_store.change_permission, actor, form["user_id"], company=int(raw), grant=granted, actor_version=version, require_actor_company=True)
            except PermissionError:
                return HTMLResponse("Acesso não autorizado", status_code=403)
            except (ValueError, sqlite3.IntegrityError):
                return HTMLResponse("Não foi possível aplicar a alteração; confira os dados e os administradores ativos", status_code=400)
            except (sqlite3.Error, OSError):
                return HTMLResponse("Não foi possível aplicar a alteração", status_code=503)
            return RedirectResponse("/admin/users?updated=1", status_code=303)

        def _permission_page(request, actor, version, user_id):
            """Estado editável do alvo e catálogo do snapshot fixado, ambos restritos ao escopo do ator."""
            state = identity_store.permission_state(actor, user_id, actor_version=version)
            catalog = {item["id"]: item for item in request.state.admin_company_source.companies()
                       if type(item.get("id")) is int}
            scope = {cid: item["name"] for cid, item in catalog.items() if cid in state.actor_companies}
            rows = [{"id": cid, "name": name, "cnpj": catalog[cid].get("cnpj"), "orphan": False}
                    for cid, name in scope.items()]
            rows += [{"id": cid, "name": "não consta no snapshot", "cnpj": None, "orphan": True}
                     for cid in state.companies if cid not in catalog]
            rows.sort(key=lambda row: (row["orphan"], *company_sort_key(row)))
            return state, catalog, scope, rows

        def _permission_response(request, state, rows, selected, modules, query, token, mode, *,
                                 notice=None, status_code=200):
            by_id = {row["id"]: row for row in rows}
            shown = [row for row in rows if matches(row, query)]
            shown_ids = {row["id"] for row in shown}
            diff = {
                "grant": [by_id[c] for c in sorted(selected - state.companies)],
                "revoke": [by_id[c] for c in sorted(state.companies - selected)],
                "grant_modules": sorted(modules - state.modules),
                "revoke_modules": sorted(state.modules - modules),
            }
            diff["empty"] = not any(diff.values())
            return templates.TemplateResponse(request, "admin_user_permissions.html", {
                "target": state.user, "rows": rows, "shown": shown, "selected": selected,
                "modules": modules, "query": query, "token": token, "mode": mode, "diff": diff,
                "hidden_selected": sorted(selected - shown_ids), "notice": notice,
                "catalog_total": sum(1 for row in rows if not row["orphan"]),
                "kept_hidden": sum(1 for c in selected if c not in shown_ids),
                "unchanged": len(state.companies & selected),
                "csrf": request.session.get("logout_csrf", ""),
                "meta": page_meta(request),
            }, status_code=status_code)

        @app.get("/admin/users/{user_id}/permissions", response_class=HTMLResponse)
        def admin_user_permissions(request: Request, user_id: str):
            actor = authenticated_actor_id(request)
            if not request.state.is_admin:
                return HTMLResponse("Acesso não autorizado", status_code=403)
            try:
                query = clean_query(request.query_params.get("q", ""))
                state, _, _, rows = _permission_page(request, actor, request.session.get("session_version"), user_id)
            except FormError:
                return HTMLResponse("Busca inválida", status_code=400)
            except PermissionError:
                return HTMLResponse("Acesso não autorizado", status_code=403)
            except ValueError:
                return HTMLResponse("Usuário inexistente", status_code=404)
            except (sqlite3.Error, OSError, TypeError):
                return HTMLResponse("Não foi possível consultar usuários", status_code=503)
            return _permission_response(request, state, rows, set(state.companies), set(state.modules),
                                        query, state.token, "edit")

        @app.post("/admin/users/{user_id}/permissions")
        async def admin_user_permissions_update(request: Request, user_id: str):
            actor = authenticated_actor_id(request)
            if not request.state.is_admin or not _request_origin_valid(request):
                return HTMLResponse("Acesso não autorizado", status_code=403)
            try:
                form = parse_permission_form(await read_body(request), request.headers.get("content-type"))
            except FormError:
                return HTMLResponse("Solicitação inválida", status_code=400)
            expected = request.session.get("logout_csrf", "")
            if not expected or not secrets.compare_digest(form.csrf, expected):
                return HTMLResponse("Solicitação inválida", status_code=403)
            version = request.session.get("session_version")
            try:
                try:
                    state, catalog, scope, rows = await run_in_threadpool(
                        _permission_page, request, actor, version, user_id)
                except ValueError:
                    return HTMLResponse("Usuário inexistente", status_code=404)
                allowed = {row["id"] for row in rows}
                if not form.selected <= allowed:
                    return HTMLResponse("Solicitação inválida", status_code=400)
                selected, modules = set(form.selected), set(form.modules)
                if form.step == "select_filtered":
                    selected |= {row["id"] for row in rows if not row["orphan"] and matches(row, form.query)}
                elif form.step == "select_all":
                    selected |= set(scope)
                elif form.step == "clear":
                    selected = set()
                elif form.step in {"preview", "apply"}:
                    if form.token != state.token and form.step == "preview":
                        raise StateConflictError("Permissões alteradas desde a abertura da página")
                    if form.step == "apply":
                        if not form.confirm:
                            return HTMLResponse("Confirmação explícita obrigatória", status_code=400)
                        result = await run_in_threadpool(
                            lambda: identity_store.apply_permission_batch(
                                actor, user_id, companies=frozenset(selected), modules=frozenset(modules),
                                token=form.token, catalog=frozenset(catalog), actor_version=version))
                        return RedirectResponse("/admin/users?updated=" + ("1" if result.changed else "none"),
                                                status_code=303)
                    return _permission_response(request, state, rows, selected, modules, form.query,
                                                form.token, "preview")
                return _permission_response(request, state, rows, selected, modules, form.query, form.token, "edit")
            except StateConflictError:
                return HTMLResponse(
                    "As permissões mudaram desde que a página foi aberta. Nada foi aplicado; "
                    "reabra o gerenciamento para revisar o estado atual.", status_code=409)
            except PermissionError:
                return HTMLResponse("Acesso não autorizado", status_code=403)
            except ValueError:
                return HTMLResponse("Não foi possível aplicar a alteração; confira os dados", status_code=400)
            except (sqlite3.Error, OSError, TypeError):
                return HTMLResponse("Não foi possível aplicar a alteração", status_code=503)

    def _company_status(request, companies):
        """Estado por empresa: atualização válida mais recente; vazio válido distinto de desatualizado."""
        pinned = request.state.admin_company_source
        if not isinstance(pinned, StoredSource):
            return []
        rows = []
        for row in pinned.company_status_rows([item["id"] for item in companies]):
            meta = metadata_for(request, row["id"])
            state = {Freshness.CURRENT: "Atualizado", Freshness.STALE: "Desatualizado"}.get(
                meta.freshness, freshness_text(meta.freshness))
            rows.append({**row, "state": state, "stale": meta.freshness is not Freshness.CURRENT,
                         "empty": row["employees"] == 0,
                         "last_valid": format_brasilia(datetime.fromisoformat(row["imported_at"]))})
        return rows

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, company: OptionalCompanyFilter = None, view: OptionalTextFilter = None):
        if len(request.query_params.getlist('company')) > 1 or len(request.query_params.getlist('view')) > 1:
            raise HTTPException(422, "Parâmetros de filtro conflitantes")
        try:
            aso_view = normalize_aso_view(view)
        except ValueError:
            raise HTTPException(422, "Modo de visualização de ASO inválido") from None
        current = report_source(request)
        today = date.today()
        metrics = {}
        companies = current.companies() if request.state.allowed_modules else []
        selected = company if company in {item['id'] for item in companies} else None
        selected_name = next((company_label(item) for item in companies if item["id"] == selected), None)
        busca = _company_search(request)
        choices, matched = _company_choices(companies, busca, selected)
        company_status = _company_status(request, companies) if len(companies) > 1 else []
        if request.state.allowed_modules:
            metrics["companies"] = len(current.companies())
        if "vacations" in request.state.allowed_modules:
            metrics["vacations"] = len(select_vacations(current, status="próximas do prazo", today=today, details=False))
        if "asos" in request.state.allowed_modules and selected is not None:
            metrics['overdue'] = len(select_asos(current, company=selected, status='vencido', view=aso_view, today=today))
            metrics['upcoming'] = len(select_asos(current, company=selected, status='próximo do vencimento', view=aso_view, today=today))
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {"metrics": metrics, "meta": page_meta(request, selected, classification=selected is not None), "companies": choices, "company": selected,
             "company_total": len(companies), "company_matched": matched, "busca": busca,
             "company_name": selected_name, "company_status": company_status, "aso_view": aso_view},
        )

    @app.get("/vacations", response_class=HTMLResponse)
    def vacations_page(
        request: Request,
        company: OptionalCompanyFilter = None,
        branch: OptionalCompanyFilter = None,
        status: OptionalTextFilter = None,
        reference_date: OptionalDateFilter = None,
    ):
        current = report_source(request)
        if any(len(request.query_params.getlist(name)) != 1 for name in request.query_params):
            raise HTTPException(422, "Parâmetros de filtro conflitantes")
        ref_date = reference_date or date.today()
        branches = sorted(_branch_ids(current, company))
        rows = select_vacations(current, company=company, branch=branch, status=status, reference_date=ref_date)
        all_companies = current.companies()
        busca = _company_search(request)
        choices, matched = _company_choices(all_companies, busca, company)
        return templates.TemplateResponse(
            request,
            "vacations.html",
            {
                "rows": rows,
                "companies": choices,
                "company_total": len(all_companies), "company_matched": matched, "busca": busca,
                "company": company,
                "branch": branch,
                "branches": branches,
                "status": status,
                "reference_date": reference_date,
                "effective_reference_date": ref_date,
                "meta": page_meta(request, company),
            },
        )

    @app.get("/asos", response_class=HTMLResponse)
    def asos_page(
        request: Request,
        company: OptionalCompanyFilter = None,
        branch: OptionalCompanyFilter = None,
        type: OptionalTextFilter = None,
        type_key: OptionalTextFilter = None,
        status: OptionalTextFilter = None,
        expiration_from: OptionalDateFilter = None,
        expiration_to: OptionalDateFilter = None,
        view: OptionalTextFilter = None,
        scope: OptionalTextFilter = None,
    ):
        current = report_source(request)
        aso_view = normalize_aso_view(view) if view in (None, "", "historico", "controle") else view
        aso_scope = normalize_aso_scope(scope) if scope in (None, "", "all") else scope
        effective_company = None if aso_scope == "all" else company
        rows, canonical_key, _ = _request_asos(
            request,
            current,
            company=company,
            branch=branch,
            type=type,
            type_key=type_key,
            status=status,
            expiration_from=expiration_from,
            expiration_to=expiration_to,
            view=view,
            scope=scope,
        )
        options = type_options(
            select_asos(current, company=effective_company, scope=aso_scope, view=aso_view)
        )
        all_companies = current.companies()
        busca = _company_search(request)
        choices, matched = _company_choices(all_companies, busca, effective_company)
        excluded_params = {"type", "type_key"} | ({"company"} if aso_scope == "all" else set())
        remaining_query = [
            (name, value)
            for name, value in request.query_params.multi_items()
            if name not in excluded_params
        ]
        branches = (
            sorted({b for item in all_companies for b in _branch_ids(current, item["id"])})
            if aso_scope == "all"
            else sorted(_branch_ids(current, effective_company))
        )
        return templates.TemplateResponse(
            request,
            "asos.html",
            {
                "rows": rows,
                "companies": choices,
                "company_total": len(all_companies), "company_matched": matched, "busca": busca,
                "types": options,
                "aso_readiness": aso_readiness_text(request.state.report_metadata),
                "company": effective_company,
                "scope": aso_scope,
                "branch": branch,
                "branches": branches,
                "type_filter": canonical_key,
                "unmatched_type": bool(canonical_key)
                and not any(option["key"] == canonical_key for option in options),
                "clear_type_query": urlencode(remaining_query),
                "type_label": type_label,
                "export_query": urlencode(
                    remaining_query + [("type_key", canonical_key)]
                ),
                "status": status,
                "expiration_from": expiration_from,
                "expiration_to": expiration_to,
                "aso_view": aso_view,
                "meta": page_meta(request, effective_company, classification=True),
            },
        )

    def pdf_response(request, kind, rows, *, company=None, selected_type_label=None, grouped_by_company=False, scope=""):
        current = report_source(request)
        labels = {'scope': 'Escopo', 'company': 'Empresa', 'branch': 'Filial', 'status': 'Situação',
                  'reference_date': 'Data-base', 'view': 'Visualização',
                  'type': 'Tipo', 'expiration_from': 'Vencimento de', 'expiration_to': 'Vencimento até'}
        view_labels = {'historico': 'Histórico completo', 'controle': 'Controle atual'}
        company_labels = {str(item["id"]): company_label(item) for item in current.companies()}
        filters = [
            f'{labels[key]}: {date.fromisoformat(value).strftime("%d/%m/%Y") if key in {"reference_date", "expiration_from", "expiration_to"} else (view_labels.get(value, value) if key == "view" else (company_labels.get(value, value) if key == "company" else ("Todas as empresas autorizadas" if key == "scope" and value == "all" else value)))}'
            for key, value in request.query_params.multi_items()
            if key in labels and value and not (scope == "all" and key == "company")
        ]
        if selected_type_label is not None:
            filters.append('Tipo: ' + selected_type_label)
        try:
            data = render_report(
                kind,
                rows,
                generated_at=request.state.report_metadata.evaluated_at,
                metadata=metadata_for(request, company),
                unknown_employee_count=_unknown_employee_count(
                    current, company=company
                ),
                filters=filters,
                grouped_by_company=grouped_by_company,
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
        branch: OptionalCompanyFilter = None,
        status: OptionalTextFilter = None,
        reference_date: OptionalDateFilter = None,
    ):
        if any(len(request.query_params.getlist(name)) != 1 for name in request.query_params):
            raise HTTPException(422, "Parâmetros de filtro conflitantes")
        ref_date = reference_date or date.today()
        return pdf_response(
            request,
            "vacations",
            select_vacations(report_source(request), company=company, branch=branch, status=status, reference_date=ref_date),
            company=company,
        )

    @app.get("/asos.pdf")
    def asos_pdf(
        request: Request,
        company: OptionalCompanyFilter = None,
        branch: OptionalCompanyFilter = None,
        type: OptionalTextFilter = None,
        type_key: OptionalTextFilter = None,
        status: OptionalTextFilter = None,
        expiration_from: OptionalDateFilter = None,
        expiration_to: OptionalDateFilter = None,
        view: OptionalTextFilter = None,
        scope: OptionalTextFilter = None,
    ):
        aso_scope = normalize_aso_scope(scope) if scope in (None, "", "all") else scope
        effective_company = None if aso_scope == "all" else company
        rows, _, selected_type_label = _request_asos(
            request,
            report_source(request),
            company=company,
            branch=branch,
            type=type,
            type_key=type_key,
            status=status,
            expiration_from=expiration_from,
            expiration_to=expiration_to,
            view=view,
            scope=scope,
        )
        return pdf_response(
            request,
            "asos",
            rows,
            company=effective_company,
            selected_type_label=selected_type_label,
            grouped_by_company=(aso_scope == "all"),
            scope=aso_scope,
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
