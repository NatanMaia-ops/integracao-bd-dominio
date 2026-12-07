"""Inspeção e retenção conservadora do estado de ingestão."""
import argparse
import json
import os
import stat
from pathlib import Path

from integracao_bd_dominio.ingestion_state import IngestionState


def main(argv=None):
    parser = argparse.ArgumentParser(description='Inspeciona nonces; somente --execute remove nonces vencidos')
    parser.add_argument('--database', required=True)
    parser.add_argument('--retention-seconds', type=int, default=86400)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        path = Path(args.database)
        if os.name != 'posix' or os.getuid() == 0 or not path.is_absolute() or path.is_symlink() or path.parent.is_symlink():
            raise ValueError('Estado inválido')
        info, parent = path.stat(), path.parent.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or parent.st_uid != os.getuid() or parent.st_mode & 0o077):
            raise ValueError('Estado inválido')
        result = IngestionState(path).maintain_nonces(dry_run=not args.execute, retention_seconds=args.retention_seconds)
    except Exception:
        raise SystemExit('Manutenção não concluída; estado preservado.') from None
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
