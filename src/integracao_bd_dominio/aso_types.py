"""Identidade e apresentação de tipos de ASO, preservando códigos desconhecidos."""

import json
import re
import sys

from integracao_bd_dominio.limits import data_limits

HOMOLOGATED_ASO_TYPES = {
    1: "Admissional",
    2: "Periódico",
}


class ASOTypeFilterError(ValueError):
    """Filtro inválido ou legado ambíguo, sem incorporar a entrada no erro."""


def type_identity(value):
    if value is None:
        return ("missing", None)
    if type(value) is int:
        return ("int", value)
    if type(value) is str:
        return ("text", value)
    raise ValueError("Tipo de ASO não suportado")


def type_key(value):
    kind, original = type_identity(value)
    parts = ["v1", kind]
    if kind != "missing":
        parts.append(str(original) if kind == "int" else original)
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def parse_type_key(value):
    if value is None or value == "":
        return None
    limits = data_limits()
    # Escapes JSON usam até seis bytes por caractere. A conversão de inteiros
    # respeita o mesmo limite de dígitos do interpretador usado pelo JSON.
    digits = sys.get_int_max_str_digits()
    maximum = min(
        limits.snapshot_bytes,
        max(
            6 * limits.text_chars + 64, digits + 64 if digits else limits.snapshot_bytes
        ),
    )
    try:
        if type(value) is not str or len(value) > maximum:
            raise ValueError
        if len(value.encode("utf-8")) > maximum:
            raise ValueError
        parts = json.loads(value)
        if type(parts) is not list or not parts or parts[0] != "v1":
            raise ValueError
        if parts == ["v1", "missing"]:
            original = None
        elif (
            len(parts) == 3
            and parts[1] == "text"
            and type(parts[2]) is str
            and len(parts[2]) <= limits.text_chars
        ):
            original = parts[2]
        elif (
            len(parts) == 3
            and parts[1] == "int"
            and type(parts[2]) is str
            and re.fullmatch(r"0|-?[1-9][0-9]*", parts[2]) is not None
        ):
            original = int(parts[2])
        else:
            raise ValueError
        if type_key(original) != value:
            raise ValueError
        return type_identity(original)
    except (ValueError, TypeError, RecursionError):
        raise ASOTypeFilterError("Filtro de tipo de ASO inválido") from None


def type_label(value):
    kind, original = type_identity(value)
    if kind == "missing":
        return "Código não informado (ausente)"
    if kind == "int":
        return HOMOLOGATED_ASO_TYPES.get(original, f"Código numérico: {original}")
    if original == "":
        return "Texto vazio"
    return f"Texto: {json.dumps(original, ensure_ascii=False)}"


def type_options(rows):
    identities = {type_identity(row["type"]) for row in rows}
    rank = {"int": 0, "text": 1, "missing": 2}
    ordered = sorted(identities, key=lambda item: (rank[item[0]], item[1]))
    return [
        {"key": type_key(value), "label": type_label(value)} for _, value in ordered
    ]


def resolve_type_filter(rows, *, key=None, legacy=None):
    if key is not None and legacy is not None:
        raise ASOTypeFilterError("Use somente um filtro de tipo de ASO")
    if key is not None:
        return parse_type_key(key)
    if legacy is None or legacy == "":
        return None
    if type(legacy) is not str or len(legacy) > data_limits().text_chars:
        raise ASOTypeFilterError("Filtro legado de tipo de ASO inválido")
    candidates = {
        type_identity(row["type"])
        for row in rows
        if (
            "Código não informado"
            if row["type"] is None or row["type"] == ""
            else str(row["type"])
        )
        == legacy
    }
    if candidates and (
        len(candidates) != 1 or next(iter(candidates)) != ("text", legacy)
    ):
        raise ASOTypeFilterError("Filtro legado ambíguo; selecione o tipo pelo painel")
    return ("text", legacy)
