"""Homologação integrada sintética ME-05 (multiempresa) via Compose local.

Cadeia real: publicação HTTPS (proxy TLS interno) -> https-receiver -> inbox -> importer
(network_mode=none) -> SQLite persistente -> web autenticado (modo individual) e PDFs.
Dados exclusivamente sintéticos; nenhuma porta publicada; sem VPS, banco real ou CD.
Valida AC-01 a AC-16 (parte integrada) e a ativação explícita por IBD_IMPORT_COMPANIES.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from a1_common import (  # noqa: E402
    APP_INIT_SCRIPT, AUX_INIT_SCRIPT, COMPONENTS, PRE_DEPLOY_VERIFY_SCRIPT, RECEIVER_INIT_SCRIPT,
    create_tls, run_cmd,
)
from smoke_a1_compose import COMPOSE_FILE, TLS_PROXY_SCRIPT, wait_healthy  # noqa: E402

USERS = {"synthetic": (1, 2, 3, 4), "scope1": (1,), "scope12": (1, 2), "noscope": ()}
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(condition), detail))
    print(f"{'PASS' if condition else 'FAIL'} {name}{(' :: ' + detail) if detail and not condition else ''}", flush=True)


SEND_SCRIPT = r"""
import json, os
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from integracao_bd_dominio import https_client, sftp_payload

today = datetime.now(UTC).date()
ids = []
for spec in json.loads(os.environ["IBD_ME05_SPECS"]):
    comps, emps, vacs, certs = [], [], [], []
    for code, info in sorted((int(k), v) for k, v in spec["companies"].items()):
        comps.append({"codi_emp": code, "nome_emp": info["name"]})
        for n in range(1, info.get("employees", 1) + 1):
            emps.append({"codi_emp": code, "i_empregados": n, "i_filiais": 1,
                         "nome": f"Pessoa {code}-{n}", "situacao_funcional": "ativo"})
            vacs.append({"codi_emp": code, "i_empregados": n, "i_ferias_aquisitivos": 1, "data_inicio": None,
                         "data_fim": None, "limite_para_gozo": (today + timedelta(days=10)).isoformat()})
            certs.append({"codi_emp": code, "i_empregados": n, "id_aso_origem": 1, "fonte_aso": "monitoramento_saude",
                          "data": "2026-01-01", "tipo": "1", "data_vencimento": (today - timedelta(days=5)).isoformat()})
    value = {"snapshot_id": str(uuid4()), "version": 3, "generated_at": spec["generated_at"],
             "fonte_aso": "monitoramento_saude", "companies": comps, "employees": emps,
             "vacations": vacs, "certificates": certs}
    result = https_client.send(
        sftp_payload.from_private_snapshot(value, allow_v3=True),
        url="https://ibd-smoke-proxy:8443/ingest", sender_id="synthetic", key_id="smoke-key",
        secret=bytes.fromhex(os.environ["IBD_A1_MACHINE_HEX"]), allow_v3=True, cafile="/tls/cert.pem")
    assert result == "published", result
    ids.append(value["snapshot_id"])
print("IDS=" + json.dumps(ids))
"""

INSPECT_SCRIPT = r"""
import json
from integracao_bd_dominio import snapshots
d = snapshots.load_snapshot('/panel/painel.sqlite3', allow_v3=True)
print("PANEL=" + json.dumps({
    "snapshot_id": d["snapshot_id"],
    "companies": {str(c["codi_emp"]): c["nome_emp"] for c in d["companies"]},
    "employees": sorted(f'{e["codi_emp"]}:{e["nome"]}' for e in d["employees"]),
    "has_state": "company_state" in d,
    "state": {str(s["codi_emp"]): [s["snapshot_id"], s["generated_at"], s["imported_at"]] for s in d.get("company_state", [])},
}, sort_keys=True))
"""

CUSTODY_SCRIPT = r"""
import json, os
out = {}
for name in sorted(os.listdir('/custody')):
    d = os.path.join('/custody', name)
    if not os.path.isdir(d):
        continue
    for state in ('imported', 'duplicate', 'superseded', 'rejected'):
        f = os.path.join(d, state + '.json')
        if os.path.exists(f):
            record = json.load(open(f))
            out[name] = {"state": state, "reason": record.get("reason"), "snapshot_id": record.get("snapshot_id")}
print("CUSTODY=" + json.dumps(out))
"""

WEB_SCRIPT = r"""
import base64, http.client, json, os, re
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
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=15)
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
token = re.search(r'name="csrf" value="([^"]+)"', body.decode()).group(1)
status, _ = request("POST", "/login", {"user": os.environ["IBD_ME05_LOGIN"], "password": os.environ["IBD_A1_WEB_PASS"], "csrf": token})
out = {"login": status}
for path in json.loads(os.environ["IBD_ME05_PATHS"]):
    status, body = request("GET", path)
    out[path] = {"status": status, "data": base64.b64encode(body).decode()}
print("WEB=" + json.dumps(out))
"""


def pdf_or_html(entry: dict) -> str:
    raw = base64.b64decode(entry["data"])
    if raw.startswith(b"%PDF"):
        from pypdf import PdfReader
        return " ".join(page.extract_text() for page in PdfReader(BytesIO(raw)).pages)
    return raw.decode("utf-8", "replace")


def main() -> int:  # noqa: C901 - roteiro linear de homologação
    parser = argparse.ArgumentParser(description="Homologação integrada sintética ME-05")
    parser.add_argument("--image", required=True)
    parser.add_argument("--evidence", help="Arquivo JSON para gravar o resultado")
    args = parser.parse_args()
    docker = shutil.which("docker") or ""
    if not docker:
        raise RuntimeError("docker CLI não encontrado")
    run_cmd(docker, ["image", "inspect", args.image], label="inspect image", capture=True)
    image_id = run_cmd(docker, ["image", "inspect", args.image, "--format", "{{.Id}}"], label="image id", capture=True).strip()

    suffix = uuid4().hex[:8]
    project, network = f"ibd-me05-{suffix}", f"ibd-me05-{suffix}-net"
    volumes = {name: f"ibd-me05-{suffix}-{name}" for name in COMPONENTS}
    machine_hex, web_pass = secrets.token_hex(32), secrets.token_urlsafe(18)
    now = datetime.now(UTC)

    def at(minutes_ago: int) -> str:
        return (now - timedelta(minutes=minutes_ago)).isoformat()

    proxy_cid = None
    compose_base: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"{project}-") as tmp:
        temp = Path(tmp)
        tls_dir = temp / "tls"
        tls_dir.mkdir()
        create_tls(tls_dir)
        (tls_dir / "proxy.py").write_text(TLS_PROXY_SCRIPT, encoding="utf-8")
        session_file = temp / "session_secret"
        session_file.write_text(secrets.token_urlsafe(48), encoding="ascii")
        env_file = temp / "me05.env"
        base_env = {
            "IBD_IMAGE": args.image, "IBD_PROXY_NETWORK": network, "IBD_TRUSTED_PROXY_IP": "127.0.0.1",
            "IBD_RECEIVER_VOLUME": volumes["receiver"], "IBD_INBOX_VOLUME": volumes["inbox"],
            "IBD_INGESTION_VOLUME": volumes["ingestion"], "IBD_RECEIPTS_VOLUME": volumes["receipts"],
            "IBD_MACHINE_SECRET_VOLUME": volumes["machine"], "IBD_PANEL_VOLUME": volumes["panel"],
            "IBD_IDENTITY_VOLUME": volumes["identity"], "IBD_BACKUP_VOLUME": volumes["backups"],
            "IBD_IDENTITY_BACKUP_VOLUME": volumes["identity-backups"], "IBD_CUSTODY_VOLUME": volumes["custody"],
            "IBD_SESSION_SECRET_FILE": str(session_file), "IBD_ALLOW_SNAPSHOT_V3": "yes",
        }

        def set_scope(scope: str | None) -> None:
            env = dict(base_env)
            if scope is not None:
                env["IBD_IMPORT_COMPANIES"] = scope
            env_file.write_text("\n".join(f"{k}={v}" for k, v in env.items()) + "\n", encoding="utf-8")

        set_scope(None)
        compose_file = COMPOSE_FILE
        compose_text = compose_file.read_text(encoding="utf-8")
        external = '"external":true' in compose_text or '"external": true' in compose_text
        compose_base = ["compose", "-p", project, "--env-file", str(env_file), "-f", str(compose_file)]

        def send(specs: list[dict]) -> list[str]:
            out = run_cmd(docker, [
                "run", "--rm", "--pull=never", "--network", network,
                "-e", f"IBD_A1_MACHINE_HEX={machine_hex}", "-e", "IBD_ME05_SPECS=" + json.dumps(specs),
                "--mount", f"type=bind,source={tls_dir.resolve()},target=/tls,readonly",
                args.image, "python", "-c", SEND_SCRIPT], label="publish snapshots", capture=True)
            return json.loads(re.search(r"IDS=(.*)", out).group(1))

        def run_importer(scope: str | None) -> int:
            set_scope(scope)
            out = run_cmd(docker, [*compose_base, "--profile", "importer", "run", "--rm", "importer"],
                          label="run importer", capture=True)
            return int(re.search(r"Snapshots novos importados: (\d+)", out).group(1))

        def inspect() -> dict:
            out = run_cmd(docker, ["run", "--rm", "--pull=never", "--network", "none", "--user", "10001:10001",
                                   "-v", f"{volumes['panel']}:/panel:ro", args.image, "python", "-c", INSPECT_SCRIPT],
                          label="inspect panel", capture=True)
            return json.loads(re.search(r"PANEL=(.*)", out).group(1))

        def custody() -> dict:
            out = run_cmd(docker, ["run", "--rm", "--pull=never", "--network", "none", "--user", "10002:10002",
                                   "-v", f"{volumes['custody']}:/custody:ro", args.image, "python", "-c", CUSTODY_SCRIPT],
                          label="inspect custody", capture=True)
            return json.loads(re.search(r"CUSTODY=(.*)", out).group(1))

        def names(panel: dict) -> dict:
            return {int(k): v for k, v in panel["companies"].items()}

        try:
            if external:
                for volume in volumes.values():
                    run_cmd(docker, ["volume", "create", volume], label="create volume", capture=True)
                run_cmd(docker, ["network", "create", "--internal", network], label="create network", capture=True)
            else:
                run_cmd(docker, [*compose_base, "--profile", "importer", "--profile", "maintenance", "create"],
                        label="create compose resources", capture=True)
            run_cmd(docker, [*compose_base, "--profile", "importer", "--profile", "maintenance", "config", "--quiet"],
                    label="validate compose config")
            check("compose: IBD_IMPORT_COMPANIES presente no importer (vazio = legado)",
                  "IBD_IMPORT_COMPANIES" in compose_text)

            receiver_init = RECEIVER_INIT_SCRIPT.replace('"companies": [1, 2]', '"companies": [1, 2, 3, 4]')
            assert receiver_init != RECEIVER_INIT_SCRIPT
            grants = (
                "for c in (1, 2, 3, 4):\n    s.change_permission(u.id, u.id, company=c, grant=True)\n"
                "for login, comps in (('scope1', (1,)), ('scope12', (1, 2)), ('noscope', ())):\n"
                "    n = s.create_user(u.id, login, os.environ['IBD_A1_WEB_PASS'])\n"
                "    for m in ('vacations', 'asos'):\n        s.change_permission(u.id, n.id, module=m, grant=True)\n"
                "    for c in comps:\n        s.change_permission(u.id, n.id, company=c, grant=True)\n"
            )
            app_init = APP_INIT_SCRIPT.replace("s.change_permission(u.id, u.id, company=1, grant=True)\n", grants)
            assert app_init != APP_INIT_SCRIPT
            for label, script, env, mounts in (
                ("init receiver state", receiver_init, [f"IBD_A1_MACHINE_HEX={machine_hex}"],
                 [("inbox", "/inbox"), ("ingestion", "/ingestion"), ("receipts", "/receipts"), ("machine", "/machine")]),
                ("init app state", app_init, [f"IBD_A1_WEB_PASS={web_pass}"],
                 [("receiver", "/receiver"), ("panel", "/panel"), ("identity", "/identity")]),
                ("init aux", AUX_INIT_SCRIPT, [],
                 [("custody", "/custody"), ("backups", "/backups"), ("identity-backups", "/identity-backups")]),
            ):
                cmd = ["run", "--rm", "--pull=never", "--network", "none", "--user", "0:0"]
                for item in env:
                    cmd += ["-e", item]
                for vol, target in mounts:
                    cmd += ["-v", f"{volumes[vol]}:{target}"]
                run_cmd(docker, [*cmd, args.image, "python", "-c", script], label=label, capture=True)
            run_cmd(docker, ["run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                             *sum((["-v", f"{volumes[v]}:{t}:ro"] for v, t in (
                                 ("inbox", "/inbox"), ("ingestion", "/ingestion"), ("receipts", "/receipts"),
                                 ("machine", "/machine"), ("receiver", "/receiver"), ("panel", "/panel"),
                                 ("identity", "/identity"), ("custody", "/custody"))), []),
                             args.image, "python", "-c", PRE_DEPLOY_VERIFY_SCRIPT], label="verify state", capture=True)

            run_cmd(docker, [*compose_base, "up", "-d", "https-receiver"], label="start receiver", capture=True)
            receiver_id = run_cmd(docker, [*compose_base, "ps", "-q", "https-receiver"], label="receiver id", capture=True).strip()
            wait_healthy(docker, receiver_id, "https-receiver")
            proxy_cid = run_cmd(docker, ["run", "-d", "--pull=never", "--name", f"{project}-proxy", "--network", network,
                                         "--network-alias", "ibd-smoke-proxy", "--mount",
                                         f"type=bind,source={tls_dir.resolve()},target=/tls,readonly",
                                         args.image, "python", "/tls/proxy.py"], label="proxy", capture=True).strip()

            # ---- Fase A: operação legada (sem escopo no receptor) -------------------------------------
            send([{"generated_at": at(600), "companies": {"1": {"name": "Alfa"}, "2": {"name": "Beta"}}}])
            check("A1 legado: importa snapshot e mantém duas empresas", run_importer(None) == 1 and names(inspect()) == {1: "Alfa", 2: "Beta"})
            send([{"generated_at": at(590), "companies": {"1": {"name": "Alfa A2"}}}])
            panel = run_importer(None), inspect()
            check("AC-01 legado: substituição integral preservada e sem estado por empresa",
                  panel[0] == 1 and names(panel[1]) == {1: "Alfa A2"} and panel[1]["has_state"] is False)

            # ---- Fase B: importação multiempresa ativada explicitamente ---------------------------------
            scope = "1,2,3"
            send([{"generated_at": at(500), "companies": {"1": {"name": "Alfa B"}, "2": {"name": "Beta B"}, "3": {"name": "Gama B"}}}])
            panel = run_importer(scope), inspect()
            state_b = panel[1]["state"]
            check("AC-02 três empresas (IDs locais coincidentes) completas e separadas",
                  panel[0] == 1 and names(panel[1]) == {1: "Alfa B", 2: "Beta B", 3: "Gama B"}
                  and panel[1]["employees"] == ["1:Pessoa 1-1", "2:Pessoa 2-1", "3:Pessoa 3-1"] and set(state_b) == {"1", "2", "3"})

            send([{"generated_at": at(400), "companies": {"1": {"name": "Alfa C"}, "3": {"name": "Gama C"}}}])
            panel = run_importer(scope), inspect()
            check("AC-03/AC-14 falha isolada na empresa 2: 1 e 3 atualizadas, 2 preservada e data não avança",
                  panel[0] == 1 and names(panel[1]) == {1: "Alfa C", 2: "Beta B", 3: "Gama C"}
                  and panel[1]["state"]["2"] == state_b["2"] and panel[1]["state"]["1"][1] != state_b["1"][1])

            send([{"generated_at": at(300), "companies": {"2": {"name": "Beta D"}}}])
            panel = run_importer(scope), inspect()
            check("AC-04 recuperação da empresa 2 sem perda das demais",
                  panel[0] == 1 and names(panel[1]) == {1: "Alfa C", 2: "Beta D", 3: "Gama C"}
                  and panel[1]["state"]["2"][1] != state_b["2"][1])

            send([{"generated_at": at(200), "companies": {"3": {"name": "Gama E", "employees": 0}}}])
            panel = run_importer(scope), inspect()
            check("AC-05 empresa válida sem funcionários: estado vazio só nessa empresa",
                  panel[0] == 1 and names(panel[1]) == {1: "Alfa C", 2: "Beta D", 3: "Gama E"}
                  and panel[1]["employees"] == ["1:Pessoa 1-1", "2:Pessoa 2-1"])
            before = inspect()

            send([
                {"generated_at": at(100), "companies": {"1": {"name": "Alfa X"}, "4": {"name": "Delta"}}},   # AC-09
                {"generated_at": at(700), "companies": {"1": {"name": "Alfa Velho"}}},                       # AC-08 antigo
                {"generated_at": at(200), "companies": {"3": {"name": "Gama Conflito", "employees": 0}}},    # AC-08 conflito
                {"generated_at": at(200), "companies": {"3": {"name": "Gama E", "employees": 0}}},           # AC-08 duplicado
            ])
            imported = run_importer(scope)
            after = inspect()
            states = [v for k, v in custody().items()]
            reasons = sorted(v["reason"] for v in states if v["state"] == "rejected")
            count = {s: sum(v["state"] == s for v in states) for s in ("imported", "duplicate", "superseded", "rejected")}
            check("AC-08/AC-09 fora de escopo, antigo e conflito rejeitados/ignorados sem mutação; duplicado idempotente",
                  imported == 0 and after == before
                  and reasons == ["company_content_conflict", "company_out_of_scope"] and count["superseded"] == 1,
                  f"imported={imported} custody={count} reasons={reasons}")
            check("AC-15 reprocessamento: nada novo e estado idêntico", run_importer(scope) == 0 and inspect() == after)

            send([{"generated_at": at(50), "companies": {"3": {"name": "Gama F"}}}])
            check("repovoa empresa 3 para os testes de interface", run_importer(scope) == 1 and names(inspect()) == {1: "Alfa C", 2: "Beta D", 3: "Gama F"})

            # ---- AC-10: falha real durante a importação (painel somente leitura) e recuperação -----------
            send([{"generated_at": at(40), "companies": {"1": {"name": "Alfa G"}, "2": {"name": "Beta G"}}}])
            frozen = inspect()
            failing = subprocess.run(
                [docker, "run", "--rm", "--pull=never", "--network", "none", "--user", "10002:10002",
                 "-e", "IBD_INBOX_SENDER_UID=10003", "-e", "IBD_INBOX_SHARED_GID=10003",
                 "-e", "IBD_RECEIVER_STATE_DIR=/receiver/control", "-e", "IBD_RECEIVER_CUSTODY_DIR=/custody",
                 "-e", "IBD_CUSTODY_RECEIPTS_DIR=/receipts", "-e", "IBD_SQLITE_READ_GID=10001",
                 "-e", "IBD_ALLOW_SNAPSHOT_V3=yes", "-e", f"IBD_IMPORT_COMPANIES={scope}",
                 "-v", f"{volumes['receiver']}:/receiver", "-v", f"{volumes['inbox']}:/receiver/inbox",
                 "-v", f"{volumes['custody']}:/custody", "-v", f"{volumes['receipts']}:/receipts",
                 "-v", f"{volumes['panel']}:/panel:ro", args.image, "python", "-m", "integracao_bd_dominio.sync",
                 "--inbox", "/receiver/inbox", "--database", "/panel/painel.sqlite3"],
                cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            check("AC-10 falha de gravação durante a importação: erro sinalizado e painel idêntico (nada parcial)",
                  failing.returncode != 0 and inspect() == frozen, f"rc={failing.returncode}")
            check("AC-10 recuperação: nova rodada aplica o snapshot pendente integralmente",
                  run_importer(scope) == 1 and names(inspect()) == {1: "Alfa G", 2: "Beta G", 3: "Gama F"})

            # ---- Fase C: interface autenticada ---------------------------------------------------------
            run_cmd(docker, [*compose_base, "up", "-d", "web"], label="start web", capture=True)
            web_id = run_cmd(docker, [*compose_base, "ps", "-q", "web"], label="web id", capture=True).strip()
            wait_healthy(docker, web_id, "web")

            def web(login: str, paths: list[str]) -> dict:
                out = run_cmd(docker, ["run", "--rm", "--pull=never", "--network", f"container:{web_id}",
                                       "-e", f"IBD_A1_WEB_PASS={web_pass}", "-e", f"IBD_ME05_LOGIN={login}",
                                       "-e", "IBD_ME05_PATHS=" + json.dumps(paths), args.image, "python", "-c", WEB_SCRIPT],
                               label=f"web {login}", capture=True)
                return json.loads(re.search(r"WEB=(.*)", out).group(1))

            paths = ["/", "/?company=2", "/vacations", "/vacations?company=1", "/vacations?company=2", "/vacations?company=3",
                     "/asos?company=1", "/asos?company=2", "/asos?company=3", "/vacations.pdf?company=1",
                     "/vacations.pdf?company=2", "/vacations.pdf?company=3", "/asos.pdf?company=1",
                     "/asos.pdf?company=2", "/asos.pdf?company=3", "/vacations?company=1&company=2", "/asos?company=99"]

            def visible(result: dict) -> set[int]:
                seen = set()
                for path, entry in result.items():
                    if path == "login":
                        continue
                    text = pdf_or_html(entry)
                    seen |= {int(code) for code in re.findall(r"Pessoa (\d)-1", text)}
                return seen

            expectations = {"synthetic": {1, 2, 3}, "scope1": {1}, "scope12": {1, 2}, "noscope": set()}
            for login, expected in expectations.items():
                result = web(login, paths)
                check(f"AC-11/AC-12 usuário {login}: login ok e dados visíveis apenas das empresas {sorted(expected) or 'nenhuma'}",
                      result["login"] == 303 and visible(result) == expected, f"visto={sorted(visible(result))}")
                if login == "scope1":
                    pdf2 = pdf_or_html(result["/vacations.pdf?company=2"])
                    check("AC-12 scope1: URL/PDF de empresa alheia sem dados nem nome", "Pessoa 2-1" not in pdf2 and "Beta" not in pdf2
                          and "Beta" not in pdf_or_html(result["/?company=2"]) and "Gama F" not in pdf_or_html(result["/"]))
                if login == "synthetic":
                    own = pdf_or_html(result["/asos.pdf?company=2"])
                    dash = pdf_or_html(result["/?company=2"])
                    check("AC-13 troca de empresa: identificação, dados e PDF coerentes",
                          "Empresa selecionada: <strong>Beta G</strong>" in dash and "Pessoa 2-1" in own and "Pessoa 1-1" not in own)
                    check("AC-17 tabela de atualização por empresa exibida para múltiplas empresas",
                          "Atualização por empresa" in pdf_or_html(result["/"]))

            # ---- Fase D: persistência após reinício ---------------------------------------------------
            run_cmd(docker, [*compose_base, "restart", "web"], label="restart web", capture=True)
            wait_healthy(docker, web_id, "web")
            check("AC-15 reinício do web: dados e escopo persistem", visible(web("scope12", ["/vacations", "/asos?company=2"])) == {1, 2})
        finally:
            if proxy_cid:
                subprocess.run([docker, "rm", "-f", proxy_cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if compose_base:
                subprocess.run([docker, *compose_base, "--profile", "importer", "--profile", "maintenance", "down", "-v",
                                "--remove-orphans"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run([docker, "network", "rm", network], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for volume in volumes.values():
                subprocess.run([docker, "volume", "rm", "-f", volume], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    failed = [name for name, ok, _ in RESULTS if not ok]
    summary = {"image": args.image, "image_id": image_id, "generated_at": datetime.now(UTC).isoformat(),
               "results": [{"check": n, "pass": ok} for n, ok, _ in RESULTS], "failed": failed}
    if args.evidence:
        Path(args.evidence).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"ME05_INTEGRATED_SMOKE={'PASS' if not failed else 'FAIL'} ({len(RESULTS) - len(failed)}/{len(RESULTS)})", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
