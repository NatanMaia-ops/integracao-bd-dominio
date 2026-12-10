"""Identificação fiscal das empresas (UX-03): normalização, validação, formatação e busca.

O CNPJ é somente um rótulo de exibição. `codi_emp` continua sendo o identificador interno e
a única chave de autorização. CPF (11 dígitos) nunca é aceito, transportado ou exibido.
"""

import re

_SEPARATORS = re.compile(r"[.\-/\s]")
_SHAPE = re.compile(r"[0-9A-Z]{12}[0-9]{2}")
_WEIGHTS = ((5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2), (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2))
MIN_CNPJ_QUERY = 4


def _check_digits_ok(value):
    """Módulo 11; o valor de cada caractere é seu código ASCII menos 48 (cobre o CNPJ alfanumérico)."""
    numbers = [ord(char) - 48 for char in value]
    for position, weights in enumerate(_WEIGHTS):
        remainder = sum(n * w for n, w in zip(numbers, weights, strict=False)) % 11
        if numbers[12 + position] != (0 if remainder < 2 else 11 - remainder):
            return False
    return True


def is_valid_cnpj(value):
    """Forma canônica (14 posições, sem pontuação, maiúsculas) com dígitos verificadores corretos."""
    if type(value) is not str or not _SHAPE.fullmatch(value) or not value.isascii():
        return False
    if value.isdecimal() and len(set(value)) == 1:
        return False
    return _check_digits_ok(value)


def normalize_cnpj(raw):
    """CNPJ canônico ou None; inscrições ausentes, CPF, formatos inesperados e DV inválido viram None."""
    if type(raw) is not str:
        return None
    compact = _SEPARATORS.sub("", raw).upper()
    return compact if is_valid_cnpj(compact) else None


def format_cnpj(value):
    """00.000.000/0000-00 para um CNPJ canônico válido; None caso contrário."""
    if not is_valid_cnpj(value):
        return None
    return f"{value[:2]}.{value[2:5]}.{value[5:8]}/{value[8:12]}-{value[12:]}"


def company_sort_key(item):
    """Ordem de exibição: nome sem distinção de caixa e, no empate, o código Domínio."""
    return (str(item.get("name", "")).casefold(), item["id"])


def company_label(item):
    """Nome · CNPJ formatado · Domínio N (CNPJ omitido quando não informado)."""
    parts = [str(item.get("name", ""))]
    formatted = format_cnpj(item.get("cnpj"))
    if formatted:
        parts.append(formatted)
    parts.append(f"Domínio {item['id']}")
    return " · ".join(parts)


def company_short(item):
    """Nome · CNPJ formatado, para listas que já exibem o código Domínio em destaque."""
    formatted = format_cnpj(item.get("cnpj"))
    return f"{item.get('name', '')} · {formatted}" if formatted else str(item.get("name", ""))


def matches_company(item, query):
    """Nome (parte, sem distinção de caixa), código (parte) ou CNPJ (com ou sem pontuação; mínimo 4 posições)."""
    if not query:
        return True
    needle = query.strip().casefold()
    if not needle:
        return True
    if needle in str(item.get("name", "")).casefold() or needle in str(item["id"]):
        return True
    digits = _SEPARATORS.sub("", query).upper()
    cnpj = item.get("cnpj")
    return bool(cnpj) and len(digits) >= MIN_CNPJ_QUERY and digits in cnpj


def filter_companies(companies, query):
    """Filtra somente a lista recebida (já restrita ao escopo da identidade) e a ordena."""
    return sorted((item for item in companies if matches_company(item, query)), key=company_sort_key)
