"""Variante I19 assistida; distribuída desativada para homologação posterior."""
import argparse
import csv
import getpass
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

ACTIVE = False  # Alteração futura exige autorização e novo manifesto.
HOST = 'RA-SERVIDOR'
SID = 'S-1-5-21-1696520520-2813028581-3652935570-1104'
MODE = 'diagnosticar-divergencia-funcional'
SCOPE = {'mode': MODE, 'empresa': '6', 'primeira': '2026-11-30', 'segunda': '2026-12-01', 'timeout': '120'}
FIELDS = ('server', 'database', 'file_identity', 'uid', 'pwd')


def _identity():
    if os.name != 'nt': raise ValueError('Ambiente inválido')
    whoami = Path(os.environ['SystemRoot']) / 'System32' / 'whoami.exe'
    result = subprocess.run([str(whoami), '/user', '/fo', 'csv', '/nh'], capture_output=True, timeout=10, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    rows = list(csv.reader(io.StringIO(result.stdout.decode('utf-8-sig'))))
    if len(rows) != 1 or len(rows[0]) != 2: raise ValueError('Identidade inválida')
    return socket.gethostname().upper(), rows[0][1]


def _scope(scope, host, sid):
    if type(scope) is not dict or scope != SCOPE or host != HOST or sid != SID:
        raise ValueError('Escopo inválido')


def _load(name, filename):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(filename))
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def _worker():
    try:
        if ACTIVE is not True: raise ValueError('Bloqueado')
        host,sid=_identity()
        if host != HOST or sid != SID: raise ValueError('Identidade inválida')
        raw=sys.stdin.buffer.read(16385)
        if len(raw)>16384: raise ValueError('Entrada inválida')
        def unique_pairs(pairs):
            result={}
            for key,value in pairs:
                if key in result: raise ValueError('Campo duplicado')
                result[key]=value
            return result
        payload=json.loads(raw, object_pairs_hook=unique_pairs)
        if type(payload) is not dict or set(payload)!={'scope','connection'}: raise ValueError('Entrada inválida')
        _scope(payload['scope'],host,sid)
        connection=payload['connection']
        if type(connection) is not dict or set(connection)!=set(FIELDS) or any(type(v) is not str or not v for v in connection.values()): raise ValueError('Entrada inválida')
        import pyodbc
        supervisor=_load('assisted_supervisor','supervise_sqlanywhere17_metadata.py')
        verifier=_load('assisted_verifier','verify_sqlanywhere17_metadata.py')
        result=supervisor._run_functional_divergence(verifier,pyodbc.connect,connection,company=6,first=SCOPE['primeira'],second=SCOPE['segunda'])
        sys.stdout.buffer.write(supervisor._serialize_functional_divergence(result,company=6,first=SCOPE['primeira'],second=SCOPE['segunda']))
        return 0
    except Exception:
        sys.stdout.buffer.write(b'{"status":"INCONCLUSIVO","motivo":"falha_supervisionada"}\r\n')
        return 2


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--execucao-autorizada',action='store_true')
    parser.add_argument('--modo',default=MODE); parser.add_argument('--empresa',default='6')
    parser.add_argument('--data-base',default=SCOPE['primeira']); parser.add_argument('--segunda-data-base',default=SCOPE['segunda'])
    parser.add_argument('--timeout',default='120')
    args=parser.parse_args(argv)
    try:
        if ACTIVE is not True or not args.execucao_autorizada: raise ValueError('Bloqueado')
        _scope({'mode':args.modo,'empresa':args.empresa,'primeira':args.data_base,'segunda':args.segunda_data_base,'timeout':args.timeout},*_identity())
        supervisor=_load('assisted_supervisor','supervise_sqlanywhere17_metadata.py')
        if not supervisor._hidden_console_ready(): raise ValueError('Console inválido')
        connection={name:getpass.getpass(f'Informe {name} (entrada oculta): ') for name in FIELDS}
        payload=json.dumps({'scope':SCOPE,'connection':connection},ensure_ascii=True).encode('ascii')
        outcome=supervisor.supervise([sys.executable,'-I','-B',str(Path(__file__).resolve()),'--worker'],payload,120)
        if outcome.get('motivo')!='concluido' or outcome.get('exit_code')!=0: raise ValueError('Falha supervisionada')
        report=supervisor._decode_functional_divergence(outcome['output'],company=6,first=SCOPE['primeira'],second=SCOPE['segunda'])
        sys.stdout.buffer.write(supervisor._serialize_functional_divergence(report,company=6,first=SCOPE['primeira'],second=SCOPE['segunda']))
        return 0
    except Exception:
        print('INCONCLUSIVO: modo_bloqueado_ou_falha.')
        return 2


if __name__ == '__main__':
    sys.exit(_worker() if sys.argv[1:] == ['--worker'] else main())
