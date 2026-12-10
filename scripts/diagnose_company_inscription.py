"""Diagnóstico agregado, somente leitura, de bethadba.geempre.cgce_emp (UX-03).

Imprime exclusivamente contagens; nenhum valor de CPF/CNPJ é impresso, gravado ou transmitido.
Reutiliza, sem alterá-los, a release instalada: credenciais DPAPI da sincronização, verificador
SharedMemory (usuário EXTERNO, identidade do servidor/arquivo) e as travas da sincronização.
Execução manual, no Windows, como o usuário que configurou as credenciais, com a tarefa parada.
"""

import argparse
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path

SELECT = "SELECT codi_emp, cgce_emp FROM bethadba.geempre WHERE codi_emp IN ({}) ORDER BY codi_emp"
WEIGHTS = ((5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2), (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2))
SEPARATORS = re.compile(r"[.\-/\s]")
CATEGORIES = ("vazias_ou_nulas", "onze_digitos", "quatorze_digitos_numericos_dv_validos",
              "quatorze_digitos_numericos_dv_invalidos", "alfanumericas_dv_validos",
              "alfanumericas_dv_invalidos", "outros_formatos")


def check_digits_ok(value):
    """DV do CNPJ (módulo 11; caractere = código ASCII - 48, válido também para o formato alfanumérico)."""
    numbers = [ord(c) - 48 for c in value]
    for position, weights in enumerate(WEIGHTS):
        total = sum(n * w for n, w in zip(numbers, weights))
        remainder = total % 11
        if numbers[12 + position] != (0 if remainder < 2 else 11 - remainder):
            return False
    return True


def classify(raw):
    """Devolve (categoria, valor normalizado de 14 posições ou None, tinha_pontuacao)."""
    if raw is None:
        return "vazias_ou_nulas", None, False
    if type(raw) is not str:
        return "outros_formatos", None, False
    text = raw.strip()
    if not text:
        return "vazias_ou_nulas", None, False
    compact = SEPARATORS.sub("", text).upper()
    punctuated = compact != text
    if re.fullmatch(r"\d{11}", compact):
        return "onze_digitos", None, punctuated
    if re.fullmatch(r"\d{14}", compact):
        ok = check_digits_ok(compact) and len(set(compact)) > 1
        return ("quatorze_digitos_numericos_dv_validos" if ok else "quatorze_digitos_numericos_dv_invalidos"), compact, punctuated
    if re.fullmatch(r"[0-9A-Z]{12}\d{2}", compact):
        ok = check_digits_ok(compact)
        return ("alfanumericas_dv_validos" if ok else "alfanumericas_dv_invalidos"), compact, punctuated
    return "outros_formatos", None, punctuated


def summarize(rows, scope, column):
    codes = [row[0] for row in rows]
    if (any(type(code) is not int or code not in scope for code in codes) or len(set(codes)) != len(codes)):
        raise ValueError("resultado fora do escopo")
    counts = dict.fromkeys(CATEGORIES, 0)
    punctuated_total, full = 0, Counter()
    for _, raw in rows:
        category, normalized, punctuated = classify(raw)
        counts[category] += 1
        punctuated_total += punctuated
        if normalized is not None:
            full[normalized] += 1
    duplicates = [n for n in full.values() if n > 1]
    report = {"empresas_no_escopo": len(scope), "empresas_consultadas": len(rows),
              "empresas_nao_encontradas": len(scope) - len(rows), **counts,
              "com_pontuacao_ou_espacos_nas_bordas": punctuated_total,
              "cnpjs_completos_duplicados": len(duplicates),
              "empresas_com_cnpj_duplicado": sum(duplicates), "coluna": column}
    if sum(counts.values()) != len(rows):
        raise ValueError("totais divergentes")
    return report


def column_metadata(connection):
    """Tipo e comprimento declarados no catálogo ODBC (metadados, não dados)."""
    cursor = connection.cursor()
    try:
        rows = cursor.columns(table="geempre", schema="bethadba", column="cgce_emp").fetchall()
        if len(rows) != 1:
            return {"tipo_declarado": "indisponivel", "comprimento_declarado": None}
        return {"tipo_declarado": str(rows[0].type_name).lower(), "comprimento_declarado": int(rows[0].column_size)}
    except Exception:  # noqa: BLE001 - metadado opcional; não expõe diagnóstico do driver
        return {"tipo_declarado": "indisponivel", "comprimento_declarado": None}
    finally:
        cursor.close()


def collect(connection, scope):
    column = column_metadata(connection)
    cursor = connection.cursor()
    try:
        cursor.execute(SELECT.format(",".join("?" * len(scope))), tuple(sorted(scope)))
        rows = [tuple(row) for row in cursor.fetchmany(len(scope) + 1)]
    finally:
        cursor.close()
    if len(rows) > len(scope) or any(len(row) != 2 for row in rows):
        raise ValueError("resultado inválido")
    return summarize(rows, set(scope), column)


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True, help=r"Ex.: C:\IBD\production\release-0872436")
    parser.add_argument("--empresas-arquivo", type=Path, required=True, help="empresas.csv do pacote (131 códigos)")
    parser.add_argument("--credenciais", type=Path, default=None)
    parser.add_argument("--execucao-autorizada", action="store_true")
    args = parser.parse_args(argv)
    if not args.execucao_autorizada:
        print("INCONCLUSIVO: execucao nao autorizada; nenhuma conexao aberta.")
        return 2
    stage = "preparacao"
    try:
        release = args.release.resolve()
        sys.path.insert(0, str(release / "src"))
        from integracao_bd_dominio.config import parse_extraction_companies
        scope = parse_extraction_companies(args.empresas_arquivo.read_text(encoding="ascii").strip())
        sync = _load(release / "scripts" / "sync_operacional_windows.py", "ibd_sync_diag")
        sup = _load(release / "scripts" / "supervise_sqlanywhere17_metadata.py", "ibd_sup_diag")
        verifier = sup._load_verifier()
        credentials_path = (args.credenciais or sync.default_credentials_path()).expanduser().resolve()
        stage = "travas"
        with (sup.SingleExecutionLock(sync.DEFAULT_LOCK_NAME),
              sync._CrossSessionFileLock(credentials_path.parent / ".ibd-sync-operacional.lock")):
            stage = "credenciais"
            creds = sync.load_dpapi_credentials(credentials_path)
            stage = "conexao_e_consulta"
            import pyodbc
            report = verifier.run_shmem(
                pyodbc.connect, server=creds["server"], database=creds["database"],
                file_identity=creds["file_identity"], uid=creds["uid"], pwd=creds["pwd"],
                _collector=lambda connection: collect(connection, scope))
        print(json.dumps({"status": "CONCLUIDO", **report}, sort_keys=True))
        return 0
    except Exception as error:  # noqa: BLE001 - nunca imprimir mensagem do driver, caminhos ou valores
        code = getattr(error, "code", None)
        reason = code if type(code) is str and re.fullmatch(r"[a-z_]{1,60}", code) else type(error).__name__
        print(json.dumps({"status": "INCONCLUSIVO", "etapa": stage, "motivo": reason}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
