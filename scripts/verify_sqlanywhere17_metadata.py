"""Homologação opt-in de metadados SQL Anywhere; não lê dados de negócio."""

import argparse
import getpass
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

OWNER = "bethadba"
MAX_ROWS = 512
STATEMENT_TIMEOUT = 15
EXPECTED = {
    "geempre": {"codi_emp": "integer", "nome_emp": "text"},
    "foempregados": {"codi_emp": "integer", "i_empregados": "integer", "i_filiais": "integer", "nome": "text", "matricula": "text_or_integer", "admissao": "date"},
    "fofiliais": {"codi_emp": "integer", "i_filiais": "integer", "nome": "text"},
    "foafastamentos": {"codi_emp": "integer", "i_empregados": "integer", "i_afastamentos": "integer", "data_real": "date", "data_fim": "date"},
    "foempregados_atestados_ocupacionais": {"codi_emp": "integer", "i_empregados": "integer", "i_atestado_ocupacional": "integer", "data": "date", "tipo": "text_or_integer", "data_vencimento": "date"},
    "foferias_aquisitivos": {"codi_emp": "integer", "i_empregados": "integer", "i_ferias_aquisitivos": "integer", "data_inicio": "date", "data_fim": "date", "limite_para_gozo": "date", "dias_direito": "number", "dias_gozados": "number", "dias_abono": "number", "situacao": "text_or_integer"},
}
EXPECTED_KEYS = {
    "geempre": ("codi_emp",),
    "foempregados": ("codi_emp", "i_empregados"),
    "fofiliais": ("codi_emp", "i_filiais"),
    "foempregados_atestados_ocupacionais": ("codi_emp", "i_empregados", "i_atestado_ocupacional"),
    "foferias_aquisitivos": ("codi_emp", "i_empregados", "i_ferias_aquisitivos"),
}
RELATIONS = {
    "empregado_empresa": ("foempregados", "geempre", (("codi_emp", "codi_emp"),)),
    "empregado_filial": ("foempregados", "fofiliais", (("codi_emp", "codi_emp"), ("i_filiais", "i_filiais"))),
    "afastamento_empregado": ("foafastamentos", "foempregados", (("codi_emp", "codi_emp"), ("i_empregados", "i_empregados"))),
    "aso_empregado": ("foempregados_atestados_ocupacionais", "foempregados", (("codi_emp", "codi_emp"), ("i_empregados", "i_empregados"))),
    "ferias_empregado": ("foferias_aquisitivos", "foempregados", (("codi_emp", "codi_emp"), ("i_empregados", "i_empregados"))),
}
TYPE_FAMILIES = {
    "integer": {"tinyint", "smallint", "integer", "int", "bigint", "unsigned int", "unsigned integer", "unsigned smallint", "unsigned bigint"},
    "text": {"char", "varchar", "long varchar", "nchar", "nvarchar", "long nvarchar"},
    "date": {"date", "timestamp", "datetime"},
    "number": {"decimal", "numeric", "float", "double", "real", "smallint", "integer", "int", "bigint", "tinyint"},
}


def _family(type_name, expected):
    name = type_name.strip().lower() if isinstance(type_name, str) else ""
    if name not in set().union(*TYPE_FAMILIES.values()):
        return "INCONCLUSIVO"
    allowed = TYPE_FAMILIES["text"] | TYPE_FAMILIES["integer"] if expected == "text_or_integer" else TYPE_FAMILIES[expected]
    return "CONFIRMADO" if name in allowed else "DIVERGENTE"


def _rows(cursor):
    rows = cursor.fetchmany(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("limite de metadados excedido")
    return rows


def _name(value):
    return value.lower() if isinstance(value, str) else ""


def collect(connection):
    """Consulta somente APIs ODBC de metadados e devolve resultado sanitizado."""
    cursor = connection.cursor()
    tables, foreign = {}, {}
    try:
        for table, fields in EXPECTED.items():
            try:
                rows = _rows(cursor.tables(table=table, schema=OWNER, tableType="TABLE"))
                matches = [r for r in rows if _name(r[1]) == OWNER and _name(r[2]) == table and _name(r[3]) == "table"]
                if len(matches) != 1:
                    tables[table] = {"estado": "INCONCLUSIVO", "motivo": "tabela_nao_confirmada"}
                    continue
                columns = _rows(cursor.columns(table=table, schema=OWNER))
                found = {}
                for row in columns:
                    # SQLColumns pode interpretar '_' como curinga ODBC.
                    if _name(row[1]) != OWNER or _name(row[2]) != table:
                        continue
                    key = _name(row[3])
                    if key in found:
                        raise ValueError("coluna duplicada")
                    found[key] = row
                compared = {}
                for name, kind in fields.items():
                    if name not in found:
                        compared[name] = {"estado": "INCONCLUSIVO", "motivo": "coluna_nao_observada"}
                    else:
                        row = found[name]
                        nullability = ({0: "NAO_NULO", 1: "NULO_PERMITIDO"}.get(row[10], "INCONCLUSIVO")
                                       if type(row[10]) is int else "INCONCLUSIVO")
                        observed = row[5].strip().lower() if isinstance(row[5], str) else ""
                        if observed not in set().union(*TYPE_FAMILIES.values()):
                            observed = "OUTRO_OU_DESCONHECIDO"
                        compared[name] = {"estado": _family(row[5], kind), "tipo_esperado": kind,
                                          "tipo_observado": observed, "nulidade": nullability}
                pkrows = _rows(cursor.primaryKeys(table=table, schema=OWNER))
                if any(_name(r[1]) != OWNER or _name(r[2]) != table for r in pkrows):
                    raise ValueError("chave fora do escopo")
                seq = [(r[4], _name(r[3])) for r in pkrows]
                if any(type(n) is not int or n < 1 for n, _ in seq) or sorted(n for n, _ in seq) != list(range(1, len(seq) + 1)):
                    raise ValueError("ordem de chave inválida")
                actual_key = tuple(name for _, name in sorted(seq))
                candidate = EXPECTED_KEYS.get(table)
                pk = "INCONCLUSIVO" if candidate is None or not actual_key else ("CONFIRMADO" if actual_key == candidate else "DIVERGENTE")
                tables[table] = {"estado": "CONFIRMADO", "colunas": compared, "chave_primaria_candidata": pk}
                fkrows = _rows(cursor.foreignKeys(foreignTable=table, foreignSchema=OWNER))
                groups = {}
                for row in fkrows:
                    if _name(row[5]) != OWNER or _name(row[6]) != table:
                        raise ValueError("relacionamento fora do escopo")
                    if _name(row[1]) != OWNER or _name(row[2]) not in EXPECTED:
                        continue
                    if not isinstance(row[11], str) or not row[11]:
                        continue  # Sem identidade da FK não é possível agrupar com segurança.
                    key = (row[11], _name(row[2]))
                    groups.setdefault(key, []).append((row[8], _name(row[7]), _name(row[3])))
                foreign[table] = groups
            except Exception:
                # Sem detalhes do driver, que podem conter identificadores ou credenciais.
                tables[table] = {"estado": "INCONCLUSIVO", "motivo": "consulta_de_metadados_falhou"}
                foreign.pop(table, None)
        relations = {}
        for label, (source, target, pairs) in RELATIONS.items():
            groups = foreign.get(source)
            if groups is None:
                relations[label] = "INCONCLUSIVO"
                continue
            matches = []
            for (_, dest), cols in groups.items():
                seq = [item[0] for item in cols]
                if dest == target and all(type(n) is int and n > 0 for n in seq) and sorted(seq) == list(range(1, len(seq) + 1)):
                    matches.append(tuple((fk, pk) for _, fk, pk in sorted(cols)))
            relations[label] = "CONFIRMADO" if pairs in matches else "INCONCLUSIVO"
        return {"tabelas": tables, "relacionamentos": relations}
    finally:
        cursor.close()


def _token(value, *, pattern):
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError("parâmetro inválido")
    return value


def _path(value, expected_hash):
    # O caminho é interpolado em ENC=TLS(...); delimitações ODBC e controles
    # permanecem proibidos, mesmo quando o sistema de arquivos os aceita.
    if (not isinstance(value, str) or not value or any(
        ch not in "_ .:/\\-" and unicodedata.category(ch)[0] not in {"L", "M", "N"}
        for ch in value
    )):
        raise ValueError("parâmetro inválido")
    if not isinstance(expected_hash, str) or re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash) is None:
        raise ValueError("hash inválido")
    path = Path(value)
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")) or ".." in path.parts:
        raise ValueError("caminho inválido")
    if os.name == "nt" and (len(path.drive) != 2 or path.drive[1] != ":" or ":" in value[2:]):
        raise ValueError("caminho inválido")
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise ValueError("caminho redirecionado")
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError("certificado inválido")
    content = path.read_bytes()
    if len(content) > 65536 or hashlib.sha256(content).hexdigest() != expected_hash.lower():
        raise ValueError("hash divergente")
    return str(path)


def run(connect, *, server, database, host, port, ca, ca_sha256, certificate, file_identity, uid, pwd):
    """Abre conexão com destino explícito, confirma identidade/TLS e fecha sempre."""
    server = _token(server, pattern=r"[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*")
    database = _token(database, pattern=r"[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*")
    host = _token(host, pattern=r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
    certificate = _token(certificate, pattern=r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
    ca = _path(ca, ca_sha256)
    if not isinstance(port, str) or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("parâmetro inválido")
    if not file_identity or not uid or not pwd:
        raise ValueError("parâmetro inválido")
    parameters = (f"DRIVER={{SQL Anywhere 17}};ServerName={server};DatabaseName={database};"
                  f"LINKS=TCPIP(HOST={host};PORT={port};DoBroadcast=NONE;VERIFY=YES;TO=10);"
                  f"ENC=TLS(TRUSTED_CERTIFICATE={ca};CERTIFICATE_NAME={certificate};MIN_TLS_VERSION=1.2);ASTART=NO")
    connection = connect(parameters, UID=uid, PWD=pwd, timeout=15, autocommit=False)
    try:
        connection.timeout = STATEMENT_TIMEOUT
        if connection.timeout != STATEMENT_TIMEOUT:
            raise ValueError("limite não confirmado")
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CONNECTION_PROPERTY('Encryption')")
            identity = cursor.fetchone()
        finally:
            cursor.close()
        if (identity is None or len(identity) != 4 or identity[0] != server or identity[1] != database
                or not isinstance(identity[2], str) or identity[2].replace('/', '\\').casefold() != file_identity.replace('/', '\\').casefold()
                or not isinstance(identity[3], str) or identity[3].lower() not in {"rsa_tls", "rsa_tls_fips"}):
            raise ValueError("identidade ou TLS não confirmados")
        return collect(connection)
    finally:
        try:
            connection.rollback()
        finally:
            connection.close()


class ShmemFailure(ValueError):
    """Diagnóstico interno sem valores fornecidos pelo driver."""
    def __init__(self, code, cleanup=()):
        super().__init__(code)
        self.code = code
        self.cleanup = tuple(cleanup)


def run_shmem(connect, *, server, database, file_identity, uid, pwd, _collector=None):
    """Consulta local exclusiva; a identidade do servidor ainda exige custódia local."""
    try:
        try:
            server = _token(server, pattern=r"[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*")
        except ValueError:
            raise ShmemFailure("server_invalido") from None
        try:
            database = _token(database, pattern=r"[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*")
        except ValueError:
            raise ShmemFailure("database_invalido") from None
        if any(key.casefold() == "sqlconnect" and value for key, value in os.environ.items()):
            raise ShmemFailure("sqlconnect_configurado")
        if not isinstance(file_identity, str) or not file_identity:
            raise ShmemFailure("file_identity_ausente")
        if uid != "EXTERNO":
            raise ShmemFailure("uid_invalido")
        if not isinstance(pwd, str) or not pwd:
            raise ShmemFailure("senha_vazia")
        parameters = (f"DRIVER={{SQL Anywhere 17}};ServerName={server};DatabaseName={database};"
                      "LINKS=ShMem;ASTART=NO")
    except ShmemFailure:
        raise
    except Exception:
        raise ShmemFailure("preparacao_inicial_falhou") from None
    connection = connect(parameters, UID=uid, PWD=pwd, timeout=15, autocommit=False)
    failure, cleanup, stage = None, [], "limite_instrucao_falhou"
    try:
        cursor = connection.cursor()
        try:
            cursor.execute("SET TEMPORARY OPTION request_timeout = 15")
        finally:
            try:
                cursor.close()
            except Exception:
                cleanup.append("fechamento_cursor_falhou")
        if cleanup:
            raise ShmemFailure("limpeza_falhou")
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT CONNECTION_PROPERTY('request_timeout')")
            timeout_row = cursor.fetchone()
            if timeout_row is None or len(timeout_row) != 1 or str(timeout_row[0]) != "15":
                raise ValueError("limite não confirmado")
        finally:
            try:
                cursor.close()
            except Exception:
                cleanup.append("fechamento_cursor_falhou")
        if cleanup:
            raise ShmemFailure("limpeza_falhou")
        stage = "consulta_propriedades_falhou"
        cursor = connection.cursor()
        try:
            cursor.execute("SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CURRENT USER, CONNECTION_PROPERTY('CommNetworkLink')")
            identity = cursor.fetchone()
        finally:
            try:
                cursor.close()
            except Exception:
                cleanup.append("fechamento_cursor_falhou")
        if identity is None or len(identity) != 5:
            raise ShmemFailure("propriedades_inconclusivas")
        if identity[0] != server or identity[1] != database:
            raise ShmemFailure("servidor_banco_divergente")
        if not isinstance(identity[2], str) or identity[2].replace('/', '\\').casefold() != file_identity.replace('/', '\\').casefold():
            raise ShmemFailure("arquivo_divergente")
        if identity[3] != "EXTERNO":
            raise ShmemFailure("usuario_divergente")
        if not isinstance(identity[4], str) or identity[4].casefold() != "sharedmemory":
            raise ShmemFailure("protocolo_inconclusivo")
        if cleanup:
            raise ShmemFailure("limpeza_falhou")
        stage = "consulta_metadados_falhou"
        result = collect(connection) if _collector is None else _collector(connection)
    except ShmemFailure as error:
        failure = error.code
    except Exception:
        failure = stage
    finally:
        try:
            connection.rollback()
        except Exception:
            cleanup.append("rollback_falhou")
        finally:
            try:
                connection.close()
            except Exception:
                cleanup.append("fechamento_conexao_falhou")
    if failure or cleanup:
        raise ShmemFailure(failure or "limpeza_falhou", cleanup) from None
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verificação autorizada de metadados SQL Anywhere 17")
    parser.add_argument("--execucao-autorizada", action="store_true")
    parser.add_argument("--modo", choices=("tls", "shmem"), default="tls")
    args = parser.parse_args(argv)
    if not args.execucao_autorizada:
        print("INCONCLUSIVO: execução não autorizada; nenhuma conexão aberta.")
        return 2
    try:
        if not sys.stdin.isatty():
            raise ValueError("entrada interativa necessária")
        import pyodbc
        fields = (("server", "database", "file_identity", "uid", "pwd") if args.modo == "shmem" else
                  ("server", "database", "host", "port", "ca", "ca_sha256", "certificate", "file_identity", "uid", "pwd"))
        if args.modo == "shmem":
            # A execução local deve usar a verificação de console do supervisor.
            raise ValueError("modo local exige supervisor")
        else:
            values = {field: getpass.getpass(f"Informe {field} (entrada oculta): ") for field in fields}
        result = (run_shmem if args.modo == "shmem" else run)(pyodbc.connect, **values)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        states = [item.get("estado") for item in result["tabelas"].values()]
        states += [col["estado"] for item in result["tabelas"].values() for col in item.get("colunas", {}).values()]
        states += ["INCONCLUSIVO" for item in result["tabelas"].values()
                   for col in item.get("colunas", {}).values() if col.get("nulidade") == "INCONCLUSIVO"]
        states += [item.get("chave_primaria_candidata", "INCONCLUSIVO") for item in result["tabelas"].values()]
        states += list(result["relacionamentos"].values())
        return 1 if "DIVERGENTE" in states else (2 if "INCONCLUSIVO" in states else 0)
    except Exception:
        print("INCONCLUSIVO: conexão, identidade, TLS ou leitura de metadados não comprovados.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
