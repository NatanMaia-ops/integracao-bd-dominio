"""Interpreta, offline, a saída do modo `diagnosticar-empresa` quanto à classificação funcional desconhecida.

Não abre conexão, não lê banco e não altera regras: lê o JSON agregado já produzido pelo
supervisor (somente contagens e códigos de situação; sem nomes, CPF ou identificadores de
funcionários) e separa as causas pelas quais um vínculo é projetado como "desconhecida"
no snapshot v1/v3, usando a própria regra de `employee_status.classify_state`.
"""

import argparse
import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from integracao_bd_dominio.employee_status import EmployeeState, classify_state  # noqa: E402


def _load_functional():
    spec = importlib.util.spec_from_file_location(
        "ibd_company_functional", Path(__file__).with_name("diagnose_company_functional.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def interpret(report):
    """Valida o relatório agregado e devolve a decomposição das causas de classificação desconhecida."""
    functional = _load_functional()
    company = report.get("empresa") if isinstance(report, dict) else None
    day = date.fromisoformat(report["data_base"])
    functional.validate(report, company, day)
    employees = report["empregados"]
    invalid_code = 0
    unmapped = {}
    known_projected_unknown = {}
    mapped = {}
    for row in report["codigos_situacao"]:
        code, quantity = row["codigo"], row["quantidade"]
        if code is None:
            invalid_code += quantity
            continue
        state = classify_state({"current_status_count": 1, "current_status_code": code})
        if state is EmployeeState.UNKNOWN:
            unmapped[code] = quantity
        elif state is EmployeeState.VACATION:
            # Código reconhecido, mas a projeção v1/v3 não distingue férias: vira "desconhecida".
            known_projected_unknown[code] = quantity
        else:
            mapped[code] = quantity
    result = {
        "empresa": company,
        "data_base": report["data_base"],
        "vinculos_elegiveis": employees["vinculos_elegiveis"],
        "causas_da_classificacao_desconhecida": {
            "sem_situacao_vigente": employees["situacao_ausente"],
            "multiplas_situacoes_vigentes": employees["situacao_multipla"],
            "codigo_invalido_nulo": invalid_code,
            "codigo_nao_mapeado": [{"codigo": k, "quantidade": v} for k, v in sorted(unmapped.items())],
            "codigo_conhecido_projetado_desconhecido": [
                {"codigo": k, "quantidade": v} for k, v in sorted(known_projected_unknown.items())],
        },
        "codigos_mapeados": [{"codigo": k, "quantidade": v} for k, v in sorted(mapped.items())],
    }
    causes = result["causas_da_classificacao_desconhecida"]
    result["total_projetado_desconhecido"] = (
        causes["sem_situacao_vigente"] + causes["multiplas_situacoes_vigentes"]
        + causes["codigo_invalido_nulo"]
        + sum(item["quantidade"] for item in causes["codigo_nao_mapeado"])
        + sum(item["quantidade"] for item in causes["codigo_conhecido_projetado_desconhecido"]))
    # Conferência cruzada com o contador do próprio diagnóstico (nulo + fora da lista, exceto férias).
    if employees["situacao_desconhecida"] != invalid_code + sum(unmapped.values()):
        raise ValueError("Totais divergentes entre códigos e situacao_desconhecida")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arquivo", nargs="?", help="JSON do diagnosticar-empresa (padrão: entrada padrão)")
    args = parser.parse_args(argv)
    text = Path(args.arquivo).read_text(encoding="utf-8") if args.arquivo else sys.stdin.read()
    print(json.dumps(interpret(json.loads(text)), ensure_ascii=True, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
