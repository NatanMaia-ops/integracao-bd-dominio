"""Homologação ponta a ponta do ambiente staging já implantado (Easypanel/Compose).

Não recria containers, redes ou volumes existentes; não reinicializa bancos nem credenciais;
não acessa produção. Reutiliza as fixtures e rotinas sintéticas A1 de a1_common.py.
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

try:
    from scripts.devops.a1_common import (
        HTTPS_SEND_SCRIPT,
        ROOT,
        WEB_VALIDATE_SCRIPT,
        create_tls,
        run_cmd,
    )
except ModuleNotFoundError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from a1_common import (
        HTTPS_SEND_SCRIPT,
        ROOT,
        WEB_VALIDATE_SCRIPT,
        create_tls,
        run_cmd,
    )

DEFAULT_COMPOSE_FILE = ROOT / "deploy" / "staging" / "compose.easypanel.yml"


def build_find_service_args(compose_project: str, service: str) -> list[str]:
    return [
        "ps",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={compose_project}",
        "--filter",
        f"label=com.docker.compose.service={service}",
    ]


def build_importer_compose_args(compose_project: str, compose_file: Path) -> list[str]:
    return [
        "compose",
        "-p",
        compose_project,
        "-f",
        str(compose_file),
        "--profile",
        "importer",
        "run",
        "--rm",
        "--no-deps",
        "importer",
    ]


def build_importer_env(deployed_image: str) -> dict[str, str]:
    env = os.environ.copy()
    env["IBD_IMAGE"] = deployed_image
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Homologação do staging já implantado")
    parser.add_argument(
        "--compose-project",
        default="sped-c170-fixer_ibd-staging",
        help="Nome do projeto Compose implantado no Easypanel",
    )
    parser.add_argument(
        "--compose-file",
        default=str(DEFAULT_COMPOSE_FILE),
        help="Arquivo Compose de staging (default: deploy/staging/compose.easypanel.yml)",
    )
    parser.add_argument(
        "--network",
        default="ibd-staging-proxy",
        help="Rede interna exclusiva de staging",
    )
    parser.add_argument("--sender-id", default="staging-synthetic", help="Sender sintético em machine.json")
    parser.add_argument("--key-id", default="staging-key-01", help="Key ID sintético em machine.json")
    parser.add_argument("--admin-user", default="staging-admin", help="Usuário sintético em identity.sqlite3")
    parser.add_argument(
        "--admin-companies",
        default="1,2,3",
        help="Empresas autorizadas ao --admin-user no staging (devem refletir identity.sqlite3)",
    )
    parser.add_argument("--machine-hex-env", default="IBD_STAGING_MACHINE_HEX")
    parser.add_argument("--web-pass-env", default="IBD_STAGING_WEB_PASS")
    args = parser.parse_args(argv)

    if not args.network.startswith("ibd-staging-"):
        raise RuntimeError("--network deve iniciar com 'ibd-staging-'")

    if not re.fullmatch(r"[0-9]+(,[0-9]+)*", args.admin_companies) or 1 not in {
        int(item) for item in args.admin_companies.split(",")
    }:
        raise RuntimeError("--admin-companies deve ser uma lista de inteiros que inclua a empresa 1")

    machine_hex = os.environ.get(args.machine_hex_env, "")
    web_pass = os.environ.get(args.web_pass_env, "")
    if not machine_hex or not web_pass:
        raise RuntimeError(
            f"Variáveis de ambiente {args.machine_hex_env} e {args.web_pass_env} devem estar definidas na sessão"
        )

    compose_file = Path(args.compose_file)
    if not compose_file.is_absolute():
        compose_file = ROOT / compose_file
    if not compose_file.is_file():
        raise RuntimeError(f"Arquivo Compose não encontrado: {compose_file}")

    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker CLI não encontrado no PATH")

    receiver_cid = run_cmd(
        docker, build_find_service_args(args.compose_project, "https-receiver"), label="find https-receiver", capture=True
    ).strip()
    web_cid = run_cmd(
        docker, build_find_service_args(args.compose_project, "web"), label="find web", capture=True
    ).strip()
    if not receiver_cid or not web_cid:
        raise RuntimeError(
            f"Containers https-receiver/web não encontrados para o projeto '{args.compose_project}'"
        )

    for label_name, cid in (("https-receiver", receiver_cid), ("web", web_cid)):
        health = run_cmd(
            docker, ["inspect", "--format", "{{.State.Health.Status}}", cid], label=f"{label_name} health", capture=True
        ).strip()
        ports = run_cmd(
            docker, ["inspect", "--format", "{{json .NetworkSettings.Ports}}", cid], label=f"{label_name} ports", capture=True
        ).strip()
        if health != "healthy":
            raise RuntimeError(f"{label_name} não está healthy (atual: {health})")
        if ports not in ("{}", "null"):
            raise RuntimeError(f"{label_name} expôs portas publicamente: {ports}")
    print("DEPLOYED_HEALTH_AND_PORTS=PASS", flush=True)

    internal_flag = run_cmd(
        docker, ["network", "inspect", args.network, "--format", "{{.Internal}}"], label="inspect staging network", capture=True
    ).strip()
    if internal_flag != "true":
        raise RuntimeError(f"Rede {args.network} deve ser internal=true (atual: {internal_flag})")
    print("DEPLOYED_NETWORK_ISOLATION=PASS", flush=True)

    image = run_cmd(
        docker, ["inspect", "--format", "{{.Config.Image}}", web_cid], label="inspect web image", capture=True
    ).strip()
    rx_image = run_cmd(
        docker, ["inspect", "--format", "{{.Config.Image}}", receiver_cid], label="inspect receiver image", capture=True
    ).strip()
    if image != rx_image or not image.startswith("ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:"):
        raise RuntimeError(f"Imagem implantada inválida ou divergente: web={image!r}, receiver={rx_image!r}")

    with tempfile.TemporaryDirectory(prefix="ibd-staging-verify-") as tmp:
        tls_dir = Path(tmp) / "tls"
        tls_dir.mkdir()
        create_tls(tls_dir)

        run_cmd(
            docker,
            [
                "run", "--rm", "--pull=never", "--network", args.network,
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
                "-e", "IBD_A1_LOCAL_TLS_RELAY=1",
                "-e", f"IBD_A1_SENDER_ID={args.sender_id}",
                "-e", f"IBD_A1_KEY_ID={args.key_id}",
                "-e", f"IBD_A1_MACHINE_HEX={machine_hex}",
                "--mount", f"type=bind,source={tls_dir.resolve()},target=/tls,readonly",
                image, "python", "-c", HTTPS_SEND_SCRIPT,
            ],
            label="publish synthetic v3 snapshot to deployed receiver",
        )

    importer_res = subprocess.run(
        [docker, *build_importer_compose_args(args.compose_project, compose_file)],
        cwd=ROOT,
        env=build_importer_env(image),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if importer_res.stdout and importer_res.stdout.strip():
        print(importer_res.stdout.rstrip(), flush=True)
    if importer_res.returncode:
        raise RuntimeError(f"run deployed staging importer failed (exit {importer_res.returncode})")
    print("DEPLOYED_IMPORTER_RUN=PASS", flush=True)

    run_cmd(
        docker,
        [
            "run", "--rm", "--pull=never", "--network", f"container:{web_cid}",
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
            "-e", f"IBD_A1_WEB_USER={args.admin_user}",
            "-e", f"IBD_A1_WEB_PASS={web_pass}",
            "-e", f"IBD_A1_WEB_COMPANIES={args.admin_companies}",
            image, "python", "-c", WEB_VALIDATE_SCRIPT,
        ],
        label="validate deployed web login, dashboard, scope and PDFs",
    )

    print("DEPLOYED_STAGING_HOMOLOGATION=PASS", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
