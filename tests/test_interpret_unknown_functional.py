"""Interpretação offline do diagnóstico agregado de classificação funcional (sem conexão)."""
import importlib.util
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_diagnose_company_functional import evidence

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


functional = load("functional_diag_for_interpret", "scripts/diagnose_company_functional.py")
interpreter = load("interpret_unknown", "scripts/interpret_unknown_functional.py")


def report_for(status_rows, employees):
    cursor = Mock()
    cursor.fetchmany.side_effect = [
        [(1,)], [employees], status_rows,
        [(0, 0, 0, 0, None, None, 0, 0)], []]
    return functional.collect(SimpleNamespace(cursor=lambda: cursor), SimpleNamespace(collect=lambda _: evidence()),
                              company=6, day=date(2026, 11, 30))


def test_each_cause_is_separated_including_code_9_hypothesis():
    # 10 cadastrados: 1 sem vigente, 1 múltipla, 8 únicas (nulo, 77, 9, 1, 8 e 3x5)
    report = report_for(
        [(None, 1), (1, 1), (5, 3), (8, 1), (9, 1), (77, 1)],
        (10, 0, 0, 0, 10, 1, 8, 1, 2, 1, 10, 0, 10))
    result = interpreter.interpret(report)
    causes = result["causas_da_classificacao_desconhecida"]
    assert causes["sem_situacao_vigente"] == 1 and causes["multiplas_situacoes_vigentes"] == 1
    assert causes["codigo_invalido_nulo"] == 1
    assert causes["codigo_nao_mapeado"] == [{"codigo": 77, "quantidade": 1}]
    assert causes["codigo_conhecido_projetado_desconhecido"] == [{"codigo": 9, "quantidade": 1}]
    assert result["total_projetado_desconhecido"] == 5
    assert {item["codigo"] for item in result["codigos_mapeados"]} == {1, 5, 8}
    assert "nome" not in json.dumps(result).lower()


def test_inconsistent_unknown_counter_is_rejected():
    report = report_for([(1, 8)], (10, 0, 0, 0, 10, 1, 8, 1, 3, 1, 10, 0, 10))
    with pytest.raises(ValueError):
        interpreter.interpret(report)
