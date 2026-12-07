"""Contrato v3 sintético; nenhuma ativação operacional."""
from copy import deepcopy

import pytest

from integracao_bd_dominio.snapshots import validate_snapshot, import_snapshot, read_snapshot_file
from integracao_bd_dominio.extractor import write_snapshot
from test_f2_branch_projection import snapshot


@pytest.fixture
def v3():
    value = snapshot()
    value['version'] = 3
    value['fonte_aso'] = 'monitoramento_saude'
    for row in value['certificates']:
        row['id_aso_origem'] = row.pop('i_atestado_ocupacional')
        row['fonte_aso'] = value['fonte_aso']
    return value


@pytest.mark.parametrize('source', ['monitoramento_saude', 'atestados_ocupacionais'])
def test_v3_accepts_explicit_source_and_empty_list(v3, source):
    v3['fonte_aso'] = source
    for row in v3['certificates']:
        row['fonte_aso'] = source
    assert validate_snapshot(v3, allow_v3=True) is v3
    v3['certificates'] = []
    assert validate_snapshot(v3, allow_v3=True) is v3


@pytest.mark.parametrize('mutation', ['source_missing','source_unknown','row_missing','row_other',
                                    'id_missing','id_bool','id_string','duplicate','legacy_field',
                                    'extra_root','extra_row','ferias','version_unknown'])
def test_v3_rejects_invalid_contract(v3, mutation):
    row=v3['certificates'][0]
    if mutation == 'source_missing': del v3['fonte_aso']
    elif mutation == 'source_unknown': v3['fonte_aso'] = 'desconhecida'
    elif mutation == 'row_missing': del row['fonte_aso']
    elif mutation == 'row_other': row['fonte_aso'] = 'atestados_ocupacionais'
    elif mutation == 'id_missing': del row['id_aso_origem']
    elif mutation == 'id_bool': row['id_aso_origem'] = True
    elif mutation == 'id_string': row['id_aso_origem'] = '1'
    elif mutation == 'duplicate': v3['certificates'].append(deepcopy(row))
    elif mutation == 'legacy_field': row['i_atestado_ocupacional'] = 1
    elif mutation == 'extra_root': v3['invalido'] = True
    elif mutation == 'extra_row': row['invalido'] = True
    elif mutation == 'ferias': v3['employees'][0]['situacao_funcional'] = 'ferias'
    else: v3['version'] = 4
    with pytest.raises(ValueError): validate_snapshot(v3, allow_v3=True)


def test_legacy_contract_and_isolated_source_domains(v3):
    v1=snapshot(); v2=deepcopy(v1); v2['version']=2; v2['employees'][0]['situacao_funcional']='ferias'
    assert validate_snapshot(v1) is v1 and validate_snapshot(v2) is v2
    a=deepcopy(v3); a['fonte_aso']='atestados_ocupacionais'
    for row in a['certificates']: row['fonte_aso']=a['fonte_aso']
    assert validate_snapshot(a, allow_v3=True) is a
    assert validate_snapshot(v3, allow_v3=True) is v3
    fields=('codi_emp', 'i_empregados', 'fonte_aso', 'id_aso_origem')
    assert a['certificates'][0]['id_aso_origem'] == v3['certificates'][0]['id_aso_origem']
    assert tuple(a['certificates'][0][key] for key in fields) != tuple(v3['certificates'][0][key] for key in fields)
    for legacy in (v1,v2):
        legacy['certificates'][0]['id_aso_origem']=1
        with pytest.raises(ValueError): validate_snapshot(legacy)


def test_v3_is_not_published_or_imported_by_default(v3, tmp_path):
    with pytest.raises(ValueError): validate_snapshot(v3)
    with pytest.raises(ValueError): import_snapshot(tmp_path/'store.sqlite', v3)
    with pytest.raises(ValueError): write_snapshot(v3, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_equal_identifiers_in_distinct_employees_and_companies(v3):
    rows = v3['certificates']
    assert rows[0]['codi_emp'] != rows[1]['codi_emp']
    rows[1]['id_aso_origem'] = rows[0]['id_aso_origem']
    assert validate_snapshot(v3, allow_v3=True) is v3
    employee = deepcopy(v3['employees'][0]); employee['i_empregados'] += 100
    v3['employees'].append(employee)
    new = deepcopy(rows[0]); new['i_empregados'] = employee['i_empregados']; rows.append(new)
    assert validate_snapshot(v3, allow_v3=True) is v3


@pytest.mark.parametrize('kind', [1, 2, 'TIPO_NAO_MAPEADO'])
def test_v3_preserves_raw_type_and_null_expiration(v3, kind):
    v3['certificates'][0]['tipo'] = kind
    v3['certificates'][0]['data_vencimento'] = None
    result = validate_snapshot(v3, allow_v3=True)
    assert result['certificates'][0]['tipo'] == kind
    assert result['certificates'][0]['data_vencimento'] is None


def test_operational_reader_and_extractor_reject_v3(v3, tmp_path):
    import json
    from integracao_bd_dominio import extractor
    path = tmp_path / 'synthetic.json'
    path.write_text(json.dumps(v3), encoding='utf-8')
    with pytest.raises(ValueError): read_snapshot_file(path)
    with pytest.raises(ValueError): extractor.extract_snapshot(object(), approved_companies=(1,), snapshot_version=3)
