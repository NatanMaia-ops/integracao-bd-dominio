"""Assemble a candidate distribution from a verified r09 and the approved synthetic tools.
Never starts Docker, imports secrets/data, or changes the baseline package.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from uuid import UUID

BASELINE="i262-package-20261205-r09-definitivo"
BASE_SHA="83e17205987b08bdfeff351368c86f43cf2f0046cd89bf22c26527c1281c2bc0"
IMAGE_ID="sha256:766a36d052659358bc0fc9dda790d5f6e4d3e62b674285f6d68cc11570921e8b"
IMAGE_TAG="ibd-i255d-final:20261204-r02-offline"
TAR_SHA="725faf3b18c699d7d14a0147de89ccc3bb414e4f40f0c359014dd2657491f975"
OUT="i263-r3-package-20261205-r01-candidate"
R1="ibd-i263-lab-20261205-r05"
R2="ibd-i263-r2-20261205-r02"
ADDITIONS=("scripts/i263_bootstrap.py","scripts/i263_prepare_fresh.py",
           "scripts/i263_start_fresh.py","scripts/i263_install_fresh.py",
           "scripts/i263_r2_isolation.py",
           "scripts/homologacao/i255d_smoke.py","scripts/homologacao/i263_fresh_sender.py",
           "scripts/homologacao/i263_install_fresh_web_check.py",
           "scripts/homologacao/i263_r2_client.py","scripts/homologacao/i263_r2_clone.py",
           "tests/test_i263_prepare_fresh.py","tests/test_i263_start_fresh.py",
           "tests/test_i263_install_fresh.py","tests/test_i263_r2_isolation.py")
# R1 bootstrap relies on the already distributed i255c_lock.py.

def require(ok,code):
    if not ok: raise ValueError(code)

def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def safe_path(root,name):
    require(isinstance(name,str) and bool(name) and "\\" not in name and ":" not in name,
            "UNSAFE_PATH")
    rel=PurePosixPath(name)
    require(not rel.is_absolute() and rel.as_posix()==name and ".." not in rel.parts and rel.parts,
            "UNSAFE_PATH")
    for part in rel.parts:
        require(not part.endswith((" ",".")) and not re.search(r'[<>|?*"]',part)
                and not re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?",part),
                "UNSAFE_PATH")
    p=root
    for part in rel.parts:
        p=p/part
        info=p.lstat()
        require(not p.is_symlink() and not (getattr(info,"st_file_attributes",0)&0x400),"UNSAFE_LINK")
    require(p.is_file(),"REGULAR_FILE_REQUIRED")
    return p

def metadata(p):
    return {"size":p.stat().st_size,"sha256":sha(p)}

def read_json(p):
    return json.loads(p.read_text(encoding="utf-8"))

def verify_manifest(root,expected=None):
    p=safe_path(root,"manifest.json")
    if expected is not None:
        require(sha(p)==expected,"BASELINE_MANIFEST_MISMATCH")
    manifest=read_json(p)
    files=manifest.get("files")
    require(manifest.get("version")==1 and isinstance(files,dict) and files,"MANIFEST_SCHEMA")
    require(len({n.casefold() for n in files})==len(files),"CASE_COLLISION")
    require("manifest.json" not in {n.casefold() for n in files},"MANIFEST_SELF_REFERENCE")
    for name,rec in files.items():
        require(metadata(safe_path(root,name))=={k:rec[k] for k in ("size","sha256")},"MANIFEST_FILE_MISMATCH")
    return manifest

def baseline_check(root):
    m=verify_manifest(root,BASE_SHA)
    require(len(m["files"])==73,"BASELINE_FILE_COUNT")
    require(m["image"]["id"]==IMAGE_ID and m["image"]["tag"]==IMAGE_TAG,"BASELINE_IMAGE")
    archives=[n for n,r in m["files"].items() if n.endswith(".tar") and r["sha256"]==TAR_SHA]
    require(len(archives)==1,"BASELINE_IMAGE_ARCHIVE")
    require("deploy/i25/compose.json" in m["files"] and "scripts/i255c_lock.py" in m["files"],"BASELINE_REQUIRED_FILES")
    return m

def evidence(root,base):
    p=root/"artifacts"
    r1=read_json(safe_path(p,f"{R1}-runtime/FRESH_LAB_COMPLETED.json"))
    r2=read_json(safe_path(p,f"{R2}-runtime/R2_COMPLETED.json"))
    require(r1["phase"]=="FRESH_LAB_COMPLETED" and r1["project"]==R1 and r1["image_id"]==IMAGE_ID
            and r1["shutdown"] is True and r1["production_authorized"] is False
            and r1["web_validation"]=="pdf_text_verified","R1_EVIDENCE")
    require(str(UUID(r1["snapshot_id"]))==r1["snapshot_id"],"R1_SNAPSHOT")
    compose=sha(safe_path(root,"deploy/i25/compose.json"))
    require(compose==r1["compose_sha256"]==sha(safe_path(base,"deploy/i25/compose.json")),"COMPOSE_DRIFT")
    pdfs=r1["evidence_sha256"]
    require(isinstance(pdfs,dict) and len(pdfs)>=3,"R1_PDF_EVIDENCE")
    for name,value in pdfs.items():
        require(name==Path(name).name and sha(safe_path(p,f"{R1}-runtime/web-evidence/{name}"))==value,"R1_EVIDENCE_DRIFT")
    require(r2["phase"]=="R2_COMPLETED" and r2["project"]==R2 and r2["source"]=="20261205-r05"
            and r2["shutdown"] is True and r2["production_authorized"] is False,"R2_EVIDENCE")
    require(set(r2["source_hashes"])=={"panel","identity","ingestion","inbox","receipts","machine-secret"}
            and all(re.fullmatch("[0-9a-f]{64}",v) for v in r2["source_hashes"].values()),"R2_SOURCE_HASHES")
    require(set(r2["proxy_images"])=={"traefik","gateway"}
            and all(re.fullmatch("sha256:[0-9a-f]{64}",v) for v in r2["proxy_images"].values()),"R2_PROXY_IMAGES")
    return {"r1_marker_sha256":sha(safe_path(p,f"{R1}-runtime/FRESH_LAB_COMPLETED.json")),
            "r2_marker_sha256":sha(safe_path(p,f"{R2}-runtime/R2_COMPLETED.json")),
            "r1_project":R1,"r2_project":R2,"compose_sha256":compose,
            "proxy_images":r2["proxy_images"],"status":"prior_local_synthetic_evidence_only",
            "production_authorized":False}

def change_once(text,old,new):
    require(text.count(old)==1,"R2_SOURCE_LAYOUT_CHANGED")
    return text.replace(old,new,1)

def parameterize_r2(text):
    require("traefik.toml" in text and "/config/dynamic.toml" in text
            and '((n.get("IPAM") or {}).get("Config") or [])' in text,"R2_PATCHES_MISSING")
    # Keep the proven default but allow a new, independently provisioned synthetic source.
    text=change_once(text,'    p.add_argument("--apply",action="store_true")',
        '    p.add_argument("--source-lab-id",default=SOURCE_ID)\n    p.add_argument("--apply",action="store_true")')
    text=change_once(text,'def main():\n    p=', 'def main():\n    global SOURCE_ID\n    p=')
    text=change_once(text,'        root=Path(__file__).resolve().parents[1]',
        '        require(re.fullmatch(r"20[0-9]{6}-r(?:0[5-9]|[1-9][0-9]+)",a.source_lab_id),"SYNTHETIC_SOURCE_REQUIRED")\n        SOURCE_ID=a.source_lab_id\n        root=Path(__file__).resolve().parents[1]')
    compile(text,"i263_r2_isolation.py","exec")
    return text

def build(root,base,out,apply=False):
    old=baseline_check(base)
    summary=evidence(root,base)
    require(sha(safe_path(root,"scripts/i255c_lock.py"))==sha(safe_path(base,"scripts/i255c_lock.py")),"LOCK_IMPLEMENTATION_DRIFT")
    require(not os.path.lexists(out),"OUTPUT_EXISTS")
    sources={n:safe_path(root,n) for n in ADDITIONS}
    # Preflight syntax + collision checks. No runtime artifacts copied.
    adapted=parameterize_r2(sources["scripts/i263_r2_isolation.py"].read_text(encoding="utf-8"))
    for name,source in sources.items():
        compile(source.read_bytes(),name,"exec")
        if name in old["files"]:
            require(name!="scripts/i263_r2_isolation.py" and metadata(source)=={k:old["files"][name][k] for k in ("size","sha256")},"BASELINE_COLLISION")
    print("BASELINE_73_FILES_AND_IMAGE_ARCHIVE=PASS")
    print("R1_R2_EVIDENCE_BINDING=PASS")
    print("SOURCE_SYNTAX_AND_CUSTODY_ALLOWLIST=PASS")
    if not apply:
        print("R3_PACKAGE_PREFLIGHT=PASS; NO_PACKAGE_CREATED")
        return 2
    partial=out.with_name(out.name+".incomplete")
    require(not os.path.lexists(partial),"PARTIAL_OUTPUT_PRESERVED")
    partial.mkdir()
    files={}
    def copy(name,source):
        target=partial.joinpath(*PurePosixPath(name).parts)
        target.parent.mkdir(parents=True,exist_ok=True)
        with source.open("rb") as a,target.open("xb") as b: shutil.copyfileobj(a,b)
        files[name]=metadata(target)
    for name in old["files"]:
        copy(name,safe_path(base,name))
        require(files[name]=={k:old["files"][name][k] for k in ("size","sha256")},"BASELINE_COPY_MISMATCH")
        files[name]=old["files"][name]
    for name,source in sources.items():
        if name in files: continue
        if name=="scripts/i263_r2_isolation.py":
            target=partial/name; target.parent.mkdir(parents=True,exist_ok=True)
            with target.open("x",encoding="utf-8",newline="\n") as f: f.write(adapted)
            files[name]=metadata(target)
        else:
            expected=metadata(source);copy(name,source);require(files[name]==expected,"SOURCE_COPY_MISMATCH")
    copy("r3-evidence/baseline-r09-manifest.json",safe_path(base,"manifest.json"))
    (partial/"r3-evidence/prior-synthetic.json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
    files["r3-evidence/prior-synthetic.json"]=metadata(partial/"r3-evidence/prior-synthetic.json")
    copy("r3-evidence/README.md",safe_path(root,"I263-R3-README.md"))
    new=dict(old);new["files"]=files
    new["r3_candidate"]={"baseline_manifest_sha256":BASE_SHA,"production_authorized":False,
                         "linux_package_homologation":"PENDING","compose_2_38_2":"PENDING"}
    (partial/"manifest.json").write_text(json.dumps(new,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    require(verify_manifest(partial)==new,"CANDIDATE_VERIFICATION")
    require(sha(partial/"r3-evidence/baseline-r09-manifest.json")==BASE_SHA,"BASELINE_MANIFEST_COPY")
    require(baseline_check(base)==old,"BASELINE_CHANGED")
    require(not os.path.lexists(out),"OUTPUT_COLLISION")
    partial.rename(out)
    print(f"R3_PACKAGE_FILES={len(files)}")
    print("R3_MANIFEST_SHA256="+sha(out/"manifest.json"))
    print("R3_PACKAGE_ASSEMBLY=PASS; LINUX_HOMOLOGATION=PENDING; PRODUCTION=NOT_AUTHORIZED")
    return 0

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("--baseline",type=Path)
    a.add_argument("--apply",action="store_true")
    args=a.parse_args()
    root=Path(__file__).resolve().parents[1]
    locations=[root/"artifacts"/BASELINE,root/BASELINE]
    if args.baseline is None:
        matches=[p for p in locations if p.is_dir()]
        require(len(matches)==1,"EXACT_BASELINE_PATH_REQUIRED")
        base=matches[0]
    else: base=args.baseline.absolute()
    require(base.is_dir() and not base.is_symlink() and not (getattr(base.lstat(),"st_file_attributes",0)&0x400),"BASELINE_DIRECTORY")
    from i255c_lock import exclusive_lock
    with exclusive_lock(root/"artifacts"/".i255c-capture.lock"):
        return build(root,base,root/"artifacts"/OUT,args.apply)

if __name__=="__main__":
    try: raise SystemExit(main())
    except SyntaxError as e:
        print(f"SYNTAX_ERROR_FILE={e.filename}; LINE={e.lineno}")
        raise SystemExit(1) from None
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as e:
        reason=str(e) if type(e) is ValueError and re.fullmatch("[A-Z0-9_]+",str(e)) else type(e).__name__
        print("R3_PACKAGE_REFUSED; PRESERVE_STATE; REASON="+reason)
        raise SystemExit(1) from None
