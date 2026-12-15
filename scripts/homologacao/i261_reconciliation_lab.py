"""Smoke integrado I25.5D usando apenas volumes e dados sintÃ©ticos novos."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


ROOT = Path(__file__).resolve().parents[2]
DOCKER = shutil.which("docker") or r"C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe"
IMAGE = "ibd-i255d-final:20261204-r02-offline"
NGINX = "nginx:stable-alpine"
PASSWORD = "i255d-synthetic-only"
COMPONENTS = (
    "receiver", "inbox", "ingestion", "receipts", "machine", "panel",
    "identity", "backups", "identity-backups", "custody",
)


def run(args: list[str], *, label: str, capture: bool = False) -> str:
    result = subprocess.run(
        args, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    output = result.stdout or ""
    if output.strip() and not capture:
        print(output.rstrip(), flush=True)
    if result.returncode:
        print("LAB_DIAGNOSTIC=" + output[-1600:], flush=True)
        raise RuntimeError(f"{label} failed (exit {result.returncode})")
    return output


def run_host(args: list[str], *, label: str) -> str:
    result = subprocess.run(
        args, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    output = result.stdout or ""
    if output.strip():
        print(output.rstrip(), flush=True)
    if result.returncode:
        print("LAB_DIAGNOSTIC=" + output[-1600:], flush=True)
        raise RuntimeError(f"{label} failed (exit {result.returncode})")
    return output


def bind(path: Path, target: str, *, readonly: bool = True) -> str:
    suffix = ",readonly" if readonly else ""
    return f"type=bind,source={path.resolve()},target={target}{suffix}"


def create_tls(directory: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "i255-proxy")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("i255-proxy")]), critical=False
        )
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
    (directory / "nginx.conf").write_text(
        """pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events { worker_connections 64; }
http {
  access_log off;
  client_body_temp_path /tmp/client_body;
  proxy_temp_path /tmp/proxy;
  fastcgi_temp_path /tmp/fastcgi;
  uwsgi_temp_path /tmp/uwsgi;
  scgi_temp_path /tmp/scgi;
  resolver 127.0.0.11 valid=2s ipv6=off;
  resolver_timeout 2s;
  server {
    listen 8443 ssl;
    ssl_certificate /tls/cert.pem;
    ssl_certificate_key /tls/key.pem;
    client_max_body_size 129m;
    location / { set $receiver https-receiver; proxy_pass http://$receiver:8001; }
  }
}
""",
        encoding="utf-8",
    )


def snapshot_state(volumes: dict[str, str]) -> str:
    code = (
        "import json,sqlite3; c=sqlite3.connect('file:/panel/painel.sqlite3?mode=ro',uri=True); "
        "print(json.dumps({'snapshot_id':c.execute('select snapshot_id from snapshot_meta').fetchone()[0],"
        "'integrity':c.execute('pragma quick_check').fetchone()[0],"
        "'integrity_rows':c.execute('select count(*) from snapshot_integrity').fetchone()[0]}))"
    )
    return run(
        [DOCKER, "run", "--rm", "--pull=never", "--network", "none", "-v",
         f"{volumes['panel']}:/panel:ro", IMAGE, "python", "-c", code],
        label="panel state inspection",
        capture=True,
    ).strip().splitlines()[-1]


def main() -> None:
    run([DOCKER, "image", "inspect", IMAGE], label="candidate image check", capture=True)
    run([DOCKER, "image", "inspect", NGINX], label="local nginx image check", capture=True)
    suffix = uuid4().hex[:8]
    project = f"i255d-smoke-{suffix}"
    network = f"ibd-i255d-smoke-{suffix}-net"
    prefix = f"ibd-i255d-smoke-{suffix}-"
    volumes = {name: prefix + name for name in COMPONENTS}
    active_proxy: str | None = None
    blocker: str | None = None
    env_path: Path | None = None

    with tempfile.TemporaryDirectory(prefix=f"{project}-", dir=ROOT / "artifacts") as tmp:
        temp = Path(tmp)
        tls = temp / "tls"
        tls.mkdir()
        create_tls(tls)
        session_secret = temp / "session_secret"
        secret_value = secrets.token_urlsafe(48)
        if len(secret_value) < 43 or len(set(secret_value)) < 16:
            raise RuntimeError("synthetic session secret did not meet production validation")
        session_secret.write_text(secret_value, encoding="ascii")
        env_path = temp / "compose.env"
        values = {
            "IBD_IMAGE": IMAGE,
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
            "IBD_SESSION_SECRET_FILE": str(session_secret),
            "IBD_ALLOW_SNAPSHOT_V3": "yes",
        }
        env_path.write_text("\n".join(f"{key}={value}" for key, value in values.items()) + "\n", encoding="utf-8")
        compose = [DOCKER, "compose", "-p", project, "--env-file", str(env_path), "-f", str(ROOT / "deploy/i25/compose.json")]

        try:
            for volume in volumes.values():
                run([DOCKER, "volume", "create", volume], label="create synthetic volume", capture=True)
            run([DOCKER, "network", "create", "--internal", "--subnet", f"10.239.{int(suffix[:2], 16)}.0/24", network], label="create isolated network", capture=True)
            run(compose + ["--profile", "importer", "--profile", "maintenance", "config", "--quiet"], label="resolve Compose")

            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                 "-v", f"{volumes['inbox']}:/inbox", "-v", f"{volumes['ingestion']}:/ingestion",
                 "-v", f"{volumes['receipts']}:/receipts", "-v", f"{volumes['machine']}:/machine",
                 "--mount", bind(ROOT / "tests/i255_compose_init.py", "/init.py"),
                 IMAGE, "python", "/init.py"],
                label="initialize synthetic receiver state",
            )
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                 "-e", f"IBD_LAB_PASSWORD={PASSWORD}", "-v", f"{volumes['receiver']}:/receiver",
                 "-v", f"{volumes['panel']}:/panel", "-v", f"{volumes['identity']}:/identity",
                 "--mount", bind(ROOT / "tests/i255_app_init.py", "/init.py"),
                 IMAGE, "python", "/init.py"],
                label="initialize synthetic identity and panel",
            )
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                 "-v", f"{volumes['custody']}:/custody", IMAGE, "python", "-c",
                 "import os; os.chown('/custody',10002,10002); os.chmod('/custody',0o700)"],
                label="set private custody volume permissions",
            )

            run(compose + ["up", "-d", "https-receiver"], label="start HTTPS receiver")
            receiver_id = run(compose + ["ps", "-q", "https-receiver"], label="find receiver", capture=True).strip()
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                health = run([DOCKER, "inspect", "--format", "{{.State.Health.Status}}", receiver_id], label="receiver health", capture=True).strip()
                if health == "healthy":
                    break
                time.sleep(1)
            else:
                raise RuntimeError("HTTPS receiver did not become healthy")
            print("RECEIVER_HEALTH=PASS", flush=True)

            active_proxy = f"{project}-proxy"
            run(
                [DOCKER, "run", "-d", "--pull=never", "--name", active_proxy, "--network", network,
                 "--network-alias", "i255-proxy", "--mount", bind(tls, "/tls"), NGINX,
                 "nginx", "-g", "daemon off;", "-c", "/tls/nginx.conf"],
                label="start synthetic TLS relay",
            )
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", network,
                 "--mount", bind(ROOT / "tests/i255_https_send.py", "/send.py"),
                 "--mount", bind(tls, "/tls"), IMAGE, "python", "/send.py"],
                label="supervised authenticated HTTPS publication",
            )
            print("HTTPS_SUPERVISED_PUBLICATION=PASS", flush=True)
            first_import = run(compose + ["--profile", "importer", "run", "--rm", "importer"], label="import baseline", capture=True)
            if "Snapshots novos importados: 1" not in first_import: raise RuntimeError("baseline not imported exactly once")
            baseline = snapshot_state(volumes)
            print("BASELINE=" + baseline, flush=True)
            payload_dir = temp / "payload"
            payload_dir.mkdir()
            helper = bind(ROOT / "scripts/homologacao/i261_same_payload.py", "/scenario.py")
            payload_mount = bind(payload_dir, "/payload", readonly=False)
            base_args = [DOCKER, "run", "--rm", "--pull=never", "--user", "10002:10002", "--network", network, "--mount", helper, "--mount", payload_mount, "--mount", bind(tls, "/tls"), "-v", f"{volumes['custody']}:/custody:ro", IMAGE, "python", "/scenario.py"]
            created = json.loads(run(base_args + ["create"], label="create new synthetic payload", capture=True).strip().split("ATTEMPT=")[-1])
            print("PREPARED=" + json.dumps(created, sort_keys=True), flush=True)
            if json.loads(baseline)['snapshot_id'] == created['uuid']: raise RuntimeError("payload already current")
            proxy_started = run([DOCKER, "inspect", "--format", "{{.State.StartedAt}}", active_proxy], label="proxy start", capture=True).strip()
            run(compose + ["stop", "https-receiver"], label="stop receiver")
            failed = json.loads(run(base_args + ["outage"], label="unconfirmed attempt", capture=True).strip().split("ATTEMPT=")[-1])
            print("OUTAGE=" + json.dumps(failed, sort_keys=True), flush=True)
            if snapshot_state(volumes) != baseline: raise RuntimeError("baseline changed during outage")
            print("OUTAGE_LAST_VALID_PRESERVED=PASS", flush=True)
            run(compose + ["up", "-d", "https-receiver"], label="restore receiver")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                probe = subprocess.run([DOCKER, "exec", active_proxy, "wget", "-q", "-O", "/dev/null", "--no-check-certificate", "https://127.0.0.1:8443/health"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if probe.returncode == 0: break
                time.sleep(0.5)
            else: raise RuntimeError("proxy recovery timed out")
            if run([DOCKER, "inspect", "--format", "{{.State.StartedAt}}", active_proxy], label="proxy unchanged", capture=True).strip() != proxy_started: raise RuntimeError("proxy restarted")
            print("PROXY_UNCHANGED=PASS", flush=True)
            published = json.loads(run(base_args + ["publish"], label="reconcile same payload", capture=True).strip().split("ATTEMPT=")[-1])
            print("PUBLISHED=" + json.dumps(published, sort_keys=True), flush=True)
            for k in created:
                if failed[k] != created[k] or published[k] != created[k]: raise RuntimeError("payload identity changed")
            imported = run(compose + ["--profile", "importer", "run", "--rm", "importer"], label="import reconciled snapshot", capture=True)
            if "Snapshots novos importados: 1" not in imported: raise RuntimeError("expected one import")
            current = snapshot_state(volumes)
            if json.loads(current)['snapshot_id'] != created['uuid']: raise RuntimeError("wrong snapshot imported")
            print("IMPORT_COUNT=1 STATE=" + current, flush=True)
            duplicate = json.loads(run(base_args + ["duplicate"], label="duplicate same payload", capture=True).strip().split("ATTEMPT=")[-1])
            print("DUPLICATE=" + json.dumps(duplicate, sort_keys=True), flush=True)
            for k in created:
                if duplicate[k] != created[k]: raise RuntimeError("duplicate payload identity changed")
            empty = run(compose + ["--profile", "importer", "run", "--rm", "importer"], label="verify no duplicate import", capture=True)
            if "Snapshots novos importados: 0" not in empty or snapshot_state(volumes) != current: raise RuntimeError("duplicate import detected")
            print("DUPLICATE_IMPORT_COUNT=0", flush=True)
            print("SMOKE_PROJECT=" + project, flush=True)
            print("SMOKE_NETWORK=" + network, flush=True)
            print("SMOKE_VOLUMES=" + json.dumps(volumes, sort_keys=True), flush=True)
        finally:
            subprocess.run(compose + ["down"], cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if blocker:
                subprocess.run([DOCKER, "rm", "-f", blocker], cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if active_proxy:
                subprocess.run([DOCKER, "rm", "-f", active_proxy], cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            subprocess.run([DOCKER, "network", "rm", network], cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            print("SMOKE_SERVICES_STOPPED=YES; volumes_preserved=YES", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"SMOKE_FAILED={type(exc).__name__}: {exc}", flush=True)
        raise SystemExit(1) from None

