"""Smoke test operacional A1 via deploy/i25/compose.json com dados exclusivamente sintéticos.

Valida compatibilidade da imagem com deploy/i25/compose.json, identidades A1 (10001/10002/10003),
https-receiver, importer (network_mode=none), web (persistent mode, login, escopo e 2 PDFs)
e entrypoints de manutenção, sem expor portas e sem depender de imagens externas.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except ModuleNotFoundError:  # pragma: no cover - fallback para openssl CLI
    x509 = None

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "deploy" / "i25" / "compose.json"
COMPONENTS = (
    "receiver",
    "inbox",
    "ingestion",
    "receipts",
    "machine",
    "panel",
    "identity",
    "backups",
    "identity-backups",
    "custody",
)

TLS_PROXY_SCRIPT = """
import http.client, http.server, ssl
from urllib.parse import urlsplit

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

RECEIVER_INIT_SCRIPT = """
import json, os, subprocess, sys
from pathlib import Path

for path, uid, gid, mode in [
    ("/inbox", 10002, 10003, 0o3770),
    ("/ingestion", 10003, 10003, 0o700),
    ("/receipts", 10002, 10003, 0o2750),
    ("/machine", 10003, 10003, 0o700),
]:
    os.chown(path, uid, gid)
    os.chmod(path, mode)

secret = Path("/machine/machine.json")
secret.write_text(json.dumps({
    "sender": "synthetic",
    "key_id": "smoke-key",
    "secret_hex": os.environ["IBD_SMOKE_MACHINE_HEX"],
    "companies": [1, 2],
}))
os.chown(secret, 10003, 10003)
os.chmod(secret, 0o600)

def drop():
    os.setgroups([])
    os.setgid(10003)
    os.setuid(10003)

subprocess.run(
    [sys.executable, "-c",
     "from integracao_bd_dominio.ingestion_state import IngestionState; "
     "s=IngestionState.initialize('/ingestion/state.sqlite3'); s.migrate_publication()"],
    preexec_fn=drop,
    check=True,
)
"""

APP_INIT_SCRIPT = """
import os, subprocess, sys
from pathlib import Path

for name, uid, gid, mode in [
    ("/receiver", 10002, 10002, 0o700),
    ("/panel", 10002, 10001, 0o750),
    ("/identity", 10001, 10001, 0o700),
]:
    os.chown(name, uid, gid)
    os.chmod(name, mode)

control = Path("/receiver/control")
control.mkdir(exist_ok=True)
os.chown(control, 10002, 10002)
os.chmod(control, 0o700)

inbox = Path("/receiver/inbox")
inbox.mkdir(exist_ok=True)
os.chown(inbox, 10002, 10003)
os.chmod(inbox, 0o3770)

def run_as(uid, gid, groups, code):
    def drop():
        os.setgroups(groups)
        os.setgid(gid)
        os.setuid(uid)
    subprocess.run([sys.executable, "-c", code], preexec_fn=drop, check=True, env=os.environ)

run_as(10002, 10002, [10001, 10003],
       "from integracao_bd_dominio.incidents import initialize_history; initialize_history('/receiver/control')")
run_as(10001, 10001, [], '''
import os
from integracao_bd_dominio.identity_store import IdentityStore
s = IdentityStore.initialize('/identity/identity.sqlite3')
u = s.bootstrap_admin('synthetic', os.environ['IBD_SMOKE_WEB_PASS'])
s.change_permission(u.id, u.id, module='vacations', grant=True)
s.change_permission(u.id, u.id, module='asos', grant=True)
s.change_permission(u.id, u.id, company=1, grant=True)
''')
"""

HTTPS_SEND_SCRIPT = """
from datetime import UTC, datetime
import os
from uuid import uuid4
from integracao_bd_dominio import https_client, sftp_payload

value = {
    "snapshot_id": str(uuid4()),
    "version": 3,
    "generated_at": datetime.now(UTC).isoformat(),
    "fonte_aso": "monitoramento_saude",
    "companies": [
        {"codi_emp": 1, "nome_emp": "Empresa Sintetica Um"},
        {"codi_emp": 2, "nome_emp": "Empresa Sintetica Dois"},
    ],
    "employees": [
        {"codi_emp": 1, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa Sintetica Um", "situacao_funcional": "ativo"},
        {"codi_emp": 2, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa Sintetica Dois", "situacao_funcional": "ativo"},
    ],
    "vacations": [
        {"codi_emp": 1, "i_empregados": 5, "i_ferias_aquisitivos": 1, "data_inicio": None, "data_fim": None, "limite_para_gozo": None},
    ],
    "certificates": [
        {"codi_emp": c, "i_empregados": 5, "id_aso_origem": 1, "fonte_aso": "monitoramento_saude",
         "data": None, "tipo": None, "data_vencimento": None}
        for c in (1, 2)
    ],
}
payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
result = https_client.send(
    payload,
    url="https://ibd-smoke-proxy:8443/ingest",
    sender_id="synthetic",
    key_id="smoke-key",
    secret=bytes.fromhex(os.environ["IBD_SMOKE_MACHINE_HEX"]),
    allow_v3=True,
    cafile="/tls/cert.pem",
)
assert result == "published", f"unexpected publish result: {result}"
print("HTTPS_SUPERVISED_PUBLICATION=PASS")
"""

WEB_VALIDATE_SCRIPT = """
import http.client, os, re
from urllib.parse import urlencode

cookie = ""
def request(method, path, data=None):
    global cookie
    headers = {"X-Forwarded-Proto": "https", "Host": "localhost:8000"}
    if cookie:
        headers["Cookie"] = cookie
    if data is not None:
        data = urlencode(data)
        headers.update({"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://localhost:8000"})
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=10)
    try:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                cookie = v.split(";", 1)[0]
        return resp.status, body
    finally:
        conn.close()

status, body = request("GET", "/login")
assert status == 200, f"login page status={status}"
token = re.search(r'name="csrf" value="([^"]+)"', body.decode()).group(1)
status, _ = request("POST", "/login", {"user": "synthetic", "password": os.environ["IBD_SMOKE_WEB_PASS"], "csrf": token})
assert status == 303, f"login post status={status}"

status, body = request("GET", "/?company=1")
page = body.decode()
assert status == 200 and "\\u00daltima importa\\u00e7\\u00e3o local" in page and "ASOs vencidos" in page

for kind in ("vacations", "asos"):
    status, html = request("GET", f"/{kind}?company=1")
    assert status == 200 and "Pessoa Sintetica Um" in html.decode(), f"{kind} html failed"
    status, pdf = request("GET", f"/{kind}.pdf?company=1")
    assert status == 200 and pdf.startswith(b"%PDF-"), f"{kind} pdf failed"
    status, restricted = request("GET", f"/{kind}?company=2")
    assert status == 200 and "Pessoa Sintetica Dois" not in restricted.decode(), f"{kind} scope isolation failed"

print("WEB_PERSISTENT_A1_SMOKE=PASS")
"""


def run_cmd(docker: str, args: list[str], *, label: str, capture: bool = False) -> str:
    result = subprocess.run(
        [docker, *args],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = result.stdout or ""
    if output.strip() and not capture:
        print(output.rstrip(), flush=True)
    if result.returncode:
        raise RuntimeError(f"{label} failed (exit {result.returncode}): {output.strip()}")
    return output


def create_tls(directory: Path) -> None:
    if x509 is not None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ibd-smoke-proxy")])
        now = datetime.now(UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("ibd-smoke-proxy")]), critical=False)
            .sign(key, hashes.SHA256())
        )
        (directory / "key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        (directory / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    else:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(directory / "key.pem"),
                "-out", str(directory / "cert.pem"),
                "-days", "1", "-subj", "/CN=ibd-smoke-proxy",
                "-addext", "subjectAltName=DNS:ibd-smoke-proxy",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    (directory / "proxy.py").write_text(TLS_PROXY_SCRIPT, encoding="utf-8")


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
            # Validar antes que compose config funciona sem --env-file e sem variáveis externas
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
                    "-e", f"IBD_SMOKE_MACHINE_HEX={machine_hex}",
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
                    "-e", f"IBD_SMOKE_WEB_PASS={web_pass}",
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
                    args.image, "python", "-c", "import os; os.chown('/custody', 10002, 10002); os.chmod('/custody', 0o700)",
                ],
                label="init custody permissions",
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
                    "-e", f"IBD_SMOKE_MACHINE_HEX={machine_hex}",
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
                    "-e", f"IBD_SMOKE_WEB_PASS={web_pass}",
                    args.image, "python", "-c", WEB_VALIDATE_SCRIPT,
                ],
                label="validate web login, scope and PDFs",
            )

            run_cmd(docker, [*compose_base, "--profile", "maintenance", "run", "--rm", "ingestion-maintenance"], label="run ingestion-maintenance")
            run_cmd(docker, [*compose_base, "--profile", "maintenance", "run", "--rm", "maintenance", "--help"], label="run maintenance help")
            print("MAINTENANCE_SMOKE=PASS", flush=True)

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
