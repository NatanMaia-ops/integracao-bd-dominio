"""Demonstração local sintética; nunca conecta a fontes externas."""
import os
import getpass
import socket
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from integracao_bd_dominio.snapshots import import_snapshot


def main():
    password = getpass.getpass('Defina a senha exclusiva da demonstração: ')
    confirmation = getpass.getpass('Confirme a senha: ')
    if not password or password != confirmation:
        raise ValueError('Senha vazia ou confirmação divergente')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 8765))
    directory = Path(tempfile.mkdtemp(prefix='ibd-i24-demo-'))
    database = directory / 'demo.sqlite3'
    today = date.today()
    people = [
        (1, 11, 'Fictício Ativo Vencido', 'ativo', -1),
        (1, 12, 'Fictício Afastado Próximo', 'afastado', 10),
        (1, 13, 'Fictício Ativo Válido', 'ativo', 180),
        (1, 14, 'Fictício Sem Vencimento', 'ativo', None),
        (1, 15, 'Fictício Desligado', 'desligado', -3),
        (2, 21, 'Fictícia Segunda Empresa', 'ativo', -2),
        (2, 22, 'Fictício Afastado Beta', 'afastado', 15),
    ]
    snapshot = {
        'snapshot_id': str(uuid4()), 'version': 3,
        'generated_at': datetime.now(UTC).isoformat(), 'fonte_aso': 'monitoramento_saude',
        'companies': [{'codi_emp': 1, 'nome_emp': 'Empresa Fictícia Alfa'},
                      {'codi_emp': 2, 'nome_emp': 'Empresa Fictícia Beta'}],
        'employees': [{'codi_emp': c, 'i_empregados': i, 'i_filiais': 1,
                       'nome': name, 'situacao_funcional': status}
                      for c, i, name, status, _ in people],
        'vacations': [{'codi_emp': c, 'i_empregados': i, 'i_ferias_aquisitivos': 1,
                       'data_inicio': (today - timedelta(days=365)).isoformat(),
                       'data_fim': (today - timedelta(days=1)).isoformat(),
                       'limite_para_gozo': (today + timedelta(days=20 if i % 2 else 90)).isoformat(),
                       'situacao': 'FICTICIO', 'dias_direito': 30, 'dias_gozados': 5, 'dias_abono': 0}
                      for c, i, _, _, _ in people],
        'certificates': [{'codi_emp': c, 'i_empregados': i, 'id_aso_origem': 1,
                          'fonte_aso': 'monitoramento_saude', 'data': (today - timedelta(days=365)).isoformat(),
                          'tipo': 2, 'data_vencimento': None if expiry is None else (today + timedelta(days=expiry)).isoformat()}
                         for c, i, _, _, expiry in people],
    }
    import_snapshot(database, snapshot, allow_v3=True)
    os.environ.update({
        'IBD_WEB_ENV': 'development', 'IBD_WEB_DATA_MODE': 'persistent',
        'IBD_SQLITE_PATH': str(database), 'IBD_ALLOW_SNAPSHOT_V3': 'yes',
        'IBD_WEB_USER': 'demo_i24', 'IBD_WEB_PASSWORD': password,
        'IBD_WEB_AUTH_MODE': 'legacy',
        'IBD_WEB_COMPANY_AUTHORIZATION': '{"demo_i24":[1,2]}',
        'IBD_WEB_SESSION_SECRET': uuid4().hex + uuid4().hex,
    })
    import uvicorn
    from integracao_bd_dominio.web import create_app
    print(f'I24_DATABASE={database}', flush=True)
    app = create_app()

    @app.middleware('http')
    async def restrict_demo_to_local_assets(request, call_next):
        response = await call_next(request)
        response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self' 'unsafe-inline'"
        return response

    uvicorn.run(app, host='127.0.0.1', port=8765, access_log=False)


if __name__ == '__main__':
    main()
