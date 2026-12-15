"""Interpretação provisória das evidências locais MVP-03B.3, sem I/O."""

from enum import Enum


class EmployeeState(Enum):
    WORKING = "trabalhando"
    DEPARTED = "desligado"
    ABSENT = "afastado"
    VACATION = "ferias"
    UNKNOWN = "desconhecida"


def classify_state(row):
    """Só interpreta código inteiro de uma única situação vigente."""
    count = row.get("current_status_count")
    code = row.get("current_status_code")
    if type(count) is not int or count != 1 or type(code) is not int:
        return EmployeeState.UNKNOWN
    if code == 1:
        return EmployeeState.WORKING
    if code == 8:
        return EmployeeState.DEPARTED
    if code == 9:
        return EmployeeState.VACATION
    if code in {5, 6, 7, 18, 32, 59}:
        return EmployeeState.ABSENT
    return EmployeeState.UNKNOWN


def snapshot_status(row, *, version=1):
    """Projeção explícita da situação funcional: v1 conservador; v2 e v3 distinguem férias (FUNC-01)."""
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("Versão de snapshot incompatível")
    return {
        EmployeeState.WORKING: "ativo",
        EmployeeState.DEPARTED: "desligado",
        EmployeeState.ABSENT: "afastado",
        EmployeeState.VACATION: "ferias" if version in (2, 3) else "desconhecida",
        EmployeeState.UNKNOWN: "desconhecida",
    }[classify_state(row)]
