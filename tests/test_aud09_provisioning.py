"""Static contract checks for the P1 SQL files. No SQL engine or driver is used."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "docs" / "sql" / "aud09-p1"
LAB = (ROOT / "tests" / "aud09_concurrency.py").read_text(encoding="utf-8")
V0 = next(
    ast.literal_eval(node.value)
    for node in ast.parse(LAB).body
    if isinstance(node, ast.Assign)
    and any(
        isinstance(target, ast.Name) and target.id == "V0" for target in node.targets
    )
)
ENTITIES = {
    "geempre": "companies",
    "foempregados": "employees",
    "foferias_aquisitivos": "vacations",
    "foempregados_atestados_ocupacionais": "certificates",
}
# V0 não tem afastamento vigente; a situação esperada permanece desconhecida.
UNSEEDED = {"foafastamentos"}
TABLES = [*ENTITIES, "fofiliais", *UNSEEDED, "aud09_provisioning"]


def sql(name):
    return re.sub(r"--[^\n]*", "", (SQL / name).read_text(encoding="utf-8"))


def test_schema_contains_all_qualified_query_columns_and_relationships():
    ddl = sql("10-schema.sql").lower()
    tables = dict(
        re.findall(r"create table bethadba\.(\w+) \((.*?)\n\);", ddl, re.DOTALL)
    )
    assert set(tables) == set(TABLES)
    for module in ("extractor", "employees", "vacations", "aso"):
        source = (
            (ROOT / "src" / "integracao_bd_dominio" / f"{module}.py")
            .read_text(encoding="utf-8")
        )
        if module == "aso":
            # AUD-09 provisiona a consulta legada A, não a fonte B do v3.
            function = next(node for node in ast.parse(source).body
                            if isinstance(node, ast.FunctionDef)
                            and node.name == "list_occupational_certificates")
            source = ast.get_source_segment(source, function)
        source = source.lower()
        for table, alias in re.findall(r"bethadba\.(\w+) as (\w+)", source):
            for column in re.findall(rf"\b{alias}\.(\w+)", source):
                assert re.search(rf"(?m)^    {column} +\w+", tables[table])
    keys = {
        "fofiliais": ("codi_emp, i_filiais", "geempre", "codi_emp"),
        "foempregados": ("codi_emp, i_empregados", "fofiliais", "codi_emp, i_filiais"),
        "foferias_aquisitivos": (
            "codi_emp, i_empregados, i_ferias_aquisitivos",
            "foempregados",
            "codi_emp, i_empregados",
        ),
        "foempregados_atestados_ocupacionais": (
            "codi_emp, i_empregados, i_atestado_ocupacional",
            "foempregados",
            "codi_emp, i_empregados",
        ),
    }
    for table, (primary, parent, foreign) in keys.items():
        compact = " ".join(tables[table].split())
        assert f"primary key ({primary})" in compact
        assert (
            f"foreign key ({foreign}) references bethadba.{parent} ({foreign})"
            in compact
        )
    absences = " ".join(tables["foafastamentos"].split())
    assert "primary key" not in absences
    assert (
        "foreign key (codi_emp, i_empregados) references bethadba.foempregados"
        " (codi_emp, i_empregados)" in absences
    )
    assert "data_fim date null" in absences
    assert "codi_emp integer not null primary key" in tables["geempre"]
    assert (
        "provisioning_id varchar(36) not null primary key"
        in tables["aud09_provisioning"]
    )
    assert tables["foferias_aquisitivos"].count("decimal(6,2)") == 3


def test_seed_matches_executor_v0_and_inserts_one_marker_in_same_atomic_block():
    seed = sql("20-seed-v0.sql")
    inserts = {}
    for table, columns, values in re.findall(
        r"INSERT INTO bethadba\.(\w+)\s*\(([^)]*)\)\s*VALUES\s*\((.*?)\);",
        seed,
        re.DOTALL,
    ):
        values = re.sub(r"CAST\(('\d{4}-\d{2}-\d{2}') AS DATE\)", r"\1", values)
        inserts[table.lower()] = dict(
            zip(
                (column.strip() for column in columns.split(",")),
                (
                    ast.literal_eval(value.strip())
                    if value.strip() != "marker"
                    else "marker"
                    for value in values.split(",")
                ),
                strict=True,
            )
        )
    assert set(inserts) == set(TABLES) - UNSEEDED
    assert {row["situacao_funcional"] for row in V0["employees"]} == {"desconhecida"}
    for table, entity in ENTITIES.items():
        expected = {k: v for k, v in V0[entity][0].items() if k != "situacao_funcional"}
        assert {k: inserts[table][k] for k in expected} == expected
    assert inserts["fofiliais"] == {
        "codi_emp": 909,
        "i_filiais": 1,
        "nome": "AUD09 FILIAL",
    }
    assert inserts["aud09_provisioning"] == {"provisioning_id": "marker"}
    assert "BEGIN ATOMIC" in seed
    assert "LOWER(UUIDTOSTR(p1_uuid))" in seed
    assert not re.search(r"\bCOMMIT\s*;", seed)


@pytest.mark.parametrize(
    ("name", "aso_extra"),
    [("30-grants-minimo.sql", ""), ("30-grants.sql", ", insert, delete")],
    ids=["cenario-a-minimo", "cenario-b-integral"],
)
def test_grants_limit_writer_to_profile_columns_and_aso_operations(name, aso_extra):
    grants = " ".join(sql(name).lower().split())
    reader = re.findall(r"grant select on bethadba\.(\w+) to aud09_reader;", grants)
    assert sorted(reader) == sorted(TABLES)
    writer = {
        table: rights
        for rights, table in re.findall(
            r"grant ([^;]+?) on bethadba\.(\w+) to aud09_writer;", grants
        )
    }
    assert writer == {
        "aud09_provisioning": "select",
        "geempre": "select (codi_emp), update (nome_emp)",
        "foempregados": "select (codi_emp, i_empregados), update (nome)",
        "foferias_aquisitivos": "select (codi_emp, i_empregados, i_ferias_aquisitivos), update (situacao, dias_gozados)",
        "foempregados_atestados_ocupacionais": (
            "select (codi_emp, i_empregados, i_atestado_ocupacional), update (tipo)"
            + aso_extra
        ),
    }
    assert len(re.findall(r"\bgrant\s", grants)) == len(reader) + len(writer)
    assert "with grant option" not in grants
    if name == "30-grants-minimo.sql":
        assert not re.search(r"\b(?:insert|delete)\b", grants)


@pytest.mark.parametrize(
    "name",
    [
        "10-schema.sql",
        "20-seed-v0.sql",
        "25-verify-v0.sql",
        "30-grants-minimo.sql",
        "30-grants.sql",
    ],
)
def test_identity_and_session_guards_precede_phase(name):
    guard, _, _ = sql(name).partition("END;")
    assert "dbo.sp_has_role('MONITOR')" in guard
    assert "dbo.sa_conn_info()" in guard
    assert "dbo.sa_db_list()" in guard
    assert "IBD_AUD09_LAB" in guard
    assert "aud09_sintetico" in guard
    assert (
        "LOWER(COALESCE(REPLACE(DB_PROPERTY('File'), CHAR(92), '/'), '')) "
        "<> 'c:/users/natan/appdata/local/ibd-aud09-lab/aud09_sintetico.db'"
    ) in " ".join(guard.split())
    assert "SnapshotIsolationState" in guard
    assert "SIGNAL wrong_target" in guard


@pytest.mark.parametrize("name", ["00-inspect.sql", "25-verify-v0.sql", "40-audit.sql"])
def test_inspection_files_have_no_sql_mutations(name):
    assert not re.search(
        r"(?im)^\s*(CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|GRANT|REVOKE|COMMIT|TRUNCATE)\b",
        sql(name),
    )


def test_sql_bundle_contains_no_credentials_or_destructive_recovery():
    for path in SQL.glob("*.sql"):
        assert not re.search(
            r"(?im)\b(?:IDENTIFIED\s+BY|PWD\s*=|DROP|TRUNCATE|DELETE\s+FROM|RESTORE)\b",
            sql(path.name),
        )
