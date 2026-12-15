"""Projeção interna de filial sem alteração do snapshot v1."""

from copy import deepcopy

import pytest

from integracao_bd_dominio.snapshots import validate_snapshot
from integracao_bd_dominio.stored_data import StoredSource


def snapshot():
    return {
        "snapshot_id": "12345678-1234-4234-8234-123456789abc",
        "version": 1,
        "generated_at": "2025-01-01T00:00:00+00:00",
        "companies": [{"codi_emp": 1, "nome_emp": "A"}, {"codi_emp": 2, "nome_emp": "B"}],
        "employees": [
            {"codi_emp": 1, "i_empregados": 5, "i_filiais": 7, "nome": "A", "situacao_funcional": "ativo"},
            {"codi_emp": 2, "i_empregados": 5, "i_filiais": 8, "nome": "B", "situacao_funcional": "desconhecida"},
        ],
        "vacations": [{"codi_emp": 1, "i_empregados": 5, "i_ferias_aquisitivos": 1, "data_inicio": None, "data_fim": None, "limite_para_gozo": None}],
        "certificates": [
            {"codi_emp": company, "i_empregados": 5, "i_atestado_ocupacional": 1, "data": None, "tipo": None, "data_vencimento": None}
            for company in (1, 2)
        ],
    }


def test_v1_branch_is_scoped_by_company_without_mutating_snapshot():
    data = snapshot()
    original = deepcopy(data)
    validate_snapshot(data)
    source = StoredSource(None, snapshot=data, pinned=True)
    assert [(row["company_id"], row["branch_id"]) for row in source.certificates()] == [(1, 7), (2, 8)]
    assert source.vacations()[0]["branch_id"] == 7
    assert source.certificates()[1]["functional_status"] == "desconhecida"
    assert data == original


def test_missing_branch_is_not_invented_or_accepted_as_valid_v1():
    data = snapshot()
    del data["employees"][0]["i_filiais"]
    with pytest.raises(ValueError):
        validate_snapshot(data)
    source = StoredSource(None, snapshot=data, pinned=True)
    assert source.certificates()[0]["branch_id"] is None
    assert source.vacations()[0]["branch_id"] is None
