"""Diagnóstico complementar de Férias no SQL Anywhere 17 (coletor supervisionado).

Executado exclusivamente através do modo autorizado `diagnosticar-ferias-homologacao`
de `scripts/supervise_sqlanywhere17_metadata.py` (mutex obrigatório fail-closed,
Job Object com 256 MiB, timeout global de 30s, leitura oculta de credenciais e
validação de identidade ShMem).

Executa exclusivamente SELECT e chamadas de catálogo ODBC, sem SET OPTION,
SET TEMPORARY OPTION ou alterações de atributos da conexão.
"""
from __future__ import annotations

import json
from datetime import date
import re
import sys

OWNER = "bethadba"
APPROVED_COMPANIES = frozenset({6})
DEFAULT_COMPANY = 6
DEFAULT_REFERENCE_DATE = "2026-11-30"
TEMPORAL_SCOPE_NOTE = "referencia_documental_sem_filtro_temporal_nas_consultas_agregadas"

EXACT_TABLES = (
    "FOFERIAS_AQUISITIVOS",
    "FOEMPREGADOS",
)
# Prioridade explícita: férias e programação antes de tokens complementares.
PRIMARY_TOKENS = (
    "FERIAS",
    "PROG",
    "GOZO",
    "PARC",
)
SECONDARY_TOKENS = (
    "FALTA",
    "AFAST",
    "ADMISS",
    "AVISO",
    "SOLIC",
)
ALL_TOKENS = PRIMARY_TOKENS + SECONDARY_TOKENS
ADMISSION_COLUMN_HINTS = ("ADMIS", "DATA_ADMIS", "DT_ADMIS", "INICIO", "VINCUL")

MAX_OBJECTS = 25
MAX_COLUMNS = 160
MAX_PK = 32
MAX_FK = 128
MAX_REPORT_BYTES = 96 * 1024  # 96 KiB (margem segura abaixo de MAX_OUTPUT=128 KiB)

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,127}")
_TYPE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_ ()/,-]{0,127}")


def _identifier(value) -> str:
    if not isinstance(value, str) or not _IDENT_RE.fullmatch(value.strip()):
        raise ValueError("Identificador inválido")
    return value.strip().upper()


def _optional_identifier(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _identifier(value)


def _type_name(value) -> str:
    if not isinstance(value, str):
        return "DESCONHECIDO"
    cleaned = " ".join(value.split())
    if not cleaned or not _TYPE_RE.fullmatch(cleaned):
        return "DESCONHECIDO"
    return cleaned.upper()


def inputs(raw_company: str, raw_date: str | None) -> tuple[int, date]:
    """Valida parâmetros operacionais: restrito à empresa 6 e data-base ISO."""
    if (
        type(raw_company) is not str
        or not raw_company.isascii()
        or not raw_company.isdecimal()
        or str(int(raw_company)) != raw_company
    ):
        raise ValueError("Empresa inválida")
    company = int(raw_company)
    if company not in APPROVED_COMPANIES:
        raise ValueError("Empresa fora do escopo autorizado")
    effective_date = DEFAULT_REFERENCE_DATE if raw_date is None else raw_date
    if type(effective_date) is not str:
        raise ValueError("Data-base inválida")
    parsed = date.fromisoformat(effective_date)
    if parsed.isoformat() != effective_date:
        raise ValueError("Data-base inválida")
    return company, parsed


def _catalog_rows(callable_obj, limit: int, limits_hit: list[str], label: str, **kwargs):
    try:
        rows = callable_obj(**kwargs).fetchmany(limit + 1)
    except Exception:
        if "FALHA_CATALOGO" not in limits_hit:
            limits_hit.append("FALHA_CATALOGO")
        return None
    if len(rows) > limit and label not in limits_hit:
        limits_hit.append(label)
    return rows[:limit]


def _encoded_size(report: dict) -> int:
    return len((json.dumps(report, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8"))


def _mark_truncated(report: dict, reason: str = "SAIDA_TRUNCADA") -> None:
    if reason not in report["limites_atingidos"]:
        report["limites_atingidos"].append(reason)
        report["limites_atingidos"].sort()
    report["completude"] = "INCOMPLETA"


def _fit_report(report: dict) -> None:
    """Garante que o JSON serializado permaneça abaixo de 96 KiB, podando do menor para o maior peso."""
    if _encoded_size(report) <= MAX_REPORT_BYTES:
        return
    _mark_truncated(report)
    objects = report["objetos_catalogo"]
    # 1. Remove objetos de menor prioridade (do final da lista ordenada) preservando as 2 tabelas base se possível.
    while len(objects) > 2 and _encoded_size(report) > MAX_REPORT_BYTES:
        objects.pop()
    # 2. Se ainda exceder 96 KiB, poda FKs e colunas excedentes nos objetos restantes (do último para o primeiro).
    for obj in reversed(objects):
        if _encoded_size(report) <= MAX_REPORT_BYTES:
            break
        if obj.get("fks"):
            obj["fks"] = []
        while obj.get("colunas") and _encoded_size(report) > MAX_REPORT_BYTES:
            obj["colunas"].pop()
    # 3. Último recurso: remove objetos restantes se ainda exceder.
    while objects and _encoded_size(report) > MAX_REPORT_BYTES:
        objects.pop()
    if _encoded_size(report) > MAX_REPORT_BYTES:
        raise ValueError("Relatório excede limite máximo de 96 KiB")


def _object_priority(entry: dict) -> tuple[int, int, str]:
    name = entry["nome"]
    is_exact = 0 if name in EXACT_TABLES else 1
    is_primary = 0 if any(tok in entry["criterios"] for tok in PRIMARY_TOKENS) else 1
    return (is_exact, is_primary, name)


def collect_ferias_metadata(
    connection,
    *,
    company: int = DEFAULT_COMPANY,
    reference_date: str = DEFAULT_REFERENCE_DATE,
) -> dict:
    """Coleta distribuição de SITUACAO (empresa 6) e metadados de catálogo."""
    company_id, parsed_date = inputs(str(company), reference_date)

    cursor = connection.cursor()
    limits_hit: list[str] = []
    try:
        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_periodos,
                COUNT(DISTINCT I_EMPREGADOS) AS empregados_distintos
            FROM bethadba.FOFERIAS_AQUISITIVOS
            WHERE CODI_EMP = ?
            """,
            (company_id,),
        )
        totals_row = cursor.fetchone()
        total_periodos = int(totals_row[0]) if totals_row and totals_row[0] is not None else 0
        empregados_distintos = int(totals_row[1]) if totals_row and totals_row[1] is not None else 0

        cursor.execute(
            """
            SELECT
                SITUACAO,
                COUNT(*) AS quantidade,
                COUNT(DISTINCT I_EMPREGADOS) AS empregados_distintos,
                SUM(CASE WHEN DIAS_DIREITO IS NULL THEN 1 ELSE 0 END) AS dias_direito_nulos,
                SUM(CASE WHEN DIAS_DIREITO = 0 THEN 1 ELSE 0 END) AS dias_direito_zeros,
                SUM(CASE WHEN DIAS_GOZADOS IS NULL THEN 1 ELSE 0 END) AS dias_gozados_nulos,
                SUM(CASE WHEN DIAS_GOZADOS = 0 THEN 1 ELSE 0 END) AS dias_gozados_zeros,
                SUM(CASE WHEN DIAS_ABONO IS NULL THEN 1 ELSE 0 END) AS dias_abono_nulos,
                SUM(CASE WHEN DIAS_ABONO = 0 THEN 1 ELSE 0 END) AS dias_abono_zeros,
                SUM(CASE WHEN LIMITE_PARA_GOZO IS NULL THEN 1 ELSE 0 END) AS limite_para_gozo_nulos
            FROM bethadba.FOFERIAS_AQUISITIVOS
            WHERE CODI_EMP = ?
            GROUP BY SITUACAO
            ORDER BY SITUACAO
            """,
            (company_id,),
        )
        situacao_rows = cursor.fetchall()
        distribuicao_situacao = [
            {
                "situacao": row[0],
                "quantidade": int(row[1]),
                "empregados_distintos": int(row[2]),
                "dias_direito_nulos": int(row[3] or 0),
                "dias_direito_zeros": int(row[4] or 0),
                "dias_gozados_nulos": int(row[5] or 0),
                "dias_gozados_zeros": int(row[6] or 0),
                "dias_abono_nulos": int(row[7] or 0),
                "dias_abono_zeros": int(row[8] or 0),
                "limite_para_gozo_nulos": int(row[9] or 0),
            }
            for row in situacao_rows
        ]

        discovered: dict[str, dict] = {}
        for exact in EXACT_TABLES:
            rows = _catalog_rows(cursor.tables, MAX_OBJECTS, limits_hit, "TABELAS", table=exact, schema=OWNER)
            if rows is None:
                continue
            for r in rows:
                if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str):
                    name = _identifier(r[2])
                    kind = str(r[3]).upper() if r[3] is not None else ""
                    if name == exact and kind in ("TABLE", "VIEW"):
                        entry = discovered.setdefault(
                            name,
                            {"nome": name, "tipo": kind, "criterios": [], "colunas": [], "pk": [], "fks": []},
                        )
                        if "EXATO" not in entry["criterios"]:
                            entry["criterios"].append("EXATO")

        for token in ALL_TOKENS:
            for pattern in (f"%{token}%", f"%{token.lower()}%"):
                rows = _catalog_rows(cursor.tables, MAX_OBJECTS, limits_hit, "TABELAS", table=pattern, schema=OWNER)
                if rows is None:
                    continue
                for r in rows:
                    if not isinstance(r[1], str) or r[1].casefold() != OWNER or not isinstance(r[2], str):
                        continue
                    name = _identifier(r[2])
                    kind = str(r[3]).upper() if r[3] is not None else ""
                    if kind not in ("TABLE", "VIEW") or token not in name:
                        continue
                    if name not in discovered and len(discovered) >= MAX_OBJECTS * 4:
                        if "OBJETOS" not in limits_hit:
                            limits_hit.append("OBJETOS")
                        continue
                    entry = discovered.setdefault(
                        name,
                        {"nome": name, "tipo": kind, "criterios": [], "colunas": [], "pk": [], "fks": []},
                    )
                    if token not in entry["criterios"]:
                        entry["criterios"].append(token)

        admission_columns: list[str] = []
        ordered_entries = sorted(discovered.values(), key=_object_priority)
        if len(ordered_entries) > MAX_OBJECTS:
            if "OBJETOS" not in limits_hit:
                limits_hit.append("OBJETOS")
            ordered_entries = ordered_entries[:MAX_OBJECTS]
        for entry in ordered_entries:
            name = entry["nome"]
            col_rows = _catalog_rows(cursor.columns, MAX_COLUMNS, limits_hit, "COLUNAS", table=name, schema=OWNER)
            if col_rows is not None:
                for r in col_rows:
                    if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name:
                        col_name = _identifier(r[3])
                        col_type = _type_name(r[5])
                        nullable = (
                            {0: "NAO_NULO", 1: "NULO_PERMITIDO"}.get(r[10], "INDETERMINADA")
                            if type(r[10]) is int
                            else "INDETERMINADA"
                        )
                        ordinal = r[16] if len(r) > 16 and type(r[16]) is int and r[16] > 0 else None
                        entry["colunas"].append(
                            {"nome": col_name, "tipo": col_type, "nulidade": nullable, "ordinal": ordinal}
                        )
                        if name == "FOEMPREGADOS" and any(h in col_name for h in ADMISSION_COLUMN_HINTS):
                            admission_columns.append(col_name)

            pk_rows = _catalog_rows(cursor.primaryKeys, MAX_PK, limits_hit, "PK", table=name, schema=OWNER)
            if pk_rows is not None:
                pk_parts = [
                    (r[4], _identifier(r[3]))
                    for r in pk_rows
                    if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name
                ]
                entry["pk"] = [col for _, col in sorted(pk_parts)]

            fk_list = []
            for direction, args in (
                ("SAIDA", {"foreignTable": name, "foreignSchema": OWNER}),
                ("ENTRADA", {"table": name, "schema": OWNER}),
            ):
                fk_rows = _catalog_rows(cursor.foreignKeys, MAX_FK, limits_hit, "FK", **args)
                if fk_rows is None:
                    continue
                groups: dict[tuple[str, str, str | None], list[tuple[int, str, str]]] = {}
                for r in fk_rows:
                    if direction == "SAIDA" and (str(r[5]).casefold() != OWNER or str(r[6]).upper() != name):
                        continue
                    if direction == "ENTRADA" and (str(r[1]).casefold() != OWNER or str(r[2]).upper() != name):
                        continue
                    # No padrão ODBC SQLForeignKeys: r[2]=PKTABLE, r[3]=PKCOLUMN, r[6]=FKTABLE, r[7]=FKCOLUMN.
                    tabela_origem = _identifier(r[6])
                    tabela_destino = _identifier(r[2])
                    other = tabela_destino if direction == "SAIDA" else tabela_origem
                    fk_name = _optional_identifier(r[11])
                    seq = r[8] if type(r[8]) is int and r[8] >= 1 else 1
                    groups.setdefault((other, tabela_origem, tabela_destino, fk_name), []).append(
                        (seq, _identifier(r[7]), _identifier(r[3]))
                    )
                for (other, t_orig, t_dest, fk_name), parts in sorted(
                    groups.items(), key=lambda item: (item[0][0], item[0][3] or "")
                ):
                    fk_list.append(
                        {
                            "direcao": direction,
                            "nome_fk": fk_name,
                            "tabela_relacionada": other,
                            "tabela_origem": t_orig,
                            "tabela_destino": t_dest,
                            "colunas": [{"origem": o, "destino": d} for _, o, d in sorted(parts)],
                        }
                    )
            entry["fks"] = fk_list

        report = {
            "versao_diagnostico": 1,
            "empresa": company_id,
            "data_base_homologacao": parsed_date.isoformat(),
            "escopo_temporal": TEMPORAL_SCOPE_NOTE,
            "somente_select_e_catalogo": True,
            "completude": "INCOMPLETA" if limits_hit else "SEM_TRUNCAMENTO_DETECTADO",
            "foferias_aquisitivos_empresa": {
                "total_periodos": total_periodos,
                "empregados_distintos": empregados_distintos,
                "distribuicao_situacao": distribuicao_situacao,
            },
            "foempregados_colunas_admissao_candidatas": sorted(set(admission_columns)),
            "limites_atingidos": sorted(set(limits_hit)),
            "objetos_catalogo": ordered_entries,
        }
        _fit_report(report)
        validate(report, company_id, parsed_date.isoformat())
        return report
    finally:
        cursor.close()


def validate(report: dict, company: int, reference_date: str) -> None:
    expected_keys = {
        "versao_diagnostico",
        "empresa",
        "data_base_homologacao",
        "escopo_temporal",
        "somente_select_e_catalogo",
        "completude",
        "foferias_aquisitivos_empresa",
        "foempregados_colunas_admissao_candidatas",
        "limites_atingidos",
        "objetos_catalogo",
    }
    if type(report) is not dict or set(report) != expected_keys:
        raise ValueError("Contrato de diagnóstico inválido")
    if (
        report["versao_diagnostico"] != 1
        or report["empresa"] != company
        or company not in APPROVED_COMPANIES
        or report["data_base_homologacao"] != reference_date
        or report["escopo_temporal"] != TEMPORAL_SCOPE_NOTE
        or report["somente_select_e_catalogo"] is not True
        or report["completude"] not in ("INCOMPLETA", "SEM_TRUNCAMENTO_DETECTADO")
    ):
        raise ValueError("Metadados de diagnóstico inválidos")


if __name__ == "__main__":
    print(
        "INCONCLUSIVO: execucao_direta_nao_autorizada; utilize "
        "scripts/supervise_sqlanywhere17_metadata.py --modo diagnosticar-ferias-homologacao.",
        file=sys.stderr,
    )
    raise SystemExit(2)
