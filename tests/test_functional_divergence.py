import importlib.util
import sqlite3
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location('divergence', Path(__file__).resolve().parents[1] / 'scripts' / 'diagnose_functional_divergence.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def db():
    conn = sqlite3.connect(':memory:')
    conn.execute("ATTACH DATABASE ':memory:' AS bethadba")
    conn.executescript('''
      CREATE TABLE bethadba.geempre(codi_emp INTEGER);
      CREATE TABLE bethadba.fofiliais(codi_emp INTEGER, i_filiais INTEGER);
      CREATE TABLE bethadba.foempregados(codi_emp INTEGER, i_empregados INTEGER, i_filiais INTEGER, admissao TEXT);
      CREATE TABLE bethadba.foafastamentos(codi_emp INTEGER, i_empregados INTEGER, i_afastamentos INTEGER, data_real TEXT, data_fim TEXT);
      CREATE TABLE bethadba.foferias_aquisitivos(codi_emp INTEGER, i_empregados INTEGER, situacao INTEGER, dias_gozados NUMERIC);
      INSERT INTO bethadba.geempre VALUES (6);
      INSERT INTO bethadba.fofiliais VALUES (6,1),(6,2),(6,2);
    ''')
    yield conn
    conn.close()


def collect(db):
    class Cursor:
        def __init__(self): self.cursor = db.cursor()
        def execute(self, sql, params): return self.cursor.execute(sql.replace('CAST(? AS DATE)', '?'), params)
        def fetchmany(self, size):
            return [(*row[:4], Decimal(str(row[4])) if type(row[4]) is float else row[4]) for row in self.cursor.fetchmany(size)]
        def close(self): self.cursor.close()
    class Connection:
        def cursor(self): return Cursor()
    return module.collect(Connection(), company=6, first='2026-11-30', second='2026-12-01')


def test_empty_population(db):
    report = collect(db)
    assert report['populacao']['linhas'] == 0
    assert report['ferias']['persistidos'] == 0


def test_transitions_and_periods_are_not_multiplied(db):
    db.executescript('''
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01'),(6,2,1,'2020-01-01'),(6,3,1,'2020-01-01'),(6,3,2,'2020-01-01'),(6,4,2,'2020-01-01');
      INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2020-01-01','2026-11-30'),(6,2,1,'2026-12-01',NULL);
      INSERT INTO bethadba.foferias_aquisitivos VALUES (6,1,1,12.5),(6,3,3,7.25),(6,4,1,NULL),(6,99,1,4);
    ''')
    r = collect(db)
    assert r['populacao']['linhas'] == 5
    assert r['populacao']['identidades_duplicadas'] == 1
    assert (r['populacao']['caminho_unico'], r['populacao']['caminho_multiplo']) == (3, 2)
    assert r['transicoes']['entrada'] == r['transicoes']['saida'] == 1
    assert r['ferias']['persistidos'] == 4
    assert r['ferias']['validos'] == 1
    assert r['ferias']['ausentes'] == 1
    assert r['ferias']['ambiguos'] == 2
    assert r['ferias']['dias_gozados'] == '23.75'
    assert r['ferias']['dias_nulos'] == 1


def test_fourteen_identities_unknown_code_and_admission_boundaries(db):
    for employee in range(1, 15):
        admission = '2026-11-30' if employee == 1 else '2026-12-01' if employee == 2 else '2026-12-02' if employee == 3 else '2020-01-01'
        db.execute('INSERT INTO bethadba.foempregados VALUES (6,?,1,?)', (employee, admission))
    db.execute("INSERT INTO bethadba.foafastamentos VALUES (6,1,NULL,'2020-01-01',NULL)")
    db.execute("INSERT INTO bethadba.foempregados VALUES (7,1,1,'2020-01-01')")
    r = collect(db)
    assert r['populacao']['identidades'] == 14
    assert r['data1']['admitidos'] == 12
    assert r['data2']['admitidos'] == 13
    assert r['data1']['unica'] == 1 and r['data1']['ausente'] == 13
    assert r['transicoes']['fora'] == 14
    assert sum(r['transicoes'][a+'_para_'+b] for a in ('ausente','unica','multipla') for b in ('ausente','unica','multipla')) == 14


def test_invalid_input_before_connection():
    class NoConnection:
        def cursor(self): raise AssertionError('conexao usada')
    for first in ('2026-2-01', '2026-02-30', None):
        with pytest.raises(ValueError): module.collect(NoConnection(), company=6, first=first, second='2026-12-01')


def test_contract_rejects_inconsistencies(db):
    valid = collect(db)
    module.validate(valid, company=6, first='2026-11-30', second='2026-12-01')
    for section, field, value in [('populacao', 'linhas', 1), ('data1', 'ausente', 1),
                                  ('transicoes', 'entrada', 1), ('ferias', 'persistidos', 1),
                                  ('ferias', 'dias_gozados', 'NaN')]:
        bad = deepcopy(valid); bad[section][field] = value
        with pytest.raises(ValueError): module.validate(bad, company=6, first='2026-11-30', second='2026-12-01')
    bad = deepcopy(valid); bad['data1']['nome'] = 'pessoal'
    with pytest.raises(ValueError): module.validate(bad, company=6, first='2026-11-30', second='2026-12-01')


@pytest.mark.parametrize('section,field,value', [
    ('populacao','linhas',True), ('populacao','identidades',-1),
    ('populacao','caminho_unico',1), ('data1','trabalhando',1),
    ('data2','unica',1), ('transicoes','ausente_para_unica',1),
    ('ferias','dias_nulos',1), ('ferias','dias_gozados','Infinity'),
])
def test_each_group_rejects_invalid_value(db,section,field,value):
    bad=collect(db); bad[section][field]=value
    with pytest.raises(ValueError): module.validate(bad, company=6, first='2026-11-30', second='2026-12-01')


def test_dates_extra_fields_and_duplicate_codes(db):
    valid=collect(db)
    for first, second in [('2026-2-01','2026-12-01'),('2026-02-30','2026-12-01'),('2026-12-02','2026-12-01')]:
        with pytest.raises(ValueError): module.validate(valid, company=6, first=first, second=second)
    bad=deepcopy(valid); bad['ferias']['cpf']='sintetico'
    with pytest.raises(ValueError): module.validate(bad, company=6, first='2026-11-30', second='2026-12-01')


def test_output_budget_boundaries(db, monkeypatch):
    result=collect(db)
    actual=len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8'))+2
    for budget in (actual+1,actual):
        monkeypatch.setattr(module,'MAX_OUTPUT',budget)
        assert module.validate(result, company=6, first='2026-11-30', second='2026-12-01') == result
    monkeypatch.setattr(module,'MAX_OUTPUT',actual-1)
    with pytest.raises(ValueError): module.validate(result, company=6, first='2026-11-30', second='2026-12-01')


def test_temporal_boundaries_and_multiple_statuses(db):
    db.executescript('''
      INSERT INTO bethadba.foempregados VALUES (6,1,1,'2026-11-29'),(6,2,1,'2026-11-30'),(6,3,1,'2026-12-01'),(6,4,1,'2026-12-02'),(6,5,1,'2020-01-01');
      INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2026-11-30','2026-11-30'),(6,2,77,'2026-12-01',NULL),(6,3,1,'2026-11-01','2026-11-29'),(6,4,1,'2026-12-02',NULL),(6,5,1,'2020-01-01',NULL),(6,5,8,'2020-01-01',NULL);
    ''')
    r=collect(db)
    assert [r['data1'][x] for x in ('ausente','unica','multipla','admitidos')] == [3,1,1,3]
    assert [r['data2'][x] for x in ('ausente','unica','multipla','admitidos')] == [3,1,1,4]
    assert r['transicoes']['unica_para_ausente']==1 and r['transicoes']['ausente_para_unica']==1
    assert r['data2']['codigos']==[{'codigo':77,'quantidade':1}]


@pytest.mark.parametrize('section,field',[
    ('populacao','linhas_excedentes'),('populacao','identidades_duplicadas'),('populacao','caminho_multiplo'),
    ('data1','trabalhando_admitidos'),('data1','com_periodos'),('data2','sem_periodos'),
    ('transicoes','permanencia'),('transicoes','saida'),('transicoes','entrada'),('transicoes','unica_para_unica'),
    ('ferias','validos'),('ferias','ausentes'),('ferias','ambiguos'),('ferias','dias_nulos_trabalhando_data1')])
def test_adversarial_aggregate_changes_rejected(db,section,field):
    bad=collect(db); bad[section][field]+=1
    with pytest.raises(ValueError): module.validate(bad,company=6,first='2026-11-30',second='2026-12-01')


def test_distribution_and_parameter_adversaries(db):
    db.executescript("INSERT INTO bethadba.foferias_aquisitivos VALUES (6,99,42,12.5),(6,99,42,NULL)")
    valid=collect(db)
    for mutation in ('duplicate','total','nulls','amount','extra'):
        bad=deepcopy(valid); row=bad['distribuicao'][0]
        if mutation=='duplicate': bad['distribuicao'].append(deepcopy(row))
        if mutation=='total': row['quantidade']+=1
        if mutation=='nulls': row['dias_nulos']+=1
        if mutation=='amount': row['dias_gozados']='12.51'
        if mutation=='extra': row['nome']='sintetico'
        with pytest.raises(ValueError): module.validate(bad,company=6,first='2026-11-30',second='2026-12-01')
    for company,first,second in [(7,'2026-11-30','2026-12-01'),(6,'2026-11-29','2026-12-01'),(6,'2026-11-30','2026-12-02')]:
        with pytest.raises(ValueError): module.validate(valid,company=company,first=first,second=second)


def test_missing_identity_and_no_path(db):
    db.executescript("INSERT INTO bethadba.foempregados VALUES (6,NULL,1,'2020-01-01'),(6,15,99,'2020-01-01'); INSERT INTO bethadba.foferias_aquisitivos VALUES (6,15,99,NULL)")
    r=collect(db)
    assert r['populacao']['identidades_ausentes']==1
    assert r['populacao']['caminho_ausente']==1
    assert r['populacao']['vinculos_validos']==0
    assert r['ferias']['ambiguos']==1 and r['ferias']['dias_nulos']==1


def test_contract_rejects_nested_personal_fields_and_nonfinite_decimal(db):
    db.executescript("INSERT INTO bethadba.foempregados VALUES (6,1,1,'2020-01-01'); INSERT INTO bethadba.foafastamentos VALUES (6,1,1,'2020-01-01',NULL); INSERT INTO bethadba.foferias_aquisitivos VALUES (6,1,3,10.25)")
    valid=collect(db)
    for path in ('codigo','distribuicao'):
        bad=deepcopy(valid)
        row=bad['data1']['codigos'][0] if path=='codigo' else bad['distribuicao'][0]
        row['cpf']='sintetico'
        with pytest.raises(ValueError): module.validate(bad,company=6,first='2026-11-30',second='2026-12-01')
    for amount in ('NaN','Infinity','-Infinity','1e10'):
        bad=deepcopy(valid); bad['distribuicao'][0]['dias_gozados']=amount
        with pytest.raises(ValueError): module.validate(bad,company=6,first='2026-11-30',second='2026-12-01')
    bad=deepcopy(valid); bad['data1']['codigos']=[{'codigo':1,'quantidade':0},{'codigo':1,'quantidade':0}]
    with pytest.raises(ValueError): module.validate(bad, company=6, first='2026-11-30', second='2026-12-01')
