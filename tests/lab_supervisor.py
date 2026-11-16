"""Desafio efêmero do processo supervisor para ensaios locais opt-in."""

import os
import secrets
import sys

CHALLENGE_KEY = "IBD_LAB_CHILD_CHALLENGE"
PARENT_KEY = "IBD_LAB_PARENT_PID"


def prepare_child(environment):
    """Enviar segredo aleatório por ambiente e stdin, nunca na linha de comando."""
    child_environment = dict(environment)
    challenge = secrets.token_hex(32)
    child_environment[CHALLENGE_KEY] = challenge
    child_environment[PARENT_KEY] = str(os.getpid())
    return child_environment, challenge + "\n"


def accept_child(environment=None, *, stream=None):
    """Falhar antes de qualquer conexão se o filho não vier do fluxo supervisionado."""
    environment = os.environ if environment is None else environment
    stream = sys.stdin if stream is None else stream
    challenge = environment.get(CHALLENGE_KEY, "")
    parent = environment.get(PARENT_KEY, "")
    if (
        len(challenge) != 64
        or any(char not in "0123456789abcdef" for char in challenge)
        or not parent.isdecimal()
        or len(parent) > 10
        or int(parent) != os.getppid()
        or stream.isatty()
    ):
        return False
    try:
        received = stream.readline(66)
    except Exception:  # noqa: BLE001 - entrada inválida nunca deve abrir conexão
        return False
    return secrets.compare_digest(received, challenge + "\n")
