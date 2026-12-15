"""I26.3.3-R1.3 / F1-A: instalação sintética consolidada e preflight operacional autorizado."""
from __future__ import annotations
import argparse, hashlib, importlib, json, os, re, shutil, subprocess, sys, unicodedata
from pathlib import Path
from uuid import uuid4
from i263_prepare_fresh import (
    COMMON, Docker, IMAGE, IMAGE_ID, lab_names, operational_names,
    validate_operational_params, prepare, require, checked_helper, record,
)
from i263_start_fresh import (
    directory, regular, digest, verify_project_empty, preflight, service_id,
    verify_service, wait_healthy, panel_code, mount, lab_run,
)
from i255c_lock import exclusive_lock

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
    require(isinstance(statuses,dict) and set(statuses)==expected
            and all(type(value) is int for value in statuses.values()),"PDF_EVIDENCE_INCOMPLETE")
    required_files={"http-status.json"} | {name+".pdf" for name,status in statuses.items() if status==200}
    require({path.name for path in evidence.iterdir()}==required_files,"UNEXPECTED_EVIDENCE_ENTRIES")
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

def create_evidence_dir(evidence):
    evidence.mkdir(mode=0o700)
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        os.chown(evidence, 10001, 10001)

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

def gate(docker,root,lab_id,extractor,create_tls,proxy_image):
    project,prefix,names=lab_names(lab_id)
    runtime=root/"artifacts"/(project+"-runtime")
    binding,cmd=preflight(docker,root,runtime,project,prefix,names)
    scripts=root/"scripts/homologacao"
    sender=regular(scripts/"i263_fresh_sender.py")
    validator=regular(scripts/"i263_install_fresh_web_check.py")
    evidence=runtime/"web-evidence"
    require(not os.path.lexists(evidence),"EXISTING_WEB_EVIDENCE")
    network=project+"-net"
    proxy_name=project+"-proxy"
    snapshot=str(uuid4())
    record(runtime,"FIRST_IMPORT_AUTHORIZED",**binding,snapshot_id=snapshot,
           allowed_services=["https-receiver","importer"],panel_startup_authorized=False)
    attempted=[]; proxy_id=None; network_id=None
    completed=False; cleanup=True
    try:
        create_evidence_dir(evidence)
        probe_evidence(docker,evidence)
        tls=runtime/"tls"; tls.mkdir(mode=0o700); create_tls(tls)
        os.chmod(tls/"cert.pem", 0o644)
        os.chmod(tls/"key.pem", 0o600)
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
                [mount(names["identity"],"/identity","volume",False),
                 mount(evidence,"/evidence",readonly=False)],validator,terminal=True)
        evidence_check(evidence,extractor)
        checked_helper(docker,{"identity":names["identity"]},SCOPE_CODE,
                       "EXISTING_SCOPE_COMPANY1_ONLY=PASS",user="10001:10001",readonly=True)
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
           shutdown=True,production_authorized=False,
           web_validation="pdf_text_verified",
           evidence_sha256={p.name:digest(p) for p in sorted(evidence.iterdir())})
    print("FRESH_INSTALLATION_HOMOLOGATION=PASS; PRODUCTION=NOT_AUTHORIZED")
    return 0

def execute(docker,root,lab_id=None,*,apply=False,confirm_custody=False,
            operational_prefix=None,authorized_operational_prefix=None,
            image=IMAGE,image_id=IMAGE_ID,proxy_network=None,
            trusted_proxy_ip="127.0.0.1",admin_login="admin-lab"):
    is_operational = operational_prefix is not None or authorized_operational_prefix is not None
    require((lab_id is not None) != is_operational,"EXCLUSIVE_TARGET_MODE_REQUIRED")
    if is_operational:
        require(not apply,"OPERATIONAL_SYNTHETIC_INSTALL_REFUSED")
        project,prefix,names=operational_names(operational_prefix,authorized_operational_prefix)
        validate_operational_params(
            image=image,image_id=image_id,proxy_network=proxy_network,
            trusted_proxy_ip=trusted_proxy_ip,admin_login=admin_login,
            require_credential=False,
        )
        verify_project_empty(docker,project,environment="operational")
        require(
            prepare(
                docker,root,apply=False,
                operational_prefix=operational_prefix,
                authorized_operational_prefix=authorized_operational_prefix,
                image=image,image_id=image_id,proxy_network=proxy_network,
                trusted_proxy_ip=trusted_proxy_ip,admin_login=admin_login,
            )==2,
            "PREPARATION_PREFLIGHT_FAILED",
        )
        print("OPERATIONAL_INSTALLATION_PREFLIGHT=PASS; STARTUP=NOT_AUTHORIZED")
        return 2
    require(isinstance(lab_id,str) and re.fullmatch(r"20[0-9]{6}-r(?:0[5-9]|[1-9][0-9]+)",lab_id),
            "NEW_SYNTHETIC_REVISION_R05_OR_LATER_REQUIRED")
    project,prefix,names=lab_names(lab_id)
    verify_project_empty(docker,project)
    # All software/dependency checks before the first persistent write.
    directory(root/"scripts/homologacao")
    for name in ("i255d_smoke.py","i263_fresh_sender.py","i263_install_fresh_web_check.py"):
        regular(root/"scripts/homologacao"/name)
    extractor_name,extractor=choose_extractor()
    print("PDF_EXTRACTOR="+extractor_name,flush=True)
    sys.path.insert(0,str(root/"scripts/homologacao"))
    from i255d_smoke import create_tls
    require(callable(create_tls),"TLS_GENERATOR_MISSING")
    proxy_image=docker.run("image","inspect","nginx:stable-alpine","--format","{{.Id}}").strip()
    require(re.fullmatch(r"sha256:[0-9a-f]{64}",proxy_image),"LOCAL_PROXY_IMAGE_REQUIRED")
    require(prepare(docker,root,lab_id,apply=False)==2,"PREPARATION_PREFLIGHT_FAILED")
    if not apply:
        print("INSTALLATION_PREFLIGHT=PASS; STARTUP=NOT_AUTHORIZED")
        return 2
    require(confirm_custody,"EXPLICIT_SYNTHETIC_CUSTODY_REVIEW_REQUIRED")
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),"INTERACTIVE_TERMINAL_REQUIRED")
    require(prepare(docker,root,lab_id,apply=True,confirm_custody=True)==0,"PREPARATION_FAILED")
    return gate(docker,root,lab_id,extractor,create_tls,proxy_image)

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
    p.add_argument("--confirm-synthetic-custody-reviewed",action="store_true")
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
        return execute(Docker(a.docker),root,a.lab_id,apply=a.apply,
                       confirm_custody=a.confirm_synthetic_custody_reviewed)

if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (Exception,KeyboardInterrupt) as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Za-z0-9_]+",str(exc)) else type(exc).__name__
        print("FRESH_INSTALLATION_REFUSED; PRESERVE_STATE; REASON="+code,file=sys.stderr)
        raise SystemExit(1) from None
