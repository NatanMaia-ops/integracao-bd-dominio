"""Ensaio opt-in do Cenário A, exclusivo da cópia sintética descartável."""

import json
import os
import stat
import subprocess
import sys
from collections import Counter
from datetime import date
from operator import itemgetter
from pathlib import Path, PureWindowsPath
from queue import Empty, Queue
from threading import Thread
from time import monotonic
from uuid import UUID

from lab_catalog import _worker_python
from lab_supervisor import accept_child, observed_parent_pid, prepare_child

from integracao_bd_dominio.config import SQL_ANYWHERE_DRIVER, DatabaseConfig
from integracao_bd_dominio.consistent import (
    DoubleReadInconclusiveError,
    extract_double_read,
)
from integracao_bd_dominio.database import open_connection
from integracao_bd_dominio.extractor import extract_snapshot
from integracao_bd_dominio.snapshots import TABLES

SERVER = "IBD_AUD09_A01"
DATABASE = "aud09_cenario_a01"
FILE = PureWindowsPath(
    r"C:\Users\natan\AppData\Local\IBD-AUD09-Cenario-A\rodada-001\aud09_cenario_a01.db"
)
READER = "aud09_reader"
WRITER = "aud09_writer"
WATCHDOG_SECONDS = 120
REQUEST_SECONDS = 15
BARRIER_SECONDS = 30
CHILD_KEYS = {
    "IBD_AUD09_RUN",
    "IBD_AUD09_WRITE_AUTHORIZED",
    "IBD_AUD09_EXPECTED_DB_FILE",
    "IBD_AUD09_PROVISIONING_ID",
    "IBD_AUD09_PRIVILEGES_REVIEWED_ID",
    "IBD_AUD09_READER_PASSWORD",
    "IBD_AUD09_WRITER_PASSWORD",
    "SYSTEMROOT",
    "WINDIR",
}
SESSION_SQL = (
    "SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File'), CURRENT USER, "
    "CONNECTION_PROPERTY('Number'), CONNECTION_PROPERTY('request_timeout'), "
    "DB_PROPERTY('SnapshotIsolationState')"
)
PROVISIONING_SQL = "SELECT provisioning_id FROM bethadba.aud09_provisioning"
PASS = "LIMPEZA_CLIENTE_OK"
FAIL = "FALHA_WORKER"
SUCCESS_EVENTS = [
    "SESSAO_READER",
    "ROLLBACK_READER_OK",
    "SESSAO_WRITER",
    "ROLLBACK_WRITER_OK",
    "V0_ANTES",
    "BARREIRA_INICIO",
    "ESCRITA_INICIO",
    "V0_SEM_COMMIT",
    "COMMIT_INICIO",
    "COMMIT_OK",
    "BARREIRA_FIM",
    "V0_APOS_COMMIT",
    "ROLLBACK_READER_OK",
    "ROLLBACK_READER_OK",
    "ROLLBACK_READER_OK",
    "ROLLBACK_READER_OK",
    "V1_NOVA_VISAO",
    "BARREIRA_ROLLBACK_INICIO",
    "ROLLBACK_WRITER_OK",
    "BARREIRA_ROLLBACK_FIM",
    "ROLLBACK_READER_OK",
    "ROLLBACK_READER_OK",
    "ROLLBACK_V1",
    "ROLLBACK_WRITER_OK",
    "CLOSE_WRITER_OK",
    "CLOSE_READER_OK",
]
EVENT_LIMITS = Counter(SUCCESS_EVENTS)
EVENT_LIMITS.update(
    {
        "ROLLBACK_READER_FALHA": 1,
        "ROLLBACK_WRITER_FALHA": 2,
        "CLOSE_READER_FALHA": 1,
        "CLOSE_WRITER_FALHA": 1,
    }
)

# Empresa sintética única do laboratório; não corresponde a cliente real.
SCOPE = (909,)

V0 = {
    "companies": [{"codi_emp": 909, "nome_emp": "AUD09 V0"}],
    "employees": [
        {
            "codi_emp": 909,
            "i_empregados": 1,
            "i_filiais": 1,
            "nome": "AUD09 V0",
            "situacao_funcional": "desconhecida",
        }
    ],
    "vacations": [
        {
            "codi_emp": 909,
            "i_empregados": 1,
            "i_ferias_aquisitivos": 1,
            "data_inicio": "2024-01-01",
            "data_fim": "2024-12-31",
            "limite_para_gozo": "2025-12-31",
            "dias_direito": 30,
            "dias_gozados": 0,
            "dias_abono": 0,
            "situacao": "V0",
        }
    ],
    "certificates": [
        {
            "codi_emp": 909,
            "i_empregados": 1,
            "i_atestado_ocupacional": 1,
            "data": "2025-01-01",
            "tipo": "V0",
            "data_vencimento": "2026-01-01",
        }
    ],
}
V1 = {
    "companies": [{**V0["companies"][0], "nome_emp": "AUD09 V1"}],
    "employees": [{**V0["employees"][0], "nome": "AUD09 V1"}],
    "vacations": [{**V0["vacations"][0], "situacao": "V1", "dias_gozados": 5}],
    "certificates": [{**V0["certificates"][0], "tipo": "V1"}],
}
WRITE_V1 = (
    ("UPDATE bethadba.geempre SET nome_emp = ? WHERE codi_emp = ?", ("AUD09 V1", 909)),
    (
        "UPDATE bethadba.foempregados SET nome = ? WHERE codi_emp = ? AND i_empregados = ?",
        ("AUD09 V1", 909, 1),
    ),
    (
        (
            "UPDATE bethadba.FOFERIAS_AQUISITIVOS SET situacao = ?, dias_gozados = ? "
            "WHERE codi_emp = ? AND i_empregados = ? AND i_ferias_aquisitivos = ?"
        ),
        ("V1", 5, 909, 1, 1),
    ),
    (
        (
            "UPDATE bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS SET tipo = ? "
            "WHERE codi_emp = ? AND i_empregados = ? AND i_atestado_ocupacional = ?"
        ),
        ("V1", 909, 1, 1),
    ),
)
WRITE_ABORTED = (
    (
        "UPDATE bethadba.geempre SET nome_emp = ? WHERE codi_emp = ?",
        ("AUD09 ABORTADA", 909),
    ),
)


def _configuration(environment):
    if (
        environment.get("IBD_AUD09_RUN") != "yes"
        or environment.get("IBD_AUD09_WRITE_AUTHORIZED") != "yes"
        or PureWindowsPath(environment.get("IBD_AUD09_EXPECTED_DB_FILE", "")) != FILE
        or any(k.upper() == "SQLCONNECT" for k in environment)
    ):
        raise ValueError("AUD09: autorização ou arquivo esperado inválido")
    provisioning_id = environment.get("IBD_AUD09_PROVISIONING_ID", "")
    provision = UUID(provisioning_id)
    if (
        provision.version != 4
        or str(provision) != provisioning_id
        or environment.get("IBD_AUD09_PRIVILEGES_REVIEWED_ID") != provisioning_id
    ):
        raise ValueError("AUD09: provisionamento ou revisão de privilégios ausente")
    configs = tuple(
        DatabaseConfig(
            SERVER,
            DATABASE,
            SQL_ANYWHERE_DRIVER,
            user,
            environment.get(f"IBD_AUD09_{role}_PASSWORD", ""),
        )
        for role, user in (("READER", READER), ("WRITER", WRITER))
    )
    for config in configs:
        config.validate_connection_attributes()
    return (*configs, provisioning_id)


def _verify_local_file():
    path = Path(FILE)
    for entry in (*reversed(path.parents), path):
        if entry.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("AUD09: arquivo ou ancestral redirecionado")
    if (
        not path.is_file()
        or path.lstat().st_nlink != 1
        or PureWindowsPath(path.resolve(strict=True)) != FILE
    ):
        raise RuntimeError("AUD09: arquivo sintético não confirmado")


def _session(connection, user, provisioning_id, emit):
    try:
        return _read_session(connection, user, provisioning_id, emit)
    finally:
        connection.rollback()


def _read_session(connection, user, provisioning_id, emit):
    cursor = connection.cursor()
    try:
        cursor.execute(SESSION_SQL)
        row = cursor.fetchone()
        if row is None or len(row) != 7:
            raise RuntimeError("AUD09: sessão indeterminada")
        server, database, filename, effective_user, number, timeout, state = row
        if (
            (server, database) != (SERVER, DATABASE)
            or not isinstance(filename, str)
            or PureWindowsPath(filename) != FILE
            or not isinstance(effective_user, str)
            or effective_user.casefold() != user
            or not isinstance(state, str)
            or state.strip().casefold() != "on"
            or str(timeout) != str(REQUEST_SECONDS)
            or not str(number).isascii()
            or not str(number).isdecimal()
            or not 0 < int(number) <= 2**32 - 1
        ):
            raise RuntimeError("AUD09: identidade, disponibilidade ou prazo divergente")
        emit("SESSAO_READER" if user == READER else "SESSAO_WRITER", int(number))
        cursor.execute(PROVISIONING_SQL)
        marker = cursor.fetchmany(2)
        if len(marker) != 1 or len(marker[0]) != 1 or marker[0][0] != provisioning_id:
            raise RuntimeError("AUD09: marcador de provisionamento divergente")
        return int(number)
    finally:
        cursor.close()


def _expect(snapshot, expected):
    for entity, (key, _) in TABLES.items():
        identity = itemgetter(*key)
        if sorted(snapshot[entity], key=identity) != sorted(
            expected[entity], key=identity
        ):
            raise RuntimeError(f"AUD09: conteúdo ou contagem divergente em {entity}")


def _write(connection, changes):
    cursor = connection.cursor()
    try:
        for sql, parameters in changes:
            cursor.execute(sql, parameters)
            if cursor.rowcount != 1:
                raise RuntimeError("AUD09: cardinalidade de escrita divergente")
    finally:
        cursor.close()


class _ObservedConnection:
    def __init__(self, connection, role, emit):
        self.connection = connection
        self.role = role
        self.emit = emit

    def __getattr__(self, name):
        return getattr(self.connection, name)

    @property
    def autocommit(self):
        return self.connection.autocommit

    @autocommit.setter
    def autocommit(self, value):
        self.connection.autocommit = value

    def rollback(self):
        try:
            self.connection.rollback()
        except Exception:
            self.emit(f"ROLLBACK_{self.role}_FALHA")
            raise
        self.emit(f"ROLLBACK_{self.role}_OK")

    def close(self):
        try:
            self.connection.close()
        except Exception:
            self.emit(f"CLOSE_{self.role}_FALHA")
            raise
        self.emit(f"CLOSE_{self.role}_OK")


def _check_barrier(deadline):
    if monotonic() >= deadline:
        raise TimeoutError("AUD09: prazo da barreira excedido")


def _extract(connection, **options):
    """Mesmo contrato do sender: escopo aprovado e situação vigente na data."""
    return extract_snapshot(
        connection, approved_companies=SCOPE, reference_date=date.today(), **options
    )


class _NonClosingReaderPass:
    """Permite duas passadas independentes sobre a sessão fake sem fechamento prematuro."""

    def __init__(self, connection):
        self._connection = connection

    @property
    def autocommit(self):
        return self._connection.autocommit

    def cursor(self):
        return self._connection.cursor()

    def rollback(self):
        return self._connection.rollback()

    def close(self):
        return None


def _exercise(reader, writer, provisioning_id, emit):
    reader_id = _session(reader, READER, provisioning_id, emit)
    if _session(writer, WRITER, provisioning_id, emit) == reader_id:
        raise RuntimeError("AUD09: sessões independentes não confirmadas")

    def commit_between_queries(connection):
        _expect(_extract(connection), V0)
        emit("V0_ANTES")

        def commit_v1(companies):
            if companies != V0["companies"]:
                raise RuntimeError("AUD09: primeira consulta divergente")
            deadline = monotonic() + BARRIER_SECONDS
            emit("BARREIRA_INICIO")
            emit("ESCRITA_INICIO")
            _write(writer, WRITE_V1)
            _expect(_extract(connection), V0)
            emit("V0_SEM_COMMIT")
            _check_barrier(deadline)
            emit("COMMIT_INICIO")
            writer.commit()
            emit("COMMIT_OK")
            _check_barrier(deadline)
            emit("BARREIRA_FIM")

        result = _extract(connection, after_companies=commit_v1)
        _expect(result, V0)
        _expect(_extract(connection), V0)
        emit("V0_APOS_COMMIT")
        return result

    def _pass_factory(first_extract):
        calls = 0

        def factory():
            nonlocal calls
            calls += 1
            return _NonClosingReaderPass(reader)

        def extract_dispatch(connection):
            if calls == 1:
                return first_extract(connection)
            return _extract(connection)

        return factory, extract_dispatch

    try:
        factory_1, dispatch_1 = _pass_factory(commit_between_queries)
        try:
            extract_double_read(
                factory_1,
                extract=dispatch_1,
                pass_interval_seconds=0.0,
            )
        except DoubleReadInconclusiveError as error:
            if error.code != "divergencia_dupla_leitura":
                raise
        else:
            raise RuntimeError("AUD09: dupla leitura não detectou commit concorrente")

        factory_2, dispatch_2 = _pass_factory(_extract)
        _expect(
            extract_double_read(
                factory_2,
                extract=dispatch_2,
                pass_interval_seconds=0.0,
            ),
            V1,
        )
        emit("V1_NOVA_VISAO")

        def abort_between_reads(connection):
            deadline = monotonic() + BARRIER_SECONDS
            emit("BARREIRA_ROLLBACK_INICIO")
            _write(writer, WRITE_ABORTED)
            _expect(_extract(connection), V1)
            writer.rollback()
            _check_barrier(deadline)
            emit("BARREIRA_ROLLBACK_FIM")
            return _extract(connection)

        factory_3, dispatch_3 = _pass_factory(abort_between_reads)
        _expect(
            extract_double_read(
                factory_3,
                extract=dispatch_3,
                pass_interval_seconds=0.0,
            ),
            V1,
        )
        emit("ROLLBACK_V1")
    finally:
        writer.rollback()


def _emit(event, session=None):
    print(json.dumps([event] if session is None else [event, session]), flush=True)


def _worker():
    if not accept_child():
        return 1
    try:
        reader_config, writer_config, provisioning_id = _configuration(os.environ)
        _verify_local_file()
        import pyodbc

        pyodbc.pooling = False

        def connect_reader(connection_string):
            connection = pyodbc.connect(connection_string, autocommit=False, timeout=5)
            return _ObservedConnection(connection, "READER", _emit)

        def connect_writer(connection_string):
            connection = pyodbc.connect(connection_string, autocommit=False, timeout=5)
            return _ObservedConnection(connection, "WRITER", _emit)

        with (
            open_connection(reader_config, connect_fn=connect_reader) as reader,
            open_connection(writer_config, connect_fn=connect_writer) as writer,
        ):
            _exercise(reader, writer, provisioning_id, _emit)
    except Exception:  # noqa: BLE001 - somente evidência fixa atravessa o supervisor
        _emit(FAIL)
        return 1
    _emit(PASS)
    return 0


def _read_events(pipe, lines):
    try:
        for line in iter(lambda: pipe.readline(512), ""):
            lines.put(line)
    except OSError:
        lines.put("")
    finally:
        lines.put(None)


def _event(line, seen):
    if not line.endswith("\n"):
        raise ValueError("Evento incompleto")
    value = json.loads(line)
    if not isinstance(value, list) or not value or type(value[0]) is not str:
        raise ValueError("Evento inválido")
    name = value[0]
    if name == PASS:
        if value != [PASS] or seen != SUCCESS_EVENTS:
            raise ValueError("Sucesso sem evidência completa")
    elif name == FAIL and value == [FAIL] and PASS not in seen and FAIL not in seen:
        pass
    elif (
        name not in EVENT_LIMITS
        or seen.count(name) >= EVENT_LIMITS[name]
        or (PASS in seen or FAIL in seen)
    ):
        raise ValueError("Evento inesperado")
    elif name in {"SESSAO_READER", "SESSAO_WRITER"}:
        if len(value) != 2 or type(value[1]) is not int or not 0 < value[1] < 2**32:
            raise ValueError("Identificador de sessão inválido")
    elif value != [name] or (name == "COMMIT_OK" and "COMMIT_INICIO" not in seen):
        raise ValueError("Evento inválido")
    return name, value[1:]


def _collect(process, lines, deadline, seen, emit):
    barrier = None
    while True:
        limit = min(deadline, barrier or deadline)
        expiry = (
            "PRAZO_BARREIRA" if barrier and barrier <= deadline else "PRAZO_SUPERVISOR"
        )
        remaining = limit - monotonic()
        if remaining <= 0:
            return expiry
        try:
            line = lines.get(timeout=remaining)
        except Empty:
            return expiry
        if line is None:
            try:
                code = process.wait(timeout=max(0, limit - monotonic()))
            except subprocess.TimeoutExpired:
                return expiry
            if code == 0 and seen[-1:] == [PASS]:
                return "OK"
            return FAIL if code == 1 and seen[-1:] == [FAIL] else "SAIDA_INCONCLUSIVA"
        name, args = _event(line, seen)
        seen.append(name)
        emit(name, *args)
        if name in {"BARREIRA_INICIO", "BARREIRA_ROLLBACK_INICIO"}:
            if barrier is not None:
                raise ValueError("Barreira sobreposta")
            barrier = monotonic() + BARRIER_SECONDS
        elif name in {"BARREIRA_FIM", "BARREIRA_ROLLBACK_FIM"}:
            if barrier is None:
                raise ValueError("Barreira não iniciada")
            barrier = None


def _terminate(process):
    try:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
            return "INTERROMPIDO"
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return "NAO_CONFIRMADO"
    return "NORMAL"


def _commit_state(seen, released, result):
    if "COMMIT_OK" in seen:
        return "CONFIRMADO"
    if "COMMIT_INICIO" in seen or (released and result != "FALHA_WORKER"):
        return "INCERTO"
    if "ESCRITA_INICIO" in seen:
        return "ESCRITA_SEM_COMMIT"
    return "ANTES_DA_ESCRITA"


def _supervise(
    environment, *, popen=subprocess.Popen, observe=observed_parent_pid, emit=_emit
):
    _configuration(environment)
    child_env, challenge = prepare_child(
        {key: value for key, value in environment.items() if key.upper() in CHILD_KEYS}
    )
    started = monotonic()
    deadline = started + WATCHDOG_SECONDS
    process = None
    observed_parent = None
    seen = []
    released = False
    result = "FALHA_SUPERVISOR"
    termination = "NAO_INICIADO"
    try:
        process = popen(
            [
                _worker_python(child_env),
                "-B",
                str(Path(__file__).resolve()),
                "--worker",
            ],
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        observed_parent = observe(process.pid)
        if observed_parent != os.getpid() or process.poll() is not None:
            raise RuntimeError("Relação pai-filho não confirmada")
        if monotonic() >= deadline:
            raise subprocess.TimeoutExpired("worker", WATCHDOG_SECONDS)
        lines = Queue()
        live_reader = Thread(
            target=_read_events, args=(process.stdout, lines), daemon=True
        )
        live_reader.start()
        released = True
        process.stdin.write(challenge)
        process.stdin.close()
        result = _collect(process, lines, deadline, seen, emit)
        if result in {"OK", FAIL, "SAIDA_INCONCLUSIVA"}:
            termination = "NORMAL"
    except subprocess.TimeoutExpired:
        result = "PRAZO_SUPERVISOR"
    except Exception:  # noqa: BLE001 - nunca retransmitir a saída ou o diagnóstico bruto
        result = "FALHA_SUPERVISOR"
    finally:
        if process is not None:
            if termination != "NORMAL":
                termination = _terminate(process)
            if termination != "NAO_CONFIRMADO":
                process.stdin.close()
                process.stdout.close()
    return {
        "resultado": result,
        "commit": _commit_state(seen, released, result),
        "processo": termination,
        "limpeza_servidor": "NAO_CONFIRMADA",
        "pid_supervisor": os.getpid(),
        "pid_worker": process.pid if process is not None else None,
        "pid_pai_observado": observed_parent,
        "codigo_saida_worker": process.poll() if process is not None else None,
        "duracao_s": round(monotonic() - started, 3),
    }


def main():
    if sys.platform != "win32":
        return 1
    if sys.argv[1:] == ["--worker"]:
        return _worker()
    if sys.argv[1:]:
        return 1
    try:
        result = _supervise(os.environ)
    except Exception:  # noqa: BLE001 - não imprimir ambiente, argumentos ou erro ODBC
        result = {"resultado": "ENSAIO_NAO_APROVADO"}
    print(json.dumps(result), flush=True)
    return 0 if result["resultado"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
