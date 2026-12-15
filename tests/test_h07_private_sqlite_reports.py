"""Fluxo de homologação com banco e relatórios exclusivamente sintéticos."""
import json
import os
import sqlite3
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from integracao_bd_dominio import sync
from integracao_bd_dominio.snapshots import import_snapshot
from integracao_bd_dominio.stored_data import StoredSource
from test_functional_consistency import client_for, pdf_text, sign_in, synthetic_snapshot
from test_ntfs_private_snapshot import private_dir
from test_ntfs_private_sqlite import store


def test_private_snapshot_to_panel_and_pdfs(private_dir, tmp_path, monkeypatch, capsys):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    data = synthetic_snapshot()
    # Estados e nomes são fixtures; não atribuem semântica a códigos Domínio.
    data['employees'][1]['situacao_funcional'] = 'desconhecida'
    payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
    publish = Mock(side_effect=AssertionError('publicação proibida'))
    monkeypatch.setattr(sync, '_publish_and_send', publish)
    identifier = store.write_private_snapshot(folder, payload, **options)
    assert store.read_private_snapshot(folder, str(uuid.uuid4()), **options) is None
    loaded = store.read_private_snapshot(folder, identifier, **options)
    assert loaded == data
    # O importador recebe somente um banco descartável diferente do operacional.
    panel_db = tmp_path / 'panel-synthetic.sqlite'
    assert import_snapshot(panel_db, loaded)
    client = client_for(monkeypatch, StoredSource(panel_db))
    sign_in(client)
    assert client.get('/').status_code == 200
    for kind in ('asos', 'vacations'):
        html = client.get(f'/{kind}?company=1')
        pdf = client.get(f'/{kind}.pdf?company=1')
        text = pdf_text(pdf)
        assert html.status_code == 200 and 'Ativo Sintético' in html.text
        assert 'Ativo Sintético' in text
        assert 'Desligado Sintético' not in html.text and 'Desligado Sintético' not in text
        if kind == 'asos':
            assert 'Afastado Sintético' not in text
            assert 'Classificação funcional pendente' in text
        output = os.environ.get('H07_SYNTHETIC_PDF_DIR')
        if output:
            with (Path(output) / f'{kind}-sintetico.pdf').open('xb') as stream:
                stream.write(pdf.content)
    assert 'Ativo Sintético' not in client.get('/asos?company=999').text
    assert 'Ativo Sintético' not in pdf_text(client.get('/asos.pdf?company=999'))
    assert not (tmp_path / 'operacional').exists()
    publish.assert_not_called()
    out = capsys.readouterr()
    assert 'Ativo Sintético' not in out.out + out.err


@pytest.mark.parametrize('change', ['payload', 'identifier'])
def test_private_sqlite_rejects_corruption_and_identifier_divergence(private_dir, tmp_path, change):
    folder, sid = private_dir
    options = {'operator_sid': sid, 'operational_dirs': [tmp_path / 'operacional']}
    data = synthetic_snapshot()
    identifier = store.write_private_snapshot(folder, json.dumps(data).encode(), **options)
    with sqlite3.connect(folder / 'homologacao.sqlite') as connection:
        if change == 'payload':
            connection.execute('UPDATE snapshots SET payload=? WHERE id=?', (b'invalid', identifier))
        else:
            replacement = str(uuid.uuid4())
            connection.execute('UPDATE snapshots SET id=? WHERE id=?', (replacement, identifier))
            identifier = replacement
    with pytest.raises(ValueError):
        store.read_private_snapshot(folder, identifier, **options)
