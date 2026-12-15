"""Diagnóstico complementar de Férias no SQL Anywhere 17 (allowlist exata via ShMem).

Executado exclusivamente através do modo autorizado `diagnosticar-ferias-homologacao`
de `scripts/supervise_sqlanywhere17_metadata.py` (mutex obrigatório fail-closed,
Job Object com 256 MiB, timeout global de 30s, leitura oculta de credenciais e
validação de identidade ShMem).

Executa exclusivamente SELECT e chamadas de catálogo ODBC, sem SET OPTION,
SET TEMPORARY OPTION ou alterações de atributos da conexão.
"""
from __future__ import annotations

import calendar
from datetime import date, datetime
import json
import re
import sys

OWNER = "bethadba"
APPROVED_COMPANIES = frozenset({6})
DEFAULT_COMPANY = 6
DEFAULT_REFERENCE_DATE = "2026-11-30"
TEMPORAL_SCOPE_NOTE = (
    "AVOS_ADQUIRIDOS e os totais agregados refletem o estado atual do banco; "
    "a data-base 2026-11-30 e usada apenas como referencia analitica comparativa."
)

# Allowlist exata de tabelas relevantes para homologação funcional de Férias.
EXACT_TABLES = (
    "FOFERIAS_AQUISITIVOS",
    "FOFERIAS_PROGRAMACAO",
    "FOFERIAS_GOZO",
    "FOEMPREGADOS",
    "FOAFASTAMENTOS_PERIODO_AQUISITIVO",
)

# Em FOEMPREGADOS coletamos apenas colunas relevantes de vínculo/admissão/filial.
FOEMPREGADOS_RELEVANT_COLUMNS = frozenset({
    "CODI_EMP",
    "I_EMPREGADOS",
    "I_FILIAIS",
    "ADMISSAO",
    "DATA_ADMISSAO",
    "DT_ADMISSAO",
    "DATA_RESCISAO",
    "RESCISAO",
    "SITUACAO",
    "TIPO_CONTR",
    "VINCULO",
})

MAX_COLUMNS = 160
MAX_PK = 32
MAX_FK = 128
MAX_PERIODS_S1 = 100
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


def _to_iso_date(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return date.fromisoformat(value[:10]).isoformat()
    raise ValueError("Tipo de data inválido")


def _to_number(value):
    if value is None:
        return None
    if type(value) is int:
        return value
    return float(value)


def _reference_avos_clt(data_inicio_iso: str | None, data_fim_iso: str | None, ref_date: date) -> int | None:
    """Referência analítica de avos adquiridos entre data_inicio e min(data_fim, data_base)."""
    if not data_inicio_iso:
        return None
    start = date.fromisoformat(data_inicio_iso)
    if start > ref_date:
        return 0
    end = min(date.fromisoformat(data_fim_iso), ref_date) if data_fim_iso else ref_date
    if end < start:
        return 0

    avos = 0
    cursor_year, cursor_month = start.year, start.month
    while True:
        last_day = calendar.monthrange(cursor_year, cursor_month)[1]
        m_start = date(cursor_year, cursor_month, min(start.day, last_day))
        if m_start > end:
            break
        # Próximo marco mensal (mesmo dia do mês seguinte - 1 dia, limitado ao fim)
        next_month = cursor_month + 1
        next_year = cursor_year + (1 if next_month > 12 else 0)
        if next_month > 12:
            next_month = 1
        next_last = calendar.monthrange(next_year, next_month)[1]
        m_end_exclusive = date(next_year, next_month, min(start.day, next_last))
        effective_end = min(end, date.fromordinal(m_end_exclusive.toordinal() - 1))
        days_worked = (effective_end - m_start).days + 1
        if days_worked >= 15:
            avos += 1
        if avos >= 12 or effective_end >= end:
            break
        cursor_year, cursor_month = next_year, next_month
    return min(avos, 12)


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
    """Garante que o JSON serializado permaneça abaixo de 96 KiB."""
    if _encoded_size(report) <= MAX_REPORT_BYTES:
        return
    _mark_truncated(report)
    objects = report["objetos_catalogo"]
    for obj in reversed(objects):
        if _encoded_size(report) <= MAX_REPORT_BYTES:
            break
        if obj.get("fks"):
            obj["fks"] = []
        while obj.get("colunas") and _encoded_size(report) > MAX_REPORT_BYTES:
            obj["colunas"].pop()
    while objects and _encoded_size(report) > MAX_REPORT_BYTES:
        objects.pop()
    if _encoded_size(report) > MAX_REPORT_BYTES:
        raise ValueError("Relatório excede limite máximo de 96 KiB")


def _safe_aggregate(cursor, sql: str, params: tuple, limits_hit: list[str], label: str):
    try:
        cursor.execute(sql, params)
        return cursor.fetchall()
    except Exception:
        if label not in limits_hit:
            limits_hit.append(label)
        return None


def collect_ferias_metadata(
    connection,
    *,
    company: int = DEFAULT_COMPANY,
    reference_date: str = DEFAULT_REFERENCE_DATE,
) -> dict:
    """Coleta metadados da allowlist exata, agregados e comparação de situação 1 (empresa 6)."""
    company_id, parsed_date = inputs(str(company), reference_date)

    cursor = connection.cursor()
    limits_hit: list[str] = []
    try:
        # 1. Distribuição agregada em FOFERIAS_AQUISITIVOS (codi_emp = 6)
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
                SUM(CASE WHEN DIAS_GOZADOS IS NULL THEN 1 ELSE 0 END) AS dias_gozados_nulos,
                SUM(CASE WHEN DIAS_ABONO IS NULL THEN 1 ELSE 0 END) AS dias_abono_nulos
            FROM bethadba.FOFERIAS_AQUISITIVOS
            WHERE CODI_EMP = ?
            GROUP BY SITUACAO
            ORDER BY SITUACAO
            """,
            (company_id,),
        )
        distribuicao_situacao = [
            {
                "situacao": row[0],
                "quantidade": int(row[1]),
                "empregados_distintos": int(row[2]),
                "dias_direito_nulos": int(row[3] or 0),
                "dias_gozados_nulos": int(row[4] or 0),
                "dias_abono_nulos": int(row[5] or 0),
            }
            for row in cursor.fetchall()
        ]

        # 2. Agregados de FOFERIAS_PROGRAMACAO, FOFERIAS_GOZO e FOAFASTAMENTOS_PERIODO_AQUISITIVO (codi_emp = 6)
        prog_rows = _safe_aggregate(
            cursor,
            """
            SELECT
                COUNT(*) AS total_registros,
                COUNT(DISTINCT p.I_EMPREGADOS) AS empregados_distintos,
                SUM(CASE WHEN a.SITUACAO = 1 THEN 1 ELSE 0 END) AS vinculados_situacao_1,
                SUM(CASE WHEN a.SITUACAO IS NOT NULL AND a.SITUACAO <> 1 THEN 1 ELSE 0 END) AS vinculados_outra_situacao,
                SUM(CASE WHEN a.I_FERIAS_AQUISITIVOS IS NULL THEN 1 ELSE 0 END) AS sem_periodo_aquisitivo
            FROM bethadba.FOFERIAS_PROGRAMACAO p
            LEFT JOIN bethadba.FOFERIAS_AQUISITIVOS a
                ON p.CODI_EMP = a.CODI_EMP
                AND p.I_EMPREGADOS = a.I_EMPREGADOS
                AND p.I_FERIAS_AQUISITIVOS = a.I_FERIAS_AQUISITIVOS
            WHERE p.CODI_EMP = ?
            """,
            (company_id,),
            limits_hit,
            "AGREGADO_PROGRAMACAO_INDISPONIVEL",
        )
        programacao_agg = (
            {
                "total_registros": int(prog_rows[0][0] or 0),
                "empregados_distintos": int(prog_rows[0][1] or 0),
                "vinculados_situacao_1": int(prog_rows[0][2] or 0),
                "vinculados_outra_situacao": int(prog_rows[0][3] or 0),
                "sem_periodo_aquisitivo": int(prog_rows[0][4] or 0),
            }
            if prog_rows
            else None
        )

        gozo_rows = _safe_aggregate(
            cursor,
            """
            SELECT
                COUNT(*) AS total_registros,
                COUNT(DISTINCT g.I_EMPREGADOS) AS empregados_distintos,
                SUM(CASE WHEN a.SITUACAO = 1 THEN 1 ELSE 0 END) AS vinculados_situacao_1,
                SUM(CASE WHEN a.SITUACAO IS NOT NULL AND a.SITUACAO <> 1 THEN 1 ELSE 0 END) AS vinculados_outra_situacao,
                SUM(CASE WHEN a.I_FERIAS_AQUISITIVOS IS NULL THEN 1 ELSE 0 END) AS sem_periodo_aquisitivo
            FROM bethadba.FOFERIAS_GOZO g
            LEFT JOIN bethadba.FOFERIAS_AQUISITIVOS a
                ON g.CODI_EMP = a.CODI_EMP
                AND g.I_EMPREGADOS = a.I_EMPREGADOS
                AND g.I_FERIAS_AQUISITIVOS = a.I_FERIAS_AQUISITIVOS
            WHERE g.CODI_EMP = ?
            """,
            (company_id,),
            limits_hit,
            "AGREGADO_GOZO_INDISPONIVEL",
        )
        gozo_agg = (
            {
                "total_registros": int(gozo_rows[0][0] or 0),
                "empregados_distintos": int(gozo_rows[0][1] or 0),
                "vinculados_situacao_1": int(gozo_rows[0][2] or 0),
                "vinculados_outra_situacao": int(gozo_rows[0][3] or 0),
                "sem_periodo_aquisitivo": int(gozo_rows[0][4] or 0),
            }
            if gozo_rows
            else None
        )

        afast_rows = _safe_aggregate(
            cursor,
            """
            SELECT COUNT(*) AS total_registros
            FROM bethadba.FOAFASTAMENTOS_PERIODO_AQUISITIVO
            WHERE CODI_EMP = ?
            """,
            (company_id,),
            limits_hit,
            "AGREGADO_AFASTAMENTOS_INDISPONIVEL",
        )
        afast_agg = {"total_registros": int(afast_rows[0][0] or 0)} if afast_rows else None

        # 3. Comparação anonimizada dos períodos em SITUACAO = 1 (codi_emp = 6)
        cursor.execute(
            """
            SELECT
                I_EMPREGADOS,
                DATA_INICIO,
                DATA_FIM,
                LIMITE_PARA_GOZO,
                AVOS_ADQUIRIDOS,
                DIAS_DIREITO,
                DIAS_GOZADOS,
                DIAS_ABONO
            FROM bethadba.FOFERIAS_AQUISITIVOS
            WHERE CODI_EMP = ? AND SITUACAO = 1
            ORDER BY I_EMPREGADOS, DATA_INICIO, DATA_FIM, I_FERIAS_AQUISITIVOS
            """,
            (company_id,),
        )
        s1_raw = cursor.fetchmany(MAX_PERIODS_S1 + 1)
        if len(s1_raw) > MAX_PERIODS_S1:
            if "PERIODOS_SITUACAO_1" not in limits_hit:
                limits_hit.append("PERIODOS_SITUACAO_1")
            s1_raw = s1_raw[:MAX_PERIODS_S1]

        emp_ids = sorted({row[0] for row in s1_raw})
        width = max(2, len(str(len(emp_ids))))
        anon_map = {eid: f"VINCULO-{i:0{width}d}" for i, eid in enumerate(emp_ids, start=1)}

        periodos_situacao_1 = []
        for row in s1_raw:
            d_ini = _to_iso_date(row[1])
            d_fim = _to_iso_date(row[2])
            d_lim = _to_iso_date(row[3])
            avos_db = _to_number(row[4])
            avos_ref = _reference_avos_clt(d_ini, d_fim, parsed_date)
            periodos_situacao_1.append(
                {
                    "vinculo_anonimo": anon_map[row[0]],
                    "data_inicio": d_ini,
                    "data_fim": d_fim,
                    "limite_para_gozo": d_lim,
                    "avos_adquiridos_atual": avos_db,
                    "avos_referencia_clt_data_base": avos_ref,
                    "diferenca_avos": (avos_db - avos_ref) if (avos_db is not None and avos_ref is not None) else None,
                    "dias_direito": _to_number(row[5]),
                    "dias_gozados": _to_number(row[6]),
                    "dias_abono": _to_number(row[7]),
                }
            )

        # 4. Metadados de catálogo restritos à allowlist exata
        objetos_catalogo = []
        for name in EXACT_TABLES:
            t_rows = _catalog_rows(cursor.tables, 5, limits_hit, "TABELAS", table=name, schema=OWNER)
            found_kind = None
            if t_rows:
                for r in t_rows:
                    if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name:
                        found_kind = str(r[3]).upper() if r[3] is not None else "TABLE"
                        break
            if found_kind is None:
                continue

            entry = {
                "nome": name,
                "tipo": found_kind,
                "colunas": [],
                "pk": [],
                "fks": [],
            }
            col_rows = _catalog_rows(cursor.columns, MAX_COLUMNS, limits_hit, "COLUNAS", table=name, schema=OWNER)
            if col_rows is not None:
                for r in col_rows:
                    if isinstance(r[1], str) and r[1].casefold() == OWNER and isinstance(r[2], str) and r[2].upper() == name:
                        col_name = _identifier(r[3])
                        if name == "FOEMPREGADOS" and col_name not in FOEMPREGADOS_RELEVANT_COLUMNS:
                            continue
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
                groups: dict[tuple[str, str, str, str | None], list[tuple[int, str, str]]] = {}
                for r in fk_rows:
                    if direction == "SAIDA" and (str(r[5]).casefold() != OWNER or str(r[6]).upper() != name):
                        continue
                    if direction == "ENTRADA" and (str(r[1]).casefold() != OWNER or str(r[2]).upper() != name):
                        continue
                    tabela_origem = _identifier(r[6])
                    tabela_destino = _identifier(r[2])
                    other = tabela_destino if direction == "SAIDA" else tabela_origem
                    if other not in EXACT_TABLES:
                        continue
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
            objetos_catalogo.append(entry)

        report = {
            "versao_diagnostico": 2,
            "empresa": company_id,
            "data_base_homologacao": parsed_date.isoformat(),
            "escopo_temporal": TEMPORAL_SCOPE_NOTE,
            "somente_select_e_catalogo": True,
            "allowlist_tabelas": list(EXACT_TABLES),
            "completude": "INCOMPLETA" if limits_hit else "SEM_TRUNCAMENTO_DETECTADO",
            "foferias_aquisitivos_empresa": {
                "total_periodos": total_periodos,
                "empregados_distintos": empregados_distintos,
                "distribuicao_situacao": distribuicao_situacao,
            },
            "programacao_empresa": programacao_agg,
            "gozo_empresa": gozo_agg,
            "afastamentos_periodo_empresa": afast_agg,
            "periodos_situacao_1": periodos_situacao_1,
            "limites_atingidos": sorted(set(limits_hit)),
            "objetos_catalogo": objetos_catalogo,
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
        "allowlist_tabelas",
        "completude",
        "foferias_aquisitivos_empresa",
        "programacao_empresa",
        "gozo_empresa",
        "afastamentos_periodo_empresa",
        "periodos_situacao_1",
        "limites_atingidos",
        "objetos_catalogo",
    }
    if type(report) is not dict or set(report) != expected_keys:
        raise ValueError("Contrato de diagnóstico inválido")
    if (
        report["versao_diagnostico"] != 2
        or report["empresa"] != company
        or company not in APPROVED_COMPANIES
        or report["data_base_homologacao"] != reference_date
        or report["escopo_temporal"] != TEMPORAL_SCOPE_NOTE
        or report["somente_select_e_catalogo"] is not True
        or report["allowlist_tabelas"] != list(EXACT_TABLES)
        or report["completude"] not in ("INCOMPLETA", "SEM_TRUNCAMENTO_DETECTADO")
    ):
        raise ValueError("Metadados de diagnóstico inválidos")
    for obj in report["objetos_catalogo"]:
        if obj.get("nome") not in EXACT_TABLES:
            raise ValueError("Tabela fora da allowlist exata")


if __name__ == "__main__":
    print(
        "INCONCLUSIVO: execucao_direta_nao_autorizada; utilize "
        "scripts/supervise_sqlanywhere17_metadata.py --modo diagnosticar-ferias-homologacao.",
        file=sys.stderr,
    )
    raise SystemExit(2)
