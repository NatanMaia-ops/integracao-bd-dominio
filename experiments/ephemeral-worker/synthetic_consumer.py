"""Read and validate a synthetic worker result without changing it."""

import json
import re
import sys
from pathlib import Path


def read_result(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('Resultado excede o limite')
    data = json.loads(raw)
    if (type(data) is not dict or set(data) != {
        'version', 'mode', 'run_id', 'count', 'sum', 'source_sha256'
    } or type(data['version']) is not int or data['version'] != 1
        or data['mode'] != 'synthetic' or type(data['count']) is not int
        or not 0 <= data['count'] <= 1000 or type(data['sum']) is not int
        or type(data['run_id']) is not str
        or re.fullmatch(r'[0-9a-f]{32}', data['run_id']) is None
        or type(data['source_sha256']) is not str
        or re.fullmatch(r'[0-9a-f]{64}', data['source_sha256']) is None):
        raise ValueError('Contrato sintetico invalido')
    return data


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise ValueError('Informe um resultado sintetico')
        read_result(sys.argv[1])
    except (OSError, ValueError, UnicodeError):
        print('CONSUMER=FAIL', file=sys.stderr)
        sys.exit(1)
    print('CONSUMER=PASS')
