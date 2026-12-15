"""Preparação experimental; requer autorização independente para executar.

Somente endpoint sintético localhost. Não modifica o sender operacional.
"""
import argparse
import base64
import hashlib
import os
from pathlib import Path
import re
import subprocess
import uuid

from experimental_e0143_windows_custody import protect_pair


def fingerprint_known_hosts(data):
    lines = data.decode("ascii").splitlines()
    if len(lines) != 1:
        raise ValueError("known_hosts deve conter exatamente uma chave")
    parts = lines[0].split()
    if len(parts) != 3 or parts[:2] != ["[127.0.0.1]:2223", "ssh-ed25519"]:
        raise ValueError("known_hosts incompatível com o laboratório")
    blob = base64.b64decode(parts[2], validate=True)
    if not blob:
        raise ValueError("chave de servidor vazia")
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def sftp_quote(path):
    text = str(path).replace("\\", "/")
    if any(c in text for c in ('"', "\n", "\r", "\x00")):
        raise ValueError("caminho incompatível com lote SFTP")
    return '"' + text + '"'


def mutations_denied(paths, alternate):
    # Testing a failed lock must never modify caller-supplied files.
    raise RuntimeError("NO_GO: ensaio de mutação descartável ainda não implementado")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--known-hosts", type=Path, required=True)
    parser.add_argument("--host-fingerprint", required=True,
                        help="fingerprint aprovada independentemente")
    parser.add_argument("--evidence-parent", type=Path, required=True)
    parser.add_argument("--allow-synthetic-transfer", action="store_true")
    args = parser.parse_args()
    # Until known_hosts is held stable and the entire process tree is contained,
    # do not access input files, create evidence or start the OpenSSH client.
    raise RuntimeError("NO_GO: custódia de known_hosts e árvore de processos não comprovadas")
    if os.name != "nt" or not args.allow_synthetic_transfer:
        parser.error("Windows e autorização explícita para transferência sintética são obrigatórios")
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", args.host_fingerprint):
        parser.error("fingerprint inválida")
    if fingerprint_known_hosts(args.known_hosts.read_bytes()) != args.host_fingerprint:
        parser.error("fingerprint da host key divergente")
    for path in (args.snapshot, args.manifest, args.key, args.known_hosts, args.evidence_parent):
        if not path.is_absolute():
            parser.error("todos os caminhos devem ser absolutos")

    # Os valores são obtidos antes da aquisição, exclusivamente para este ensaio
    # sintético; não constituem procedência confiável para o sender operacional.
    content, raw = args.snapshot.read_bytes(), args.manifest.read_bytes()
    run = uuid.uuid4().hex
    evidence = args.evidence_parent / ("e01443-" + run)
    evidence.mkdir()  # falha se já existir; não há limpeza automática
    alternate = evidence / "mutation-probe"
    alternate.write_bytes(b"synthetic mutation probe")
    received = [evidence / name for name in ("snapshot.received", "manifest-1.received", "manifest-2.received")]
    remote = "/inbox/e01443-" + run
    commands = [f"mkdir {remote}", f"put {sftp_quote(args.snapshot)} {remote}/snapshot",
                f"put {sftp_quote(args.manifest)} {remote}/manifest-1",
                f"put {sftp_quote(args.manifest)} {remote}/manifest-2",
                f"get {remote}/snapshot {sftp_quote(received[0])}",
                f"get {remote}/manifest-1 {sftp_quote(received[1])}",
                f"get {remote}/manifest-2 {sftp_quote(received[2])}", "bye"]
    sftp = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "sftp.exe"
    argv = [str(sftp), "-F", "NUL", "-b", "-", "-P", "2223", "-i", str(args.key),
            "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(args.known_hosts),
            "-o", "GlobalKnownHostsFile=NUL", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "ProxyCommand=none", "-o", "ProxyJump=none", "-o", "ConnectTimeout=10",
            "ibd-sftp-lab@127.0.0.1"]
    try:
        with protect_pair(args.snapshot, args.manifest, expected_snapshot=content, expected_manifest=raw):
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                if process.poll() is not None:
                    raise RuntimeError("cliente SFTP terminou antes das verificações")
                mutations_denied((args.snapshot, args.manifest), alternate)
                if process.poll() is not None:
                    raise RuntimeError("cliente SFTP terminou durante as verificações")
                output, errors = process.communicate(("\n".join(commands) + "\n").encode(), timeout=60)
                if process.returncode != 0:
                    raise RuntimeError("cliente SFTP retornou erro")
                for path, expected in zip(received, (content, raw, raw)):
                    if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(expected).digest():
                        raise RuntimeError("bytes recebidos divergentes")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        with (evidence / "result.txt").open("x", encoding="ascii") as result:
            result.write("PASS\nsnapshot_sha256=" + hashlib.sha256(content).hexdigest() +
                         "\nmanifest_sha256=" + hashlib.sha256(raw).hexdigest() + "\n")
        print("PASS; evidências:", evidence)
    except BaseException:
        # Não sobrescreve qualquer resultado e não publica detalhes sensíveis.
        with (evidence / "result.txt").open("x", encoding="ascii") as result:
            result.write("FAIL_OR_INCONCLUSIVE\n")
        print("FAIL ou INCONCLUSIVE; evidências:", evidence)
        raise


if __name__ == "__main__":
    main()
