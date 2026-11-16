"""Suporte ao modo nativo do ensaio supervisionado; sem CLI ou conexão própria."""

import ctypes

from lab_catalog import _load_timeout_api, _statement_timeout

SET_REQUEST_TIMEOUT_SQL = "SET TEMPORARY OPTION request_timeout = 15"
REQUEST_TIMEOUT_SQL = "SELECT CONNECTION_PROPERTY('request_timeout')"
MAX_DIAGNOSTIC_RECORDS = 8
# Compatibilidade observada apenas no driver SQL Anywhere 17 do laboratório
# guardado por lab_timeout.py; nunca inferir timeout de HY000 isolado.
NATIVE_TIMEOUT_PAIRS = frozenset({("57W01", -1043), ("HY000", -1043)})
DIAGNOSTIC_SOURCES = (
    "nao_coletado",
    "SQLExecDirectW",
    "SQLGetDiagRecW",
    "pyodbc.Error.args",
    "python_exception",
)
COMPLETE_CATEGORIES = (
    "par_nativo_confirmado",
    "par_odbc_compativel",
    "pares_compativeis_confirmados",
    "sqlstate_divergente",
    "codigo_nativo_divergente",
    "diagnosticos_mistos",
    "timeout_odbc",
    "cancelamento_generico",
    "erro_nao_relacionado",
)
DIAGNOSTIC_CATEGORIES = (
    *COMPLETE_CATEGORIES,
    "nao_coletado",
    "sem_registros",
    "falha_api",
    "limite_excedido",
    "campos_invalidos",
    "execucao_sem_erro",
    "retorno_execucao_inesperado",
    "falha_execucao",
    "excecao_sem_codigo_nativo",
    "formato_excecao_invalido",
)


def empty_diagnostics():
    return {"source": "nao_coletado", "category": "nao_coletado", "records": []}


def _valid_sqlstate(value):
    return (
        isinstance(value, str)
        and len(value) == 5
        and all("A" <= char <= "Z" or "0" <= char <= "9" for char in value)
    )


def validate_diagnostics(report):
    """Validar o protocolo antes de imprimir; nunca aceitar texto livre do filho."""
    if not isinstance(report, dict) or set(report) != set(empty_diagnostics()):
        raise ValueError("Diagnóstico inválido")
    if (
        report["source"] not in DIAGNOSTIC_SOURCES
        or report["category"] not in DIAGNOSTIC_CATEGORIES
    ):
        raise ValueError("Origem ou categoria inválida")
    records = report["records"]
    if not isinstance(records, list) or len(records) > MAX_DIAGNOSTIC_RECORDS:
        raise ValueError("Registros inválidos")
    for record in records:
        if not isinstance(record, dict) or set(record) != {"sqlstate", "native_code"}:
            raise ValueError("Registro inválido")
        if record["sqlstate"] is not None and not _valid_sqlstate(record["sqlstate"]):
            raise ValueError("SQLSTATE inválido")
        code = record["native_code"]
        if code is not None and (type(code) is not int or not -(2**31) <= code < 2**31):
            raise ValueError("Código inválido")


def summarize_pyodbc_error(error, error_type):
    """args[0] identifica SQLSTATE no caminho GetErrorFromHandle do pyodbc 5.5.

    O código nativo nesse caminho é formatado dentro da mensagem, sem campo
    separado garantido. Não procurar números em args[1], args[2] ou no texto.
    """
    report = empty_diagnostics()
    report["source"] = (
        "pyodbc.Error.args" if isinstance(error, error_type) else "python_exception"
    )
    report["category"] = "formato_excecao_invalido"
    if isinstance(error, error_type) and error.args and _valid_sqlstate(error.args[0]):
        report["category"] = "excecao_sem_codigo_nativo"
        report["records"] = [{"sqlstate": error.args[0], "native_code": None}]
    return report


def load_native_api():
    api = _load_timeout_api()
    api.SQLExecDirectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int32]
    api.SQLExecDirectW.restype = ctypes.c_int16
    api.SQLGetDiagRecW.argtypes = [
        ctypes.c_int16,
        ctypes.c_void_p,
        ctypes.c_int16,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int32),
        ctypes.c_void_p,
        ctypes.c_int16,
        ctypes.POINTER(ctypes.c_int16),
    ]
    api.SQLGetDiagRecW.restype = ctypes.c_int16
    return api


def verify_request_timeout(connection, api):
    """Cursor separado, limitado e fechado; não consultar SYSOPTION temporário."""
    cursor = connection.cursor()
    try:
        _statement_timeout(cursor, api)
        cursor.execute(REQUEST_TIMEOUT_SQL)
        row = cursor.fetchone()
        if row is None or len(row) != 1 or str(row[0]) != "15":
            raise RuntimeError("Limite efetivo do servidor não comprovado")
        _statement_timeout(cursor, api, configure=False)
    finally:
        cursor.close()


def _complete_category(records):
    pairs = [(record["sqlstate"], record["native_code"]) for record in records]
    if all(pair == ("57W01", -1043) for pair in pairs):
        return "par_nativo_confirmado"
    if all(pair == ("HY000", -1043) for pair in pairs):
        return "par_odbc_compativel"
    if all(pair in NATIVE_TIMEOUT_PAIRS for pair in pairs):
        return "pares_compativeis_confirmados"
    if len(set(pairs)) > 1:
        return "diagnosticos_mistos"
    state, code = pairs[0]
    if state == "HYT00":
        return "timeout_odbc"
    if state == "HY008":
        return "cancelamento_generico"
    if code == -1043:
        return "sqlstate_divergente"
    if state == "57W01":
        return "codigo_nativo_divergente"
    return "erro_nao_relacionado"


def classify_native_diagnostics(report):
    if (
        report["source"] != "SQLGetDiagRecW"
        or report["category"] not in COMPLETE_CATEGORIES
    ):
        return "diagnostico_nao_confirmado"
    records = report["records"]
    if not records or report["category"] != _complete_category(records):
        return "diagnostico_nao_confirmado"
    if all(
        (record["sqlstate"], record["native_code"]) in NATIVE_TIMEOUT_PAIRS
        for record in records
    ):
        return "timeout_nativo"
    if any(record["sqlstate"] == "HYT00" for record in records):
        return "timeout_odbc_nao_aceito"
    if any(record["sqlstate"] == "HY008" for record in records):
        return "cancelamento_nao_confirmado"
    return "diagnostico_nao_confirmado"


def _diagnostic_outcome(api, handle, *, diagnostics=None):
    """Ler somente campos estruturados, antes de outra função usar o statement."""
    report = empty_diagnostics() if diagnostics is None else diagnostics
    report.update(source="SQLGetDiagRecW", category="sem_registros", records=[])
    for number in range(1, MAX_DIAGNOSTIC_RECORDS + 2):
        state = ctypes.create_unicode_buffer(6)
        native = ctypes.c_int32()
        length = ctypes.c_int16()
        try:
            status = api.SQLGetDiagRecW(
                3,  # SQL_HANDLE_STMT
                handle,
                number,
                state,
                ctypes.byref(native),
                None,  # Nunca solicitar/copiar a mensagem livre.
                0,
                ctypes.byref(length),
            )
        except Exception:  # noqa: BLE001 - nunca serializar exceções da API
            report["category"] = "falha_api"
            return "diagnostico_nao_confirmado"
        if status == 100:  # SQL_NO_DATA: diagnósticos completos.
            if report["records"]:
                report["category"] = _complete_category(report["records"])
            break
        if status not in (0, 1):
            report["category"] = "falha_api"
            return "diagnostico_nao_confirmado"
        if number > MAX_DIAGNOSTIC_RECORDS:
            report["category"] = "limite_excedido"
            return "diagnostico_nao_confirmado"
        valid_state = _valid_sqlstate(state.value)
        report["records"].append(
            {
                "sqlstate": state.value if valid_state else None,
                "native_code": native.value,
            }
        )
        if not valid_state:
            report["category"] = "campos_invalidos"
            return "diagnostico_nao_confirmado"
    # Somente cadeia completa, não vazia e formada pelos dois pares autorizados.
    return classify_native_diagnostics(report)


def observe_native_wait(cursor, api, sql, clock, *, diagnostics=None):
    """Executar uma vez e obter o diagnóstico antes de pyodbc limpar o handle."""
    handle = cursor.hstmt
    report = empty_diagnostics() if diagnostics is None else diagnostics
    report.update(source="SQLExecDirectW", category="nao_coletado", records=[])
    started = clock()
    try:
        status = api.SQLExecDirectW(handle, sql, -3)  # SQL_NTS
    except Exception:  # noqa: BLE001 - não examinar/registrar a mensagem Python
        report["category"] = "falha_execucao"
        return "erro_consulta", clock() - started
    elapsed = clock() - started
    if status in (0, 1, 100):
        report["category"] = "execucao_sem_erro"
        return "concluida_sem_timeout", elapsed
    if status != -1:  # Somente SQL_ERROR possui o diagnóstico esperado.
        report["category"] = "retorno_execucao_inesperado"
        return "erro_consulta", elapsed
    return _diagnostic_outcome(api, handle, diagnostics=report), elapsed
