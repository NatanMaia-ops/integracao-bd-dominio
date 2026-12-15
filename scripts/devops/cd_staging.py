"""Utilitários de Continuous Delivery e rollback para staging (DEVOPS-05)."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COMPOSE = ROOT / "deploy" / "staging" / "compose.easypanel.yml"
DEFAULT_STABLE = ROOT / "deploy" / "staging" / "last-stable.json"
IMAGE_REPO = "ghcr.io/natanmaia-ops/integracao-bd-dominio"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
COMPOSE_DIGEST_RE = re.compile(
    r"ghcr\.io/natanmaia-ops/integracao-bd-dominio@sha256:[0-9a-f]{64}"
)


def validate_digest(digest: str) -> str:
    if not DIGEST_RE.fullmatch(digest):
        raise ValueError(f"Digest OCI inválido: {digest!r}")
    return digest


def update_compose_digest(compose_path: Path, digest: str) -> bool:
    """Atualiza todas as referências de imagem no Compose para o digest informado.

    Retorna True se houve alteração no arquivo, False se já estava no digest alvo.
    """
    validate_digest(digest)
    content = compose_path.read_text(encoding="utf-8")
    target_ref = f"{IMAGE_REPO}@{digest}"
    matches = COMPOSE_DIGEST_RE.findall(content)
    if not matches:
        raise ValueError(f"Nenhuma referência {IMAGE_REPO}@sha256:... encontrada em {compose_path}")
    if all(m == target_ref for m in matches):
        return False
    updated = COMPOSE_DIGEST_RE.sub(target_ref, content)
    compose_path.write_text(updated, encoding="utf-8")
    return True


def read_last_stable(stable_path: Path) -> dict:
    data = json.loads(stable_path.read_text(encoding="utf-8"))
    validate_digest(data["digest"])
    return data


def record_last_stable(stable_path: Path, *, digest: str, commit_sha: str) -> None:
    validate_digest(digest)
    payload = {
        "image_repo": IMAGE_REPO,
        "digest": digest,
        "commit_sha": commit_sha,
        "schema_compatibility": {
            "ingestion_user_version": 3,
        },
        "verified_at": datetime.now(UTC).isoformat(),
    }
    stable_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gerenciamento de digest e rollback de staging")
    sub = parser.add_subparsers(dest="command", required=True)

    p_update = sub.add_parser("update-digest", help="Atualiza o digest OCI em compose.easypanel.yml")
    p_update.add_argument("--digest", required=True)
    p_update.add_argument("--compose-file", default=str(DEFAULT_COMPOSE))

    p_record = sub.add_parser("record-stable", help="Registra última versão estável homologada")
    p_record.add_argument("--digest", required=True)
    p_record.add_argument("--commit-sha", required=True)
    p_record.add_argument("--stable-file", default=str(DEFAULT_STABLE))

    p_read = sub.add_parser("read-stable", help="Lê o digest da última versão estável")
    p_read.add_argument("--stable-file", default=str(DEFAULT_STABLE))

    args = parser.parse_args(argv)

    if args.command == "update-digest":
        changed = update_compose_digest(Path(args.compose_file), args.digest)
        print(f"COMPOSE_DIGEST_UPDATED={'true' if changed else 'false'}")
        return 0

    if args.command == "record-stable":
        record_last_stable(
            Path(args.stable_file),
            digest=args.digest,
            commit_sha=args.commit_sha,
        )
        print(f"LAST_STABLE_RECORDED={args.digest}")
        return 0

    if args.command == "read-stable":
        data = read_last_stable(Path(args.stable_file))
        print(data["digest"])
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
