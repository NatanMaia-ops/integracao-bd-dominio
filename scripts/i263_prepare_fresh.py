"""I26.3.3-R1.1 / F1-A — preparo de instalação sintética ou operacional autorizada.

Não inicia serviços, não autoriza startup, não restaura nem concede escopo.
Requer i263_bootstrap.py e i255c_lock.py existentes no mesmo diretório.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys

from i263_bootstrap import COMPONENTS, IMAGE_ID, validate_volumes, validate_volume_metadata
from i255c_lock import exclusive_lock

IMAGE = "ibd-i255d-final:20261204-r02-offline"
PROTECTED_PREFIXES = (
    "ibd-i263-lab-",
    "ibd-restore-synthetic-",
    "easypanel",
    "sped-c170-fixer",
    "traefik",
    "rustdesk",
    "openbot",
    "evolution",
)
PROTECTED_NETWORKS = frozenset({
    "easypanel", "bridge", "host", "none", "ingress", "docker_gwbridge",
})
ENVIRONMENTS = frozenset({"synthetic", "operational"})
# Layout demonstrado no laboratório I263-r02.
LAYOUT = {
    "panel": (10002, 10001, 0o750),
    "identity": (10001, 10001, 0o700),
    "ingestion": (10003, 10003, 0o700),
    "inbox": (10002, 10003, 0o3770),
    "custody": (10002, 10002, 0o700),
    "receipts": (10002, 10003, 0o2750),
    "receiver": (10002, 10002, 0o700),
    "machine-secret": (10003, 10003, 0o700),
    "backups": (10002, 10002, 0o700),
    "identity-backups": (10001, 10001, 0o700),
}
ENV_KEYS = {
    "panel": "PANEL", "identity": "IDENTITY", "ingestion": "INGESTION",
    "inbox": "INBOX", "custody": "CUSTODY", "receipts": "RECEIPTS",
    "receiver": "RECEIVER", "machine-secret": "MACHINE_SECRET",
    "backups": "BACKUP", "identity-backups": "IDENTITY_BACKUP",
}
SERVICES = {"web", "https-receiver", "importer", "maintenance",
            "identity-backup", "ingestion-maintenance"}

def require(condition, code):
    if not condition:
        raise ValueError(code)

def lab_names(lab_id):
    require(isinstance(lab_id, str) and re.fullmatch(r"20[0-9]{6}-r(?:0[4-9]|[1-9][0-9]+)", lab_id),
            "SYNTHETIC_LAB_ID_REQUIRED")
    prefix = f"ibd-i263-lab-{lab_id}-"
    project = f"ibd-i263-lab-{lab_id}"
    names = {n: prefix + n for n in COMPONENTS}
    validate_volumes(names, prefix)
    return project, prefix, names

def operational_names(prefix, authorized_prefix):
    require(isinstance(prefix, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{3,40}-", prefix),
            "INVALID_OPERATIONAL_PREFIX")
    require(isinstance(authorized_prefix, str) and authorized_prefix == prefix,
            "EXPLICIT_OPERATIONAL_PREFIX_AUTHORIZATION_REQUIRED")
    require(not any(prefix.startswith(item) for item in PROTECTED_PREFIXES),
            "PROTECTED_PREFIX_COLLISION")
    project = prefix[:-1]
    names = {n: prefix + n for n in COMPONENTS}
    validate_volumes(names, prefix)
    return project, prefix, names

def validate_operational_params(*, image, image_id, proxy_network, trusted_proxy_ip,
                                admin_login, sender_id=None, key_id=None,
                                companies=None, require_credential=False):
    require(isinstance(image, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{1,200}", image),
            "INVALID_OPERATIONAL_IMAGE")
    require(isinstance(image_id, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id),
            "INVALID_OPERATIONAL_IMAGE_ID")
    require(isinstance(proxy_network, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,80}", proxy_network),
            "INVALID_OPERATIONAL_NETWORK")
    require(proxy_network not in PROTECTED_NETWORKS
            and not any(proxy_network.startswith(item) for item in PROTECTED_PREFIXES),
            "PROTECTED_NETWORK_COLLISION")
    require(isinstance(trusted_proxy_ip, str) and bool(trusted_proxy_ip) and trusted_proxy_ip != "*",
            "INVALID_TRUSTED_PROXY_IP")
    try:
        net = ipaddress.ip_network(trusted_proxy_ip, strict=False)
    except ValueError:
        raise ValueError("INVALID_TRUSTED_PROXY_IP") from None
    require(net.prefixlen > 0, "INVALID_TRUSTED_PROXY_IP")
    require(isinstance(admin_login, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,40}", admin_login)
            and admin_login != "admin-lab",
            "INVALID_OPERATIONAL_ADMIN_LOGIN")
    if require_credential:
        require(isinstance(sender_id, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,64}", sender_id)
                and "synthetic" not in sender_id.casefold(),
                "INVALID_OPERATIONAL_SENDER_ID")
        require(isinstance(key_id, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,64}", key_id)
                and key_id.casefold() != "key"
                and "synthetic" not in key_id.casefold(),
                "INVALID_OPERATIONAL_KEY_ID")
        require(isinstance(companies, (list, tuple)) and len(companies) > 0
                and all(type(c) is int and 1 <= c <= 999999 for c in companies)
                and len(set(companies)) == len(companies),
                "INVALID_OPERATIONAL_COMPANIES")

def compose_values(project, names, session_file, *, image=IMAGE, proxy_network=None,
                   trusted_proxy_ip="127.0.0.1"):
    return {
        "IBD_IMAGE": image,
        "IBD_PROXY_NETWORK": proxy_network if proxy_network is not None else project + "-net",
        "IBD_TRUSTED_PROXY_IP": trusted_proxy_ip,
        "IBD_SESSION_SECRET_FILE": session_file.as_posix(),
        "IBD_ALLOW_SNAPSHOT_V3": "yes",
        **{f"IBD_{key}_VOLUME": names[n] for n, key in ENV_KEYS.items()},
    }

def validate_compose(cfg, names, project, *, image=IMAGE, proxy_network=None):
    expected_network = proxy_network if proxy_network is not None else project + "-net"
    volumes = cfg["volumes"]
    require(set(volumes) == set(COMPONENTS), "COMPOSE_VOLUME_SET")
    for key, name in names.items():
        v = volumes[key]
        require(v.get("name") == name and v.get("external") is True,
                "COMPOSE_VOLUME_MISMATCH")
    require(set(cfg["services"]) == SERVICES, "COMPOSE_SERVICE_SET")
    for key, service in cfg["services"].items():
        require(service.get("image") == image, "COMPOSE_IMAGE_MISMATCH")
        require(not service.get("ports"), "COMPOSE_PUBLISHED_PORT")
        if key not in {"web", "https-receiver"}:
            require(service.get("network_mode") == "none", "COMPOSE_NETWORK_MODE")
    networks = cfg["networks"]
    require(set(networks) == {"proxy"} and networks["proxy"].get("external") is True
            and networks["proxy"].get("name") == expected_network,
            "COMPOSE_NETWORK_MISMATCH")

def check_volume(info, name, project, component, *, environment="synthetic"):
    require(environment in ENVIRONMENTS, "INVALID_ENVIRONMENT")
    validate_volume_metadata(info, name, project, component)
    code = "SYNTHETIC_LABEL_REQUIRED" if environment == "synthetic" else "OPERATIONAL_LABEL_REQUIRED"
    require((info.get("Labels") or {}).get("ibd.environment") == environment, code)

def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

def write_new(path, value, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)

class Docker:
    def __init__(self, executable):
        self.executable = executable
        env = os.environ.copy()
        require(not env.get("DOCKER_HOST"), "DOCKER_HOST_OVERRIDE_REFUSED")
        self.env = {k: v for k, v in env.items()
                    if not k.upper().startswith(("IBD_", "COMPOSE_"))}
        self.context = None
        context = self.run("context", "show").strip()
        info = json.loads(self.run("context", "inspect", context))
        require(len(info) == 1, "DOCKER_CONTEXT_INVALID")
        host = info[0]["Endpoints"]["docker"]["Host"]
        # Never use SSH/TCP or an arbitrary remote Docker context.
        require(host in {"npipe:////./pipe/dockerDesktopLinuxEngine",
                         "unix:///var/run/docker.sock",
                         "npipe:////./pipe/docker_engine"},
                "LOCAL_DOCKER_CONTEXT_REQUIRED")
        self.context = context
        self.env.pop("DOCKER_CONTEXT", None)
        require(self.run("info", "--format", "{{.OSType}}/{{.Architecture}}").strip()
                in {"linux/x86_64", "linux/amd64"}, "LINUX_AMD64_REQUIRED")

    def run(self, *args, terminal=False):
        cmd = [self.executable]
        if self.context:
            cmd += ["--context", self.context]
        cmd += list(args)
        result = subprocess.run(cmd, env=self.env, check=False, text=True,
                                capture_output=not terminal)
        # Never print Docker output containing configuration, credentials, or DB data.
        if result.returncode:
            raise ValueError(f"DOCKER_COMMAND_FAILED_{args[0]}_{result.returncode}")
        return result.stdout or ""

    def image_check(self, *, image=IMAGE, image_id=IMAGE_ID):
        actual = self.run("image", "inspect", image, "--format", "{{.Id}}").strip()
        require(actual == image_id, "IMAGE_IDENTITY_MISMATCH")

    def volume_inventory(self, project, names, *, environment="synthetic"):
        existing = set(self.run("volume", "ls", "--format", "{{.Name}}").splitlines())
        present = set(names.values()) & existing
        require(not present or present == set(names.values()), "PARTIAL_VOLUME_INVENTORY")
        if not present:
            return False
        for n, name in names.items():
            info = json.loads(self.run("volume", "inspect", name))
            require(len(info) == 1, "VOLUME_METADATA_INVALID")
            check_volume(info[0], name, project, n, environment=environment)
            require(not self.run("ps", "-aq", "--filter", "volume=" + name).strip(),
                    "REFERENCED_VOLUME")
        return True

    def create_volumes(self, project, names, *, environment="synthetic"):
        require(environment in ENVIRONMENTS, "INVALID_ENVIRONMENT")
        for component, name in names.items():
            require(name not in self.run("volume", "ls", "--format", "{{.Name}}").splitlines(),
                    "VOLUME_COLLISION")
            out = self.run("volume", "create", "--driver", "local",
                           "--label", f"ibd.environment={environment}",
                           "--label", f"ibd.installation={project}",
                           "--label", f"ibd.component={component}", name).strip()
            require(out == name, "VOLUME_CREATE_MISMATCH")

    def helper(self, names, code, *, user="0:0", groups=(), caps=(), readonly=False, readonly_components=(),
               terminal=False, module=None, image_id=IMAGE_ID):
        args = ["run", "--rm", "--pull=never", "--network", "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt",
                "no-new-privileges:true", "--pids-limit", "64", "--memory",
                "256m", "--cpus", "0.5", "--user", user,
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m"]
        for group in groups:
            args += ["--group-add", str(group)]
        for cap in caps:
            args += ["--cap-add", cap]
        for component, name in names.items():
            mount = f"type=volume,source={name},target=/v/{component},volume-nocopy"
            if readonly or component in readonly_components:
                mount += ",readonly"
            args += ["--mount", mount]
        if terminal:
            args += ["-it"]
        args += ["--entrypoint", "python", image_id, "-B"]
        args += list(module) if module else ["-c", code]
        return self.run(*args, terminal=terminal)

# Embedded code runs in the approved Linux image; host has no volume filesystem access.
COMMON = """
import os, stat, sqlite3, json, secrets
from pathlib import Path
from contextlib import closing

def require(ok, code):
    if not ok:
        raise RuntimeError(code)

def mounted(p):
    require(p.is_mount() and stat.S_ISDIR(p.lstat().st_mode), 'MOUNT_REQUIRED')

def perms(p, uid, gid, mode, directory=True):
    i = p.lstat()
    require((stat.S_ISDIR(i.st_mode) if directory else stat.S_ISREG(i.st_mode))
            and (directory or i.st_nlink == 1)
            and (i.st_uid, i.st_gid, stat.S_IMODE(i.st_mode)) == (uid,gid,mode),
            'PERMISSION_MISMATCH')

def integrity(p):
    require(p.is_file() and not p.is_symlink(), 'SQLITE_MISSING')
    with closing(sqlite3.connect(p.as_uri() + '?mode=ro', uri=True)) as c:
        require(c.execute('pragma integrity_check').fetchall() == [('ok',)], 'SQLITE_INTEGRITY')
        return c.execute('pragma user_version').fetchone()[0]

def sync_dir(p):
    fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
"""
EMPTY = COMMON + "\nlayout = " + repr(LAYOUT) + """
for name in layout:
    p = Path('/v') / name
    mounted(p)
    require(not any(p.iterdir()), 'NONEMPTY_VOLUME')
print('EMPTY_VOLUMES=PASS')
"""
LAYOUT_CODE = EMPTY + """
for name, (uid,gid,mode) in layout.items():
    p = Path('/v') / name
    os.chown(p, uid, gid)
    os.chmod(p, mode)
    perms(p, uid, gid, mode)
for child, gid, mode in [('control',10002,0o700),('inbox',10003,0o3770)]:
    p = Path('/v/receiver') / child
    p.mkdir(mode=0o700)
    os.chown(p,10002,gid)
    os.chmod(p,mode)
    perms(p,10002,gid,mode)
for name in layout:
    sync_dir(Path('/v') / name)
print('POSIX_LAYOUT=PASS')
"""
INGESTION = COMMON + """
from integracao_bd_dominio.ingestion_state import IngestionState
p=Path('/v/ingestion/state.sqlite3')
mounted(p.parent)
perms(p.parent,10003,10003,0o700)
require(not any(p.parent.iterdir()), 'NONEMPTY_INGESTION')
s=IngestionState.initialize(str(p))
s.migrate_publication()
integrity(p)
sync_dir(p.parent)
print('INGESTION_INITIALIZED=PASS')
"""
INCIDENTS = COMMON + """
from integracao_bd_dominio.incidents import initialize_history
p=Path('/v/receiver/control')
mounted(p.parent)
perms(p,10002,10002,0o700)
require(not any(p.iterdir()), 'NONEMPTY_CONTROL')
initialize_history(str(p))
require(integrity(p/'incidents.sqlite3')==2, 'INCIDENT_SCHEMA')
perms(p/'incidents.sqlite3',10002,10002,0o600,False)
perms(p/'incidents.initialized',10002,10002,0o600,False)
sync_dir(p)
print('INCIDENT_HISTORY_INITIALIZED=PASS')
"""

def credential_code(sender="synthetic", key_id="key", companies=(1, 2)):
    return (
        COMMON
        + f"\n_sender = {sender!r}\n_key_id = {key_id!r}\n_companies = {list(companies)!r}\n"
        + """
p=Path('/v/machine-secret')
mounted(p)
perms(p,10003,10003,0o700)
require(not any(p.iterdir()), 'NONEMPTY_CREDENTIAL_VOLUME')
fd=os.open(p/'machine.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w',encoding='utf-8') as stream:
    os.fchmod(stream.fileno(),0o600)
    json.dump({'sender':_sender,'key_id':_key_id,'secret_hex':secrets.token_hex(32),
               'companies':_companies},stream)
    stream.flush()
    os.fsync(stream.fileno())
perms(p/'machine.json',10003,10003,0o600,False)
sync_dir(p)
print('MACHINE_CREDENTIAL_CREATED=PASS')
"""
    )

CREDENTIAL = credential_code()

RECEIVER_VERIFY = COMMON + """
from integracao_bd_dominio.https_runtime import create_app
require((os.getuid(),os.getgid())==(10003,10003),'RECEIVER_IDENTITY')
for name in ['inbox','ingestion','receipts','machine-secret']:
    mounted(Path('/v')/name)
for name in ['inbox','ingestion']:
    require(os.access(Path('/v')/name,os.W_OK),'RECEIVER_WRITE_REQUIRED')
for name in ['receipts','machine-secret']:
    require(os.access(Path('/v')/name,os.R_OK|os.X_OK)
            and not os.access(Path('/v')/name,os.W_OK),'RECEIVER_READONLY_REQUIRED')
credential=Path('/v/machine-secret/machine.json')
require(os.access(credential,os.R_OK) and not os.access(credential,os.W_OK),
        'CREDENTIAL_READONLY_REQUIRED')
os.environ.update({
    'IBD_HTTPS_RECEIVER_ENABLED':'yes',
    'IBD_HTTPS_CREDENTIAL_FILE':str(credential),
    'IBD_HTTPS_INGESTION_SQLITE':'/v/ingestion/state.sqlite3',
    'IBD_HTTPS_INBOX':'/v/inbox',
    'IBD_HTTPS_RECEIPTS_DIR':'/v/receipts',
    'IBD_HTTPS_IMPORTER_UID':'10002',
    'IBD_INGESTION_MAX_RECORDS':'100000',
    'IBD_ALLOW_SNAPSHOT_V3':'yes',
})
app=create_app()
require(any(getattr(r,'path',None)=='/health' for r in app.routes),'HEALTH_ROUTE_MISSING')
print('RECEIVER_FACTORY_AND_EFFECTIVE_PERMISSIONS=PASS')
"""

def identity_verify_code(admin_login="admin-lab"):
    return (
        COMMON
        + f"\n_admin_login = {admin_login!r}\n"
        + """
p=Path('/v/identity/identity.sqlite3')
mounted(p.parent)
perms(p.parent,10001,10001,0o700)
require(integrity(p)==1,'IDENTITY_SCHEMA')
with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as c:
    require(c.execute('pragma application_id').fetchone()[0]==1229079625,'IDENTITY_APP_ID')
    require(c.execute('select login,active,administrator from users').fetchall()
            == [(_admin_login,1,1)],'INITIAL_ADMIN_MISMATCH')
    for table in ['user_module_permissions','user_company_permissions']:
        require(c.execute('select count(*) from '+table).fetchone()==(0,), 'INITIAL_SCOPE_NOT_EMPTY')
print('IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS')
"""
    )

IDENTITY_VERIFY = identity_verify_code()

FINAL = COMMON + "\nlayout = " + repr(LAYOUT) + """
for name,(uid,gid,mode) in layout.items():
    p=Path('/v')/name
    mounted(p)
    perms(p,uid,gid,mode)
    if name not in {'identity','ingestion','receiver','machine-secret'}:
        require(not any(p.iterdir()),'UNEXPECTED_ENTRIES')
perms(Path('/v/receiver/control'),10002,10002,0o700)
perms(Path('/v/receiver/inbox'),10002,10003,0o3770)
perms(Path('/v/machine-secret/machine.json'),10003,10003,0o600,False)
integrity(Path('/v/ingestion/state.sqlite3'))
require(integrity(Path('/v/receiver/control/incidents.sqlite3'))==2,'INCIDENT_SCHEMA')
require(integrity(Path('/v/identity/identity.sqlite3'))==1,'IDENTITY_SCHEMA')
print('PREPARED_LAYOUT_AND_THREE_SQLITE=PASS')
"""

def checked_helper(docker, names, code, expected, **kwargs):
    output = docker.helper(names, code, **kwargs)
    require(expected in output.splitlines(), "HELPER_EVIDENCE_MISSING")
    print(expected, flush=True)

def record(runtime, phase, **fields):
    # Each step is exclusive. A partial state is retained; never auto-resume.
    write_new(runtime / (phase + ".json"), json.dumps({
        "phase": phase, "created_utc": datetime.now(timezone.utc).isoformat(), **fields
    }, indent=2) + "\n")

def prepare(docker, root, lab_id=None, *, apply=False, confirm_custody=False,
            operational_prefix=None, authorized_operational_prefix=None,
            image=IMAGE, image_id=IMAGE_ID, proxy_network=None,
            trusted_proxy_ip="127.0.0.1", admin_login="admin-lab",
            sender_id=None, key_id=None, companies=None):
    is_operational = operational_prefix is not None or authorized_operational_prefix is not None
    require((lab_id is not None) != is_operational, "EXCLUSIVE_TARGET_MODE_REQUIRED")
    if is_operational:
        project, prefix, names = operational_names(operational_prefix, authorized_operational_prefix)
        validate_operational_params(
            image=image,
            image_id=image_id,
            proxy_network=proxy_network,
            trusted_proxy_ip=trusted_proxy_ip,
            admin_login=admin_login,
            sender_id=sender_id,
            key_id=key_id,
            companies=companies,
            require_credential=apply,
        )
        environment = "operational"
        custody_error = "EXPLICIT_OPERATIONAL_CUSTODY_REVIEW_REQUIRED"
        eff_image, eff_image_id = image, image_id
        eff_network, eff_trusted_ip = proxy_network, trusted_proxy_ip
        eff_admin = admin_login
        eff_cred_code = credential_code(sender=sender_id, key_id=key_id, companies=companies) if apply else CREDENTIAL
        eff_id_verify = identity_verify_code(eff_admin)
    else:
        project, prefix, names = lab_names(lab_id)
        environment = "synthetic"
        custody_error = "EXPLICIT_SYNTHETIC_CUSTODY_REVIEW_REQUIRED"
        eff_image, eff_image_id = IMAGE, IMAGE_ID
        eff_network, eff_trusted_ip = None, "127.0.0.1"
        eff_admin = "admin-lab"
        eff_cred_code = CREDENTIAL
        eff_id_verify = IDENTITY_VERIFY

    runtime = root / "artifacts" / (project + "-runtime")
    compose = root / "deploy/i25/compose.json"
    require(compose.is_file(), "COMPOSE_FILE_REQUIRED")
    require(not os.path.lexists(runtime), "EXISTING_BOOTSTRAP_STATE_PRESERVED")
    if is_operational:
        docker.image_check(image=eff_image, image_id=eff_image_id)
        existing = docker.volume_inventory(project, names, environment=environment)
    else:
        docker.image_check()
        existing = docker.volume_inventory(project, names)
    helper_img_kw = {"image_id": eff_image_id} if is_operational else {}
    if existing:
        checked_helper(docker, names, EMPTY, "EMPTY_VOLUMES=PASS",
                       readonly=True, caps=("DAC_OVERRIDE",), **helper_img_kw)
    if not apply:
        print("INVENTORY=PASS; PREPARATION=NOT_EXECUTED")
        return 2
    require(confirm_custody, custody_error)
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(), "INTERACTIVE_TERMINAL_REQUIRED")
    runtime.mkdir(mode=0o700)
    binding = {"project": project, "prefix": prefix, "image_id": eff_image_id,
               "volumes": names, "compose_sha256": hashlib.sha256(compose.read_bytes()).hexdigest()}
    if is_operational:
        binding.update({
            "environment": "operational",
            "scope": "authorized_operational",
            "image": eff_image,
            "proxy_network": eff_network,
            "trusted_proxy_ip": eff_trusted_ip,
            "admin_login": eff_admin,
        })
    record(runtime, "BOOTSTRAP_INCOMPLETE", **binding)
    session = runtime / "session_secret"
    # Host-side session key created at 0600 on POSIX; Windows ACL custody is validated separately.
    write_new(session, secrets.token_urlsafe(48))
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        os.chown(session, 0, 10001)
        os.chmod(session, 0o640)
    env = runtime / "compose.env"
    values = (
        compose_values(project, names, session, image=eff_image,
                       proxy_network=eff_network, trusted_proxy_ip=eff_trusted_ip)
        if is_operational
        else compose_values(project, names, session)
    )
    # Compose single quotes avoid interpreting '$' in local paths.
    require(all("'" not in v and "\n" not in v and "\r" not in v for v in values.values()),
            "ENV_VALUE_UNSUPPORTED")
    write_new(env, "".join(f"{k}='{v}'\n" for k, v in values.items()))
    cfg = json.loads(docker.run("compose", "-p", project, "--env-file", str(env),
                                "-f", str(compose), "--profile", "importer",
                                "--profile", "maintenance", "config", "--format", "json"))
    if is_operational:
        validate_compose(cfg, names, project, image=eff_image, proxy_network=eff_network)
    else:
        validate_compose(cfg, names, project)
    if not existing:
        if is_operational:
            docker.create_volumes(project, names, environment=environment)
        else:
            docker.create_volumes(project, names)
    if is_operational:
        require(docker.volume_inventory(project, names, environment=environment), "VOLUME_INVENTORY_MISSING")
    else:
        require(docker.volume_inventory(project, names), "VOLUME_INVENTORY_MISSING")
    checked_helper(docker, names, LAYOUT_CODE, "POSIX_LAYOUT=PASS",
                   caps=("CHOWN","FOWNER","FSETID","DAC_OVERRIDE"), **helper_img_kw)
    record(runtime, "01_layout")
    checked_helper(docker, {"receiver": names["receiver"]}, INCIDENTS,
                   "INCIDENT_HISTORY_INITIALIZED=PASS", user="10002:10002", groups=(10001,10003), **helper_img_kw)
    checked_helper(docker, {"ingestion": names["ingestion"]}, INGESTION,
                   "INGESTION_INITIALIZED=PASS", user="10003:10003", **helper_img_kw)
    checked_helper(docker, {"machine-secret": names["machine-secret"]}, eff_cred_code,
                   "MACHINE_CREDENTIAL_CREATED=PASS", user="10003:10003", **helper_img_kw)
    checked_helper(docker, {n: names[n] for n in ("inbox","ingestion","receipts","machine-secret")},
                   RECEIVER_VERIFY, "RECEIVER_FACTORY_AND_EFFECTIVE_PERMISSIONS=PASS",
                   user="10003:10003", readonly_components=("receipts","machine-secret"), **helper_img_kw)
    record(runtime, "02_state")
    # The existing CLI prompts on a real TTY. No password in argv, env or logs.
    docker.helper({"identity": names["identity"]}, "", user="10001:10001",
                  terminal=True, module=("-m","integracao_bd_dominio.bootstrap_identity",
                      "--database","/v/identity/identity.sqlite3",
                      "--approved-directory","/v/identity","--login",eff_admin,
                      "--confirm-custody-reviewed"), **helper_img_kw)
    checked_helper(docker, {"identity": names["identity"]}, eff_id_verify,
                   "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS", user="10001:10001", readonly=True, **helper_img_kw)
    checked_helper(docker, names, FINAL, "PREPARED_LAYOUT_AND_THREE_SQLITE=PASS",
                   readonly=True, caps=("DAC_OVERRIDE",), **helper_img_kw)
    if is_operational:
        require(docker.volume_inventory(project, names, environment=environment), "VOLUME_INVENTORY_MISSING")
        docker.image_check(image=eff_image, image_id=eff_image_id)
    else:
        require(docker.volume_inventory(project, names), "VOLUME_INVENTORY_MISSING")
        docker.image_check()
    record(runtime, "PREPARED_AWAITING_FIRST_IMPORT", **binding,
           startup_authorized=False, panel_database="PENDING_FIRST_IMPORT")
    # BOOTSTRAP_INCOMPLETE intentionally remains. Only a future distinct gate may
    # authorize service startup after appropriate further checks.
    print("PREPARATION=PASS; PANEL_DATABASE=PENDING_FIRST_IMPORT; STARTUP=NOT_AUTHORIZED")
    return 0

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab-id", help="YYYYMMDD-rNN, r04 or later (modo sintético)")
    p.add_argument("--operational-prefix", help="Prefixo operacional autorizado terminado em '-' (ex.: ibd-prod-)")
    p.add_argument("--authorized-operational-prefix", help="Confirmação idêntica do prefixo operacional")
    p.add_argument("--image", default=IMAGE)
    p.add_argument("--image-id", default=IMAGE_ID)
    p.add_argument("--proxy-network")
    p.add_argument("--trusted-proxy-ip", default="127.0.0.1")
    p.add_argument("--admin-login", default="admin-lab")
    p.add_argument("--sender-id")
    p.add_argument("--key-id")
    p.add_argument("--company", type=int, action="append")
    p.add_argument("--docker", default=shutil.which("docker"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm-synthetic-custody-reviewed", action="store_true")
    p.add_argument("--confirm-operational-custody-reviewed", action="store_true")
    a=p.parse_args(argv)
    root=Path(__file__).resolve().parents[1]
    if not a.docker:
        raise ValueError("DOCKER_NOT_FOUND")
    artifacts=root/"artifacts"
    artifacts.mkdir(exist_ok=True)
    info=artifacts.lstat()
    require(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not getattr(info,"st_file_attributes",0) & 0x400,
            "ARTIFACTS_DIRECTORY_REDIRECTED")
    with exclusive_lock(artifacts/".i255c-capture.lock"):
        if a.operational_prefix is not None or a.authorized_operational_prefix is not None:
            return prepare(
                Docker(a.docker),
                root,
                apply=a.apply,
                confirm_custody=a.confirm_operational_custody_reviewed,
                operational_prefix=a.operational_prefix,
                authorized_operational_prefix=a.authorized_operational_prefix,
                image=a.image,
                image_id=a.image_id,
                proxy_network=a.proxy_network,
                trusted_proxy_ip=a.trusted_proxy_ip,
                admin_login=a.admin_login,
                sender_id=a.sender_id,
                key_id=a.key_id,
                companies=a.company,
            )
        return prepare(Docker(a.docker),root,a.lab_id,apply=a.apply,
                       confirm_custody=a.confirm_synthetic_custody_reviewed)

if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        # ValueErrors created in this file have fixed codes. Do not echo arbitrary
        # errors from Docker/JSON or filesystem paths containing sensitive data.
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+",str(exc)) else type(exc).__name__
        print("BOOTSTRAP_REFUSED; STATE_PRESERVED; REASON="+code, file=sys.stderr)
        raise SystemExit(1) from None
