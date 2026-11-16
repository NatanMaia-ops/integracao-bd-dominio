"""Diagnóstico opt-in de metadados; não consulta registros de funcionários."""

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from lab_integration import local_lab_destination_allowed
from lab_supervisor import accept_child, prepare_child

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.database import build_connection_string
from integracao_bd_dominio.queries import rows_to_dicts

MAX_METADATA_ROWS = 500
CATALOG_WATCHDOG_SECONDS = 45
_SUPERVISED_WORKER = False
QUERY_TIMEOUT_SECONDS = 15
SQL_ATTR_QUERY_TIMEOUT = 0  # ODBC sql.h: atributo do statement, não da conexão.
EXPECTED_FILE = PureWindowsPath(r"C:\IBD-Laboratorio\homologacao-m32\contabil.db")
IDENTITY_SQL = """
    SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File')
"""
CATALOG_SQL = """
    SELECT TOP 501
        t.table_name AS tabela,
        c.column_name AS coluna,
        d.domain_name AS tipo,
        c.nulls AS permite_nulo,
        c.column_id AS ordem_coluna
    FROM SYS.SYSTAB AS t
    JOIN SYS.SYSUSER AS u ON u.user_id = t.creator
    JOIN SYS.SYSTABCOL AS c ON c.table_id = t.table_id
    JOIN SYS.SYSDOMAIN AS d ON d.domain_id = c.domain_id
    WHERE u.user_name = ?
      AND LOWER(t.table_name) LIKE 'fo%'
      AND (
          LOWER(t.table_name) IN ('foempregados', 'forescisoes')
          OR LOWER(t.table_name) LIKE '%afast%'
          OR LOWER(t.table_name) LIKE '%licen%'
          OR LOWER(t.table_name) LIKE '%situ%'
          OR LOWER(t.table_name) LIKE '%histor%'
          OR LOWER(t.table_name) LIKE '%mov%'
          OR LOWER(c.column_name) LIKE '%situ%'
          OR LOWER(c.column_name) LIKE '%status%'
          OR LOWER(c.column_name) LIKE '%afast%'
          OR LOWER(c.column_name) LIKE '%inativ%'
      )
    ORDER BY
        CASE LOWER(t.table_name)
            WHEN 'foempregados' THEN 0
            WHEN 'forescisoes' THEN 1
            ELSE 2
        END,
        t.table_name, c.column_id
"""


def _confirm_identity(cursor):
    cursor.execute(IDENTITY_SQL)
    row = cursor.fetchone()
    if row is None or len(row) != 3:
        raise ValueError("Identidade indisponível")
    server, database, filename = row
    if server != "IBD_M32_LAB" or database != "contabil_atual":
        raise ValueError("Identidade divergente")
    return filename


def _validate_config(config, authorized):
    if not local_lab_destination_allowed(config, authorized=authorized is True):
        raise RuntimeError("Destino local ou autorização não confirmados")
    # O construtor compartilhado concatena valores ODBC. Neste ensaio rejeitamos
    # delimitadores para impedir parâmetros adicionais em credenciais.
    if any(
        any(char in value for char in ";{}\r\n\x00")
        for value in (config.user, config.password)
    ):
        raise RuntimeError("Configuração de autenticação incompatível com o ensaio")


def _load_timeout_api():
    """API ODBC do Windows; nunca acessar offsets privados de objetos pyodbc."""
    if os.name != "nt":
        raise RuntimeError("Ensaio nativo disponível somente no laboratório Windows")
    # LOAD_LIBRARY_SEARCH_SYSTEM32: não procurar DLL no diretório do projeto.
    api = ctypes.WinDLL("odbc32.dll", winmode=0x00000800)
    api.SQLSetStmtAttr.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_void_p,
        ctypes.c_int32,
    ]
    api.SQLSetStmtAttr.restype = ctypes.c_int16
    api.SQLGetStmtAttr.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.POINTER(ctypes.c_int32),
    ]
    api.SQLGetStmtAttr.restype = ctypes.c_int16
    return api


def _statement_timeout(cursor, api, *, configure=True, seconds=QUERY_TIMEOUT_SECONDS):
    """Aplica e relê limite exato no handle público; recurso ignorado falha."""
    if type(seconds) is not int or seconds not in (0, QUERY_TIMEOUT_SECONDS):
        raise ValueError("Limite de statement não autorizado")
    handle = cursor.hstmt
    if not isinstance(handle, ctypes.c_void_p) or not handle.value:
        raise RuntimeError("Handle público de statement indisponível")
    if configure:
        status = api.SQLSetStmtAttr(
            handle, SQL_ATTR_QUERY_TIMEOUT, ctypes.c_void_p(seconds), 0
        )
        if status not in (0, 1):  # SQL_SUCCESS / SQL_SUCCESS_WITH_INFO
            raise RuntimeError("Timeout de statement não suportado")
    # SQLGetStmtAttr retorna SQLULEN; buffer começa zerado (inclusive em 64 bits).
    effective = ctypes.c_size_t(0)
    status = api.SQLGetStmtAttr(
        handle,
        SQL_ATTR_QUERY_TIMEOUT,
        ctypes.byref(effective),
        ctypes.sizeof(effective),
        None,
    )
    if status not in (0, 1) or effective.value != seconds:
        raise RuntimeError("Timeout de statement não comprovado")


def _catalog_rows(connection, timeout_api):
    cursor = connection.cursor()
    try:
        _statement_timeout(cursor, timeout_api)
        cursor.execute(CATALOG_SQL, ("bethadba",))
        if cursor.description is None:
            raise ValueError("Catálogo sem metadados")
        names = [column[0] for column in cursor.description]
        rows = cursor.fetchmany(MAX_METADATA_ROWS + 1)
        _statement_timeout(cursor, timeout_api, configure=False)
        return rows_to_dicts(names, rows)
    finally:
        cursor.close()


def _probe_timeout(connection, timeout_api):
    cursor = connection.cursor()
    try:
        _statement_timeout(cursor, timeout_api)
        cursor.execute("SELECT 1")
        row = cursor.fetchone()
        if row is None or row[0] != 1:
            raise RuntimeError("SELECT de controle não confirmado")
        _statement_timeout(cursor, timeout_api, configure=False)
    finally:
        cursor.close()


def diagnose_catalog(
    config, *, authorized, connect_fn=None, mode="probe", timeout_verified=False
):
    """Registra somente etapas e contagem; nenhuma exceção ODBC é propagada."""
    result = {"stages": [], "total": None, "rows": []}
    connection = None
    stage = "A"
    try:
        _validate_config(config, authorized)
        if mode not in ("probe", "catalog") or (
            mode == "catalog" and timeout_verified is not True
        ):
            raise ValueError("Timeout ainda não homologado para catálogo completo")
        if connect_fn is None and (not _SUPERVISED_WORKER or mode == "catalog"):
            # B19 comprova somente WAITFOR sintético, não consulta/fetch do catálogo.
            raise RuntimeError("Leitura real sem proteção homologada")
        result["stages"].append((stage, "OK"))
        stage = "B1"
        connection_string = (
            build_connection_string(config) + ";LINKS=SharedMemory;ASTART=NO"
        )
        result["stages"].append((stage, "OK"))
        stage = "B2"
        if connect_fn is None:
            import pyodbc

            connect_fn = pyodbc.connect
        connection = connect_fn(connection_string, autocommit=False, timeout=5)
        result["stages"].append((stage, "OK"))
        stage = "B3"
        # Não usar connection.timeout: seu setter aplica o atributo de conexão
        # incompatível no laboratório. O limite é configurado em cada statement.
        timeout_api = _load_timeout_api()
        result["stages"].append((stage, "OK"))
        stage = "B4"
        identity_cursor = connection.cursor()
        try:
            _statement_timeout(identity_cursor, timeout_api)
        except Exception:
            identity_cursor.close()
            raise
        result["stages"].append((stage, "OK"))
        stage = "C"
        try:
            filename = _confirm_identity(identity_cursor)
            _statement_timeout(identity_cursor, timeout_api, configure=False)
        finally:
            identity_cursor.close()
        result["stages"].append((stage, "OK"))
        stage = "D"
        if not isinstance(filename, str) or PureWindowsPath(filename) != EXPECTED_FILE:
            raise ValueError("Caminho divergente")
        result["stages"].append((stage, "OK"))
        if mode == "probe":
            stage = "T"
            _probe_timeout(connection, timeout_api)
            result["stages"].append((stage, "OK"))
        else:
            stage = "E"
            rows = _catalog_rows(connection, timeout_api)
            result["total"] = len(rows)
            result["stages"].append((stage, "OK"))
            stage = "F"
            if len(rows) > MAX_METADATA_ROWS:
                raise ValueError("Limite de metadados excedido")
            result["stages"].append((stage, "OK"))
            result["rows"] = rows
    except Exception:  # noqa: BLE001 - nunca propagar detalhes ODBC
        result["stages"].append((stage, "FALHA"))
    finally:
        if connection is not None:
            for code, operation in (("G", "rollback"), ("H", "close")):
                try:
                    getattr(connection, operation)()
                    result["stages"].append((code, "OK"))
                except Exception:  # noqa: BLE001 - preservar também a falha inicial
                    result["stages"].append((code, "FALHA"))
    if any(state == "FALHA" for _, state in result["stages"]):
        result["rows"] = []
    return result


def read_catalog(config, *, authorized, connect_fn=None, timeout_verified=False):
    """Preserva a interface de leitura; falhas nunca retornam uma lista parcial."""
    result = diagnose_catalog(
        config,
        authorized=authorized,
        connect_fn=connect_fn,
        mode="catalog",
        timeout_verified=timeout_verified,
    )
    if any(state == "FALHA" for _, state in result["stages"]):
        raise RuntimeError(
            "Diagnóstico não concluído: conexão, destino, catálogo, limite ou encerramento"
        ) from None
    return result["rows"]


def _run_catalog():
    """Executor local usado pelos testes com conexão injetada; real exige worker."""
    if os.environ.get("IBD_LAB_CATALOG_RUN") != "yes":
        print("A FALHA")
        raise SystemExit(1)
    try:
        config = DatabaseConfig.from_env()
    except Exception:  # noqa: BLE001 - inclusive erros de configuração
        print("A FALHA")
        raise SystemExit(1) from None
    result = diagnose_catalog(
        config,
        authorized=os.environ.get("IBD_LAB_AUTHORIZED") == "yes",
        mode=os.environ.get("IBD_LAB_CATALOG_MODE", "probe"),
        timeout_verified=os.environ.get("IBD_LAB_QUERY_TIMEOUT_VERIFIED") == "yes",
    )
    for code, state in result["stages"]:
        print(f"{code} {state}")
    if result["total"] is not None:
        print(f"total_metadados_lidos={result['total']}")
    if any(state == "FALHA" for _, state in result["stages"]):
        raise SystemExit(1)


def _approved(result):
    stages = result["stages"]
    required = ("A", "B1", "B2", "B3", "B4", "C", "D", "T", "G", "H")
    return stages == [(code, "OK") for code in required] and result["total"] is None


def _safe_result(payload):
    if not isinstance(payload, str) or len(payload) > 2048:
        raise ValueError("Resposta inválida")
    value = json.loads(payload)
    if not isinstance(value, dict) or set(value) != {"stages", "total"}:
        raise ValueError("Resposta inválida")
    allowed = ("A", "B1", "B2", "B3", "B4", "C", "D", "T", "G", "H")
    stages = value["stages"]
    if not isinstance(stages, list) or not 1 <= len(stages) <= len(allowed):
        raise ValueError("Etapas inválidas")
    seen = []
    for item in stages:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or item[0] not in allowed
            or item[1] not in ("OK", "FALHA")
            or item[0] in seen
        ):
            raise ValueError("Etapa inválida")
        seen.append(item[0])
    if seen != sorted(seen, key=allowed.index):
        raise ValueError("Etapas fora de ordem")
    if value["total"] is not None:
        raise ValueError("Total inesperado no probe")
    return {"stages": [tuple(item) for item in stages], "total": None, "rows": []}


def run_isolated(*, environment=None, run_fn=None):
    """Supervisionar todo acesso real, inclusive abertura e encerramento."""
    environment = dict(os.environ if environment is None else environment)
    result = {"stages": [], "total": None, "rows": []}
    try:
        if environment.get("IBD_LAB_CATALOG_RUN") != "yes":
            raise ValueError("Autorização ausente")
        config = DatabaseConfig(
            server=environment.get("IBD_DB_SERVER", ""),
            database=environment.get("IBD_DB_NAME", ""),
            driver=environment.get("IBD_DB_DRIVER", ""),
            user=environment.get("IBD_DB_USER"),
            password=environment.get("IBD_DB_PASSWORD"),
            host=environment.get("IBD_DB_HOST"),
        )
        _validate_config(config, environment.get("IBD_LAB_AUTHORIZED") == "yes")
        if environment.get("IBD_LAB_CATALOG_MODE", "probe") != "probe":
            raise ValueError("Catálogo completo não homologado")
    except Exception:  # noqa: BLE001 - nunca expor configuração
        result["stages"] = [("A", "FALHA")]
        return result
    try:
        child_environment, challenge_input = prepare_child(environment)
        completed = (run_fn or subprocess.run)(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--worker"],
            env=child_environment,
            input=challenge_input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=CATALOG_WATCHDOG_SECONDS,
            check=False,
        )
        result = _safe_result(completed.stdout)
        if completed.returncode != (0 if _approved(result) else 1):
            raise ValueError("Saída divergente")
        result["stages"].append(("P", "OK"))
    except subprocess.TimeoutExpired:
        result = {"stages": [("X", "FALHA")], "total": None, "rows": []}
    except Exception:  # noqa: BLE001 - não retransmitir stdout/stderr brutos
        result = {"stages": [("P", "FALHA")], "total": None, "rows": []}
    return result


def _worker():
    global _SUPERVISED_WORKER
    result = {"stages": [("A", "FALHA")], "total": None, "rows": []}
    if accept_child():
        _SUPERVISED_WORKER = True
        try:
            config = DatabaseConfig.from_env()
            result = diagnose_catalog(
                config,
                authorized=os.environ.get("IBD_LAB_AUTHORIZED") == "yes"
                and os.environ.get("IBD_LAB_CATALOG_RUN") == "yes",
                mode=os.environ.get("IBD_LAB_CATALOG_MODE", "probe"),
                timeout_verified=False,
            )
        except Exception:  # noqa: BLE001 - configuração e erros ODBC são sensíveis
            result = {"stages": [("A", "FALHA")], "total": None, "rows": []}
        finally:
            _SUPERVISED_WORKER = False
    print(json.dumps({"stages": result["stages"], "total": result["total"]}))
    return 0 if _approved(result) else 1


def main():
    if sys.argv[1:] == ["--worker"]:
        raise SystemExit(_worker())
    if sys.argv[1:]:
        result = {"stages": [("A", "FALHA")], "total": None, "rows": []}
    else:
        result = run_isolated()
    for code, state in result["stages"]:
        print(f"{code} {state}")
    if result["total"] is not None:
        print(f"total_metadados_lidos={result['total']}")
    supervised = result["stages"][-1:] == [("P", "OK")]
    child_result = {**result, "stages": result["stages"][:-1]}
    raise SystemExit(0 if supervised and _approved(child_result) else 1)


if __name__ == "__main__":
    main()
