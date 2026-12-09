"""Smoke test operacional A1 via Compose com dados exclusivamente sintéticos.

Valida compatibilidade da imagem com deploy/i25/compose.json e deploy/staging/compose.easypanel.yml,
identidades A1 (10001/10002/10003), https-receiver, importer (network_mode=none),
web (persistent mode, login, escopo e 2 PDFs) e entrypoints de manutenção,
sem expor portas e sem depender de imagens externas.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

try:
    from scripts.devops.a1_common import (
        APP_INIT_SCRIPT,
        AUX_INIT_SCRIPT,
        COMPONENTS,
        HTTPS_SEND_SCRIPT,
        PRE_DEPLOY_VERIFY_SCRIPT,
        RECEIVER_INIT_SCRIPT,
        WEB_VALIDATE_SCRIPT,
        create_tls,
        run_cmd,
    )
except ModuleNotFoundError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from a1_common import (
        APP_INIT_SCRIPT,
        AUX_INIT_SCRIPT,
        COMPONENTS,
        HTTPS_SEND_SCRIPT,
        PRE_DEPLOY_VERIFY_SCRIPT,
        RECEIVER_INIT_SCRIPT,
        WEB_VALIDATE_SCRIPT,
        create_tls,
        run_cmd,
    )

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "deploy" / "i25" / "compose.json"

TLS_PROXY_SCRIPT = """
import http.client, http.server, ssl

class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        fwd_headers = {k: v for k, v in self.headers.items() if k.lower() != "host"}
        conn = http.client.HTTPConnection("https-receiver", 8001, timeout=15)
        try:
            conn.request("POST", self.path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            data = resp.read()
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in ("transfer-encoding", "connection"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        finally:
            conn.close()

    def do_GET(self):
        conn = http.client.HTTPConnection("https-receiver", 8001, timeout=15)
        try:
            conn.request("GET", self.path)
            resp = conn.getresponse()
            data = resp.read()
            self.send_response(resp.status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        finally:
            conn.close()

    def log_message(self, format, *args):
        pass

server = http.server.ThreadingHTTPServer(("0.0.0.0", 8443), Handler)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("/tls/cert.pem", "/tls/key.pem")
server.socket = ctx.wrap_socket(server.socket, server_side=True)
server.serve_forever()
"""


def wait_healthy(docker: str, container_id: str, label: str, timeout_s: int = 60) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status = run_cmd(
            docker,
            ["inspect", "--format", "{{.State.Health.Status}}", container_id],
            label=f"{label} health",
            capture=True,
        ).strip()
        if status == "healthy":
            return
        time.sleep(1)
    logs = run_cmd(docker, ["logs", "--tail", "30", container_id], label=f"{label} logs", capture=True)
    raise RuntimeError(f"{label} did not become healthy. Logs:\n{logs}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test operacional A1 para Compose")
    parser.add_argument("--image", required=True, help="Referência da imagem Docker a homologar")
    parser.add_argument(
        "--compose-file",
        default=str(COMPOSE_FILE),
        help="Caminho do arquivo Compose a validar (default: deploy/i25/compose.json)",
    )
    args = parser.parse_args()
    compose_file = Path(args.compose_file)
    if not compose_file.is_absolute():
        compose_file = ROOT / compose_file
    if not compose_file.is_file():
        raise RuntimeError(f"arquivo Compose não encontrado: {compose_file}")

    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker CLI não encontrado no PATH")

    run_cmd(docker, ["image", "inspect", args.image], label="inspect target image", capture=True)

    suffix = uuid4().hex[:8]
    project = f"ibd-smoke-{suffix}"
    network = f"ibd-smoke-{suffix}-net"
    volumes = {name: f"ibd-smoke-{suffix}-{name}" for name in COMPONENTS}

    machine_hex = secrets.token_hex(32)
    web_pass = secrets.token_urlsafe(18)
    session_secret_val = secrets.token_urlsafe(48)

    proxy_cid: str | None = None
    compose_base: list[str] = []

    with tempfile.TemporaryDirectory(prefix=f"{project}-") as tmp:
        temp = Path(tmp)
        tls_dir = temp / "tls"
        tls_dir.mkdir()
        create_tls(tls_dir)
        (tls_dir / "proxy.py").write_text(TLS_PROXY_SCRIPT, encoding="utf-8")

        session_file = temp / "session_secret"
        session_file.write_text(session_secret_val, encoding="ascii")

        env_file = temp / "smoke.env"
        env_values = {
            "IBD_IMAGE": args.image,
            "IBD_PROXY_NETWORK": network,
            "IBD_TRUSTED_PROXY_IP": "127.0.0.1",
            "IBD_RECEIVER_VOLUME": volumes["receiver"],
            "IBD_INBOX_VOLUME": volumes["inbox"],
            "IBD_INGESTION_VOLUME": volumes["ingestion"],
            "IBD_RECEIPTS_VOLUME": volumes["receipts"],
            "IBD_MACHINE_SECRET_VOLUME": volumes["machine"],
            "IBD_PANEL_VOLUME": volumes["panel"],
            "IBD_IDENTITY_VOLUME": volumes["identity"],
            "IBD_BACKUP_VOLUME": volumes["backups"],
            "IBD_IDENTITY_BACKUP_VOLUME": volumes["identity-backups"],
            "IBD_CUSTODY_VOLUME": volumes["custody"],
            "IBD_SESSION_SECRET_FILE": str(session_file),
            "IBD_ALLOW_SNAPSHOT_V3": "yes",
        }
        env_file.write_text("\n".join(f"{k}={v}" for k, v in env_values.items()) + "\n", encoding="utf-8")

        compose_text = compose_file.read_text(encoding="utf-8")
        uses_external_resources = '"external":true' in compose_text or '"external": true' in compose_text or "external: true" in compose_text

        compose_base = [
            "compose",
            "-p",
            project,
            "--env-file",
            str(env_file),
            "-f",
            str(compose_file),
        ]
        if "/etc/ibd-staging/session_secret" in compose_text:
            run_cmd(
                docker,
                ["compose", "-f", str(compose_file), "--profile", "importer", "--profile", "maintenance", "config", "--quiet"],
                label="validate standalone compose config without env-file",
            )
            print("STANDALONE_COMPOSE_CONFIG=PASS", flush=True)
            smoke_override = temp / "smoke-bind.override.yml"
            smoke_override.write_text(
                f"services:\n  web:\n    volumes:\n"
                f"      - type: bind\n        source: {session_file}\n        target: /run/secrets/session_secret\n        read_only: true\n",
                encoding="utf-8",
            )
            compose_base.extend(["-f", str(smoke_override)])

        try:
            if uses_external_resources:
                for vol in volumes.values():
                    run_cmd(docker, ["volume", "create", vol], label="create smoke volume", capture=True)
                run_cmd(docker, ["network", "create", "--internal", network], label="create isolated smoke network", capture=True)
            else:
                run_cmd(
                    docker,
                    [*compose_base, "--profile", "importer", "--profile", "maintenance", "create"],
                    label="create compose-managed staging resources",
                    capture=True,
                )

            run_cmd(
                docker,
                [*compose_base, "--profile", "importer", "--profile", "maintenance", "config", "--quiet"],
                label="validate compose config",
            )
            print("COMPOSE_CONFIG_SMOKE=PASS", flush=True)

            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                    "-e", f"IBD_A1_MACHINE_HEX={machine_hex}",
                    "-v", f"{volumes['inbox']}:/inbox",
                    "-v", f"{volumes['ingestion']}:/ingestion",
                    "-v", f"{volumes['receipts']}:/receipts",
                    "-v", f"{volumes['machine']}:/machine",
                    args.image, "python", "-c", RECEIVER_INIT_SCRIPT,
                ],
                label="init receiver state",
            )
            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                    "-e", f"IBD_A1_WEB_PASS={web_pass}",
                    "-v", f"{volumes['receiver']}:/receiver",
                    "-v", f"{volumes['panel']}:/panel",
                    "-v", f"{volumes['identity']}:/identity",
                    args.image, "python", "-c", APP_INIT_SCRIPT,
                ],
                label="init app state",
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
                label="init custody and backup permissions",
            )
            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                    "-v", f"{volumes['inbox']}:/inbox:ro",
                    "-v", f"{volumes['ingestion']}:/ingestion:ro",
                    "-v", f"{volumes['receipts']}:/receipts:ro",
                    "-v", f"{volumes['machine']}:/machine:ro",
                    "-v", f"{volumes['receiver']}:/receiver:ro",
                    "-v", f"{volumes['panel']}:/panel:ro",
                    "-v", f"{volumes['identity']}:/identity:ro",
                    "-v", f"{volumes['custody']}:/custody:ro",
                    args.image, "python", "-c", PRE_DEPLOY_VERIFY_SCRIPT,
                ],
                label="verify A1 permissions and SQLite state",
            )

            run_cmd(docker, [*compose_base, "up", "-d", "https-receiver"], label="start https-receiver")
            receiver_id = run_cmd(docker, [*compose_base, "ps", "-q", "https-receiver"], label="get receiver id", capture=True).strip()
            wait_healthy(docker, receiver_id, "https-receiver")
            print("RECEIVER_HEALTH=PASS", flush=True)

            proxy_cid = run_cmd(
                docker,
                [
                    "run", "-d", "--pull=never", "--name", f"{project}-proxy",
                    "--network", network, "--network-alias", "ibd-smoke-proxy",
                    "--mount", f"type=bind,source={tls_dir.resolve()},target=/tls,readonly",
                    args.image, "python", "/tls/proxy.py",
                ],
                label="start internal TLS proxy",
                capture=True,
            ).strip()

            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", network,
                    "-e", f"IBD_A1_MACHINE_HEX={machine_hex}",
                    "--mount", f"type=bind,source={tls_dir.resolve()},target=/tls,readonly",
                    args.image, "python", "-c", HTTPS_SEND_SCRIPT,
                ],
                label="publish synthetic v3 snapshot",
            )

            run_cmd(docker, [*compose_base, "--profile", "importer", "run", "--rm", "importer"], label="run importer")
            print("IMPORTER_RUN=PASS", flush=True)

            run_cmd(docker, [*compose_base, "up", "-d", "web"], label="start web")
            web_id = run_cmd(docker, [*compose_base, "ps", "-q", "web"], label="get web id", capture=True).strip()
            wait_healthy(docker, web_id, "web")
            print("WEB_HEALTH=PASS", flush=True)

            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", f"container:{web_id}",
                    "-e", f"IBD_A1_WEB_PASS={web_pass}",
                    args.image, "python", "-c", WEB_VALIDATE_SCRIPT,
                ],
                label="validate web login, scope and PDFs",
            )

            run_cmd(docker, [*compose_base, "--profile", "maintenance", "run", "--rm", "ingestion-maintenance"], label="run ingestion-maintenance")
            run_cmd(docker, [*compose_base, "--profile", "maintenance", "run", "--rm", "maintenance", "--help"], label="run maintenance help")
            print("MAINTENANCE_SMOKE=PASS", flush=True)

            # Teste Docker efetivo do gate SQLite por UID:GID com --cap-drop ALL e volumes :ro
            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", "none", "--user", "10003:10003",
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--pids-limit", "32", "--memory", "256m",
                    "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
                    "-v", f"{volumes['ingestion']}:/ingestion:ro",
                    args.image, "python", "-c",
                    "import sqlite3; from integracao_bd_dominio.ingestion_state import IngestionState; "
                    "db=sqlite3.connect('file:/ingestion/state.sqlite3?mode=ro',uri=True); "
                    "assert db.execute('PRAGMA application_id').fetchone()[0]==1229080649; "
                    "assert db.execute('PRAGMA user_version').fetchone()[0]==3; "
                    "assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'; "
                    "IngestionState('/ingestion/state.sqlite3').is_published('00000000-0000-4000-8000-000000000000'); "
                    "print('INGESTION_DB_COMPATIBILITY=PASS')",
                ],
                label="verify ingestion DB compatibility as UID 10003",
            )
            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", "none", "--user", "10001:10001",
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--pids-limit", "32", "--memory", "256m",
                    "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
                    "-v", f"{volumes['identity']}:/identity:ro",
                    args.image, "python", "-c",
                    "import shutil, sqlite3; from integracao_bd_dominio.identity_store import IdentityStore; "
                    "db=sqlite3.connect('file:/identity/identity.sqlite3?mode=ro',uri=True); "
                    "assert db.execute('PRAGMA application_id').fetchone()[0]==1229079625; "
                    "assert db.execute('PRAGMA user_version').fetchone()[0]==1; "
                    "assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'; "
                    "shutil.copyfile('/identity/identity.sqlite3','/tmp/identity.sqlite3'); "
                    "assert IdentityStore('/tmp/identity.sqlite3').get_by_login('synthetic') is not None; "
                    "print('IDENTITY_DB_COMPATIBILITY=PASS')",
                ],
                label="verify identity DB compatibility as UID 10001",
            )
            run_cmd(
                docker,
                [
                    "run", "--rm", "--pull=never", "--network", "none", "--user", "10001:10001",
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--pids-limit", "32", "--memory", "256m",
                    "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
                    "-v", f"{volumes['panel']}:/panel:ro",
                    args.image, "python", "-c",
                    "import sqlite3; from integracao_bd_dominio import snapshots; "
                    "db=sqlite3.connect('file:/panel/painel.sqlite3?mode=ro',uri=True); "
                    "assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'; "
                    "assert snapshots.load_snapshot('/panel/painel.sqlite3', allow_v3=True) is not None; "
                    "print('PANEL_DB_COMPATIBILITY=PASS')",
                ],
                label="verify panel DB compatibility as UID 10001",
            )

        finally:
            if proxy_cid:
                subprocess.run([docker, "rm", "-f", proxy_cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if compose_base:
                subprocess.run([docker, *compose_base, "--profile", "importer", "--profile", "maintenance", "down", "-v", "--remove-orphans"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run([docker, "network", "rm", network], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for vol in volumes.values():
                subprocess.run([docker, "volume", "rm", "-f", vol], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print("DEVOPS_A1_COMPOSE_SMOKE=PASS", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
