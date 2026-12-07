import importlib.util
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location('candidates', Path(__file__).resolve().parents[1] / 'scripts' / 'select_homologation_candidates.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def evidence():
    tables = {}
    for name, fields in {'geempre': ('codi_emp',), 'fofiliais': ('codi_emp', 'i_filiais'),
                         'foempregados': ('codi_emp', 'i_empregados', 'i_filiais', 'admissao'),
                         'foempregados_atestados_ocupacionais': ('codi_emp', 'i_empregados'),
                         'foferias_aquisitivos': ('codi_emp', 'i_empregados')}.items():
        tables[name] = {'estado': 'CONFIRMADO', 'chave_primaria_candidata': 'CONFIRMADO',
                        'colunas': {field: {'estado': 'CONFIRMADO'} for field in fields}}
    relations = dict.fromkeys(('empregado_empresa', 'empregado_filial', 'aso_empregado', 'ferias_empregado'), 'CONFIRMADO')
    relations['empregado_empresa'] = 'INCONCLUSIVO'
    return {'tabelas': tables, 'relacionamentos': relations}


@pytest.mark.parametrize('relationship', ['empregado_filial', 'aso_empregado', 'ferias_empregado'])
def test_blocks_aggregate_when_required_relationship_unconfirmed(relationship):
    metadata = evidence()
    metadata['relacionamentos'][relationship] = 'INCONCLUSIVO'
    conn = SimpleNamespace(cursor=Mock())
    with pytest.raises(ValueError):
        module.collect(conn, SimpleNamespace(collect=lambda _: metadata), after=0, reference_date='2026-11-28')
    conn.cursor.assert_not_called()


def test_parametrized_aggregate_and_limit():
    cursor = Mock()
    cursor.fetchmany.return_value = [(101, 5, 2, 3)]
    conn = SimpleNamespace(cursor=lambda: cursor)
    result = module.collect(conn, SimpleNamespace(collect=lambda _: evidence()), after=100, reference_date='2026-11-28')
    assert result == {'candidatas': [{'codi_emp': 101, 'com_admissao': 5, 'com_aso': 2, 'com_ferias': 3}]}
    assert cursor.execute.call_args.args[0] == module.QUERY
    assert cursor.execute.call_args.args[1][0] == 100
    assert 'WHERE filial.codi_emp > ?' in module.QUERY
    cursor.close.assert_called_once()
    cursor.fetchmany.return_value = [(101, 5, 2, 3)] * 6
    with pytest.raises(ValueError):
        module.collect(conn, SimpleNamespace(collect=lambda _: evidence()), after=100, reference_date='2026-11-28')


def test_aggregate_uses_branch_path_and_rejects_divergent_missing_or_multiple_matches():
    conn = sqlite3.connect(':memory:')
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    conn.executescript('''
        CREATE TABLE bethadba.geempre (codi_emp INTEGER);
        CREATE TABLE bethadba.fofiliais (codi_emp INTEGER, i_filiais INTEGER);
        CREATE TABLE bethadba.foempregados (codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
        CREATE TABLE bethadba.foempregados_atestados_ocupacionais (codi_emp INTEGER, i_empregados INTEGER);
        CREATE TABLE bethadba.foferias_aquisitivos (codi_emp INTEGER, i_empregados INTEGER);
        INSERT INTO bethadba.geempre VALUES (100), (200);
        INSERT INTO bethadba.fofiliais VALUES (100, 1), (200, 2), (100, 4), (100, 4);
        INSERT INTO bethadba.foempregados VALUES
            (100, 1, 1, '2020-01-01'),
            (100, 2, 2, '2020-01-01'), -- codi_emp=100, filial code=200: divergent, no match
            (100, 3, 3, '2020-01-01'), -- no branch
            (100, 4, 4, '2020-01-01'); -- duplicated branch key: ambiguous, excluded
        INSERT INTO bethadba.foempregados_atestados_ocupacionais VALUES (100,1),(100,2),(100,3),(100,4);
        INSERT INTO bethadba.foferias_aquisitivos VALUES (100,1),(100,2),(100,3),(100,4);
    ''')
    sqlite_query = module.QUERY.replace('SELECT TOP 5', 'SELECT').replace(
        'ORDER BY filial.codi_emp', 'ORDER BY filial.codi_emp LIMIT 5')
    rows = conn.execute(sqlite_query, (0, '2026-11-28')).fetchall()
    assert rows == [(100, 1, 1, 1)]
    assert 'GROUP BY filial.codi_emp' in module.QUERY
    assert 'g.codi_emp=filial.codi_emp' in module.QUERY
    assert 'JOIN bethadba.geempre g ON g.codi_emp=e.codi_emp' not in module.QUERY
    conn.close()


def test_output_contract_limits_and_unexpected_fields():
    rows = [{'codi_emp': n, 'com_admissao': 3, 'com_aso': 1, 'com_ferias': 2} for n in range(1, 6)]
    module.validate({'candidatas': rows}, 0)
    with pytest.raises(ValueError):
        module.validate({'candidatas': rows + [dict(rows[-1])]}, 0)
    with pytest.raises(ValueError):
        module.validate({'candidatas': [dict(rows[0], nome='privado')]}, 0)


@pytest.mark.parametrize('after,day', [(True, '2026-11-28'), (-1, '2026-11-28'), (0, '2026-2-01'), (0, '2026-02-30')])
def test_invalid_inputs(after, day):
    with pytest.raises(ValueError):
        module.inputs(after, day)
