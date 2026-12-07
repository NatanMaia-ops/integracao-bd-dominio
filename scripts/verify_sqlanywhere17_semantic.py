"""Coleta agregada limitada; executada apenas após as guardas ShMem."""
from datetime import date

LIMIT = 128
FIELDS = {"i_afastamentos": "integer", "descricao": "text", "company_id": "integer"}
CODE_SQL = """SELECT I_AFASTAMENTOS, COUNT(*), SUM(CASE WHEN DATA_REAL <= ? AND (DATA_FIM IS NULL OR DATA_FIM >= ?) THEN 1 ELSE 0 END) FROM bethadba.FOAFASTAMENTOS WHERE codi_emp = ? GROUP BY I_AFASTAMENTOS ORDER BY I_AFASTAMENTOS"""
COUNT_SQL = """WITH por_vinculo AS (SELECT emp.codi_emp, emp.i_empregados, (SELECT COUNT(*) FROM bethadba.FOAFASTAMENTOS af WHERE af.codi_emp = emp.codi_emp AND af.i_empregados = emp.i_empregados AND af.DATA_REAL <= ? AND (af.DATA_FIM IS NULL OR af.DATA_FIM >= ?)) AS vigentes FROM bethadba.foempregados emp WHERE emp.codi_emp = ?) SELECT vigentes, COUNT(*) FROM por_vinculo GROUP BY vigentes ORDER BY vigentes"""


def inputs(company, day):
    if type(company) is not str or not company.isascii() or not company.isdecimal() or not 1 <= int(company) <= 2147483647:
        raise ValueError("empresa inválida")
    if type(day) is not str or len(day) != 10:
        raise ValueError("data inválida")
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise ValueError("data inválida")
    return int(company), parsed


def validate(report):
    if type(report) is not dict or set(report) != {"catalogo", "codigos", "vigencias"}:
        raise ValueError("relatório inválido")
    catalog = report["catalogo"]
    if type(catalog) is not dict or set(catalog) != {"tabela", *FIELDS} or catalog["tabela"] not in ("presente", "ausente"):
        raise ValueError("catálogo inválido")
    if any(catalog[k] not in ("compativel", "ausente", "incompativel") for k in FIELDS):
        raise ValueError("colunas inválidas")
    if catalog["tabela"] == "ausente" and any(catalog[k] != "ausente" for k in FIELDS):
        raise ValueError("catálogo inconsistente")
    ready = catalog["tabela"] == "presente" and all(catalog[k] == "compativel" for k in ("i_afastamentos", "descricao"))
    for key, size in (("codigos", 3), ("vigencias", 2)):
        result = report[key]
        if type(result) is not dict or set(result) != {"estado", "linhas"}:
            raise ValueError("agregado inválido")
        rows = result["linhas"]
        if type(rows) is not list or len(rows) > LIMIT:
            raise ValueError("agregado inválido")
        expected = ("nao_executada" if not ready else
                    "executada_com_resultados" if rows else "executada_sem_linhas")
        if result["estado"] != expected or (not ready and rows):
            raise ValueError("agregado inválido")
        for row in rows:
            if type(row) is not list or len(row) != size:
                raise ValueError("linha inválida")
            if key == "codigos":
                if row[0] is not None and (type(row[0]) is not int or not -2147483648 <= row[0] <= 2147483647):
                    raise ValueError("código inválido")
                counts = row[1:]
            else:
                counts = row
            if any(type(x) is not int or not 0 <= x <= 2147483647 for x in counts):
                raise ValueError("contagem inválida")
            if key == "codigos" and row[2] > row[1]:
                raise ValueError("contagem divergente")
    return ready


def collect(connection, verifier, company, day):
    cursor = connection.cursor()
    try:
        table = "foafastamentos_tipos"
        rows = verifier._rows(cursor.tables(table=table, schema=verifier.OWNER, tableType="TABLE"))
        matches = [r for r in rows if verifier._name(r[1]) == verifier.OWNER and verifier._name(r[2]) == table and verifier._name(r[3]) == "table"]
        if len(matches) > 1:
            raise ValueError("tabela ambígua")
        catalog = {"tabela": "presente" if matches else "ausente", **{k: "ausente" for k in FIELDS}}
        if matches:
            columns = verifier._rows(cursor.columns(table=table, schema=verifier.OWNER))
            seen = set()
            for row in columns:
                if verifier._name(row[1]) != verifier.OWNER or verifier._name(row[2]) != table:
                    continue
                name = verifier._name(row[3])
                if name not in FIELDS:
                    continue
                if name in seen:
                    raise ValueError("coluna ambígua")
                seen.add(name)
                catalog[name] = "compativel" if verifier._family(row[5], FIELDS[name]) == "CONFIRMADO" else "incompativel"
        report = {"catalogo": catalog, "codigos": {"estado": "nao_executada", "linhas": []},
                  "vigencias": {"estado": "nao_executada", "linhas": []}}
        if matches and all(catalog[k] == "compativel" for k in ("i_afastamentos", "descricao")):
            for key, sql in (("codigos", CODE_SQL), ("vigencias", COUNT_SQL)):
                cursor.execute(sql, (day, day, company))
                rows = cursor.fetchmany(LIMIT + 1)
                if len(rows) > LIMIT:
                    raise ValueError("limite excedido")
                report[key] = {"estado": "executada_com_resultados" if rows else "executada_sem_linhas",
                               "linhas": [list(row) for row in rows]}
        validate(report)
        return report
    finally:
        cursor.close()
