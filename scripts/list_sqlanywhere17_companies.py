"""Lista limitada de códigos; seleção não implica autorização."""

PAGE_SIZE = 128
QUERY = "SELECT TOP 129 codi_emp FROM bethadba.geempre WHERE codi_emp > ? ORDER BY codi_emp"


def parse_after(value):
    if value == "-1" and type(value) is str:
        return -1
    if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise ValueError("cursor inválido")
    after = int(value)
    if after > 2147483647:
        raise ValueError("cursor inválido")
    return after


def validate(report, after):
    if type(report) is not dict or set(report) != {"codigos", "proximo"}:
        raise ValueError("resultado inválido")
    codes = report["codigos"]
    if type(codes) is not list or len(codes) > PAGE_SIZE:
        raise ValueError("resultado inválido")
    prev = after
    for code in codes:
        if type(code) is not int or not prev < code <= 2147483647:
            raise ValueError("código inválido")
        prev = code
    next_value = report["proximo"]
    if next_value is not None and (type(next_value) is not int or len(codes) != PAGE_SIZE or next_value != codes[-1]):
        raise ValueError("cursor inválido")


def collect(connection, after):
    cursor = connection.cursor()
    try:
        cursor.execute(QUERY, (after,))
        rows = cursor.fetchmany(PAGE_SIZE + 1)
        if len(rows) > PAGE_SIZE + 1 or any(len(row) != 1 for row in rows):
            raise ValueError("resultado inválido")
        codes = [row[0] for row in rows]
        # Validar também a linha extra antes de oferecer a próxima página.
        for i, code in enumerate(codes):
            if type(code) is not int or not (after if i == 0 else codes[i - 1]) < code <= 2147483647:
                raise ValueError("código inválido")
        report = {"codigos": codes[:PAGE_SIZE], "proximo": codes[PAGE_SIZE - 1] if len(codes) > PAGE_SIZE else None}
        validate(report, after)
        return report
    finally:
        cursor.close()
