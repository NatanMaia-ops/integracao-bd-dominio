"""I26.3.3-R1.2 / F1-A — gate sintético r04+ e preflight operacional autorizado."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from uuid import uuid4
from i263_prepare_fresh import (
    COMMON, FINAL, IDENTITY_VERIFY, Docker, IMAGE, IMAGE_ID, lab_names,
    operational_names, validate_operational_params, identity_verify_code,
    compose_values, validate_compose, require, checked_helper, record,
)
from i255c_lock import exclusive_lock

TARGETS = {
    "https-receiver": {"inbox":("/inbox",False), "ingestion":("/ingestion",False),
        "receipts":("/receipts",True), "machine-secret":("/run/secrets",True)},
    "web": {"panel":("/panel",True), "identity":("/identity",False)},
    "importer": {"receiver":("/receiver",False), "inbox":("/receiver/inbox",False),
                 "custody":("/custody",False), "receipts":("/receipts",False),
                 "panel":("/panel",False)},
}
USERS = {"https-receiver":"10003:10003", "web":"10001:10001", "importer":"10002:10002"}

def regular(path):
    info=path.lstat()
    require(stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not getattr(info,"st_file_attributes",0)&0x400, "REGULAR_FILE_REQUIRED")
    return path

def directory(path):
    info=path.lstat()
    require(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not getattr(info,"st_file_attributes",0)&0x400, "SAFE_DIRECTORY_REQUIRED")

def digest(path):
    return hashlib.sha256(regular(path).read_bytes()).hexdigest()

def load_marker(runtime, name):
    result=json.loads(regular(runtime/(name+".json")).read_text(encoding="utf-8"))
    require(result.get("phase")==name,"MARKER_PHASE_MISMATCH")
    return result

def validate_markers(runtime, project, prefix, names, compose, *,
                     environment="synthetic", image=IMAGE, image_id=IMAGE_ID,
                     proxy_network=None, trusted_proxy_ip="127.0.0.1",
                     admin_login="admin-lab"):
    directory(runtime)
    expected={"project":project,"prefix":prefix,"image_id":image_id,"volumes":names,
              "compose_sha256":digest(compose)}
    if environment == "operational":
        expected.update({
            "environment": "operational",
            "scope": "authorized_operational",
            "image": image,
            "proxy_network": proxy_network,
            "trusted_proxy_ip": trusted_proxy_ip,
            "admin_login": admin_login,
        })
    for phase in ("BOOTSTRAP_INCOMPLETE","PREPARED_AWAITING_FIRST_IMPORT"):
        marker=load_marker(runtime,phase)
        require(all(marker.get(key)==v for key,v in expected.items()), "PREPARATION_BINDING_MISMATCH")
    require(marker.get("startup_authorized") is False and
            marker.get("panel_database")=="PENDING_FIRST_IMPORT","PREPARATION_STATE_INVALID")
    for phase in ("01_layout","02_state"):
        load_marker(runtime,phase)
    require(not any(os.path.lexists(runtime/(phase+".json")) for phase in
                    ("FIRST_IMPORT_AUTHORIZED","FIRST_IMPORT_VALIDATED","FRESH_STARTUP_AUTHORIZED",
                     "FRESH_LAB_COMPLETED")), "PREVIOUS_GATE_STATE_PRESERVED")
    require(not os.path.lexists(runtime/"tls"), "PREVIOUS_TLS_STATE_PRESERVED")
    session=regular(runtime/"session_secret")
    values=(
        compose_values(project,names,session,image=image,
                       proxy_network=proxy_network,trusted_proxy_ip=trusted_proxy_ip)
        if environment == "operational"
        else compose_values(project,names,session)
    )
    env=regular(runtime/"compose.env")
    expected_env="".join(f"{k}='{v}'\n" for k,v in values.items())
    require(env.read_text(encoding="utf-8")==expected_env, "ENV_CHANGED")
    require(re.fullmatch(r"[A-Za-z0-9_-]{43,128}", session.read_text(encoding="ascii")),
            "SESSION_SECRET_INVALID")
    return expected

def validate_runtime_config(cfg,names,project,session,*,image=IMAGE,proxy_network=None):
    if image == IMAGE and proxy_network is None:
        validate_compose(cfg,names,project)
    else:
        validate_compose(cfg,names,project,image=image,proxy_network=proxy_network)
    for name,targets in TARGETS.items():
        s=cfg["services"][name]
        require(s.get("user")==USERS[name] and s.get("read_only") is True
                and "ALL" in s.get("cap_drop",[]) and not s.get("privileged")
                and "no-new-privileges:true" in s.get("security_opt",[]),
                "SERVICE_SECURITY_MISMATCH")
        mounts=s.get("volumes",[])
        actual={v["source"]:(v["target"],v.get("read_only",False))
                for v in mounts if v.get("type")=="volume"}
        require(actual==targets and len(mounts)==len(targets)+(name=="web"),
                "SERVICE_MOUNT_MISMATCH")
        binds=[v for v in mounts if v.get("type")!="volume"]
        if name=="web":
            require(len(binds)==1 and binds[0].get("type")=="bind"
                    and Path(binds[0]["source"]).resolve()==session.resolve()
                    and binds[0]["target"]=="/run/secrets/session_secret"
                    and binds[0].get("read_only") is True, "SESSION_BIND_MISMATCH")
        if name=="importer":
            require(set(map(str,s.get("group_add",[])))=={"10001","10003"},
                    "IMPORTER_GROUPS_MISMATCH")
        else:
            require(set(s.get("networks",{}))=={"proxy"},"SERVICE_NETWORK_MISMATCH")

def compose_args(root,runtime,project):
    return ["compose","-p",project,"--env-file",str(runtime/"compose.env"),
            "-f",str(root/"deploy/i25/compose.json"),"--profile","importer","--profile","maintenance"]

def verify_project_empty(docker,project,*,environment="synthetic"):
    require(not docker.run("ps","-aq","--filter","label=com.docker.compose.project="+project).strip(),
            "PROJECT_CONTAINERS_EXIST")
    require(not docker.run("ps","-aq","--filter","name=^/"+project+"-proxy$").strip(),
            "PROXY_NAME_OCCUPIED")
    if environment == "synthetic":
        require(project+"-net" not in docker.run("network","ls","--format","{{.Name}}").splitlines(),
                "NETWORK_ALREADY_EXISTS")

def preflight(docker,root,runtime,project,prefix,names,*,
              environment="synthetic",image=IMAGE,image_id=IMAGE_ID,
              proxy_network=None,trusted_proxy_ip="127.0.0.1",admin_login="admin-lab"):
    is_operational = environment == "operational"
    if is_operational:
        binding=validate_markers(runtime,project,prefix,names,root/"deploy/i25/compose.json",
                                 environment=environment,image=image,image_id=image_id,
                                 proxy_network=proxy_network,trusted_proxy_ip=trusted_proxy_ip,
                                 admin_login=admin_login)
        docker.image_check(image=image,image_id=image_id)
        require(docker.volume_inventory(project,names,environment=environment),"VOLUMES_MISSING")
        verify_project_empty(docker,project,environment=environment)
    else:
        binding=validate_markers(runtime,project,prefix,names,root/"deploy/i25/compose.json")
        docker.image_check()
        require(docker.volume_inventory(project,names),"VOLUMES_MISSING")
        verify_project_empty(docker,project)
    cmd=compose_args(root,runtime,project)
    cfg=json.loads(docker.run(*cmd,"config","--format","json"))
    if is_operational:
        validate_runtime_config(cfg,names,project,runtime/"session_secret",
                                image=image,proxy_network=proxy_network)
        helper_kw={"image_id":image_id}
        id_code=identity_verify_code(admin_login)
    else:
        validate_runtime_config(cfg,names,project,runtime/"session_secret")
        helper_kw={}
        id_code=IDENTITY_VERIFY
    checked_helper(docker,names,FINAL,"PREPARED_LAYOUT_AND_THREE_SQLITE=PASS",
                   readonly=True,caps=("DAC_OVERRIDE",),**helper_kw)
    checked_helper(docker,{"identity":names["identity"]},id_code,
                   "IDENTITY_BOOTSTRAP_AND_EMPTY_SCOPE=PASS",user="10001:10001",readonly=True,**helper_kw)
    # Previous prepared root layout is insufficient alone: make the empty inbox,
    # panel, receipts and custody check explicit; FINAL already checks them.
    print("FRESH_GATE_PREFLIGHT=PASS")
    return binding,cmd

def inspect_one(docker, identifier):
    arr=json.loads(docker.run("inspect",identifier))
    require(len(arr)==1,"CONTAINER_INSPECT_INVALID")
    return arr[0]

def service_id(docker,cmd,service):
    ids=docker.run(*cmd,"ps","-q",service).splitlines()
    require(len(ids)==1 and re.fullmatch(r"[0-9a-f]{12,64}",ids[0]),"SERVICE_ID_INVALID")
    return ids[0]

def verify_service(docker,identifier,project,name,names,network,session):
    c=inspect_one(docker,identifier)
    config=c["Config"]; host=c["HostConfig"]
    labels=config.get("Labels") or {}
    require(labels.get("com.docker.compose.project")==project
            and labels.get("com.docker.compose.service")==name
            and c["Image"]==IMAGE_ID and config["User"]==USERS[name],
            "RUNNING_SERVICE_IDENTITY_MISMATCH")
    require(host.get("ReadonlyRootfs") is True and not host.get("Privileged")
            and not host.get("PortBindings") and not host.get("PublishAllPorts"),
            "RUNNING_SERVICE_SECURITY_MISMATCH")
    require(set(c["NetworkSettings"]["Networks"])=={network},"RUNNING_NETWORK_MISMATCH")
    mounts=[m for m in c["Mounts"] if m["Type"]!="tmpfs"]
    require(all(m["Destination"]=="/tmp" for m in c["Mounts"] if m["Type"]=="tmpfs"),"UNEXPECTED_TMPFS")
    actual={m["Name"]:(m["Destination"],not m["RW"]) for m in mounts if m["Type"]=="volume"}
    expected={names[k]:v for k,v in TARGETS[name].items()}
    require(actual==expected and len(mounts) == len(expected)+(name=="web"),
            "RUNNING_MOUNTS_MISMATCH")
    if name=="web":
        binds=[m for m in c["Mounts"] if m["Type"]=="bind"]
        require(len(binds)==1 and binds[0]["Destination"]=="/run/secrets/session_secret"
                and not binds[0]["RW"],"RUNNING_SECRET_MOUNT_MISMATCH")

def wait_healthy(docker,identifier):
    deadline=time.monotonic()+100
    while time.monotonic()<deadline:
        state=inspect_one(docker,identifier)["State"]
        require(state.get("Running"),"SERVICE_STOPPED")
        health=(state.get("Health") or {}).get("Status")
        if health=="healthy":
            return
        require(health!="unhealthy","SERVICE_UNHEALTHY")
        time.sleep(1)
    raise ValueError("SERVICE_HEALTH_TIMEOUT")

def panel_code(snapshot_id):
    return COMMON + "\nsnapshot_id=" + repr(snapshot_id) + """
p=Path('/v/panel/painel.sqlite3')
mounted(p.parent)
require((os.getuid(),os.getgid())==(10001,10001),'PANEL_READER_IDENTITY')
require(os.access(p,os.R_OK) and not os.access(p,os.W_OK)
        and not os.access(p.parent,os.W_OK),'PANEL_NOT_READONLY')
integrity(p)
with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as c:
    require(c.execute('select snapshot_id from snapshot_meta').fetchall()==[(snapshot_id,)],'SNAPSHOT_MISMATCH')
    require(c.execute('select count(*) from snapshot_integrity').fetchone()==(1,),'INTEGRITY_ROW_MISMATCH')
print('FIRST_PANEL_SNAPSHOT_VALIDATED=PASS')
"""

def mount(src,target,kind="bind",readonly=True):
    return "type="+kind+",source="+str(src)+",target="+target+(
        ",volume-nocopy" if kind=="volume" else "")+(",readonly" if readonly else "")

def lab_run(docker,network,user,mounts,script,*,snapshot=None,terminal=False):
    args=["run","--rm","--pull=never","--network",network,"--read-only","--cap-drop","ALL",
          "--security-opt","no-new-privileges:true","--user",user,"--pids-limit","64",
          "--memory","256m","--cpus","0.5","--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=32m"]
    for value in mounts:
        args+=["--mount",value]
    if snapshot:
        args+=["--env","IBD_LAB_SNAPSHOT_ID="+snapshot]
    if terminal:
        args+=["-it"]
    args+=["--mount",mount(regular(script),"/lab.py"),"--entrypoint","python",
           IMAGE_ID,"-B","/lab.py"]
    return docker.run(*args,terminal=terminal)

def execute(docker,root,lab_id=None,*,apply=False,
            operational_prefix=None,authorized_operational_prefix=None,
            image=IMAGE,image_id=IMAGE_ID,proxy_network=None,
            trusted_proxy_ip="127.0.0.1",admin_login="admin-lab"):
    is_operational = operational_prefix is not None or authorized_operational_prefix is not None
    require((lab_id is not None) != is_operational,"EXCLUSIVE_TARGET_MODE_REQUIRED")
    if is_operational:
        require(not apply,"OPERATIONAL_SYNTHETIC_GATE_REFUSED")
        project,prefix,names=operational_names(operational_prefix,authorized_operational_prefix)
        validate_operational_params(
            image=image,image_id=image_id,proxy_network=proxy_network,
            trusted_proxy_ip=trusted_proxy_ip,admin_login=admin_login,
            require_credential=False,
        )
        runtime=root/"artifacts"/(project+"-runtime")
        preflight(
            docker,root,runtime,project,prefix,names,
            environment="operational",image=image,image_id=image_id,
            proxy_network=proxy_network,trusted_proxy_ip=trusted_proxy_ip,
            admin_login=admin_login,
        )
        print("OPERATIONAL_PREFLIGHT=PASS; STARTUP=NOT_AUTHORIZED")
        return 2
    project,prefix,names=lab_names(lab_id)
    runtime=root/"artifacts"/(project+"-runtime")
    binding,cmd=preflight(docker,root,runtime,project,prefix,names)
    if not apply:
        print("GATE_PREFLIGHT_ONLY; STARTUP=NOT_AUTHORIZED")
        return 2
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),"INTERACTIVE_TERMINAL_REQUIRED")
    # Existing synthetic TLS generator from the previously approved smoke.
    sys.path.insert(0,str(root/"scripts/homologacao"))
    from i255d_smoke import create_tls
    scripts=root/"scripts/homologacao"
    sender=regular(scripts/"i263_fresh_sender.py")
    validator=regular(scripts/"i263_fresh_web_check.py")
    proxy_image=docker.run("image","inspect","nginx:stable-alpine","--format","{{.Id}}").strip()
    require(re.fullmatch(r"sha256:[0-9a-f]{64}",proxy_image),"LOCAL_PROXY_IMAGE_REQUIRED")
    network=project+"-net"
    proxy_name=project+"-proxy"
    snapshot=str(uuid4())
    record(runtime,"FIRST_IMPORT_AUTHORIZED",**binding,snapshot_id=snapshot,
           allowed_services=["https-receiver","importer"],panel_startup_authorized=False)
    attempted=[]; proxy_id=None; network_id=None
    completed=False; cleanup=True
    try:
        tls=runtime/"tls"; tls.mkdir(mode=0o700); create_tls(tls)
        network_id=docker.run("network","create","--internal","--driver","bridge",
                   "--label","ibd.environment=synthetic","--label","ibd.installation="+project,network).strip()
        ni=json.loads(docker.run("network","inspect",network))
        require(len(ni)==1 and ni[0]["Id"]==network_id and ni[0]["Internal"]
                and not ni[0].get("Containers"),"ISOLATED_NETWORK_INVALID")
        docker.image_check()
        attempted.append("https-receiver")
        docker.run(*cmd,"up","-d","--pull","never","--no-build","--no-deps","https-receiver")
        receiver=service_id(docker,cmd,"https-receiver")
        verify_service(docker,receiver,project,"https-receiver",names,network,runtime/"session_secret")
        wait_healthy(docker,receiver)
        print("RECEIVER_HEALTH=PASS")
        require(not docker.run(*cmd,"ps","-q","web").strip(),"PANEL_STARTED_PREMATURELY")
        proxy_id=docker.run("run","-d","--pull=never","--name",proxy_name,
             "--network",network,"--network-alias","i255-proxy",
             "--label","ibd.environment=synthetic","--label","ibd.installation="+project,
             "--security-opt","no-new-privileges:true","--memory","128m","--cpus","0.25",
             "--mount",mount(tls,"/tls"),proxy_image,
             "nginx","-g","daemon off;","-c","/tls/nginx.conf").strip()
        docker.run("exec",proxy_id,"nginx","-t","-c","/tls/nginx.conf")
        print("TLS_PROXY_START=PASS")
        out=lab_run(docker,network,"10003:10003",
                    [mount(names["machine-secret"],"/credential","volume"),mount(tls/"cert.pem","/tls/cert.pem")],
                    sender,snapshot=snapshot)
        require("SYNTHETIC_HTTPS_PUBLISHED=PASS" in out.splitlines(),"PUBLICATION_NOT_CONFIRMED")
        print("SYNTHETIC_HTTPS_PUBLISHED=PASS")
        docker.image_check()
        out=docker.run(*cmd,"run","--rm","--no-deps","--pull","never","importer")
        require("Snapshots novos importados: 1" in out.splitlines(),"FIRST_IMPORT_COUNT_MISMATCH")
        print("FIRST_IMPORT_COUNT=1")
        checked_helper(docker,{"panel":names["panel"]},panel_code(snapshot),
                       "FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
        out=docker.run(*cmd,"run","--rm","--no-deps","--pull","never","importer")
        require("Snapshots novos importados: 0" in out.splitlines(),"SECOND_IMPORT_COUNT_MISMATCH")
        print("SECOND_IMPORT_COUNT=0")
        checked_helper(docker,{"panel":names["panel"]},panel_code(snapshot),
                       "FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
        record(runtime,"FIRST_IMPORT_VALIDATED",**binding,snapshot_id=snapshot)
        # Only after the imported SQLite has passed the read-only reader check.
        docker.image_check()
        record(runtime,"FRESH_STARTUP_AUTHORIZED",**binding,snapshot_id=snapshot,
               scope="synthetic_lab_only",allowed_services=["web","https-receiver"])
        attempted.append("web")
        docker.run(*cmd,"up","-d","--pull","never","--no-build","--no-deps","web")
        web=service_id(docker,cmd,"web")
        verify_service(docker,web,project,"web",names,network,runtime/"session_secret")
        wait_healthy(docker,web)
        print("PANEL_HEALTH=PASS")
        lab_run(docker,"container:"+web,"10001:10001",
                [mount(names["identity"],"/identity","volume",False)],validator,terminal=True)
        checked_helper(docker,{"panel":names["panel"]},panel_code(snapshot),
                       "FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
        completed=True
    finally:
        # Only stop our own project services/proxy. Preserve containers, volumes,
        # network, marker files and TLS evidence; never invoke down -v or prune.
        for name in reversed(attempted):
            try:
                docker.run(*cmd,"stop",name)
            except Exception:
                cleanup=False
        if proxy_id:
            try:
                docker.run("stop",proxy_id)
            except Exception:
                cleanup=False
        try:
            require(not docker.run("ps","-q","--filter",
                    "label=com.docker.compose.project="+project).strip(),"LAB_CONTAINER_ACTIVE")
            require(not docker.run("ps","-q","--filter",
                    "label=ibd.installation="+project).strip(),"LAB_PROXY_ACTIVE")
        except Exception:
            cleanup=False
        print("LAB_SHUTDOWN="+("PASS" if cleanup else "FAIL"),flush=True)
    require(cleanup,"LAB_SHUTDOWN_FAILED")
    require(completed,"LAB_INCOMPLETE")
    record(runtime,"FRESH_LAB_COMPLETED",**binding,snapshot_id=snapshot,
           shutdown=True,production_authorized=False)
    print("FRESH_INSTALLATION_HOMOLOGATION=PASS; PRODUCTION=NOT_AUTHORIZED")
    return 0

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab-id")
    p.add_argument("--operational-prefix")
    p.add_argument("--authorized-operational-prefix")
    p.add_argument("--image",default=IMAGE)
    p.add_argument("--image-id",default=IMAGE_ID)
    p.add_argument("--proxy-network")
    p.add_argument("--trusted-proxy-ip",default="127.0.0.1")
    p.add_argument("--admin-login",default="admin-lab")
    p.add_argument("--docker",default=shutil.which("docker"))
    p.add_argument("--apply",action="store_true")
    a=p.parse_args(argv)
    require(a.docker,"DOCKER_NOT_FOUND")
    root=Path(__file__).resolve().parents[1]
    directory(root/"artifacts")
    with exclusive_lock(root/"artifacts"/".i255c-capture.lock"):
        if a.operational_prefix is not None or a.authorized_operational_prefix is not None:
            return execute(
                Docker(a.docker),root,apply=a.apply,
                operational_prefix=a.operational_prefix,
                authorized_operational_prefix=a.authorized_operational_prefix,
                image=a.image,image_id=a.image_id,proxy_network=a.proxy_network,
                trusted_proxy_ip=a.trusted_proxy_ip,admin_login=a.admin_login,
            )
        return execute(Docker(a.docker),root,a.lab_id,apply=a.apply)

if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (Exception,KeyboardInterrupt) as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+",str(exc)) else type(exc).__name__
        print("FRESH_GATE_REFUSED; PRESERVE_STATE; REASON="+code,file=sys.stderr)
        raise SystemExit(1) from None
