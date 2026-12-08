"""Diagnóstico somente leitura de períodos de férias no snapshot v3 (SQLite).

Uso para homologação funcional sem exposição de dados pessoais (nomes, CPFs
ou identificadores reais de empregados). Preserva valores nulos (distintos de 0)
e não aplica filtros ou interpretações não homologadas.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from integracao_bd_dominio.snapshots import load_snapshot  # noqa: E402

DEFAULT_COMPANY = 6
DEFAULT_REFERENCE_DATE = "2026-11-30"


def _parse_reference_date(value: str) -> str:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Data-base inválida; utilize YYYY-MM-DD")
    return value


def _number_kind(value) -> str:
    if value is None:
        return "null"
    if value == 0:
        return "zero"
    return "nonzero"


def diagnose_snapshot_vacations(
    sqlite_path: str | Path,
    *,
    company: int = DEFAULT_COMPANY,
    reference_date: str = DEFAULT_REFERENCE_DATE,
) -> dict:
    """Lê o snapshot v3 em modo somente leitura e retorna registros anonimizados."""
    if type(company) is not int or company < 1:
        raise ValueError("Código de empresa inválido")
    ref_date = _parse_reference_date(reference_date)

    db_path = Path(sqlite_path).expanduser().resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"Arquivo SQLite não encontrado: {db_path}")

    # load_snapshot abre via _open_readonly (?mode=ro) e valida o contrato v3.
    snapshot = load_snapshot(db_path, allow_v3=True)
    if snapshot is None:
        raise ValueError("Nenhum snapshot ativo encontrado no banco SQLite")

    employees = {
        (row["codi_emp"], row["i_empregados"]): row
        for row in snapshot.get("employees", [])
        if row["codi_emp"] == company
    }

    company_vacations = [
        row
        for row in snapshot.get("vacations", [])
        if row["codi_emp"] == company
    ]
    company_vacations.sort(
        key=lambda r: (
            r["i_empregados"],
            r.get("data_inicio") or "",
            r.get("data_fim") or "",
            r["i_ferias_aquisitivos"],
        )
    )

    # Mapeamento determinístico e anônimo por vínculo (sem expor i_empregados/nome).
    emp_ids_ordered = sorted({row["i_empregados"] for row in company_vacations})
    width = max(2, len(str(len(emp_ids_ordered))))
    anon_map = {
        emp_id: f"VINCULO-{idx:0{width}d}"
        for idx, emp_id in enumerate(emp_ids_ordered, start=1)
    }

    per_emp_counter: Counter[int] = Counter()
    records = []
    func_status_counts: Counter[str] = Counter()
    orig_status_counts: Counter[str] = Counter()
    null_zero_summary = {
        field: {"null": 0, "zero": 0, "nonzero": 0}
        for field in ("dias_direito", "dias_gozados", "dias_abono")
    }

    for row in company_vacations:
        emp_id = row["i_empregados"]
        per_emp_counter[emp_id] += 1
        emp_info = employees.get((company, emp_id), {})
        func_status = emp_info.get("situacao_funcional")
        orig_status = row.get("situacao")

        func_status_counts[str(func_status) if func_status is not None else "NULL"] += 1
        orig_status_counts[str(orig_status) if orig_status is not None else "NULL"] += 1

        for field in ("dias_direito", "dias_gozados", "dias_abono"):
            null_zero_summary[field][_number_kind(row.get(field))] += 1

        records.append(
            {
                "vinculo_anonimo": anon_map[emp_id],
                "periodo_ordem_vinculo": per_emp_counter[emp_id],
                "situacao_funcional": func_status,
                "data_inicio": row.get("data_inicio"),
                "data_fim": row.get("data_fim"),
                "limite_para_gozo": row.get("limite_para_gozo"),
                "situacao_original": orig_status,
                "dias_direito": row.get("dias_direito"),
                "dias_gozados": row.get("dias_gozados"),
                "dias_abono": row.get("dias_abono"),
            }
        )

    return {
        "versao_diagnostico": 1,
        "modo_leitura": "sqlite_readonly",
        "empresa": company,
        "data_base_homologacao": ref_date,
        "snapshot": {
            "snapshot_id": snapshot.get("snapshot_id"),
            "version": snapshot.get("version"),
            "generated_at": snapshot.get("generated_at"),
            "imported_at": snapshot.get("imported_at"),
            "fonte_aso": snapshot.get("fonte_aso"),
        },
        "resumo": {
            "total_registros_ferias": len(records),
            "vinculos_distintos_com_periodos": len(anon_map),
            "vinculos_com_multiplos_periodos": sum(1 for c in per_emp_counter.values() if c > 1),
            "distribuicao_situacao_funcional": dict(sorted(func_status_counts.items())),
            "distribuicao_situacao_original": dict(sorted(orig_status_counts.items())),
            "nulos_e_zeros": null_zero_summary,
        },
        "registros": records,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Diagnóstico somente leitura de períodos de férias no snapshot v3."
    )
    parser.add_argument("--sqlite", required=True, help="Caminho para o arquivo painel.sqlite3")
    parser.add_argument("--company", type=int, default=DEFAULT_COMPANY, help="Código da empresa (padrão: 6)")
    parser.add_argument(
        "--reference-date",
        default=DEFAULT_REFERENCE_DATE,
        help="Data-base da homologação YYYY-MM-DD (padrão: 2026-11-30)",
    )
    parser.add_argument("--output", help="Arquivo JSON de saída opcional (stdout se omitido)")
    args = parser.parse_args(argv)

    try:
        report = diagnose_snapshot_vacations(
            args.sqlite,
            company=args.company,
            reference_date=args.reference_date,
        )
    except (ValueError, FileNotFoundError, sqlite3.Error) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
        print(f"DIAGNOSTICO_SNAPSHOT_OK; REGISTROS={report['resumo']['total_registros_ferias']}; VINCULOS={report['resumo']['vinculos_distintos_com_periodos']}")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
