"""Recuperação administrativa de senha de administrador operacional (IBD).

Reutiliza IdentityStore.replace_password() (Argon2id + incremento de session_version)
e backup_identity() diretamente na imagem Docker existente, sem reconstrução.
Monta exclusivamente os volumes identity e identity-backups, preservando todos
os demais volumes, dados importados, usuários e permissões.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys

from i255c_lock import exclusive_lock
from i263_activate_operational import resolve_runtime_dir
from i263_prepare_fresh import (
    COMMON,
    Docker,
    check_volume,
    operational_names,
    require,
)


def validate_recovery_params(*, login, image, image_id):
    require(
        isinstance(login, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", login),
        "INVALID_ADMIN_LOGIN",
    )
    require(
        isinstance(image, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{1,200}", image),
        "INVALID_OPERATIONAL_IMAGE",
    )
    require(
        isinstance(image_id, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id),
        "INVALID_OPERATIONAL_IMAGE_ID",
    )


def preflight_code(login):
    return (
        COMMON
        + f"\n_login = {login!r}\n"
        + """
from integracao_bd_dominio.identity_store import IdentityStore
p = Path('/v/identity/identity.sqlite3')
b = Path('/v/identity-backups')
mounted(p.parent)
mounted(b)
perms(p.parent, 10001, 10001, 0o700)
perms(b, 10001, 10001, 0o700)
require(integrity(p) == 1, 'IDENTITY_SCHEMA')
store = IdentityStore(str(p))
user = store.get_by_login(_login)
require(user is not None and user.active and user.administrator, 'ADMIN_USER_NOT_FOUND_OR_INACTIVE')
print('PASSWORD_RECOVERY_PREFLIGHT=PASS')
"""
    )


def recovery_code(login):
    return (
        COMMON
        + f"\n_login = {login!r}\n"
        + """
import getpass, sys, warnings
from integracao_bd_dominio.backup_identity import backup_identity
from integracao_bd_dominio.identity_store import IdentityStore

def _snapshot_access(db_path):
    with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=5)) as c:
        users = c.execute('SELECT id, login, active, administrator FROM users ORDER BY id').fetchall()
        mods = c.execute('SELECT user_id, module FROM user_module_permissions ORDER BY user_id, module').fetchall()
        comps = c.execute('SELECT user_id, company_id FROM user_company_permissions ORDER BY user_id, company_id').fetchall()
    return users, mods, comps

p = Path('/v/identity/identity.sqlite3')
b = Path('/v/identity-backups')
mounted(p.parent)
mounted(b)
perms(p.parent, 10001, 10001, 0o700)
perms(b, 10001, 10001, 0o700)
require(integrity(p) == 1, 'IDENTITY_SCHEMA')

store = IdentityStore(str(p))
before = store.get_by_login(_login)
require(before is not None and before.active and before.administrator, 'ADMIN_USER_NOT_FOUND_OR_INACTIVE')
access_before = _snapshot_access(p)

backup_name, backup_ts, backup_sha256 = backup_identity(str(p), str(b))
print(f'IDENTITY_BACKUP=PASS arquivo={backup_name} horario_utc={backup_ts} sha256={backup_sha256}', flush=True)

with warnings.catch_warnings():
    warnings.simplefilter('error', getpass.GetPassWarning)
    first = getpass.getpass('Nova senha do administrador (entrada oculta): ')
    second = getpass.getpass('Confirme a nova senha (entrada oculta): ')

require(first == second and 1 <= len(first.encode('utf-8')) <= 1024, 'PASSWORD_CONFIRMATION_INVALID')

store.replace_password(before.id, before.id, first, actor_version=before.session_version)

after = store.authenticate(_login, first)
first = ''
second = ''
require(after is not None, 'NEW_PASSWORD_AUTH_FAILED')
require(
    after.id == before.id
    and after.login == before.login
    and after.active is True
    and after.administrator is True,
    'ADMIN_IDENTITY_MISMATCH',
)
require(after.session_version == before.session_version + 1, 'SESSION_VERSION_NOT_INCREMENTED')
require(not store.is_session_valid(before.id, before.session_version), 'PREVIOUS_SESSION_STILL_VALID')
require(_snapshot_access(p) == access_before, 'USER_OR_PERMISSIONS_MUTATED')
require(integrity(p) == 1, 'IDENTITY_INTEGRITY_AFTER_RECOVERY')
print('PASSWORD_RECOVERY=PASS; SESSION_VERSION_INCREMENTED=PASS; AUTH_VERIFIED=PASS', flush=True)
"""
    )


def _validate_identity_volumes(docker, project, names):
    existing = set(docker.run("volume", "ls", "--format", "{{.Name}}").splitlines())
    target = {k: names[k] for k in ("identity", "identity-backups")}
    require(set(target.values()) <= existing, "IDENTITY_VOLUMES_MISSING")
    for component, name in target.items():
        info = json.loads(docker.run("volume", "inspect", name))
        require(len(info) == 1, "VOLUME_METADATA_INVALID")
        check_volume(info[0], name, project, component, environment="operational")
    return target


def execute(
    docker,
    root,
    *,
    operational_prefix,
    authorized_operational_prefix,
    login,
    image,
    image_id,
    runtime_dir=None,
    apply=False,
    confirm_recovery=False,
):
    project, _, names = operational_names(operational_prefix, authorized_operational_prefix)
    validate_recovery_params(login=login, image=image, image_id=image_id)
    resolve_runtime_dir(root, project, runtime_dir)
    docker.image_check(image=image, image_id=image_id)
    target_volumes = _validate_identity_volumes(docker, project, names)

    output = docker.helper(
        target_volumes,
        preflight_code(login),
        user="10001:10001",
        readonly=True,
        image_id=image_id,
    )
    require("PASSWORD_RECOVERY_PREFLIGHT=PASS" in output.splitlines(), "PREFLIGHT_FAILED")
    print("PASSWORD_RECOVERY_PREFLIGHT=PASS", flush=True)

    if not apply:
        print("PASSWORD_RECOVERY=NOT_EXECUTED")
        return 2

    require(confirm_recovery, "EXPLICIT_PASSWORD_RECOVERY_CONFIRMATION_REQUIRED")
    require(
        sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
        "INTERACTIVE_TERMINAL_REQUIRED",
    )

    docker.helper(
        target_volumes,
        recovery_code(login),
        user="10001:10001",
        readonly=False,
        terminal=True,
        image_id=image_id,
    )
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--operational-prefix", required=True)
    p.add_argument("--authorized-operational-prefix", required=True)
    p.add_argument("--login", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--image-id", required=True)
    p.add_argument("--runtime-dir", help="Diretório runtime existente (ex.: de release anterior)")
    p.add_argument("--docker", default=shutil.which("docker"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm-password-recovery", action="store_true")
    a = p.parse_args(argv)
    require(a.docker, "DOCKER_NOT_FOUND")
    root = Path(__file__).resolve().parents[1]
    project, _, _ = operational_names(a.operational_prefix, a.authorized_operational_prefix)
    runtime = resolve_runtime_dir(root, project, a.runtime_dir)
    with exclusive_lock(runtime.parent / ".i255c-capture.lock"):
        return execute(
            Docker(a.docker),
            root,
            operational_prefix=a.operational_prefix,
            authorized_operational_prefix=a.authorized_operational_prefix,
            login=a.login,
            image=a.image,
            image_id=a.image_id,
            runtime_dir=runtime,
            apply=a.apply,
            confirm_recovery=a.confirm_password_recovery,
        )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Exception, KeyboardInterrupt) as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+", str(exc)) else type(exc).__name__
        print("PASSWORD_RECOVERY_REFUSED; PRESERVE_STATE; REASON=" + code, file=sys.stderr)
        raise SystemExit(1) from None
