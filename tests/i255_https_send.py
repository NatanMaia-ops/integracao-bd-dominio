"""Envia dados sintéticos pelo proxy HTTPS da rede interna do laboratório."""
from datetime import UTC, datetime
import os
from integracao_bd_dominio import https_client, sftp_payload

def main():
    value = {
        'snapshot_id': os.environ.get('IBD_LAB_SNAPSHOT_ID', 'e6968de0-1904-4887-b4de-2d25f555d307'), 'version': 3,
        'generated_at': datetime.now(UTC).isoformat(), 'fonte_aso': 'monitoramento_saude',
        'companies': [{'codi_emp': 1, 'nome_emp': 'Empresa Ficticia Um'}, {'codi_emp': 2, 'nome_emp': 'Empresa Ficticia Dois'}],
        'employees': [{'codi_emp': 1, 'i_empregados': 5, 'i_filiais': 1, 'nome': 'Pessoa Ficticia Um', 'situacao_funcional': 'ativo'},
                      {'codi_emp': 2, 'i_empregados': 5, 'i_filiais': 1, 'nome': 'Pessoa Ficticia Dois', 'situacao_funcional': 'ativo'}],
        'vacations': [{'codi_emp': 1, 'i_empregados': 5, 'i_ferias_aquisitivos': 1, 'data_inicio': None, 'data_fim': None, 'limite_para_gozo': None}],
        'certificates': [{'codi_emp': company, 'i_empregados': 5, 'id_aso_origem': 1, 'fonte_aso': 'monitoramento_saude',
                          'data': None, 'tipo': None, 'data_vencimento': None} for company in (1, 2)],
    }
    payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
    result = https_client.send(payload, url='https://i255-proxy:8443/ingest', sender_id='synthetic',
                               key_id='key', secret=b'x'*32, allow_v3=True, cafile='/tls/cert.pem')
    assert result == 'published'
    print('SYNTHETIC_HTTPS_PUBLISHED=PASS')


if __name__ == "__main__":
    main()
