"""I26.3.3-R2: isolated, disposable synthetic topology, never EasyPanel/Swarm."""
from __future__ import annotations
import argparse
import ipaddress
import json
from pathlib import Path
import re
import secrets
import shutil
import sys
import time
from uuid import uuid4

from i263_prepare_fresh import Docker, IMAGE_ID, IMAGE, lab_names, require, check_volume, checked_helper, record, write_new
from i263_start_fresh import (TARGETS, USERS, directory, regular, digest, load_marker, compose_args,
                              validate_runtime_config, panel_code, mount, inspect_one, lab_run)
from i263_install_fresh import SCOPE_CODE
from i255c_lock import exclusive_lock

SOURCE_ID="20261205-r05"
PARTS=("panel","identity","ingestion","inbox","receipts","machine-secret")
ZONES=("front","edge","web","receiver")
PROXY_IMAGES={"traefik":"traefik:v3.7.13","gateway":"nginx:stable-alpine"}
BASE=["--pull=never","--security-opt","no-new-privileges:true","--pids-limit","128","--memory","512m","--cpus","1"]

def address_plan(existing):
    occupied=[ipaddress.ip_network(x,strict=False) for x in existing if x]
    for i in range(1,255):
        nets={zone:ipaddress.ip_network(f"10.252.{i}.{16*j}/28") for j,zone in enumerate(ZONES)}
        if not any(n.overlaps(o) for n in nets.values() for o in occupied if o.version==4):
            return {k:{"subnet":str(n),"first":str(n[2]),"second":str(n[3]),"third":str(n[4])} for k,n in nets.items()}
    raise ValueError("NO_FREE_LAB_SUBNET")

def source_check(d,root):
    project,prefix,names=lab_names(SOURCE_ID)
    runtime=root/"artifacts"/(project+"-runtime")
    directory(runtime)
    marker=load_marker(runtime,"FRESH_LAB_COMPLETED")
    expected={"project":project,"prefix":prefix,"image_id":IMAGE_ID,"volumes":names,
              "compose_sha256":digest(root/"deploy/i25/compose.json"),"shutdown":True,
              "production_authorized":False,"web_validation":"pdf_text_verified"}
    require(all(marker.get(k)==v for k,v in expected.items()),"R05_MARKER_MISMATCH")
    evidence=runtime/"web-evidence"; directory(evidence)
    require({p.name:digest(p) for p in sorted(evidence.iterdir())}==marker["evidence_sha256"],"R05_EVIDENCE_CHANGED")
    require(not d.run("ps","-q","--filter","label=com.docker.compose.project="+project).strip(),"R05_RUNNING")
    for n in PARTS:
        info=json.loads(d.run("volume","inspect",names[n]))
        require(len(info)==1,"R05_VOLUME_INSPECT")
        check_volume(info[0],names[n],project,n)
        require(not d.run("ps","-q","--filter","volume="+names[n]).strip(),"R05_VOLUME_ACTIVE")
    cfg=json.loads(d.run(*compose_args(root,runtime,project),"config","--format","json"))
    validate_runtime_config(cfg,names,project,runtime/"session_secret")
    snapshot=marker["snapshot_id"]
    checked_helper(d,{"panel":names["panel"]},panel_code(snapshot),"FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
    checked_helper(d,{"identity":names["identity"]},SCOPE_CODE,"EXISTING_SCOPE_COMPANY1_ONLY=PASS",user="10001:10001",readonly=True)
    return {n:names[n] for n in PARTS},cfg,snapshot

def clone_volumes(d,root,src,dst=None):
    args=["run","--rm",*BASE,"--network","none","--read-only","--cap-drop","ALL","--cap-add","DAC_OVERRIDE",
          "--cap-add","CHOWN","--cap-add","FOWNER","--cap-add","FSETID","--user","0:0"]
    for n,v in src.items(): args+=["--mount",mount(v,"/source/"+n,"volume")]
    if dst:
        for n,v in dst.items(): args+=["--mount",mount(v,"/dest/"+n,"volume",False)]
    args+=["--mount",mount(regular(root/"scripts/homologacao/i263_r2_clone.py"),"/clone.py"),
           "--entrypoint","python",IMAGE_ID,"-B","/clone.py","copy" if dst else "inspect"]
    data=json.loads(d.run(*args))
    require(set(data)==set(PARTS) and all(re.fullmatch(r"[0-9a-f]{64}",v) for v in data.values()),"CLONE_EVIDENCE")
    return data

def configs(runtime,plan):
    t=plan["edge"]["first"]; gateway=plan["edge"]["second"]
    web=plan["web"]["second"]; receiver=plan["receiver"]["second"]
    write_new(runtime/"traefik.toml", f"""
[http.routers.ibd]
rule = "Host(`i255-proxy`)"
entryPoints = ["websecure"]
service = "ibd"

[http.routers.ibd.tls]

[[http.services.ibd.loadBalancer.servers]]
url = "http://{gateway}:8080"

[[tls.certificates]]
certFile = "/tls/cert.pem"
keyFile = "/tls/key.pem"
""".lstrip())
    content=f"""pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events {{ worker_connections 64; }}
http {{
  log_format audit 'R2AUDIT|$remote_addr|$http_x_forwarded_for|$http_x_forwarded_proto|$http_x_forwarded_host';
  access_log /dev/stdout audit;
  client_body_temp_path /tmp/client_body;
  proxy_temp_path /tmp/proxy;
  fastcgi_temp_path /tmp/fastcgi;
  uwsgi_temp_path /tmp/uwsgi;
  scgi_temp_path /tmp/scgi;
  server {{
    listen {gateway}:8080;
    allow {t};
    deny all;
    client_max_body_size 129m;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $http_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-Host $http_host;
    proxy_set_header Forwarded "";
    proxy_set_header X-Real-IP "";
    location = /ingest {{ proxy_pass http://{receiver}:8001; }}
    location / {{ proxy_pass http://{web}:8000; }}
  }}
}}
"""
    write_new(runtime/"gateway.conf",content)

def run(d,root,project,runtime,src,cfg,snapshot,plan,images,apply):
    nets={z:project+"-"+z for z in ZONES}
    dest={n:project+"-"+n for n in PARTS}
    existing=set(d.run("volume","ls","--format","{{.Name}}").splitlines())
    require(not existing.intersection(dest.values()),"DEST_VOLUME_EXISTS")
    require(not set(nets.values()).intersection(d.run("network","ls","--format","{{.Name}}").splitlines()),"DEST_NETWORK_EXISTS")
    require(not d.run("ps","-aq","--filter","label=ibd.installation="+project).strip(),"DEST_CONTAINER_EXISTS")
    require(not runtime.exists(),"DEST_RUNTIME_EXISTS")
    if not apply:
        print("R2_PREFLIGHT=PASS; NO_CHANGES")
        return 2
    runtime.mkdir(mode=0o700)
    record(runtime,"R2_INCOMPLETE",project=project,source=SOURCE_ID,plan=plan,volumes=dest)
    ids={}; initial_hashes=None; completed=False; shutdown=True
    labels=["--label","ibd.environment=synthetic","--label","ibd.installation="+project]
    def create(name,args,connections=()):
        identifier=d.run("create","--name",project+"-"+name,*BASE,*labels,*args).strip()
        require(re.fullmatch(r"[0-9a-f]{64}",identifier),"CONTAINER_ID")
        ids[name]=identifier
        for zone,ip in connections:
            d.run("network","connect","--ip",ip,nets[zone],identifier)
        d.run("start",identifier)
        return identifier
    def connect(zone,ip):
        return ["--network",nets[zone],"--ip",ip]
    def backend(name,zone):
        s=cfg["services"][name]
        args=[*connect(zone,plan[zone]["second"]),"--user",USERS[name],"--read-only","--cap-drop","ALL",
              "--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=32m"]
        for key,value in s["environment"].items():
            args+=["--env",f"{key}={value}"]
        for n,(path,ro) in TARGETS[name].items():
            args+=["--mount",mount(dest[n],path,"volume",ro)]
        cmd=list(s["command"])
        if name=="web":
            cmd[cmd.index("--forwarded-allow-ips")+1]="127.0.0.1,"+plan["web"]["first"]
            args+=["--mount",mount(runtime/"session_secret","/run/secrets/session_secret")]
        return create(name,[*args,IMAGE_ID,*cmd])
    def proxy(name):
        if name=="traefik":
            return create(name,[*connect("front",plan["front"]["first"]),"--network-alias","i255-proxy",
                "--mount",mount(runtime/"tls","/tls"),"--mount",mount(runtime/"traefik.toml","/config/dynamic.toml"),
                images[name],f"--entrypoints.websecure.address={plan['front']['first']}:8443",
                "--entrypoints.websecure.forwardedheaders.insecure=false","--providers.file.filename=/config/dynamic.toml",
                "--api=false","--log.level=ERROR","--global.checknewversion=false","--global.sendanonymoususage=false"],
                [("edge",plan["edge"]["first"])])
        return create(name,[*connect("edge",plan["edge"]["second"]),"--mount",mount(runtime/"gateway.conf","/gateway.conf"),
                            "--entrypoint","nginx",images[name],"-g","daemon off;","-c","/gateway.conf"],
                      [("web",plan["web"]["first"]),("receiver",plan["receiver"]["first"])])
    def topology():
        expected={"web":{"web":plan["web"]["second"]},"https-receiver":{"receiver":plan["receiver"]["second"]},
                  "traefik":{"front":plan["front"]["first"],"edge":plan["edge"]["first"]},
                  "gateway":{"edge":plan["edge"]["second"],"web":plan["web"]["first"],"receiver":plan["receiver"]["first"]}}
        for name,interfaces in expected.items():
            c=inspect_one(d,ids[name]); host=c["HostConfig"]
            require(c["State"]["Running"] and not host.get("PortBindings") and not host.get("PublishAllPorts")
                    and not host.get("Privileged"),"CONTAINER_SECURITY")
            require({k:v["IPAddress"] for k,v in c["NetworkSettings"]["Networks"].items()}==
                    {nets[k]:v for k,v in interfaces.items()},"NETWORK_IDENTITY")
            require(c["Image"]==(IMAGE_ID if name in TARGETS else images[name]),"CONTAINER_IMAGE")
            if name in TARGETS:
                actual={m["Name"]:(m["Destination"],not m["RW"]) for m in c["Mounts"] if m["Type"]=="volume"}
                require(c["Config"]["User"]==USERS[name] and host["ReadonlyRootfs"] and
                        actual=={dest[n]:v for n,v in TARGETS[name].items()},"BACKEND_SECURITY")
            require(not any(m.get("Destination")=="/var/run/docker.sock" for m in c["Mounts"]),"DOCKER_SOCKET_MOUNT")
        for zone,net in nets.items():
            obj=json.loads(d.run("network","inspect",net))[0]
            require(obj["Internal"] and obj["Driver"]=="bridge" and
                    set(obj.get("Containers",{}))=={ids[n] for n,z in expected.items() if zone in z},"NETWORK_MEMBERSHIP")
        print("TOPOLOGY_AND_BACKEND_PERMISSIONS=PASS",flush=True)
    def probe(mode,zone="front",terminal=False):
        args=["run","--rm",*BASE,*labels,*connect(zone,plan[zone]["third"] if zone=="edge" else plan[zone]["second"]),
              "--read-only","--cap-drop","ALL","--user","10001:10001",
              "--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=32m"]
        for k,v in {"R2_GATEWAY":plan["edge"]["second"],"R2_WEB":plan["web"]["second"],"R2_RECEIVER":plan["receiver"]["second"]}.items():
            args+=["--env",k+"="+v]
        if terminal: args+=["-it"]
        args+=["--mount",mount(runtime/"tls/cert.pem","/tls/cert.pem"),
                "--mount",mount(root/"scripts/homologacao/i263_r2_client.py","/client.py"),
                "--entrypoint","python",IMAGE_ID,"-B","/client.py",mode]
        result=d.run(*args,terminal=terminal)
        if result: print(result.strip(),flush=True)
    def audit():
        lines=d.run("logs",ids["gateway"]).splitlines()
        prefix="R2AUDIT|"+plan["edge"]["first"]+"|"
        rows=[x for x in lines if x.startswith(prefix)]
        expect=prefix+plan["front"]["second"]+"|https|i255-proxy:8443"
        require(rows and all(x==expect for x in rows),"FORWARDED_HEADERS_NOT_SANITIZED")
        print("FORWARDED_HEADERS_AND_CLIENT_IP=PASS",flush=True)
    def sender():
        out=lab_run(d,nets["front"],"10003:10003",
                    [mount(dest["machine-secret"],"/credential","volume"),mount(runtime/"tls/cert.pem","/tls/cert.pem")],
                    root/"scripts/homologacao/i263_fresh_sender.py",snapshot=str(uuid4()))
        require("SYNTHETIC_HTTPS_PUBLISHED=PASS" in out.splitlines(),"RECEIVER_PUBLICATION")
        print("REAL_RECEIVER_HTTPS_PUBLICATION=PASS",flush=True)
    try:
        initial_hashes=clone_volumes(d,root,src)
        d.create_volumes(project,dest)
        require(clone_volumes(d,root,src,dest)==initial_hashes,"CLONE_SOURCE_MISMATCH")
        print("PRIVATE_CLONES_AND_METADATA=PASS",flush=True)
        checked_helper(d,{"panel":dest["panel"]},panel_code(snapshot),"FIRST_PANEL_SNAPSHOT_VALIDATED=PASS",user="10001:10001",readonly=True)
        write_new(runtime/"session_secret",secrets.token_urlsafe(48))
        tls=runtime/"tls"; tls.mkdir()
        sys.path.insert(0,str(root/"scripts/homologacao"))
        from i255d_smoke import create_tls
        create_tls(tls)
        configs(runtime,plan)
        for zone,net in nets.items():
            d.run("network","create","--internal","--driver","bridge","--subnet",plan[zone]["subnet"],*labels,net)
        backend("web","web"); backend("https-receiver","receiver")
        for name in ("web","https-receiver"):
            code=cfg["services"][name]["healthcheck"]["test"][-1]
            deadline=time.monotonic()+60
            while True:
                try: d.run("exec",ids[name],"python","-c",code); break
                except ValueError:
                    require(time.monotonic()<deadline,"BACKEND_HEALTH_TIMEOUT")
                    time.sleep(1)
        print("REAL_BACKENDS_HEALTH=PASS",flush=True)
        proxy("gateway"); proxy("traefik")
        topology()
        time.sleep(3)
        probe("edge","edge")
        probe("login",terminal=True)
        audit()
        sender()
        # Recreate only these new dedicated proxies, not application or historical containers.
        for name in ("traefik","gateway"):
            old=ids[name]
            d.run("stop",old); d.run("rm",old); del ids[name]
            proxy(name)
            require(ids[name]!=old,"PROXY_NOT_RECREATED")
        topology()
        time.sleep(3)
        probe("health")
        audit()
        sender()
        print("PROXY_RECREATION_AND_REACHABILITY=PASS",flush=True)
        completed=True
    finally:
        for identifier in reversed(list(ids.values())):
            try: d.run("stop",identifier)
            except Exception: shutdown=False
        try:
            require(not d.run("ps","-q","--filter","label=ibd.installation="+project).strip(),"LAB_RUNNING")
        except Exception: shutdown=False
        print("R2_LAB_SHUTDOWN="+("PASS" if shutdown else "FAIL"),flush=True)
        if initial_hashes is not None:
            require(clone_volumes(d,root,src)==initial_hashes,"R05_SOURCE_CHANGED")
            print("R05_SOURCE_HASHES_UNCHANGED=PASS",flush=True)
    require(completed and shutdown,"R2_INCOMPLETE")
    record(runtime,"R2_COMPLETED",project=project,source=SOURCE_ID,volumes=dest,plan=plan,
           source_hashes=initial_hashes,proxy_images=images,production_authorized=False,shutdown=True)
    print("R2_SYNTHETIC_ISOLATION=PASS; PRODUCTION=NOT_AUTHORIZED")
    return 0

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--docker",default=shutil.which("docker"));p.add_argument("--attempt",default="01")
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    try:
        require(a.docker and re.fullmatch(r"0[1-9]|[1-9][0-9]",a.attempt),"ARGUMENTS")
        root=Path(__file__).resolve().parents[1]
        project="ibd-i263-r2-20261205-r"+a.attempt
        runtime=root/"artifacts"/(project+"-runtime")
        d=Docker(a.docker)
        with exclusive_lock(root/"artifacts"/".i255c-capture.lock"):
            d.image_check()
            images={n:d.run("image","inspect",v,"--format","{{.Id}}").strip() for n,v in PROXY_IMAGES.items()}
            require(all(re.fullmatch(r"sha256:[0-9a-f]{64}",v) for v in images.values()),"PROXY_IMAGE_MISSING")
            nids=d.run("network","ls","-q").splitlines()
            occupied=[c.get("Subnet") for n in json.loads(d.run("network","inspect",*nids)) for c in ((n.get("IPAM") or {}).get("Config") or [])] if nids else []
            src,cfg,snapshot=source_check(d,root)
            return run(d,root,project,runtime,src,cfg,snapshot,address_plan(occupied),images,a.apply)
    except (Exception,KeyboardInterrupt) as e:
        reason=str(e) if type(e) is ValueError and re.fullmatch(r"[A-Z0-9_]+",str(e)) else type(e).__name__
        print("R2_REFUSED; PRESERVE_STATE; REASON="+reason+"; LOCATION="+str(__import__("traceback").extract_tb(e.__traceback__)[-1].lineno),flush=True)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
