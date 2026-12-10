"""Formulário de permissões em lote (UX-01): leitura estrita e filtros, sem estado persistido."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl

MAX_BODY_BYTES = 131072
MAX_FORM_FIELDS = 5100
MAX_SELECTION = 5000
MAX_QUERY_LENGTH = 100
STEPS = frozenset({"filter", "select_filtered", "select_all", "clear", "preview", "apply"})
MODULES = frozenset({"asos", "vacations"})
_SINGLE = frozenset({"csrf", "step", "q", "token", "confirm"})
_MULTI = frozenset({"sel", "mod"})


class FormError(ValueError):
    """Formulário malformado, com campos inesperados, duplicados indevidos ou acima dos limites."""


@dataclass(frozen=True)
class PermissionForm:
    csrf: str
    step: str
    query: str
    token: str
    confirm: bool
    selected: frozenset
    modules: frozenset


def clean_query(value):
    if not isinstance(value, str) or len(value) > MAX_QUERY_LENGTH or any(ord(char) < 32 for char in value):
        raise FormError("Busca inválida")
    return value.strip()


async def read_body(request):
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
        raise FormError("Formulário acima do limite")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise FormError("Formulário acima do limite")
        chunks.append(chunk)
    return b"".join(chunks)


def parse_permission_form(body, content_type):
    if (content_type or "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        raise FormError("Tipo de conteúdo inválido")
    try:
        pairs = parse_qsl(body.decode("utf-8"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=MAX_FORM_FIELDS)
    except (UnicodeDecodeError, ValueError):
        raise FormError("Formulário inválido") from None
    single, selected, modules = {}, [], []
    for key, value in pairs:
        if key in _SINGLE:
            if key in single:
                raise FormError("Campo duplicado")
            single[key] = value
        elif key == "sel":
            if not (value.isascii() and value.isdecimal() and len(value) <= 19):
                raise FormError("Empresa inválida")
            selected.append(int(value))
        elif key == "mod":
            if value not in MODULES:
                raise FormError("Módulo inválido")
            modules.append(value)
        else:
            raise FormError("Campo inesperado")
    if len(selected) > MAX_SELECTION or len(set(selected)) != len(selected) or len(set(modules)) != len(modules):
        raise FormError("Seleção inválida")
    if not {"csrf", "step", "token"} <= set(single) or single["step"] not in STEPS:
        raise FormError("Formulário incompleto")
    if not re.fullmatch(r"[0-9a-f]{32}", single["token"]):
        raise FormError("Estado inválido")
    confirm = single.get("confirm")
    if confirm is not None and (confirm != "yes" or single["step"] != "apply"):
        raise FormError("Confirmação inválida")
    return PermissionForm(single["csrf"], single["step"], clean_query(single.get("q", "")), single["token"],
                          confirm == "yes", frozenset(selected), frozenset(modules))


def matches(item, query):
    """Código (substring) ou razão social (sem diferenciar maiúsculas); busca vazia casa tudo."""
    if not query:
        return True
    needle = query.casefold()
    return needle in str(item["id"]) or needle in str(item["name"]).casefold()
