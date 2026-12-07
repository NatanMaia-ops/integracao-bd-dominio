"""Persistência v3 sintética, sem conexão externa."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

from integracao_bd_dominio.snapshots import import_snapshot, load_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from test_snapshot_v3_contract import v3 as fixture_v3
from test_ntfs_private_snapshot import private_dir
from test_ntfs_private_sqlite import store
from test_extraction_scope import db


@pytest.fixture
def data():
    value=fixture_v3.__wrapped__()
    value['snapshot_id']=str(uuid4())
    value['generated_at']=(datetime.now(UTC)-timedelta(seconds=10)).isoformat()
    return value


def change(data, source=None, empty=False):
    value=deepcopy(data); value['snapshot_id']=str(uuid4()); value['generated_at']=datetime.now(UTC).isoformat()
    if source is not None:
        value['fonte_aso']=source
        for row in value['certificates']: row['fonte_aso']=source
    if empty: value['certificates']=[]
    return value


def test_v3_requires_opt_in_and_roundtrip(data, tmp_path):
    db=tmp_path/'synthetic.sqlite'
    with pytest.raises(ValueError): import_snapshot(db,data)
    assert import_snapshot(db,data,allow_v3=True)
    with pytest.raises(ValueError): load_snapshot(db)
    loaded=load_snapshot(db,allow_v3=True)
    assert loaded['fonte_aso']==data['fonte_aso']
    assert loaded['certificates']==data['certificates']
    rows=StoredSource(db,allow_v3=True).certificates()
    assert rows[0]['id'][2:]==(data['fonte_aso'],data['certificates'][0]['id_aso_origem'])


@pytest.mark.parametrize('previous_empty,incoming_empty',[(False,False),(True,False),(False,True),(True,True)])
@pytest.mark.parametrize('initial', ['monitoramento_saude','atestados_ocupacionais'])
def test_source_switch_is_rejected_even_without_certificates(data,tmp_path,previous_empty,incoming_empty,initial):
    db=tmp_path/'synthetic.sqlite'
    data['fonte_aso']=initial
    for row in data['certificates']: row['fonte_aso']=initial
    if previous_empty: data['certificates']=[]
    import_snapshot(db,data,allow_v3=True)
    before=load_snapshot(db,allow_v3=True)
    other=change(data,'atestados_ocupacionais' if initial=='monitoramento_saude' else 'monitoramento_saude',incoming_empty)
    with pytest.raises(ValueError): import_snapshot(db,other,allow_v3=True)
    assert load_snapshot(db,allow_v3=True)==before


@pytest.mark.parametrize('version', [1, 2])
def test_same_source_update_and_legacy_version_barrier(data,tmp_path,version):
    db=tmp_path/'synthetic.sqlite';import_snapshot(db,data,allow_v3=True)
    updated=change(data); assert import_snapshot(db,updated,allow_v3=True)
    assert load_snapshot(db,allow_v3=True)['snapshot_id']==updated['snapshot_id']
    from test_f2_branch_projection import snapshot
    legacy = snapshot(); legacy['version'] = version
    with pytest.raises(ValueError): import_snapshot(db,legacy,allow_v3=True)


@pytest.mark.parametrize('version', [1,2])
def test_legacy_storage_rejects_v3_and_preserves_data(data,tmp_path,version):
    from test_f2_branch_projection import snapshot
    db=tmp_path/'legacy.sqlite';legacy=snapshot();legacy['version']=version
    import_snapshot(db,legacy);before=load_snapshot(db)
    with pytest.raises(ValueError): import_snapshot(db,data,allow_v3=True)
    assert load_snapshot(db)==before


def test_serialized_keys_and_explicit_pinned_access(data,tmp_path):
    db=tmp_path/'synthetic.sqlite';import_snapshot(db,data,allow_v3=True)
    with sqlite3.connect(db) as connection:
        keys=[json.loads(row[0]) for row in connection.execute("SELECT key FROM snapshot_rows WHERE kind='certificates'")]
    assert all(len(key)==4 and key[2]==data['fonte_aso'] for key in keys)
    with pytest.raises(ValueError): StoredSource(None,snapshot=data,pinned=True).certificates()
    assert StoredSource(None,snapshot=data,pinned=True,allow_v3=True).certificates()[0]['fonte_aso']==data['fonte_aso']


def test_metadata_tampering_fails_closed(data,tmp_path):
    db=tmp_path/'synthetic.sqlite';import_snapshot(db,data,allow_v3=True)
    with sqlite3.connect(db) as connection:
        connection.execute("DELETE FROM snapshot_rows WHERE kind='__snapshot_envelope_v3__'")
    with pytest.raises(ValueError): load_snapshot(db,allow_v3=True)
    with pytest.raises(ValueError): import_snapshot(db,change(data),allow_v3=True)


def test_invalid_serialized_identity_is_rejected(data, tmp_path):
    db = tmp_path / 'synthetic.sqlite'; import_snapshot(db, data, allow_v3=True)
    with sqlite3.connect(db) as connection:
        key = connection.execute("SELECT key FROM snapshot_rows WHERE kind='certificates'").fetchone()[0]
        parts = json.loads(key)
        parts[0] = True  # Boolean is not a valid integer identity component.
        connection.execute("UPDATE snapshot_rows SET key=? WHERE kind='certificates' AND key=?", (json.dumps(parts), key))
    with pytest.raises(ValueError): load_snapshot(db, allow_v3=True)
    with pytest.raises(ValueError): import_snapshot(db, change(data), allow_v3=True)


@pytest.mark.parametrize('source',['atestados_ocupacionais','monitoramento_saude'])
def test_private_independent_snapshots_and_v3_optin(data,private_dir,tmp_path,source):
    folder,sid=private_dir; options={'operator_sid':sid,'operational_dirs':[tmp_path/'operacional']}
    data['fonte_aso']=source
    for row in data['certificates']: row['fonte_aso']=source
    payload=json.dumps(data).encode()
    with pytest.raises(ValueError): store.write_private_snapshot(folder,payload,**options)
    identifier=store.write_private_snapshot(folder,payload,allow_v3=True,**options)
    with pytest.raises(ValueError): store.read_private_snapshot(folder,identifier,**options)
    assert store.read_private_snapshot(folder,identifier,allow_v3=True,**options)==data
    other=change(data,'atestados_ocupacionais' if source=='monitoramento_saude' else 'monitoramento_saude')
    other_id=store.write_private_snapshot(folder,json.dumps(other).encode(),allow_v3=True,**options)
    assert store.read_private_snapshot(folder,other_id,allow_v3=True,**options)==other
    assert store.read_private_snapshot(folder,identifier,allow_v3=True,**options)==data


def test_rollback_preserves_v3_after_intermediate_failure(data,tmp_path,monkeypatch):
    from integracao_bd_dominio import snapshots
    db=tmp_path/'synthetic.sqlite';import_snapshot(db,data,allow_v3=True); before=load_snapshot(db,allow_v3=True)
    def fail(*_args, **_kwargs): raise OSError('synthetic')
    monkeypatch.setattr(snapshots,'apply_sqlite_permissions',fail)
    with pytest.raises(OSError): import_snapshot(db,change(data),allow_v3=True)
    assert load_snapshot(db,allow_v3=True)==before


def test_competing_sources_cannot_both_commit(data,tmp_path):
    db=tmp_path/'concurrent.sqlite'; barrier=Barrier(2)
    first=deepcopy(data); second=change(data,'atestados_ocupacionais')
    def write(item):
        barrier.wait()
        try: import_snapshot(db,item,allow_v3=True); return 'committed'
        except ValueError: return 'rejected'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(write,[first,second]))
    assert sorted(results)==['committed','rejected']
    assert load_snapshot(db,allow_v3=True)['fonte_aso'] in ('monitoramento_saude','atestados_ocupacionais')


def test_source_b_producer_private_import_panel_pdf(db,private_dir,tmp_path,monkeypatch,capsys):
    from integracao_bd_dominio.extractor import extract_snapshot
    from test_functional_consistency import client_for,pdf_text,sign_in
    from datetime import date
    db.execute('CREATE TABLE bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR (codi_emp INTEGER,i_empregados INTEGER,sequencial INTEGER,data_aso TEXT,tipo_aso INTEGER,vencimento_aso TEXT)')
    db.execute('UPDATE bethadba.foafastamentos SET i_afastamentos=1 WHERE codi_emp=1')
    for employee in range(11,15):
        db.execute("INSERT INTO bethadba.foempregados VALUES (1,7,?,'Sintetico ' || ?,'M','2025-01-01')",(employee,employee))
        db.execute("INSERT INTO bethadba.foafastamentos VALUES (1,?,1,'2025-01-01',NULL)",(employee,))
    for employee in range(10,15):
        db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,?,1,'2026-01-01',1,NULL)",(employee,))
        if employee<14: db.execute("INSERT INTO bethadba.FOMONITORAMENTO_SAUDE_TRABALHADOR VALUES (1,?,2,'2026-01-01',2,'2026-12-01')",(employee,))
    data=extract_snapshot(db,approved_companies=(1,),snapshot_version=3,fonte_aso='monitoramento_saude',reference_date=date(2026,11,30))
    assert len(data['employees'])==5 and len(data['certificates'])==9
    folder,sid=private_dir; options={'operator_sid':sid,'operational_dirs':[tmp_path/'operacional']}
    ident=store.write_private_snapshot(folder,json.dumps(data).encode(),allow_v3=True,**options)
    loaded=store.read_private_snapshot(folder,ident,allow_v3=True,**options)
    assert loaded==data
    panel_db=tmp_path/'synthetic-panel.sqlite'; assert import_snapshot(panel_db,loaded,allow_v3=True)
    source=StoredSource(panel_db,allow_v3=True)
    assert len(source.certificates())==9 and all(row['fonte_aso']=='monitoramento_saude' for row in source.certificates())
    client=client_for(monkeypatch,source);sign_in(client)
    html=client.get('/asos?company=1');pdf=client.get('/asos.pdf?company=1')
    assert html.status_code==pdf.status_code==200
    for employee in range(11,15):
        assert f'Sintetico {employee}' in html.text and f'Sintetico {employee}' in pdf_text(pdf)
    assert 'Sintetico 11' not in client.get('/asos?company=2').text
    client.close(); captured=capsys.readouterr();assert 'Sintetico 11' not in captured.out+captured.err
