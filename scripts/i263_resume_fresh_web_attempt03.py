"""Segunda tentativa de validação web r04; preserva evidências anteriores."""
from __future__ import annotations
import argparse
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata
from uuid import UUID

from i263_prepare_fresh import Docker,IMAGE_ID,COMMON,lab_names,compose_values,check_volume,checked_helper,record,require
from i263_start_fresh import (directory,regular,digest,load_marker,compose_args,
    validate_runtime_config,inspect_one,verify_service,wait_healthy,panel_code,mount,lab_run)
from i255c_lock import exclusive_lock

LAB="20261205-r04"
SCOPE_CODE=COMMON+"""
p=Path('/v/identity/identity.sqlite3')
mounted(p.parent)
perms(p.parent,10001,10001,0o700)
require(integrity(p)==1,'IDENTITY_SCHEMA')
with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as c:
    users=c.execute('select id,login,active,administrator from users').fetchall()
    require(len(users)==1 and users[0][1:]==('admin-lab',1,1),'ADMIN_MISMATCH')
    uid=users[0][0]
    require(set(c.execute('select user_id,module from user_module_permissions'))==
            {(uid,'vacations'),(uid,'asos')},'MODULE_SCOPE_MISMATCH')
    require(c.execute('select user_id,company_id from user_company_permissions').fetchall()==
            [(uid,1)],'COMPANY_SCOPE_MISMATCH')
print('EXISTING_SCOPE_COMPANY1_ONLY=PASS')
"""

def choose_extractor():
    for module in ("pypdf","PyPDF2"):
        try:
            reader=importlib.import_module(module).PdfReader
        except (ImportError,AttributeError,OSError):
            continue
        def extract(path,reader=reader):
            with path.open("rb") as stream:
                pdf=reader(stream)
                return "\n".join(p.extract_text() or "" for p in pdf.pages)
        return module,extract
    try:
        fitz=importlib.import_module("fitz")
        if hasattr(fitz,"open"):
            def extract(path):
                with fitz.open(path) as pdf:
                    return "\n".join(p.get_text() for p in pdf)
            return "PyMuPDF",extract
    except (ImportError,OSError):
        pass
    try:
        pdfplumber=importlib.import_module("pdfplumber")
        def extract(path):
            with pdfplumber.open(path) as pdf:
                return "\n".join(p.extract_text() or "" for p in pdf.pages)
        return "pdfplumber",extract
    except (ImportError,OSError):
        pass
    exe=shutil.which("pdftotext")
    if exe:
        def extract(path):
            return subprocess.run([exe,"-layout","-enc","UTF-8",str(path),"-"],check=True,
                   capture_output=True).stdout.decode("utf-8")
        return "pdftotext",extract
    raise ValueError("PDF_TEXT_EXTRACTOR_UNAVAILABLE")

def normalized(text):
    return " ".join(unicodedata.normalize("NFKC",text).casefold().split())

def validate_text(text,company):
    value=normalized(text)
    require(bool(value),"PDF_TEXT_EMPTY")
    if company==1:
        require("pessoa ficticia um" in value,"PDF_POSITIVE_CONTROL_MISSING")
        require("pessoa ficticia dois" not in value and "empresa ficticia dois" not in value,
                "PDF_UNAUTHORIZED_COMPANY2_CONTENT")
    else:
        require("pessoa ficticia" not in value and "empresa ficticia" not in value,
                "PDF_UNAUTHORIZED_CONTENT")
        require("nenhum registro" in value,"PDF_EMPTY_REPORT_NOT_CONFIRMED")

def evidence_check(evidence,extractor):
    statuses=json.loads(regular(evidence/"http-status.json").read_text(encoding="utf-8"))
    expected={f"{kind}-company{company}" for kind in ("vacations","asos") for company in (1,2)}
    require(set(statuses)==expected,"PDF_EVIDENCE_INCOMPLETE")
    for kind in ("vacations","asos"):
        for company in (1,2):
            name=f"{kind}-company{company}"
            status=statuses[name]
            print("CHECKING_PDF="+name,flush=True)
            path=evidence/(name+".pdf")
            if company==2 and status in (403,404):
                require(not os.path.lexists(path),"PDF_EVIDENCE_CONFLICT")
                print(name.upper()+"_DENIED_HTTP=PASS")
            else:
                require(status==200,"UNEXPECTED_PDF_STATUS")
                with regular(path).open("rb") as stream:
                    require(stream.read(5)==b"%PDF-","PDF_SIGNATURE_INVALID")
                validate_text(extractor(path),company)
                print(name.upper()+"_TEXT_SCOPE=PASS")

def markers(runtime,project,prefix,names,compose):
    directory(runtime)
    binding={"project":project,"prefix":prefix,"image_id":IMAGE_ID,"volumes":names,
             "compose_sha256":digest(compose)}
    phases=["BOOTSTRAP_INCOMPLETE","PREPARED_AWAITING_FIRST_IMPORT",
            "FIRST_IMPORT_AUTHORIZED","FIRST_IMPORT_VALIDATED","FRESH_STARTUP_AUTHORIZED"]
    data={}
    for phase in phases:
        m=load_marker(runtime,phase)
        require(all(m.get(k)==v for k,v in binding.items()),"MARKER_BINDING_MISMATCH")
        data[phase]=m
    snapshot=data["FIRST_IMPORT_VALIDATED"]["snapshot_id"]
    require(str(UUID(snapshot))==snapshot,"SNAPSHOT_UUID_INVALID")
    require(all(data[p]["snapshot_id"]==snapshot for p in phases[2:]),"SNAPSHOT_BINDING_MISMATCH")
    require(data["FIRST_IMPORT_AUTHORIZED"].get("panel_startup_authorized") is False,
            "FIRST_IMPORT_GATE_INVALID")
    require(data["FRESH_STARTUP_AUTHORIZED"].get("scope")=="synthetic_lab_only",
            "STARTUP_SCOPE_INVALID")
    for phase,dirname in (("WEB_VALIDATION_RESUMED","web-resume-evidence"),
                          ("WEB_VALIDATION_RESUMED_02","web-resume-evidence-02")):
        prior=load_marker(runtime,phase)
        require(all(prior.get(k)==v for k,v in binding.items())
                and prior.get("snapshot_id")==snapshot
                and prior.get("action")=="restart_existing_web_only",
                "PREVIOUS_ATTEMPT_BINDING_MISMATCH")
        old_evidence=runtime/dirname
        if os.path.lexists(old_evidence):
            directory(old_evidence)
            require(not any(old_evidence.iterdir()),"PREVIOUS_PDF_EVIDENCE_REQUIRES_REVIEW")
    for filename in ("FRESH_LAB_COMPLETED.json","WEB_VALIDATION_RESUMED_03.json","web-resume-evidence-03"):
        require(not os.path.lexists(runtime/filename),"EXISTING_RESUME_EVIDENCE_PRESERVED")
    session=regular(runtime/"session_secret")
    values=compose_values(project,names,session)
    require(regular(runtime/"compose.env").read_text(encoding="utf-8")==
            "".join(f"{k}='{v}'\n" for k,v in values.items()),"ENV_CHANGED")
    return binding,snapshot

def verify_stopped(docker,root,runtime,project,names):
    docker.image_check()
    cmd=compose_args(root,runtime,project)
    cfg=json.loads(docker.run(*cmd,"config","--format","json"))
    validate_runtime_config(cfg,names,project,runtime/"session_secret")
    network=project+"-net"
    info=json.loads(docker.run("network","inspect",network))
    require(len(info)==1 and info[0]["Internal"] and info[0]["Driver"]=="bridge"
            and (info[0].get("Labels") or {}).get("ibd.installation")==project,
            "ISOLATED_NETWORK_INVALID")
    require(not info[0].get("Containers"),"NETWORK_HAS_ACTIVE_ENDPOINTS")
    containers={}
    for cid in docker.run("ps","-aq","--filter","label=com.docker.compose.project="+project).splitlines():
        c=inspect_one(docker,cid)
        service=c["Config"]["Labels"]["com.docker.compose.service"]
        require(service in {"web","https-receiver"} and service not in containers and
                not c["State"]["Running"],"UNEXPECTED_PROJECT_CONTAINER")
        containers[service]=c["Id"]
    require(set(containers)=={"web","https-receiver"},"PROJECT_CONTAINER_SET_MISMATCH")
    require(not docker.run("ps","-q","--filter","label=ibd.installation="+project).strip(),
            "LAB_PROXY_ACTIVE")
    for name,cid in containers.items():
        verify_service(docker,cid,project,name,names,network,runtime/"session_secret")
    for component,name in names.items():
        info=json.loads(docker.run("volume","inspect",name))
        require(len(info)==1,"VOLUME_METADATA_INVALID")
        check_volume(info[0],name,project,component)
        for cid in docker.run("ps","-aq","--filter","volume="+name).splitlines():
            require(any(full.startswith(cid) for full in containers.values()),"FOREIGN_VOLUME_REFERENCE")
    return containers["web"]

def probe_evidence(docker,evidence):
    code=("from pathlib import Path; import os; p=Path('/evidence'); "
          "assert p.is_mount() and not any(p.iterdir()), 'MOUNT_OR_EMPTY'; "
          "f=p/'.write-probe'; "
          "fd=os.open(f,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600); "
          "os.close(fd); f.unlink(); print('EVIDENCE_MOUNT_WRITE=PASS')")
    out=docker.run("run","--rm","--pull=never","--network","none","--read-only",
        "--cap-drop","ALL","--security-opt","no-new-privileges:true",
        "--user","10001:10001","--pids-limit","32","--memory","128m",
        "--mount",mount(evidence,"/evidence",readonly=False),
        "--entrypoint","python",IMAGE_ID,"-B","-c",code)
    require("EVIDENCE_MOUNT_WRITE=PASS" in out.splitlines() and not any(evidence.iterdir()),
            "EVIDENCE_MOUNT_NOT_WRITABLE")
    print("EVIDENCE_MOUNT_WRITE=PASS",flush=True)

def execute(docker,root,*,apply=False):
    project,prefix,names=lab_names(LAB)
    runtime=root/"artifacts"/(project+"-runtime")
    binding,snapshot=markers(runtime,project,prefix,names,root/"deploy/i25/compose.json")
    extractor_name,extractor=choose_extractor()
    print("PDF_EXTRACTOR="+extractor_name,flush=True)
    web=verify_stopped(docker,root,runtime,project,names)
    checked_helper(docker,{"panel":names["panel"]},panel_code(snapshot),
                   "FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
    checked_helper(docker,{"identity":names["identity"]},SCOPE_CODE,
                   "EXISTING_SCOPE_COMPANY1_ONLY=PASS",user="10001:10001",readonly=True)
    print("WEB_RESUME_PREFLIGHT=PASS; ATTEMPT=03",flush=True)
    if not apply:
        return 2
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
            "INTERACTIVE_TERMINAL_REQUIRED")
    script=regular(root/"scripts/homologacao/i263_resume_web_check_attempt03.py")
    record(runtime,"WEB_VALIDATION_RESUMED_03",**binding,snapshot_id=snapshot,
           action="restart_existing_web_only")
    evidence=runtime/"web-resume-evidence-03"
    evidence.mkdir(mode=0o700)
    probe_evidence(docker,evidence)
    print("STARTING_EXISTING_PANEL",flush=True)
    try:
        docker.run("start",web)
        verify_service(docker,web,project,"web",names,project+"-net",runtime/"session_secret")
        wait_healthy(docker,web)
        print("PANEL_HEALTH=PASS",flush=True)
        print("STARTING_WEB_VALIDATOR",flush=True)
        lab_run(docker,"container:"+web,"10001:10001",
                [mount(evidence,"/evidence",readonly=False),
                 mount(names["identity"],"/identity","volume",True)],script,terminal=True)
        evidence_check(evidence,extractor)
        checked_helper(docker,{"panel":names["panel"]},panel_code(snapshot),
                       "FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
        checked_helper(docker,{"identity":names["identity"]},SCOPE_CODE,
                       "EXISTING_SCOPE_COMPANY1_ONLY=PASS",user="10001:10001",readonly=True)
    finally:
        docker.run("stop",web)
        require(not docker.run("ps","-q","--filter","label=com.docker.compose.project="+project).strip(),
                "LAB_CONTAINER_ACTIVE")
        require(not docker.run("ps","-q","--filter","label=ibd.installation="+project).strip(),
                "LAB_PROXY_ACTIVE")
        print("LAB_SHUTDOWN=PASS")
    record(runtime,"FRESH_LAB_COMPLETED",**binding,snapshot_id=snapshot,
           shutdown=True,production_authorized=False,web_validation="resumed_pdf_text_checked_attempt_03")
    print("FRESH_INSTALLATION_HOMOLOGATION=PASS; PRODUCTION=NOT_AUTHORIZED")
    return 0

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--docker",default=shutil.which("docker"))
    p.add_argument("--apply",action="store_true")
    a=p.parse_args(argv)
    require(a.docker,"DOCKER_NOT_FOUND")
    root=Path(__file__).resolve().parents[1]
    directory(root/"artifacts")
    with exclusive_lock(root/"artifacts"/".i255c-capture.lock"):
        return execute(Docker(a.docker),root,apply=a.apply)

if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (Exception,KeyboardInterrupt) as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Za-z0-9_]+",str(exc)) else type(exc).__name__
        print("WEB_RESUME_REFUSED; PRESERVE_STATE; REASON="+code,file=sys.stderr)
        raise SystemExit(1) from None
