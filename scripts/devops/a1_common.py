"""Rotinas compartilhadas A1 (idempotentes) para inicialização de staging e smoke Compose."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import ipaddress
from pathlib import Path
import subprocess

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except ModuleNotFoundError:  # pragma: no cover - fallback para openssl CLI
    x509 = None

ROOT = Path(__file__).resolve().parents[2]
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

# Mapeamento nome lógico no Compose -> sufixo padrão do volume em staging
COMPOSE_VOLUME_MAP = {
    "receiver": "receiver",
    "inbox": "inbox",
    "ingestion": "ingestion",
    "receipts": "receipts",
    "machine-secret": "machine-secret",
    "panel": "panel",
    "identity": "identity",
    "backups": "backups",
    "identity-backups": "identity-backups",
    "custody": "custody",
}

RECEIVER_INIT_SCRIPT = """
import json, os, secrets, sqlite3, subprocess, sys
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
if secret.exists():
    os.chown(secret, 10003, 10003)
    os.chmod(secret, 0o600)
    print("MACHINE_CREDENTIAL=preserved")
else:
    hex_val = os.environ.get("IBD_A1_MACHINE_HEX") or secrets.token_hex(32)
    secret.write_text(json.dumps({
        "sender": os.environ.get("IBD_A1_SENDER_ID", "synthetic"),
        "key_id": os.environ.get("IBD_A1_KEY_ID", "smoke-key"),
        "secret_hex": hex_val,
        "companies": [1, 2],
    }))
    os.chown(secret, 10003, 10003)
    os.chmod(secret, 0o600)
    print("MACHINE_CREDENTIAL=created")

state_db = Path("/ingestion/state.sqlite3")
if state_db.exists():
    with sqlite3.connect(f"file:{state_db}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    os.chown(state_db, 10003, 10003)
    os.chmod(state_db, 0o600)
    print("INGESTION_DB=preserved")
else:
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
    print("INGESTION_DB=created")
"""

APP_INIT_SCRIPT = """
import os, secrets, sqlite3, subprocess, sys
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

if any(control.iterdir()):
    print("INCIDENTS_HISTORY=preserved")
else:
    run_as(10002, 10002, [10001, 10003],
           "from integracao_bd_dominio.incidents import initialize_history; initialize_history('/receiver/control')")
    print("INCIDENTS_HISTORY=created")

panel_db = Path("/panel/painel.sqlite3")
if panel_db.exists():
    with sqlite3.connect(f"file:{panel_db}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    os.chown(panel_db, 10002, 10001)
    os.chmod(panel_db, 0o640)
    print("PANEL_DB=preserved")
else:
    run_as(10002, 10002, [10001, 10003], '''
import os, sqlite3
from pathlib import Path
db_path = Path("/panel/painel.sqlite3")
fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o640)
os.close(fd)
os.chown(db_path, 10002, 10001)
os.chmod(db_path, 0o640)
conn = sqlite3.connect(str(db_path))
try:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("CREATE TABLE IF NOT EXISTS snapshot_meta (snapshot_id TEXT PRIMARY KEY, version INTEGER NOT NULL, generated_at TEXT NOT NULL, imported_at TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS snapshot_rows (kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind, key))")
    conn.execute("CREATE TABLE IF NOT EXISTS import_audit (snapshot_id TEXT NOT NULL, reason TEXT NOT NULL, authorized_at TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS receiver_update_failure (id INTEGER PRIMARY KEY CHECK(id=1), failed_at TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS snapshot_integrity (snapshot_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
    conn.commit()
finally:
    conn.close()
''')
    print("PANEL_DB=created")

identity_db = Path("/identity/identity.sqlite3")
if identity_db.exists():
    with sqlite3.connect(f"file:{identity_db}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    os.chown(identity_db, 10001, 10001)
    os.chmod(identity_db, 0o600)
    print("IDENTITY_DB=preserved")
else:
    if not os.environ.get("IBD_A1_WEB_PASS"):
        os.environ["IBD_A1_WEB_PASS"] = secrets.token_urlsafe(18)
    run_as(10001, 10001, [], '''
import os
from integracao_bd_dominio.identity_store import IdentityStore
s = IdentityStore.initialize('/identity/identity.sqlite3')
os.chmod('/identity/identity.sqlite3', 0o600)
u = s.bootstrap_admin(os.environ.get('IBD_A1_WEB_USER', 'synthetic'), os.environ['IBD_A1_WEB_PASS'])
s.change_permission(u.id, u.id, module='vacations', grant=True)
s.change_permission(u.id, u.id, module='asos', grant=True)
s.change_permission(u.id, u.id, company=1, grant=True)
''')
    print("IDENTITY_DB=created")
"""

AUX_INIT_SCRIPT = """
import os
for path, uid, gid, mode in [
    ("/custody", 10002, 10002, 0o700),
    ("/backups", 10002, 10002, 0o700),
    ("/identity-backups", 10001, 10001, 0o700),
]:
    os.chown(path, uid, gid)
    os.chmod(path, mode)
print("AUX_PERMS=OK")
"""

PRE_DEPLOY_VERIFY_SCRIPT = """
import os, sqlite3, stat

checks = [
    ("/inbox", 10002, 10003, 0o3770),
    ("/ingestion", 10003, 10003, 0o700),
    ("/receipts", 10002, 10003, 0o2750),
    ("/machine", 10003, 10003, 0o700),
    ("/machine/machine.json", 10003, 10003, 0o600),
    ("/receiver", 10002, 10002, 0o700),
    ("/receiver/control", 10002, 10002, 0o700),
    ("/receiver/inbox", 10002, 10003, 0o3770),
    ("/panel", 10002, 10001, 0o750),
    ("/panel/painel.sqlite3", 10002, 10001, 0o640),
    ("/identity", 10001, 10001, 0o700),
    ("/identity/identity.sqlite3", 10001, 10001, 0o600),
    ("/custody", 10002, 10002, 0o700),
]
for p, uid, gid, mode in checks:
    st = os.stat(p)
    actual = (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))
    assert actual == (uid, gid, mode), f"{p}: expected {(uid, gid, oct(mode))}, got {(actual[0], actual[1], oct(actual[2]))}"

with sqlite3.connect("file:/ingestion/state.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA user_version").fetchone()[0] == 3
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"

with sqlite3.connect("file:/identity/identity.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"

with sqlite3.connect("file:/panel/painel.sqlite3?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"snapshot_meta", "snapshot_rows", "import_audit", "receiver_update_failure", "snapshot_integrity"} <= tables

print("A1_STATE_VERIFICATION=PASS")
"""

HTTPS_SEND_SCRIPT = """
from datetime import UTC, datetime
import http.client
import http.server
import os
import ssl
import threading
from uuid import uuid4
from integracao_bd_dominio import https_client, sftp_payload

relay_srv = None
target_url = os.environ.get("IBD_A1_HTTPS_URL", "https://ibd-smoke-proxy:8443/ingest")
if os.environ.get("IBD_A1_LOCAL_TLS_RELAY") == "1":
    class _RelayHandler(http.server.BaseHTTPRequestHandler):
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

        def log_message(self, format, *args):
            pass

    relay_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8443), _RelayHandler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/tls/cert.pem", "/tls/key.pem")
    relay_srv.socket = ctx.wrap_socket(relay_srv.socket, server_side=True)
    threading.Thread(target=relay_srv.serve_forever, daemon=True).start()
    target_url = "https://127.0.0.1:8443/ingest"

try:
    value = {
        "snapshot_id": str(uuid4()),
        "version": 3,
        "generated_at": datetime.now(UTC).isoformat(),
        "fonte_aso": "monitoramento_saude",
        "companies": [
            {"codi_emp": 1, "nome_emp": "Empresa Sintetica Um", "cnpj": "11222333000181"},
            {"codi_emp": 2, "nome_emp": "Empresa Sintetica Dois", "cnpj": "11444777000161"},
        ],
        "employees": [
            {"codi_emp": 1, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa Sintetica Um", "situacao_funcional": "ativo"},
            {"codi_emp": 2, "i_empregados": 5, "i_filiais": 1, "nome": "Pessoa Sintetica Dois", "situacao_funcional": "ativo"},
            {"codi_emp": 1, "i_empregados": 6, "i_filiais": 1, "nome": "Pessoa Sintetica Ferias", "situacao_funcional": "ferias"},
        ],
        "vacations": [
            {"codi_emp": 1, "i_empregados": 5, "i_ferias_aquisitivos": 1, "data_inicio": None, "data_fim": None, "limite_para_gozo": None},
        ],
        "certificates": [
            {"codi_emp": c, "i_empregados": 5, "id_aso_origem": 1, "fonte_aso": "monitoramento_saude",
             "data": None, "tipo": None, "data_vencimento": None}
            for c in (1, 2)
        ] + [
            {"codi_emp": 1, "i_empregados": 6, "id_aso_origem": 2, "fonte_aso": "monitoramento_saude",
             "data": "2025-01-10", "tipo": "Periodico", "data_vencimento": "2025-02-10"},
        ],
    }
    payload = sftp_payload.from_private_snapshot(value, allow_v3=True)
    result = https_client.send(
        payload,
        url=target_url,
        sender_id=os.environ.get("IBD_A1_SENDER_ID", "synthetic"),
        key_id=os.environ.get("IBD_A1_KEY_ID", "smoke-key"),
        secret=bytes.fromhex(os.environ["IBD_A1_MACHINE_HEX"]),
        allow_v3=True,
        cafile="/tls/cert.pem",
    )
    assert result == "published", f"unexpected publish result: {result}"
    print("HTTPS_SUPERVISED_PUBLICATION=PASS")
finally:
    if relay_srv is not None:
        relay_srv.shutdown()
"""

WEB_VALIDATE_SCRIPT = """
import http.client, os, re
from urllib.parse import quote, urlencode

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
status, _ = request("POST", "/login", {
    "user": os.environ.get("IBD_A1_WEB_USER", "synthetic"),
    "password": os.environ["IBD_A1_WEB_PASS"],
    "csrf": token,
})
assert status == 303, f"login post status={status}"

status, body = request("GET", "/?company=1")
page = body.decode()
assert status == 200 and "\\u00daltima importa\\u00e7\\u00e3o local" in page and "ASOs vencidos" in page

# Empresas que o usuario da homologacao realmente pode ver (padrao: so a 1, como no smoke A1).
allowed = {int(x) for x in os.environ.get("IBD_A1_WEB_COMPANIES", "1").split(",") if x}
assert 1 in allowed, "empresa 1 deve estar autorizada para o usuario da homologacao"
names = {1: "Pessoa Sintetica Um", 2: "Pessoa Sintetica Dois"}
has_rows = {("vacations", 1), ("asos", 1), ("asos", 2)}  # linhas efetivamente publicadas
for kind in ("vacations", "asos"):
    for company, name in names.items():
        status, html = request("GET", f"/{kind}?company={company}")
        page = html.decode()
        assert status == 200, f"{kind} company {company} html status={status}"
        status, pdf = request("GET", f"/{kind}.pdf?company={company}")
        if company in allowed:
            assert status == 200 and pdf.startswith(b"%PDF-"), f"{kind} company {company} pdf failed"
            if (kind, company) in has_rows:
                assert name in page, f"{kind} company {company} authorized data missing"
        else:
            assert name not in page, f"{kind} scope isolation failed (company {company})"

# UX-02 (avisos e horario de Brasilia) e FUNC-01 (vinculo em ferias elegivel a ASO, sem aviso indevido).
status, body = request("GET", "/?company=1")
page = body.decode()
head, _, about = page.partition('<details class="about-data">')
assert status == 200 and about, "secao Sobre os dados ausente"
assert "Dados atualizados" in head and "hor\u00e1rio de Bras\u00edlia" in head and "UTC+0000" not in page
assert "Proced\u00eancia n\u00e3o confirmada" not in head and "n\u00e3o homologada" not in head
assert 'role="alert"' not in page and "Classifica\u00e7\u00e3o funcional pendente" not in page
assert re.search(r"ASOs vencidos.*?<strong[^>]*>1</strong>", page, re.DOTALL), "ASO do vinculo em ferias fora da contagem"
status, html = request("GET", "/asos?company=1")
page = html.decode()
assert status == 200 and "Pessoa Sintetica Ferias" in page, "ASO do vinculo em ferias nao listado"
assert "Classifica\u00e7\u00e3o funcional pendente" not in page
status, pdf = request("GET", "/asos.pdf?company=1")
assert status == 200 and pdf.startswith(b"%PDF-")
for kind in ("vacations", "asos"):
    status, html = request("GET", f"/{kind}?company=2")
    assert status == 200 and "Pessoa Sintetica Ferias" not in html.decode(), f"{kind}: vinculo da empresa 1 vazou para a empresa 2"
print("WEB_UX02_FUNC01_NOTICES_FERIAS=PASS")

# UX-03: identificacao das empresas por nome, CNPJ formatado e codigo Dominio; busca no servidor e isolamento.
label_1 = "Empresa Sintetica Um \u00b7 11.222.333/0001-81 \u00b7 Dom\u00ednio 1"
label_2 = "Empresa Sintetica Dois \u00b7 11.444.777/0001-61 \u00b7 Dom\u00ednio 2"
for path in ("/", "/vacations", "/asos"):
    status, html = request("GET", path)
    page = html.decode()
    assert status == 200 and label_1 in page, f"{path}: rotulo da empresa 1 ausente"
    assert (label_2 in page) == (2 in allowed), f"{path}: escopo do seletor divergente"
status, html = request("GET", "/asos?company=1")
page = html.decode()
assert "<th>CNPJ</th>" in page and "11.222.333/0001-81" in page, "colunas CNPJ/Dominio ausentes na tabela de ASOs"
status, html = request("GET", "/?company=1")
assert "Empresa selecionada: <strong>" + label_1 + "</strong>" in html.decode()
for path in ("/", "/vacations", "/asos"):
    for term, company in (("11.222.333/0001-81", 1), ("11222333000181", 1), ("Sintetica Um", 1), ("11.444.777/0001-61", 2), ("Dois", 2)):
        status, html = request("GET", path + "?busca=" + quote(term))
        page = html.decode()
        assert status == 200, f"{path} busca {term}: status {status}"
        found = set(int(x) for x in re.findall(r'<option value="([0-9]+)"[^>]*>Empresa Sintetica [^<]*Dom\u00ednio', page))
        assert found == ({company} if company in allowed else set()), f"{path} busca {term}: resultado/escopo divergente {found}"
status, pdf = request("GET", "/asos.pdf?company=1")
assert status == 200 and pdf.startswith(b"%PDF-")
print("WEB_UX03_COMPANY_IDENTITY=PASS")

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


def create_tls(
    directory: Path,
    *,
    dns_names: tuple[str, ...] = ("ibd-smoke-proxy", "https-receiver", "localhost"),
    ip_addresses: tuple[str, ...] = ("127.0.0.1",),
) -> None:
    """Gera certificado TLS sintético com SAN contendo nomes DNS e IPs permitidos."""
    if x509 is not None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dns_names[0])])
        now = datetime.now(UTC)
        san_entries: list[x509.GeneralName] = [x509.DNSName(d) for d in dns_names]
        san_entries.extend(x509.IPAddress(ipaddress.ip_address(ip)) for ip in ip_addresses)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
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
        san = ",".join([*(f"DNS:{d}" for d in dns_names), *(f"IP:{ip}" for ip in ip_addresses)])
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(directory / "key.pem"),
                "-out", str(directory / "cert.pem"),
                "-days", "1", "-subj", f"/CN={dns_names[0]}",
                "-addext", f"subjectAltName={san}",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    # Garantir leitura pelo container não privilegiado (USER 10001:10001) mesmo quando criado por root
    directory.chmod(0o755)
    (directory / "cert.pem").chmod(0o644)
    (directory / "key.pem").chmod(0o644)
