"""Validação offline do ensaio AUD-09: nenhuma chamada ODBC nativa."""

import json
import os
import re
import subprocess
from copy import deepcopy
from io import StringIO
from pathlib import Path, PureWindowsPath
from unittest.mock import MagicMock

import aud09_concurrency as lab
import pytest

EXPECTED_SERVER = "IBD_AUD09_A01"
EXPECTED_DATABASE = "aud09_cenario_a01"
EXPECTED_FILE = (
    r"C:\Users\natan\AppData\Local\IBD-AUD09-Cenario-A\rodada-001\aud09_cenario_a01.db"
)
PREVIOUS_LAB_FILE = r"C:\Projetos\lab-sqlanywhere-snapshot\aud09_sintetico.db"
P1_FILE = r"C:\Users\natan\AppData\Local\IBD-AUD09-Lab\aud09_sintetico.db"

# Existing offline fixture, never an approved provisioning ID.
PROVISIONING_ID = "7162dfea-3394-4a13-afc0-2329658c7882"


def environment():
    return {
        "IBD_AUD09_RUN": "yes",
        "IBD_AUD09_WRITE_AUTHORIZED": "yes",
        "IBD_AUD09_EXPECTED_DB_FILE": EXPECTED_FILE,
        "IBD_AUD09_PROVISIONING_ID": PROVISIONING_ID,
        "IBD_AUD09_PRIVILEGES_REVIEWED_ID": PROVISIONING_ID,
        "IBD_AUD09_READER_PASSWORD": "fixture-reader",
        "IBD_AUD09_WRITER_PASSWORD": "fixture-writer",
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("IBD_AUD09_RUN", "no"),
        ("IBD_AUD09_WRITE_AUTHORIZED", "no"),
        ("IBD_AUD09_EXPECTED_DB_FILE", ""),
        ("IBD_AUD09_EXPECTED_DB_FILE", r"C:\wrong\contabil.db"),
        ("IBD_AUD09_EXPECTED_DB_FILE", PREVIOUS_LAB_FILE),
        ("IBD_AUD09_EXPECTED_DB_FILE", P1_FILE),
        ("IBD_AUD09_READER_PASSWORD", ""),
        ("IBD_AUD09_PROVISIONING_ID", ""),
        ("IBD_AUD09_PRIVILEGES_REVIEWED_ID", "wrong"),
        ("SQLCONNECT", ""),
    ],
)
def test_invalid_environment_never_starts_worker(key, value):
    run = MagicMock()
    with pytest.raises(ValueError):
        lab._supervise({**environment(), key: value}, popen=run)
    run.assert_not_called()


def test_configuration_pins_scenario_a_identity():
    reader, writer, marker = lab._configuration(environment())
    assert lab.FILE == PureWindowsPath(EXPECTED_FILE)
    assert [(config.server, config.database) for config in (reader, writer)] == [
        (EXPECTED_SERVER, EXPECTED_DATABASE),
        (EXPECTED_SERVER, EXPECTED_DATABASE),
    ]
    assert marker == PROVISIONING_ID


def test_worker_denies_direct_invocation(monkeypatch):
    config = MagicMock()
    monkeypatch.setattr(lab, "accept_child", lambda: False)
    monkeypatch.setattr(lab, "_configuration", config)
    assert lab._worker() == 1
    config.assert_not_called()


def exercise(reader, writer):
    lab._exercise(reader, writer, PROVISIONING_ID, MagicMock())


def output(*names):
    return "".join(
        json.dumps(
            [name, 1 if name.endswith("READER") else 2]
            if name.startswith("SESSAO_")
            else [name]
        )
        + "\n"
        for name in names
    )


@pytest.mark.parametrize(
    ("data", "code", "expected", "commit"),
    [
        (output(*lab.SUCCESS_EVENTS, lab.PASS), 0, "OK", "CONFIRMADO"),
        (output(lab.FAIL), 1, lab.FAIL, "ANTES_DA_ESCRITA"),
        (output("ESCRITA_INICIO", lab.FAIL), 1, lab.FAIL, "ESCRITA_SEM_COMMIT"),
        (output("COMMIT_INICIO", lab.FAIL), 1, lab.FAIL, "INCERTO"),
        (output("COMMIT_INICIO", "COMMIT_OK", lab.FAIL), 1, lab.FAIL, "CONFIRMADO"),
        (output("V0_ANTES"), 0, "SAIDA_INCONCLUSIVA", "INCERTO"),
        (output(lab.PASS), 0, "FALHA_SUPERVISOR", "INCERTO"),
        (output("COMMIT_INICIO") + "[raw secret", 1, "FALHA_SUPERVISOR", "INCERTO"),
    ],
)
def test_supervisor_validates_and_preserves_only_safe_events(
    monkeypatch, data, code, expected, commit
):
    monkeypatch.setattr(lab, "_worker_python", lambda env: "fake-python")
    popen, emit = MagicMock(), MagicMock()
    process = popen.return_value
    process.poll.return_value = None
    process.stdout = StringIO(data)
    process.wait.return_value = code
    result = lab._supervise(
        {**environment(), "IBD_AUD09_UNEXPECTED": "ignored"},
        popen=popen,
        observe=lambda pid: os.getpid(),
        emit=emit,
    )
    assert result["resultado"] == expected
    assert result["commit"] == commit
    assert result["limpeza_servidor"] == "NAO_CONFIRMADA"
    args, kwargs = popen.call_args
    assert args[0][-1] == "--worker"
    assert "IBD_AUD09_UNEXPECTED" not in kwargs["env"]
    assert "fixture-reader" not in str(args) + str(process.stdin.write.call_args)
    assert "raw secret" not in str(emit.mock_calls)
    if commit == "CONFIRMADO":
        emit.assert_any_call("COMMIT_OK")


@pytest.mark.skipif(os.name != "nt", reason="observador Toolhelp do Windows")
@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("ok", lab.FAIL),
        ("parent", "FALHA_SUPERVISOR"),
        ("barrier", "PRAZO_BARREIRA"),
        ("watchdog", "PRAZO_SUPERVISOR"),
    ],
)
def test_real_inert_child_release_and_deadlines(
    monkeypatch, tmp_path, scenario, expected
):
    child = tmp_path / "inert_child.py"
    child.write_text(
        f"""import sys
from threading import Event
sys.path.insert(0, {str(Path(lab.__file__).parent)!r})
from lab_supervisor import accept_child
if not accept_child():
    raise SystemExit(2)
if sys.argv[1] == 'ok':
    print('["FALHA_WORKER"]', flush=True)
    raise SystemExit(1)
if sys.argv[1] == 'barrier':
    print('["BARREIRA_INICIO"]', flush=True)
Event().wait()
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(lab, "WATCHDOG_SECONDS", 2 if scenario == "watchdog" else 10)
    monkeypatch.setattr(lab, "BARRIER_SECONDS", 0.25)
    emit = MagicMock()

    def spawn(args, **kwargs):
        return subprocess.Popen([*args[:2], str(child), scenario], **kwargs)

    observe = (lambda pid: 0) if scenario == "parent" else lab.observed_parent_pid
    result = lab._supervise(environment(), popen=spawn, observe=observe, emit=emit)
    assert result["resultado"] == expected
    assert result["limpeza_servidor"] == "NAO_CONFIRMADA"
    if scenario == "ok":
        assert result["processo"] == "NORMAL"
        emit.assert_called_once_with(lab.FAIL)
    else:
        assert result["processo"] == "INTERROMPIDO"
    if scenario == "parent":
        emit.assert_not_called()
        assert result["commit"] == "ANTES_DA_ESCRITA"
    if scenario == "barrier":
        emit.assert_called_once_with("BARREIRA_INICIO")


@pytest.mark.parametrize("filename", [r"C:\wrong\contabil.db", PREVIOUS_LAB_FILE, P1_FILE])
def test_session_failure_never_configures_snapshot_or_writes(filename):
    reader, writer = MagicMock(), MagicMock()
    reader.autocommit = False
    reader.cursor.return_value.fetchone.return_value = (
        EXPECTED_SERVER,
        EXPECTED_DATABASE,
        EXPECTED_FILE,
        lab.READER,
        1,
        15,
        "On",
    )
    writer.cursor.return_value.fetchone.return_value = (
        EXPECTED_SERVER,
        EXPECTED_DATABASE,
        filename,
        lab.WRITER,
        2,
        15,
        "On",
    )
    reader.cursor.return_value.fetchmany.return_value = [(PROVISIONING_ID,)]
    with pytest.raises(RuntimeError, match="identidade"):
        exercise(reader, writer)
    reader.set_attr.assert_not_called()
    writer.commit.assert_not_called()
    writer.cursor.return_value.execute.assert_called_once_with(lab.SESSION_SQL)
    writer.rollback.assert_called_once()


def test_failed_preflight_rollback_prevents_isolation_and_writes():
    reader, writer = simulate()[:2]
    writer.rollback.side_effect = RuntimeError("rollback failed")
    with pytest.raises(RuntimeError, match="rollback"):
        exercise(reader, writer)
    reader.set_attr.assert_not_called()
    writer.commit.assert_not_called()
    writer.cursor.assert_called_once()


def test_failed_file_check_prevents_connection(monkeypatch):
    monkeypatch.setattr(lab, "accept_child", lambda: True)
    monkeypatch.setattr(
        lab, "_configuration", lambda env: (None, None, PROVISIONING_ID)
    )
    monkeypatch.setattr(
        lab, "_verify_local_file", MagicMock(side_effect=RuntimeError("redirected"))
    )
    connector = MagicMock()
    monkeypatch.setattr(lab, "open_connection", connector)
    assert lab._worker() == 1
    connector.assert_not_called()


@pytest.mark.parametrize(
    ("index", "value"),
    [(0, "WRONG"), (1, "wrong"), (2, None), (3, "DBA"), (4, 0), (5, 0), (6, "Off")],
)
def test_session_rejects_wrong_identity_or_unbounded_settings(index, value):
    writer = MagicMock()
    row = [EXPECTED_SERVER, EXPECTED_DATABASE, EXPECTED_FILE, lab.WRITER, 2, 15, "On"]
    row[index] = value
    writer.cursor.return_value.fetchone.return_value = tuple(row)
    with pytest.raises(RuntimeError):
        lab._session(writer, lab.WRITER, PROVISIONING_ID, MagicMock())
    writer.rollback.assert_called_once()


SOURCES = {
    "geempre": "companies",
    "foempregados": "employees",
    "FOFERIAS_AQUISITIVOS": "vacations",
    "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS": "certificates",
}

UPDATE_TARGETS = {
    "geempre": (("nome_emp",), ("codi_emp",)),
    "foempregados": (("nome",), ("codi_emp", "i_empregados")),
    "FOFERIAS_AQUISITIVOS": (
        ("situacao", "dias_gozados"),
        ("codi_emp", "i_empregados", "i_ferias_aquisitivos"),
    ),
    "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS": (
        ("tipo",),
        ("codi_emp", "i_empregados", "i_atestado_ocupacional"),
    ),
}


def simulate(
    *,
    lose_snapshot=False,
    dirty_phase=None,
    first_query_failure=None,
    wrong_user=None,
    write_failure=None,
    abort_rollback_failure=False,
):
    events = []
    committed = deepcopy(lab.V0)
    pending = None
    reader, writer = MagicMock(), MagicMock()
    reader.autocommit = False
    pinned = None
    company_reads = 0
    writes = 0
    phase = "v1"

    def rollback_reader():
        nonlocal pinned
        pinned = None

    def rollback_writer():
        nonlocal pending
        if pending is not None:
            if phase == "abort" and abort_rollback_failure:
                events.append("writer rollback failed")
                raise RuntimeError("abort rollback failed")
            events.append("writer rollback")
        pending = None

    def commit_writer():
        nonlocal committed, pending, phase
        assert pending is not None and phase == "v1"
        committed, pending = pending, None
        phase = "abort"
        events.append("commit")

    def update(sql, parameters):
        nonlocal pending, writes
        match = re.fullmatch(r"UPDATE bethadba\.(\w+) SET (.+) WHERE (.+)", sql)
        assert match, sql
        table, assignments, predicate = match.groups()
        columns, keys = UPDATE_TARGETS[table]
        assert assignments == ", ".join(f"{column} = ?" for column in columns)
        assert predicate == " AND ".join(f"{key} = ?" for key in keys)
        assert len(parameters) == len(columns) + len(keys)
        changes = dict(zip(columns, parameters[: len(columns)], strict=True))
        identity = dict(zip(keys, parameters[len(columns) :], strict=True))
        writes += 1
        events.append(("update", table, changes, identity))
        if write_failure == (writes, "execute"):
            raise RuntimeError("update failed")
        if pending is None:
            pending = deepcopy(committed)
        rows = [
            row
            for row in pending[SOURCES[table]]
            if all(row[key] == value for key, value in identity.items())
        ]
        for row in rows:
            row.update(changes)
        # The update can be pending even if the driver cannot confirm its rowcount.
        return -1 if write_failure == (writes, "rowcount") else len(rows)

    def cursor_factory(user):
        cursor = MagicMock()

        def execute(sql, parameters=()):
            nonlocal pinned, company_reads
            if sql == lab.SESSION_SQL:
                cursor.fetchone.return_value = (
                    EXPECTED_SERVER,
                    EXPECTED_DATABASE,
                    EXPECTED_FILE,
                    user,
                    1 if user == lab.READER else 2,
                    "15",
                    "ON",
                )
            elif sql == lab.PROVISIONING_SQL:
                cursor.fetchmany.return_value = [
                    ("other" if user == wrong_user else PROVISIONING_ID,)
                ]
            elif "CONNECTION_PROPERTY('isolation_level')" in sql:
                cursor.fetchone.return_value = ("Snapshot",)
            elif user == lab.WRITER:
                cursor.rowcount = update(sql, parameters)
            else:
                if pinned is None:
                    pinned = committed
                model = (
                    pending
                    if pending is not None and dirty_phase == phase
                    else (committed if lose_snapshot else pinned)
                )
                # A subconsulta de FOAFASTAMENTOS precede o FROM principal.
                table = next(
                    name
                    for name in re.findall(r"FROM bethadba\.(\w+)", sql)
                    if name != "FOAFASTAMENTOS"
                )
                entity = SOURCES[table]
                events.append(entity)
                rows = [dict(row) for row in model[entity]]
                if sql.lstrip().startswith("SELECT COUNT(*) FROM"):
                    cursor.fetchone.return_value = (len(rows),)
                else:
                    for row in rows:
                        if entity == "employees":
                            row["funcionario_nome"] = row.pop("nome")
                            # V0/V1 não têm afastamento vigente: situação desconhecida.
                            assert "FROM bethadba.FOAFASTAMENTOS AS af" in sql
                            row["current_status_count"] = 0
                            row["current_status_code"] = None
                    cursor.description = [(key,) for key in rows[0]]
                    cursor.fetchmany.return_value = [
                        tuple(row.values()) for row in rows
                    ]
                    if entity == "companies":
                        company_reads += 1
                        if company_reads == 2:
                            if first_query_failure == "duplicate":
                                cursor.description = [("codi_emp",), ("codi_emp",)]
                            elif first_query_failure == "malformed":
                                cursor.fetchmany.return_value = [(909,)]
                            elif first_query_failure == "limit":
                                cursor.fetchmany.side_effect = lambda size: (
                                    [(909, "AUD09 V0")] * size
                                )
                            elif first_query_failure == "close":
                                cursor.close.side_effect = RuntimeError("close")

        cursor.execute.side_effect = execute
        return cursor

    reader.cursor.side_effect = lambda: cursor_factory(lab.READER)
    writer.cursor.side_effect = lambda: cursor_factory(lab.WRITER)
    reader.rollback.side_effect = rollback_reader
    writer.rollback.side_effect = rollback_writer
    writer.commit.side_effect = commit_writer
    return reader, writer, events


def test_real_extractor_and_deterministic_commit_order_using_fake_sessions():
    reader, writer, events = simulate()
    exercise(reader, writer)
    assert events.count("commit") == events.count("writer rollback") == 1
    assert tuple(len(lab.V0[entity]) for entity in SOURCES.values()) == (1, 1, 1, 1)
    assert tuple(len(lab.V1[entity]) for entity in SOURCES.values()) == (1, 1, 1, 1)
    writes = [index for index, event in enumerate(events) if isinstance(event, tuple)]
    assert [events[index][1:] for index in writes] == [
        ("geempre", {"nome_emp": "AUD09 V1"}, {"codi_emp": 909}),
        ("foempregados", {"nome": "AUD09 V1"}, {"codi_emp": 909, "i_empregados": 1}),
        (
            "FOFERIAS_AQUISITIVOS",
            {"situacao": "V1", "dias_gozados": 5},
            {"codi_emp": 909, "i_empregados": 1, "i_ferias_aquisitivos": 1},
        ),
        (
            "FOEMPREGADOS_ATESTADOS_OCUPACIONAIS",
            {"tipo": "V1"},
            {"codi_emp": 909, "i_empregados": 1, "i_atestado_ocupacional": 1},
        ),
        ("geempre", {"nome_emp": "AUD09 ABORTADA"}, {"codi_emp": 909}),
    ]
    commit = events.index("commit")
    assert events[writes[0] - 1] == "companies"
    assert events[commit + 1] == "employees"
    assert set(events[writes[3] + 1 : commit]) == set(SOURCES.values())
    rollback = events.index("writer rollback")
    assert commit < writes[-1] < rollback
    assert set(events[writes[-1] + 1 : rollback]) == set(SOURCES.values())
    writer.commit.assert_called_once()


@pytest.mark.parametrize("failure", ["execute", "rowcount"])
@pytest.mark.parametrize("position", [4, 5])
def test_last_update_failure_rolls_back_pending_writes(position, failure):
    reader, writer, events = simulate(write_failure=(position, failure))
    with pytest.raises(RuntimeError, match="passada 1"):
        exercise(reader, writer)
    assert sum(isinstance(event, tuple) for event in events) == position
    assert writer.commit.call_count == (position == 5)
    if position == 4 or failure == "rowcount":
        assert events[-1] == "writer rollback"
    else:
        assert events[-1][0] == "update"  # No pending change to discard in this phase.
    assert writer.rollback.call_count == 2  # Preflight and cleanup.


def test_aborted_update_rollback_failure_does_not_pass():
    reader, writer, events = simulate(abort_rollback_failure=True)
    with pytest.raises(RuntimeError, match="abort rollback failed"):
        exercise(reader, writer)
    writer.commit.assert_called_once()
    assert events.count("writer rollback failed") == 2
    assert "writer rollback" not in events


@pytest.mark.parametrize("failure", ["duplicate", "malformed", "limit", "close"])
def test_invalid_first_query_never_writes(failure):
    reader, writer, events = simulate(first_query_failure=failure)
    with pytest.raises(RuntimeError, match="passada 1"):
        exercise(reader, writer)
    assert not any(isinstance(event, tuple) for event in events)
    writer.commit.assert_not_called()
    assert writer.cursor.call_count == 1  # somente a consulta de identidade e marcador


@pytest.mark.parametrize("wrong_user", [lab.READER, lab.WRITER])
def test_missing_provisioning_identity_blocks_snapshot_and_writes(wrong_user):
    reader, writer, events = simulate(wrong_user=wrong_user)
    with pytest.raises(RuntimeError, match="provisionamento"):
        exercise(reader, writer)
    reader.set_attr.assert_not_called()
    writer.commit.assert_not_called()
    assert not events


@pytest.mark.parametrize("rows", [[], [(PROVISIONING_ID,), (PROVISIONING_ID,)]])
def test_provisioning_marker_requires_exactly_one_row(rows):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = (
        EXPECTED_SERVER,
        EXPECTED_DATABASE,
        EXPECTED_FILE,
        lab.READER,
        1,
        15,
        "ON",
    )
    cursor.fetchmany.return_value = rows
    with pytest.raises(RuntimeError, match="provisionamento"):
        lab._session(connection, lab.READER, PROVISIONING_ID, MagicMock())
    connection.rollback.assert_called_once()


def test_barrier_expiration_before_commit_rolls_back_without_confirmation(monkeypatch):
    reader, writer, events = simulate()
    monkeypatch.setattr(
        lab, "monotonic", MagicMock(side_effect=[0, lab.BARRIER_SECONDS])
    )
    with pytest.raises(RuntimeError, match="passada 1"):
        exercise(reader, writer)
    writer.commit.assert_not_called()
    assert "writer rollback" in events


@pytest.mark.parametrize("failure", ["dirty", "lost_snapshot", "dirty_abort"])
def test_mixed_or_dirty_results_never_satisfy_acceptance(failure):
    reader, writer, _ = simulate(
        lose_snapshot=failure == "lost_snapshot",
        dirty_phase={"dirty": "v1", "dirty_abort": "abort"}.get(failure),
    )
    with pytest.raises(RuntimeError):
        exercise(reader, writer)
    assert writer.commit.call_count == (failure != "dirty")


def test_content_comparison_catches_change_with_same_counts():
    wrong = {**lab.V0, "companies": lab.V1["companies"]}
    with pytest.raises(RuntimeError, match="companies"):
        lab._expect(wrong, lab.V0)


def test_worker_does_not_expose_driver_error(monkeypatch, capsys):
    monkeypatch.setattr(lab, "accept_child", lambda: True)
    for key, value in environment().items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("SQLCONNECT", raising=False)
    monkeypatch.setattr(lab, "_verify_local_file", lambda: None)
    monkeypatch.setattr(
        lab, "open_connection", MagicMock(side_effect=RuntimeError("secret"))
    )
    import pyodbc

    monkeypatch.setattr(pyodbc, "pooling", pyodbc.pooling)
    caller = MagicMock()
    monkeypatch.setattr(pyodbc, "connect", caller)
    assert lab._worker() == 1
    assert capsys.readouterr().out == output(lab.FAIL)
    caller.assert_not_called()
    assert os.getenv("IBD_AUD09_RUN") == "yes"


@pytest.mark.parametrize("failure", [None, "close", "commit"])
def test_worker_reports_lifecycle_and_sanitizes_failure(monkeypatch, capsys, failure):
    import pyodbc

    monkeypatch.setattr(lab, "accept_child", lambda: True)
    for key, value in environment().items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("SQLCONNECT", raising=False)
    monkeypatch.setattr(lab, "_verify_local_file", lambda: None)
    monkeypatch.setattr(pyodbc, "pooling", pyodbc.pooling)
    reader, writer, _ = simulate()
    if failure == "close":
        writer.close.side_effect = RuntimeError("raw close secret")
    elif failure == "commit":
        writer.commit.side_effect = RuntimeError("raw commit secret")
    monkeypatch.setattr(pyodbc, "connect", MagicMock(side_effect=[reader, writer]))
    assert lab._worker() == int(failure is not None)
    reader.close.assert_called_once()
    writer.close.assert_called_once()
    captured = capsys.readouterr()
    if failure is None:
        assert captured.out == output(*lab.SUCCESS_EVENTS, lab.PASS)
    else:
        assert captured.out.endswith(output("CLOSE_READER_OK", lab.FAIL))
        assert ('["COMMIT_OK"]' in captured.out) == (failure == "close")
        assert "secret" not in captured.out
    assert captured.err == ""
