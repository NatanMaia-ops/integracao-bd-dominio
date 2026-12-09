"""Inicialização idempotente A1 dos volumes exclusivos de staging (Easypanel/Compose).

- Cria apenas volumes ausentes, aplicando labels compatíveis com Docker Compose / Easypanel.
- Preserva volumes, credenciais (machine.json) e bancos SQLite existentes em reexecuções.
- Inicializa state.sqlite3, incidents, identity.sqlite3 e painel.sqlite3.
- Valida todas as permissões POSIX A1 e integridade SQLite ao final.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

try:
    from scripts.devops.a1_common import (
        APP_INIT_SCRIPT,
        AUX_INIT_SCRIPT,
        COMPOSE_VOLUME_MAP,
        PRE_DEPLOY_VERIFY_SCRIPT,
        RECEIVER_INIT_SCRIPT,
        run_cmd,
    )
except ModuleNotFoundError:  # pragma: no cover - execução direta via caminho do arquivo
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from a1_common import (
        APP_INIT_SCRIPT,
        AUX_INIT_SCRIPT,
        COMPOSE_VOLUME_MAP,
        PRE_DEPLOY_VERIFY_SCRIPT,
        RECEIVER_INIT_SCRIPT,
        run_cmd,
    )

DEFAULT_IMAGE = (
    "ghcr.io/natanmaia-ops/integracao-bd-dominio"
    "@sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636"
)


def build_volume_create_args(
    volume_name: str,
    *,
    compose_project: str,
    compose_volume_key: str,
) -> list[str]:
    """Monta argumentos de criação de volume com labels compatíveis com Compose/Easypanel."""
    return [
        "volume",
        "create",
        "--label",
        f"com.docker.compose.project={compose_project}",
        "--label",
        f"com.docker.compose.volume={compose_volume_key}",
        "--label",
        "com.docker.compose.version=2.37.0",
        volume_name,
    ]


def ensure_volumes(
    docker: str,
    *,
    volume_prefix: str,
    compose_project: str,
) -> dict[str, str]:
    volumes: dict[str, str] = {}
    for logical_name, suffix in COMPOSE_VOLUME_MAP.items():
        vol_name = f"{volume_prefix}{suffix}"
        volumes[logical_name] = vol_name
        probe = subprocess.run(
            [docker, "volume", "inspect", vol_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if probe.returncode != 0:
            run_cmd(
                docker,
                build_volume_create_args(
                    vol_name,
                    compose_project=compose_project,
                    compose_volume_key=logical_name,
                ),
                label=f"create volume {vol_name}",
                capture=True,
            )
            print(f"VOLUME_{logical_name}=created ({vol_name})", flush=True)
        else:
            print(f"VOLUME_{logical_name}=preserved ({vol_name})", flush=True)
    return volumes


def verify_a1_state(docker: str, *, image: str, volumes: dict[str, str]) -> None:
    run_cmd(
        docker,
        [
            "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
            "-v", f"{volumes['inbox']}:/inbox:ro",
            "-v", f"{volumes['ingestion']}:/ingestion:ro",
            "-v", f"{volumes['receipts']}:/receipts:ro",
            "-v", f"{volumes['machine-secret']}:/machine:ro",
            "-v", f"{volumes['receiver']}:/receiver:ro",
            "-v", f"{volumes['panel']}:/panel:ro",
            "-v", f"{volumes['identity']}:/identity:ro",
            "-v", f"{volumes['custody']}:/custody:ro",
            image, "python", "-c", PRE_DEPLOY_VERIFY_SCRIPT,
        ],
        label="verify A1 permissions and SQLite integrity",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inicialização idempotente A1 para staging (Easypanel/Compose)")
    parser.add_argument("--image", default=DEFAULT_IMAGE, help="Referência imutável por digest da imagem GHCR")
    parser.add_argument(
        "--compose-project",
        default="sped-c170-fixer_ibd-staging",
        help="Nome do projeto Compose usado no Easypanel (para labels dos volumes)",
    )
    parser.add_argument("--volume-prefix", default="ibd-staging-", help="Prefixo exclusivo dos volumes de staging")
    parser.add_argument("--admin-user", default="staging-admin", help="Usuário administrativo sintético inicial")
    parser.add_argument(
        "--admin-password-env",
        default="IBD_STAGING_WEB_PASS",
        help="Nome da variável de ambiente contendo a senha sintética inicial (opcional)",
    )
    parser.add_argument(
        "--machine-hex-env",
        default="IBD_STAGING_MACHINE_HEX",
        help="Nome da variável de ambiente contendo secret_hex sintético (opcional)",
    )
    parser.add_argument("--verify-only", action="store_true", help="Apenas validar volumes e estados sem modificar")
    args = parser.parse_args(argv)

    if not args.volume_prefix.startswith("ibd-staging-"):
        raise RuntimeError("--volume-prefix deve iniciar com 'ibd-staging-'")

    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker CLI não encontrado no PATH")

    run_cmd(docker, ["image", "inspect", args.image], label="inspect local GHCR image", capture=True)

    volumes = {k: f"{args.volume_prefix}{v}" for k, v in COMPOSE_VOLUME_MAP.items()}

    if args.verify_only:
        verify_a1_state(docker, image=args.image, volumes=volumes)
        print("STAGING_A1_VERIFY=PASS", flush=True)
        return 0

    volumes = ensure_volumes(
        docker,
        volume_prefix=args.volume_prefix,
        compose_project=args.compose_project,
    )

    machine_hex = os.environ.get(args.machine_hex_env) or secrets.token_hex(32)
    web_pass = os.environ.get(args.admin_password_env) or secrets.token_urlsafe(18)

    run_cmd(
        docker,
        [
            "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
            "-e", f"IBD_A1_MACHINE_HEX={machine_hex}",
            "-e", "IBD_A1_SENDER_ID=staging-synthetic",
            "-e", "IBD_A1_KEY_ID=staging-key-01",
            "-v", f"{volumes['inbox']}:/inbox",
            "-v", f"{volumes['ingestion']}:/ingestion",
            "-v", f"{volumes['receipts']}:/receipts",
            "-v", f"{volumes['machine-secret']}:/machine",
            args.image, "python", "-c", RECEIVER_INIT_SCRIPT,
        ],
        label="init staging receiver volumes (idempotent)",
    )

    run_cmd(
        docker,
        [
            "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
            "-e", f"IBD_A1_WEB_USER={args.admin_user}",
            "-e", f"IBD_A1_WEB_PASS={web_pass}",
            "-v", f"{volumes['receiver']}:/receiver",
            "-v", f"{volumes['panel']}:/panel",
            "-v", f"{volumes['identity']}:/identity",
            args.image, "python", "-c", APP_INIT_SCRIPT,
        ],
        label="init staging app volumes (idempotent)",
    )

    run_cmd(
        docker,
        [
            "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
            "-v", f"{volumes['custody']}:/custody",
            "-v", f"{volumes['backups']}:/backups",
            "-v", f"{volumes['identity-backups']}:/identity-backups",
            args.image, "python", "-c", AUX_INIT_SCRIPT,
        ],
        label="init staging custody and backup volumes",
    )

    verify_a1_state(docker, image=args.image, volumes=volumes)
    print("STAGING_A1_INIT=PASS", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
