"""Provisionamento inicial de escopo administrativo operacional (IBD).

Reutiliza IdentityStore.change_permission() (contexto confiável de infraestrutura,
preservando as restrições de web.py) e backup_identity() diretamente na imagem
Docker existente, sem rebuild. Monta panel somente leitura e não modifica
snapshots, demais volumes, usuários ou outras permissões.
"""
from __future__ import annotations

import argparse
import json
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

ALLOWED_MODULES = frozenset({"vacations", "asos"})


def validate_provisioning_params(*, login, companies, modules, image, image_id):
    require(
        isinstance(login, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", login),
        "INVALID_ADMIN_LOGIN",
    )
    require(
        isinstance(companies, (list, tuple))
        and len(companies) > 0
        and all(type(c) is int and 1 <= c <= 999999 for c in companies)
        and len(set(companies)) == len(companies),
        "INVALID_OPERATIONAL_COMPANIES",
    )
    require(
        isinstance(modules, (list, tuple))
        and len(modules) > 0
        and all(isinstance(m, str) and m in ALLOWED_MODULES for m in modules)
        and len(set(modules)) == len(modules),
        "INVALID_OPERATIONAL_MODULES",
    )
    require(
        isinstance(image, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{1,200}", image),
        "INVALID_OPERATIONAL_IMAGE",
    )
    require(
        isinstance(image_id, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id),
        "INVALID_OPERATIONAL_IMAGE_ID",
    )
    return tuple(sorted(companies)), tuple(sorted(modules))


def preflight_code(login, companies, modules):
    return (
        COMMON
        + f"\n_login = {login!r}\n_companies = {list(companies)!r}\n_modules = {list(modules)!r}\n"
        + """
from integracao_bd_dominio.identity_store import IdentityStore
from integracao_bd_dominio.snapshots import load_snapshot

id_db = Path('/v/identity/identity.sqlite3')
bk_dir = Path('/v/identity-backups')
panel_db = Path('/v/panel/painel.sqlite3')
mounted(id_db.parent)
mounted(bk_dir)
mounted(panel_db.parent)
perms(id_db.parent, 10001, 10001, 0o700)
perms(bk_dir, 10001, 10001, 0o700)
require(os.access(panel_db, os.R_OK) and not os.access(panel_db, os.W_OK)
        and not os.access(panel_db.parent, os.W_OK), 'PANEL_NOT_READONLY')
require(integrity(id_db) == 1, 'IDENTITY_SCHEMA')
integrity(panel_db)

snap = load_snapshot(str(panel_db), allow_v3=True)
available = {row['codi_emp'] for row in snap['companies']}
require(set(_companies) <= available, 'COMPANY_NOT_IN_IMPORTED_SNAPSHOT')

store = IdentityStore(str(id_db))
user = store.get_by_login(_login)
require(user is not None and user.active and user.administrator, 'ADMIN_USER_NOT_FOUND_OR_INACTIVE')
print('SCOPE_PROVISIONING_PREFLIGHT=PASS')
"""
    )


def provision_code(login, companies, modules):
    return (
        COMMON
        + f"\n_login = {login!r}\n_companies = {list(companies)!r}\n_modules = {list(modules)!r}\n"
        + """
import hashlib
from integracao_bd_dominio.backup_identity import backup_identity
from integracao_bd_dominio.identity_store import IdentityStore
from integracao_bd_dominio.snapshots import load_snapshot

def _file_sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

def _snapshot_other_state(db_path, admin_id):
    with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=5)) as c:
        users = c.execute(
            'SELECT id, login, password_hash, active, administrator, session_version FROM users ORDER BY id'
        ).fetchall()
        other_mods = c.execute(
            'SELECT user_id, module FROM user_module_permissions WHERE user_id <> ? ORDER BY user_id, module',
            (admin_id,),
        ).fetchall()
        other_comps = c.execute(
            'SELECT user_id, company_id FROM user_company_permissions WHERE user_id <> ? ORDER BY user_id, company_id',
            (admin_id,),
        ).fetchall()
    return users, other_mods, other_comps

id_db = Path('/v/identity/identity.sqlite3')
bk_dir = Path('/v/identity-backups')
panel_db = Path('/v/panel/painel.sqlite3')
mounted(id_db.parent)
mounted(bk_dir)
mounted(panel_db.parent)
perms(id_db.parent, 10001, 10001, 0o700)
perms(bk_dir, 10001, 10001, 0o700)
require(os.access(panel_db, os.R_OK) and not os.access(panel_db, os.W_OK)
        and not os.access(panel_db.parent, os.W_OK), 'PANEL_NOT_READONLY')
require(integrity(id_db) == 1, 'IDENTITY_SCHEMA')
integrity(panel_db)

panel_hash_before = _file_sha256(panel_db)
snap = load_snapshot(str(panel_db), allow_v3=True)
available = {row['codi_emp'] for row in snap['companies']}
require(set(_companies) <= available, 'COMPANY_NOT_IN_IMPORTED_SNAPSHOT')

store = IdentityStore(str(id_db))
admin = store.get_by_login(_login)
require(admin is not None and admin.active and admin.administrator, 'ADMIN_USER_NOT_FOUND_OR_INACTIVE')

mods_before, comps_before = store.permissions(admin.id)
other_before = _snapshot_other_state(id_db, admin.id)

backup_name, backup_ts, backup_sha256 = backup_identity(str(id_db), str(bk_dir))
print(f'IDENTITY_BACKUP=PASS arquivo={backup_name} horario_utc={backup_ts} sha256={backup_sha256}', flush=True)

for mod in _modules:
    store.change_permission(
        admin.id, admin.id, module=mod, grant=True,
        actor_version=admin.session_version, require_actor_company=False,
    )
for comp in _companies:
    store.change_permission(
        admin.id, admin.id, company=comp, grant=True,
        actor_version=admin.session_version, require_actor_company=False,
    )

mods_after, comps_after = store.permissions(admin.id)
require(mods_after == (mods_before | set(_modules)), 'FINAL_MODULES_MISMATCH')
require(comps_after == (comps_before | set(_companies)), 'FINAL_COMPANIES_MISMATCH')
require(_snapshot_other_state(id_db, admin.id) == other_before, 'OTHER_USERS_OR_PERMISSIONS_MUTATED')
require(integrity(id_db) == 1, 'IDENTITY_INTEGRITY_AFTER_PROVISIONING')
require(_file_sha256(panel_db) == panel_hash_before, 'PANEL_DATABASE_MODIFIED')
print(
    f'SCOPE_PROVISIONING=PASS login={_login} companies={sorted(comps_after)} modules={sorted(mods_after)}',
    flush=True,
)
"""
    )


def _validate_volumes(docker, project, names):
    existing = set(docker.run("volume", "ls", "--format", "{{.Name}}").splitlines())
    target = {k: names[k] for k in ("identity", "identity-backups", "panel")}
    require(set(target.values()) <= existing, "REQUIRED_VOLUMES_MISSING")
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
    companies,
    modules,
    image,
    image_id,
    runtime_dir=None,
    apply=False,
    confirm_provisioning=False,
):
    project, _, names = operational_names(operational_prefix, authorized_operational_prefix)
    scope_companies, scope_modules = validate_provisioning_params(
        login=login, companies=companies, modules=modules, image=image, image_id=image_id
    )
    resolve_runtime_dir(root, project, runtime_dir)
    docker.image_check(image=image, image_id=image_id)
    target_volumes = _validate_volumes(docker, project, names)

    output = docker.helper(
        target_volumes,
        preflight_code(login, scope_companies, scope_modules),
        user="10001:10001",
        readonly=True,
        image_id=image_id,
    )
    require("SCOPE_PROVISIONING_PREFLIGHT=PASS" in output.splitlines(), "PREFLIGHT_FAILED")
    print("SCOPE_PROVISIONING_PREFLIGHT=PASS", flush=True)

    if not apply:
        print("SCOPE_PROVISIONING=NOT_EXECUTED")
        return 2

    require(confirm_provisioning, "EXPLICIT_SCOPE_PROVISIONING_CONFIRMATION_REQUIRED")

    out = docker.helper(
        target_volumes,
        provision_code(login, scope_companies, scope_modules),
        user="10001:10001",
        readonly=False,
        readonly_components=("panel",),
        image_id=image_id,
    )
    for line in out.splitlines():
        if line.startswith(("IDENTITY_BACKUP=PASS", "SCOPE_PROVISIONING=PASS")):
            print(line, flush=True)
    require(any(line.startswith("IDENTITY_BACKUP=PASS") for line in out.splitlines()), "BACKUP_EVIDENCE_MISSING")
    require(any(line.startswith("SCOPE_PROVISIONING=PASS") for line in out.splitlines()), "PROVISIONING_EVIDENCE_MISSING")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--operational-prefix", required=True)
    p.add_argument("--authorized-operational-prefix", required=True)
    p.add_argument("--login", required=True)
    p.add_argument("--company", type=int, action="append", required=True)
    p.add_argument("--module", choices=sorted(ALLOWED_MODULES), action="append", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--image-id", required=True)
    p.add_argument("--runtime-dir", help="Diretório runtime existente (ex.: de release anterior)")
    p.add_argument("--docker", default=shutil.which("docker"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm-scope-provisioning", action="store_true")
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
            companies=a.company,
            modules=a.module,
            image=a.image,
            image_id=a.image_id,
            runtime_dir=runtime,
            apply=a.apply,
            confirm_provisioning=a.confirm_scope_provisioning,
        )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Exception, KeyboardInterrupt) as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+", str(exc)) else type(exc).__name__
        print("SCOPE_PROVISIONING_REFUSED; PRESERVE_STATE; REASON=" + code, file=sys.stderr)
        raise SystemExit(1) from None
