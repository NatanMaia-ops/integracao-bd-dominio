"""Sender exclusivo do laboratório sintético, executado como arquivo para spawn."""
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from uuid import UUID
from integracao_bd_dominio import https_client, sftp_payload

def main():
    snapshot_id = str(UUID(os.environ["IBD_LAB_SNAPSHOT_ID"]))
    c = json.loads(Path("/credential/machine.json").read_text(encoding="utf-8"))
    if c["sender"] != "synthetic" or c["companies"] != [1, 2]:
        raise RuntimeError("NOT_SYNTHETIC_CREDENTIAL")
    data = {
        "snapshot_id": snapshot_id, "version": 3,
        "generated_at": datetime.now(UTC).isoformat(), "fonte_aso": "monitoramento_saude",
        "companies": [{"codi_emp": i, "nome_emp": "Empresa Ficticia " + name}
                      for i, name in ((1, "Um"), (2, "Dois"))],
        "employees": [{"codi_emp": i, "i_empregados": 5, "i_filiais": 1,
                       "nome": "Pessoa Ficticia " + name, "situacao_funcional": "ativo"}
                      for i, name in ((1, "Um"), (2, "Dois"))],
        "vacations": [{"codi_emp": i, "i_empregados": 5, "i_ferias_aquisitivos": 1,
                       "data_inicio": None, "data_fim": None, "limite_para_gozo": None}
                      for i in (1, 2)],
        "certificates": [{"codi_emp": i, "i_empregados": 5, "id_aso_origem": 1,
                          "fonte_aso": "monitoramento_saude", "data": None,
                          "tipo": None, "data_vencimento": None} for i in (1, 2)],
    }
    payload = sftp_payload.from_private_snapshot(data, allow_v3=True)
    result = https_client.send(payload, url="https://i255-proxy:8443/ingest",
        sender_id=c["sender"], key_id=c["key_id"], secret=bytes.fromhex(c["secret_hex"]),
        allow_v3=True, cafile="/tls/cert.pem")
    if result != "published":
        raise RuntimeError("FIRST_PUBLICATION_NOT_CONFIRMED")
    print("SYNTHETIC_HTTPS_PUBLISHED=PASS")

if __name__ == "__main__":
    main()
