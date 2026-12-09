"""Gera a baseline sintética do PERF-01 (somente dados fictícios) em um diretório novo.

131 empresas, 286 funcionários, 612 períodos de férias e 408 ASOs, mais um IdentityStore com um
administrador autorizado em todas as empresas. A senha é gerada na execução e gravada em
`meta.json` dentro do diretório de saída (fora do repositório).

Uso: python scripts/perf/synthetic_baseline.py --out DIR [--snapshot-version 1|3]
"""

import argparse
import json
import random
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
COMPANIES = range(1, 132)
EMPLOYEES, VACATIONS, CERTIFICATES = 286, 612, 408


def build_snapshot(version, *, now=None, rng=None):
    rng = rng or random.Random(1)
    now = now or datetime.now(UTC)
    today = now.date()
    counts = {code: 2 for code in COMPANIES}
    for code in list(COMPANIES)[: EMPLOYEES - 2 * len(COMPANIES)]:
        counts[code] += 1
    parts = {code: {"companies": [{"codi_emp": code, "nome_emp": f"Empresa Sintetica {code}"}], "employees": [],
                    "vacations": [], "certificates": []} for code in COMPANIES}
    pairs = []
    for code in COMPANIES:
        for number in range(1, counts[code] + 1):
            parts[code]["employees"].append({
                "codi_emp": code, "i_empregados": number, "i_filiais": 1, "nome": f"Pessoa {code}-{number}",
                "situacao_funcional": rng.choice(["ativo", "ativo", "afastado", None])})
            pairs.append((code, number))
    for k in range(VACATIONS):
        code, number = pairs[k % len(pairs)]
        n = k // len(pairs) + 1
        parts[code]["vacations"].append({
            "codi_emp": code, "i_empregados": number, "i_ferias_aquisitivos": n,
            "data_inicio": f"{2020 + n}-01-01", "data_fim": f"{2020 + n}-12-31",
            "limite_para_gozo": (today + timedelta(days=rng.randint(-50, 300))).isoformat(),
            "situacao": rng.choice([1, 1, 3, 2]), "dias_direito": 30,
            "dias_gozados": rng.choice([0, 10]), "dias_abono": 0})
    for k in range(CERTIFICATES):
        code, number = pairs[k % len(pairs)]
        n = k // len(pairs) + 1
        row = {"codi_emp": code, "i_empregados": number, "data": "2026-01-01",
               "tipo": rng.choice(["Admissional", "Periódico", "Demissional"]),
               "data_vencimento": (today + timedelta(days=rng.randint(-60, 300))).isoformat()}
        if version == 3:
            row.update(id_aso_origem=n, fonte_aso="monitoramento_saude")
        else:
            row["i_atestado_ocupacional"] = n
        parts[code]["certificates"].append(row)
    snapshot = {"snapshot_id": str(uuid4()), "version": version,
                "generated_at": (now - timedelta(minutes=5)).isoformat()}
    for table in ("companies", "employees", "vacations", "certificates"):
        snapshot[table] = [row for code in COMPANIES for row in parts[code][table]]
    if version == 3:
        snapshot["fonte_aso"] = "monitoramento_saude"
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--snapshot-version", type=int, choices=(1, 3), default=1)
    parser.add_argument("--src", type=Path, default=ROOT / "src", help="árvore src a usar (padrão: a do repositório)")
    args = parser.parse_args()
    sys.path.insert(0, str(args.src))
    from integracao_bd_dominio.identity_store import IdentityStore
    from integracao_bd_dominio.snapshots import import_company_snapshot

    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.iterdir()):
        parser.error("o diretório de saída deve estar vazio")
    snapshot = build_snapshot(args.snapshot_version)
    import_company_snapshot(args.out / "panel.sqlite3", snapshot, authorized_companies=tuple(COMPANIES),
                            verified_sha256=uuid4().hex * 2, allow_v3=True)
    password = secrets.token_urlsafe(18)
    store = IdentityStore.initialize(args.out / "identity.sqlite3")
    admin = store.bootstrap_admin("bench-admin", password)
    for module in ("vacations", "asos"):
        store.change_permission(admin.id, admin.id, module=module, grant=True)
    for code in COMPANIES:
        store.change_permission(admin.id, admin.id, company=code, grant=True)
    (args.out / "meta.json").write_text(json.dumps({
        "snapshot_version": args.snapshot_version, "login": "bench-admin", "password": password,
        "counts": {"companies": len(COMPANIES), "employees": len(snapshot["employees"]),
                   "vacations": len(snapshot["vacations"]), "certificates": len(snapshot["certificates"])}}), "utf-8")
    print(json.dumps({"out": str(args.out), **json.loads((args.out / "meta.json").read_text("utf-8"))["counts"],
                      "snapshot_version": args.snapshot_version, "panel_kib": (args.out / "panel.sqlite3").stat().st_size // 1024}))


if __name__ == "__main__":
    main()
