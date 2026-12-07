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
            old_ip = run([DOCKER, "inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", receiver_id], label="old receiver IP", capture=True).strip()
            proxy_started = run([DOCKER, "inspect", "--format", "{{.State.StartedAt}}", active_proxy], label="proxy start time", capture=True).strip()
            run(compose + ["stop", "https-receiver"], label="stop receiver for controlled outage")
            failed = subprocess.run([DOCKER, "run", "--rm", "--pull=never", "--network", network, "--mount", bind(ROOT / "tests/i255_https_send.py", "/send.py"), "--mount", bind(tls, "/tls"), IMAGE, "python", "/send.py"], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if failed.returncode == 0 or "SYNTHETIC_HTTPS_PUBLISHED=PASS" in failed.stdout:
                raise RuntimeError("outage incorrectly confirmed a publication")
            print("OUTAGE_NO_POSITIVE_CONFIRMATION=PASS", flush=True)
            run(compose + ["rm", "-f", "https-receiver"], label="remove stopped receiver container")
            blocker = project + "-ip-holder"
            run([DOCKER, "run", "-d", "--pull=never", "--name", blocker, "--network", network, "--ip", old_ip, "--entrypoint", "sleep", NGINX, "300"], label="reserve former IP", capture=True)
            started = time.monotonic()
            run(compose + ["up", "-d", "--force-recreate", "https-receiver"], label="recreate receiver")
            receiver_new = run(compose + ["ps", "-q", "https-receiver"], label="new receiver", capture=True).strip()
            new_ip = run([DOCKER, "inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", receiver_new], label="new receiver IP", capture=True).strip()
            if not old_ip or not new_ip or old_ip == new_ip or receiver_id == receiver_new:
                raise RuntimeError("receiver IP or container did not change")
            print(f"RECEIVER_IP_CHANGE={old_ip}->{new_ip}", flush=True)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                probe = subprocess.run([DOCKER, "exec", active_proxy, "wget", "-q", "-O", "/dev/null", "--no-check-certificate", "https://127.0.0.1:8443/health"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if probe.returncode == 0:
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("proxy did not recover")
            elapsed = time.monotonic() - started
            proxy_after = run([DOCKER, "inspect", "--format", "{{.State.StartedAt}}", active_proxy], label="proxy unchanged", capture=True).strip()
            if proxy_after != proxy_started: raise RuntimeError("proxy restarted")
            print(f"PROXY_AUTO_RECOVERY=PASS seconds={elapsed:.3f} proxy_unchanged=YES", flush=True)

            run(compose + ["--profile", "importer", "run", "--rm", "importer"], label="import first v3 snapshot")

            run(compose + ["up", "-d", "web"], label="start panel")
            web_id = run(compose + ["ps", "-q", "web"], label="find panel", capture=True).strip()
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                health = run([DOCKER, "inspect", "--format", "{{.State.Health.Status}}", web_id], label="panel health", capture=True).strip()
                if health == "healthy":
                    break
                time.sleep(1)
            else:
                state_raw = run([DOCKER, "inspect", "--format", "{{json .State}}", web_id], label="panel failure state", capture=True)
                state = json.loads(state_raw)
                health_output = ""
                checks = (state.get("Health") or {}).get("Log") or []
                if checks:
                    health_output = checks[-1].get("Output", "").strip().replace("\n", " ")[:300]
                print(
                    "PANEL_HEALTH_FAILURE="
                    + json.dumps({"state": state.get("Status"), "health": health,
                                  "exit_code": state.get("ExitCode"), "detail": health_output},
                                 sort_keys=True),
                    flush=True,
                )
                logs = run([DOCKER, "logs", "--tail", "40", web_id], label="panel startup log", capture=True)
                safe_lines = [line for line in logs.splitlines() if any(
                    marker in line.lower() for marker in ("error", "exception", "traceback", "startup")
                )]
                print("PANEL_STARTUP_DIAGNOSTIC=" + " | ".join(safe_lines[-8:])[:1200], flush=True)
                raise RuntimeError("panel did not become healthy")
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", f"container:{web_id}",
                 "-e", f"IBD_LAB_PASSWORD={PASSWORD}", "--mount",
                 bind(ROOT / "tests/i255_web_validate.py", "/validate.py"),
                 IMAGE, "python", "/validate.py"],
                label="synthetic login, access scope, queries and PDFs",
            )

            before_restart = snapshot_state(volumes)
            run(compose + ["restart", "web"], label="restart panel")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                status = run([DOCKER, "inspect", "--format", "{{.State.Health.Status}}", web_id], label="panel restart health", capture=True).strip()
                if status == "healthy": break
                time.sleep(1)
            else: raise RuntimeError("panel did not recover health after restart")
            run([DOCKER, "run", "--rm", "--pull=never", "--network", f"container:{web_id}", "-e", f"IBD_LAB_PASSWORD={PASSWORD}", "--mount", bind(ROOT / "tests/i255_web_validate.py", "/validate.py"), IMAGE, "python", "/validate.py"], label="authenticate after panel restart")
            if before_restart != snapshot_state(volumes): raise RuntimeError("panel data changed during restart")
            print("PANEL_RESTART_AUTH_DATA=PASS", flush=True)
            tls_client_args = ["--mount", bind(tls, "/tls")]
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", network,
                 "--user", "10002:10002",
                 "-v", f"{volumes['custody']}:/custody:ro", *tls_client_args,
                 "--mount", bind(ROOT / "tests/i255c2_receive_lab.py", "/reconcile.py"),
                 IMAGE, "python", "/reconcile.py"],
                label="idempotent resend and second valid publication",
            )
            run(compose + ["--profile", "importer", "run", "--rm", "importer"], label="import second v3 snapshot")
            run(compose + ["--profile", "importer", "run", "--rm", "importer"], label="idempotent empty import pass")

            before = snapshot_state(volumes)
            print("PANEL_BEFORE_INVALID=" + before, flush=True)
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", network,
                 "--user", "10002:10002",
                 "-v", f"{volumes['custody']}:/custody:ro", *tls_client_args,
                 "--mount", bind(ROOT / "tests/i255b_tampered_lab.py", "/tamper.py"),
                 IMAGE, "python", "/tamper.py"],
                label="reject authenticated malformed publication",
            )
            after = snapshot_state(volumes)
            print("PANEL_AFTER_INVALID=" + after, flush=True)
            if before != after:
                raise RuntimeError("invalid publication changed the last valid snapshot")
            print("LAST_VALID_SNAPSHOT_PRESERVED=PASS", flush=True)

            backup_id = f"{project}-bundle"
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                 "-v", f"{volumes['backups']}:/backup", IMAGE, "python", "-c",
                 "import os; os.chown('/backup',0,0); os.chmod('/backup',0o700)"],
                label="prepare private synthetic backup volume",
            )
            run_host(
                [sys.executable, "scripts/i255c_capture.py", "--project", project,
                 "--compose", "deploy/i25/compose.json", "--env-file", str(env_path),
                 "--backup-volume", volumes["backups"], "--backup-id", backup_id,
                 "--image", IMAGE],
                label="coordinated capture with final candidate",
            )
            restore_project = f"{project}-restore"
            restore_prefix = f"ibd-restore-synthetic-i255d{suffix}-"
            restored = {name: restore_prefix + name for name in
                        ("panel", "identity", "ingestion", "inbox", "custody", "receipts", "receiver")}
            for volume in restored.values():
                run([DOCKER, "volume", "create", volume], label="create empty restore destination", capture=True)
            run_host(
                [sys.executable, "scripts/i255c_restore.py", "--project", restore_project,
                 "--compose", "deploy/i25/compose.json", "--env-file", str(env_path),
                 "--backup-volume", volumes["backups"], "--backup-id", backup_id,
                 "--image", IMAGE, "--destination-prefix", restore_prefix],
                label="coordinated restore with final candidate",
            )
            marker_code = (
                "from pathlib import Path; import json,sqlite3; roots=" + repr(restored) + "; "
                "assert all((Path('/restore')/n/'RESTORE_VALIDATED').read_text()=='" + backup_id + "' for n in roots); "
                "dbs={'panel':'painel.sqlite3','identity':'identity.sqlite3','ingestion':'state.sqlite3'}; "
                "checks={n:sqlite3.connect('file:/restore/'+n+'/'+f+'?mode=ro',uri=True).execute('pragma integrity_check').fetchone()[0] for n,f in dbs.items()}; "
                "assert set(checks.values())=={'ok'},checks; print('RESTORE_MARKERS_AND_SQLITE=PASS')"
            )
            restore_mounts = [item for name, volume in restored.items()
                              for item in ("-v", f"{volume}:/restore/{name}:ro")]
            run(
                [DOCKER, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                 *restore_mounts, IMAGE, "python", "-c", marker_code],
                label="verify candidate restoration markers and SQLite",
            )
            print("CANDIDATE_CAPTURE_RESTORE=PASS", flush=True)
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

