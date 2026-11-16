"""Ensaio opt-in de expiração, sempre iniciado pela CLI com watchdog externo."""

import importlib
import json
import math
import os
import struct
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath

from lab_catalog import (
    EXPECTED_FILE,
    QUERY_TIMEOUT_SECONDS,
    _confirm_identity,
    _load_timeout_api,
    _statement_timeout,
    _validate_config,
)
from lab_request_timeout import (
    SET_REQUEST_TIMEOUT_SQL,
    classify_native_diagnostics,
    empty_diagnostics,
    load_native_api,
    observe_native_wait,
    summarize_pyodbc_error,
    validate_diagnostics,
    verify_request_timeout,
)
from lab_supervisor import accept_child, prepare_child

from integracao_bd_dominio.config import DatabaseConfig
from integracao_bd_dominio.database import build_connection_string

# WAITFOR suspende a conexão, sem consultar tabelas nem executar loop ocupado.
# CHECK EVERY controla somente a verificação de cancelamento, em milissegundos.
WAIT_SQL = "WAITFOR DELAY '00:00:30' CHECK EVERY 250"
EXTERNAL_TIMEOUT_SECONDS = 45
_SUPERVISED_WORKER = False
MIN_ELAPSED_SECONDS = QUERY_TIMEOUT_SECONDS - 1
MAX_ELAPSED_SECONDS = 25
OPEN_STAGES = ("A", "B1", "B2a", "B2b", "B2c", "B2d", "B3", "B4", "C", "D")
STAGES = (*OPEN_STAGES, "T", "R", "J", "G", "H")
NATIVE_STAGES = (*OPEN_STAGES, "I", "S", "V", "W", "T", "R", "J", "G", "H")
CONNECTION_STAGES = (*OPEN_STAGES, "J", "G", "H")
CONNECTION_FAILURES = {
    "IM002": "driver_ou_dsn_indisponivel",
    "IM003": "driver_nao_carregado",
    "IM014": "arquitetura_incompativel",
    "28000": "autenticacao_rejeitada",
    "HYT00": "timeout_na_abertura",
    "HYT01": "timeout_na_abertura",
    "08001": "conexao_indisponivel",
    "08S01": "comunicacao_interrompida",
}
OUTCOMES = (
    "nao_executada",
    "concluida_sem_timeout",
    "timeout_odbc",
    "timeout_servidor_reportado",
    "cancelamento_nao_confirmado",
    "timeout_conexao",
    "erro_consulta",
    "tempo_incompativel",
    "limite_externo",
    "falha_supervisor",
    "timeout_nativo",
    "timeout_odbc_nao_aceito",
    "diagnostico_nao_confirmado",
    "conexao_confirmada",
)


def _result(mode="odbc", connection_only=False):
    return {
        "mode": mode,
        "connection_only": connection_only,
        "connection_failure": "nao_aplicavel",
        "stages": [],
        "elapsed": None,
        "odbc_timeout": False,
        "outcome": "nao_executada",
        "diagnostics": empty_diagnostics(),
    }


def _elapsed_valid(value):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and MIN_ELAPSED_SECONDS <= value <= MAX_ELAPSED_SECONDS
    )


def _load_pyodbc():
    # Importação dentro de B2a: falhas de DLL não escapam antes do protocolo.
    return importlib.import_module("pyodbc")


def _verify_received_config(config, environment):
    if environment is None:  # Interface injetável dos testes, sem ler segredos locais.
        return
    expected = {
        "IBD_DB_SERVER": config.server,
        "IBD_DB_NAME": config.database,
        "IBD_DB_DRIVER": config.driver,
        "IBD_DB_USER": config.user,
        "IBD_DB_PASSWORD": config.password,
        "IBD_DB_HOST": config.host,
    }
    if any(environment.get(key) != value for key, value in expected.items()):
        raise ValueError("Configuração recebida divergente")


def classify_wait(error, elapsed, *, odbc_module=None):
    """Classificação restrita, sem ler mensagens livres nem habilitar opções SQL."""
    if error is None:
        return "concluida_sem_timeout"
    odbc_module = odbc_module or _load_pyodbc()
    if not isinstance(error, odbc_module.Error) or not error.args:
        return "erro_consulta"
    state = error.args[0]
    if state in ("HYT00", "57W01"):
        if not _elapsed_valid(elapsed):
            return "tempo_incompativel"
        # 57W01 é evidência reportada do servidor, NÃO sucesso do limite ODBC.
        # Este modo não configura nem homologa request_timeout.
        return "timeout_odbc" if state == "HYT00" else "timeout_servidor_reportado"
    return {
        "HY008": "cancelamento_nao_confirmado",
        "HYT01": "timeout_conexao",
    }.get(state, "erro_consulta")


def approved(result):
    stages = dict(result["stages"])
    if result["connection_only"]:
        return (
            result["outcome"] == "conexao_confirmada"
            and result["odbc_timeout"] is False
            and result["elapsed"] is None
            and all(stages.get(code) == "OK" for code in CONNECTION_STAGES)
            and all(state == "OK" for _, state in result["stages"])
        )
    native = result["mode"] == "native"
    timeout_confirmed = (
        result["outcome"] == "timeout_nativo"
        and result["odbc_timeout"] is False
        and classify_native_diagnostics(result["diagnostics"]) == "timeout_nativo"
        if native
        else result["outcome"] == "timeout_odbc" and result["odbc_timeout"] is True
    )
    return (
        result["mode"] in ("odbc", "native")
        and timeout_confirmed
        and _elapsed_valid(result["elapsed"])
        and all(
            stages.get(code) == "OK" for code in (NATIVE_STAGES if native else STAGES)
        )
        and all(state == "OK" for _, state in result["stages"])
    )


def diagnose_timeout(
    config,
    *,
    authorized,
    expiration_authorized,
    connect_fn=None,
    clock=time.monotonic,
    mode="odbc",
    native_set_authorized=False,
    connection_only=False,
    received_environment=None,
):
    """Worker testável; uso conectado somente através da CLI supervisionada."""
    result = _result(
        mode if mode in ("odbc", "native") else "odbc", connection_only is True
    )
    connection = cursor = None
    odbc_module = None
    stage = "A"
    try:
        _validate_config(config, authorized)
        if expiration_authorized is not True:
            raise ValueError("Autorização específica ausente")
        if connect_fn is None and not _SUPERVISED_WORKER:
            raise RuntimeError("Execução real exige supervisor")
        if (
            type(connection_only) is not bool
            or mode not in ("odbc", "native")
            or (
                mode == "native"
                and not connection_only
                and native_set_authorized is not True
            )
        ):
            raise ValueError("Modo ou autorização de SET não confirmados")
        if connect_fn is None and os.name != "nt":
            raise RuntimeError("Ensaio conectado exclusivo do Windows")
        result["stages"].append((stage, "OK"))
        stage = "B1"
        connection_string = (
            build_connection_string(config) + ";LINKS=SharedMemory;ASTART=NO"
        )
        result["stages"].append((stage, "OK"))
        stage = "B2a"
        odbc_module = _load_pyodbc()
        result["stages"].append((stage, "OK"))
        stage = "B2b"
        if mode == "native":
            # drivers() já aloca HENV no pyodbc 5.5: desligar pooling ANTES dela.
            odbc_module.pooling = False
        if struct.calcsize("P") != 8 or config.driver not in odbc_module.drivers():
            raise RuntimeError("Driver local compatível indisponível")
        result["stages"].append((stage, "OK"))
        stage = "B2c"
        _verify_received_config(config, received_environment)
        result["stages"].append((stage, "OK"))
        stage = "B2d"
        connection = (connect_fn or odbc_module.connect)(
            connection_string, autocommit=False, timeout=5
        )
        result["stages"].append((stage, "OK"))
        stage = "B3"
        api = (
            load_native_api()
            if mode == "native" and not connection_only
            else _load_timeout_api()
        )
        result["stages"].append((stage, "OK"))
        stage = "B4"
        cursor = connection.cursor()
        _statement_timeout(cursor, api)
        configured_handle = cursor.hstmt.value
        result["stages"].append((stage, "OK"))
        stage = "C"
        filename = _confirm_identity(cursor)
        result["stages"].append((stage, "OK"))
        stage = "D"
        if not isinstance(filename, str) or PureWindowsPath(filename) != EXPECTED_FILE:
            raise ValueError("Caminho divergente")
        if cursor.hstmt.value != configured_handle:
            raise RuntimeError("Statement divergente")
        _statement_timeout(cursor, api, configure=False)
        result["stages"].append((stage, "OK"))
        if connection_only:
            result["outcome"] = "conexao_confirmada"
            return result  # finally ainda exige cursor.close / rollback / close.
        if mode == "native":
            stage = "I"
            cursor.close()
            cursor = None
            result["stages"].append((stage, "OK"))
            stage = "S"
            cursor = connection.cursor()
            _statement_timeout(cursor, api)
            cursor.execute(SET_REQUEST_TIMEOUT_SQL)
            cursor.close()
            cursor = None
            result["stages"].append((stage, "OK"))
            stage = "V"
            verify_request_timeout(connection, api)
            result["stages"].append((stage, "OK"))
            stage = "W"
            cursor = connection.cursor()
            _statement_timeout(cursor, api, seconds=0)
            configured_handle = cursor.hstmt.value
            result["stages"].append((stage, "OK"))
        stage = "T"
        if mode == "native":
            result["outcome"], result["elapsed"] = observe_native_wait(
                cursor, api, WAIT_SQL, clock, diagnostics=result["diagnostics"]
            )
            if result["outcome"] == "timeout_nativo" and not _elapsed_valid(
                result["elapsed"]
            ):
                result["outcome"] = "tempo_incompativel"
            confirmed = result["outcome"] == "timeout_nativo"
        else:
            started = clock()
            execution_error = None
            try:
                cursor.execute(WAIT_SQL)
            except Exception as error:  # noqa: BLE001 - somente categoria sai do worker
                execution_error = error
            finally:
                result["elapsed"] = clock() - started
            result["outcome"] = classify_wait(
                execution_error, result["elapsed"], odbc_module=odbc_module
            )
            if execution_error is not None:
                result["diagnostics"] = summarize_pyodbc_error(
                    execution_error, odbc_module.Error
                )
            confirmed = result["odbc_timeout"] = result["outcome"] == "timeout_odbc"
        result["stages"].append((stage, "OK" if confirmed else "FALHA"))
        # Também reler o atributo se a espera terminar normalmente ou com erro.
        # Essa leitura não executa SQL e não converte T FALHA em aprovação.
        stage = "R"
        if cursor.hstmt.value != configured_handle:
            raise RuntimeError("Statement divergente")
        _statement_timeout(
            cursor, api, configure=False, seconds=0 if mode == "native" else 15
        )
        if mode == "native":
            verify_request_timeout(connection, api)
        result["stages"].append((stage, "OK"))
    except Exception as error:  # noqa: BLE001 - nunca expor diagnóstico ODBC bruto
        if stage == "B2d":
            state = (
                error.args[0]
                if isinstance(error, odbc_module.Error) and error.args
                else None
            )
            result["connection_failure"] = (
                CONNECTION_FAILURES.get(state, "erro_nao_classificado")
                if isinstance(state, str)
                else "erro_nao_classificado"
            )
        result["stages"].append((stage, "FALHA"))
    finally:
        resources = (("J", cursor, "close"), ("G", connection, "rollback"))
        resources += (("H", connection, "close"),)
        for code, resource, operation in resources:
            if resource is not None:
                try:
                    getattr(resource, operation)()
                    result["stages"].append((code, "OK"))
                except Exception:  # noqa: BLE001 - ainda tentar as demais limpezas
                    result["stages"].append((code, "FALHA"))
    return result


def _safe_worker_result(payload):
    """Não retransmitir stdout/stderr nem campos arbitrários do subprocesso."""
    if not isinstance(payload, str) or len(payload) > 4096:
        raise ValueError("Resposta inválida")
    result = json.loads(payload)
    if not isinstance(result, dict) or set(result) != set(_result()):
        raise ValueError("Resposta inválida")
    if result["mode"] not in ("odbc", "native"):
        raise ValueError("Modo inválido")
    if type(result["connection_only"]) is not bool:
        raise ValueError("Tipo de ensaio inválido")
    if result["connection_failure"] not in (
        "nao_aplicavel",
        "erro_nao_classificado",
        *CONNECTION_FAILURES.values(),
    ):
        raise ValueError("Categoria de conexão inválida")
    allowed_stages = (
        CONNECTION_STAGES
        if result["connection_only"]
        else NATIVE_STAGES
        if result["mode"] == "native"
        else STAGES
    )
    stages = result["stages"]
    if not isinstance(stages, list) or not 1 <= len(stages) <= len(allowed_stages):
        raise ValueError("Etapas inválidas")
    seen = []
    for item in stages:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or item[0] not in allowed_stages
            or item[1] not in ("OK", "FALHA")
            or item[0] in seen
        ):
            raise ValueError("Etapa inválida")
        seen.append(item[0])
    if seen != sorted(seen, key=allowed_stages.index):
        raise ValueError("Ordem inválida")
    elapsed = result["elapsed"]
    if elapsed is not None and (
        type(elapsed) not in (float, int)
        or not math.isfinite(elapsed)
        or not 0 <= elapsed <= EXTERNAL_TIMEOUT_SECONDS
    ):
        raise ValueError("Tempo inválido")
    if type(result["odbc_timeout"]) is not bool:
        raise ValueError("Resultado inválido")
    if result["outcome"] not in OUTCOMES:
        raise ValueError("Categoria inválida")
    validate_diagnostics(result["diagnostics"])
    return result


def run_isolated(*, environment=None, run_fn=None):
    """Watchdog real do SO, não uma thread incapaz de interromper ODBC bloqueado."""
    environment = dict(os.environ if environment is None else environment)
    mode = environment.get("IBD_LAB_TIMEOUT_MODE", "odbc")
    probe_flag = environment.get("IBD_LAB_TIMEOUT_CONNECT_ONLY", "no")
    connection_only = probe_flag == "yes"
    result = _result(mode if mode in ("odbc", "native") else "odbc", connection_only)
    if (
        environment.get("IBD_LAB_AUTHORIZED") != "yes"
        or environment.get("IBD_LAB_TIMEOUT_EXPIRATION_RUN") != "yes"
        or mode not in ("odbc", "native")
        or probe_flag not in ("yes", "no")
        or (
            mode == "native"
            and not connection_only
            and environment.get("IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED") != "yes"
        )
    ):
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
            timeout=EXTERNAL_TIMEOUT_SECONDS,
            check=False,
        )
        result = _safe_worker_result(completed.stdout)
        if result["mode"] != mode or result["connection_only"] != connection_only:
            raise ValueError("Modo divergente")
        if completed.returncode != (0 if approved(result) else 1):
            raise ValueError("Encerramento inesperado")
        result["stages"].append(("P", "OK"))
    except subprocess.TimeoutExpired:
        # subprocess.run mata e aguarda o filho antes de propagar TimeoutExpired.
        # Seu stdout parcial é descartado; rollback/close NÃO estão comprovados.
        result = _result(mode, connection_only)
        result["stages"] = [("X", "FALHA")]
        result["outcome"] = "limite_externo"
    except Exception:  # noqa: BLE001 - não imprimir stdout/stderr de falhas externas
        result = _result(mode, connection_only)
        result["stages"] = [("P", "FALHA")]
        result["outcome"] = "falha_supervisor"
    return result


def _worker():
    global _SUPERVISED_WORKER
    environment = dict(os.environ)
    mode = environment.get("IBD_LAB_TIMEOUT_MODE", "odbc")
    probe_flag = environment.get("IBD_LAB_TIMEOUT_CONNECT_ONLY", "no")
    try:
        if not accept_child(environment):
            raise ValueError("Supervisor não confirmado")
        if probe_flag not in ("yes", "no"):
            raise ValueError("Tipo de ensaio inválido")
        _SUPERVISED_WORKER = True
        try:
            result = diagnose_timeout(
                DatabaseConfig.from_env(),
                authorized=environment.get("IBD_LAB_AUTHORIZED") == "yes",
                expiration_authorized=environment.get("IBD_LAB_TIMEOUT_EXPIRATION_RUN")
                == "yes",
                mode=mode,
                native_set_authorized=environment.get(
                    "IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED"
                )
                == "yes",
                connection_only=probe_flag == "yes",
                received_environment=environment,
            )
        finally:
            _SUPERVISED_WORKER = False
    except Exception:  # noqa: BLE001 - configuração não deve aparecer no protocolo
        result = _result(
            mode if mode in ("odbc", "native") else "odbc", probe_flag == "yes"
        )
        result["stages"] = [("A", "FALHA")]
    print(json.dumps(result))
    return 0 if approved(result) else 1


def main():
    if sys.argv[1:] == ["--worker"]:
        raise SystemExit(_worker())
    if sys.argv[1:]:
        result = _result()
        result["stages"] = [("A", "FALHA")]
    else:
        result = run_isolated()
    for code, state in result["stages"]:
        print(f"{code} {state}")
    print(f"timeout_configurado_s={QUERY_TIMEOUT_SECONDS}")
    elapsed = result["elapsed"]
    print(
        "tempo_decorrido_s=" + ("indisponivel" if elapsed is None else f"{elapsed:.3f}")
    )
    print("timeout_odbc_confirmado=" + ("SIM" if result["odbc_timeout"] else "NAO"))
    print("resultado_consulta=" + result["outcome"])
    diagnostics = result["diagnostics"]
    if diagnostics["source"] != "nao_coletado":
        print("diagnostico_origem=" + diagnostics["source"])
        print("diagnostico_categoria=" + diagnostics["category"])
        for number, record in enumerate(diagnostics["records"], 1):
            state = (
                record["sqlstate"] if record["sqlstate"] is not None else "indisponivel"
            )
            code = (
                record["native_code"]
                if record["native_code"] is not None
                else "indisponivel"
            )
            print(f"diagnostico_{number}_sqlstate={state}")
            print(f"diagnostico_{number}_codigo_nativo={code}")
    if result["connection_failure"] != "nao_aplicavel":
        print("falha_conexao=" + result["connection_failure"])
    if result["mode"] == "native":
        print(
            "timeout_nativo_confirmado="
            + ("SIM" if result["outcome"] == "timeout_nativo" else "NAO")
        )
    closed = all(dict(result["stages"]).get(code) == "OK" for code in ("J", "G", "H"))
    print("encerramento=" + ("OK" if closed else "NAO_CONFIRMADO"))
    supervised = dict(result["stages"]).get("P") == "OK"
    raise SystemExit(0 if approved(result) and supervised else 1)


if __name__ == "__main__":
    main()
