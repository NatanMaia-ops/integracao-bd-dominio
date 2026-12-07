"""I26.3.4-C2: dedicated local synthetic mTLS on real R2 backends."""
from __future__ import annotations
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import sys

EXPECTED="c5a5f9c28154d5a4c3c00cdd8e51006acf625c8ce3cfd717657c33a6d998c4d7"
IMAGES={"traefik":"sha256:24841fe2de7304c149343d877d2923b4c8800a38ba015dea9174c23b20e344a0",
        "gateway":"sha256:901e593c95dc85f5a729f5765516321366ef4ac401821431d408897e95287d0a"}

def require(ok,code):
    if not ok: raise ValueError(code)

def replace(text,old,new):
    require(text.count(old)==1,"R2_LAYOUT_MISMATCH")
    return text.replace(old,new,1)

def adapt_run(text):
    text=replace(text,"def run(", "def mtls_run(")
    text=replace(text,'                images[name],f"--entrypoints', '                "--mount",mount(runtime/"mtls/proxy","/mtls"),\n                images[name],f"--entrypoints')
    text=replace(text,'                            "--entrypoint","nginx",images[name]', '                            "--mount",mount(runtime/"mtls/gateway","/mtls"),\n                            "--entrypoint","nginx",images[name]')
    text=replace(text,'        probe("edge","edge")','        edge_probe(d,runtime,nets,plan,labels)')
    text=replace(text,'            proxy(name)\n            require(ids[name]!=old,"PROXY_NOT_RECREATED")','            if name=="traefik":\n                plan["edge"]["first"]=str(ipaddress.ip_address(plan["edge"]["third"])+1)\n            proxy(name)\n            require(ids[name]!=old,"PROXY_NOT_RECREATED")')
    text=replace(text,'        probe("health")','        edge_probe(d,runtime,nets,plan,labels)\n        probe("health")')
    text=replace(text,'record(runtime,"R2_COMPLETED"', 'record(runtime,"MTLS_COMPLETED"')
    text=replace(text,'R2_SYNTHETIC_ISOLATION=PASS; PRODUCTION=NOT_AUTHORIZED','I2634_C2_MTLS_REAL_BACKENDS=PASS; PRODUCTION=NOT_AUTHORIZED')
    compile(text,"<mtls-overlay>","exec")
    return text

def make_certs(runtime,plan):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID,ExtendedKeyUsageOID
    root=runtime/"mtls"; root.mkdir(mode=0o700)
    for n in ("gateway","proxy","rogue"): (root/n).mkdir(mode=0o700)
    now=datetime.now(timezone.utc)
    def issue(name,ca=None,client=False,is_ca=False):
        k=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        sub=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])
        b=(x509.CertificateBuilder().subject_name(sub).issuer_name(ca[1].subject if ca else sub)
           .public_key(k.public_key()).serial_number(x509.random_serial_number())
           .not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(days=1))
           .add_extension(x509.BasicConstraints(ca=is_ca,path_length=0 if is_ca else None),True))
        if not is_ca:
            b=b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH if client else ExtendedKeyUsageOID.SERVER_AUTH]),False)
            if not client:
                b=b.add_extension(x509.SubjectAlternativeName([x509.DNSName(name),x509.IPAddress(ipaddress.ip_address(plan["edge"]["second"]))]),False)
        return k,b.sign(ca[0] if ca else k,hashes.SHA256())
    def pair(folder,p):
        k,c=p
        (folder/"key.pem").write_bytes(k.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        (folder/"cert.pem").write_bytes(c.public_bytes(serialization.Encoding.PEM))
    ca=issue("IBD C2 private CA",is_ca=True); other=issue("IBD C2 foreign CA",is_ca=True)
    pair(root/"gateway",issue("ibd-gateway",ca))
    pair(root/"proxy",issue("ibd-traefik",ca,client=True))
    pair(root/"rogue",issue("ibd-foreign",other,client=True))
    pem=ca[1].public_bytes(serialization.Encoding.PEM)
    for p in (root,root/"gateway",root/"proxy"):
        (p/"ca.pem").write_bytes(pem)
    # No CA private keys are written. Each service mounts only its own leaf key.
    print("MTLS_PRIVATE_CERTIFICATES=PASS",flush=True)

def adapt_config(runtime,plan,original):
    import tomllib
    original(runtime,plan)
    make_certs(runtime,plan)
    p=runtime/"traefik.toml"; t=p.read_text()
    ip=plan["edge"]["second"]
    t=replace(t,'[[http.services.ibd.loadBalancer.servers]]',
              '[http.services.ibd.loadBalancer]\nserversTransport = "ibd-mtls"\n\n[[http.services.ibd.loadBalancer.servers]]')
    t=replace(t,f'url = "http://{ip}:8080"',f'url = "https://{ip}:8080"')
    t+='\n[http.serversTransports.ibd-mtls]\nserverName = "ibd-gateway"\nrootCAs = ["/mtls/ca.pem"]\ninsecureSkipVerify = false\n\n[[http.serversTransports.ibd-mtls.certificates]]\ncertFile = "/mtls/cert.pem"\nkeyFile = "/mtls/key.pem"\n'
    tomllib.loads(t)
    p.write_text(t)
    p=runtime/"gateway.conf"; t=p.read_text()
    t=replace(t,f'    listen {ip}:8080;\n    allow {plan["edge"]["first"]};\n    deny all;',
              f'    listen {ip}:8080 ssl;\n    ssl_certificate /mtls/cert.pem;\n    ssl_certificate_key /mtls/key.pem;\n    ssl_client_certificate /mtls/ca.pem;\n    ssl_verify_client on;')
    p.write_text(t)
    print("MTLS_CONFIG=PASS",flush=True)

EDGE_CODE="""
import http.client,ssl,sys
mode,host=sys.argv[1:]
ctx=ssl.create_default_context(cafile='/ca.pem')
if mode=='rogue': ctx.load_cert_chain('/rogue/cert.pem','/rogue/key.pem')
try:
    c=http.client.HTTPSConnection(host,8080,context=ctx,timeout=8)
    c.request('GET','/health',headers={'Host':'i255-proxy:8443','X-Forwarded-For':'198.51.100.77','X-Forwarded-Proto':'https'})
    r=c.getresponse()
    assert r.status in (400,403,495,496),r.status
except ssl.SSLError as e:
    # Do not mistake invalid server name/chain for successful client authentication.
    assert not isinstance(e,ssl.SSLCertVerificationError),'SERVER_CERTIFICATE_INVALID'
    assert 'CERTIFICATE_REQUIRED' in str(e) or 'UNKNOWN_CA' in str(e) or 'BAD_CERTIFICATE' in str(e) or 'CERTIFICATE_UNKNOWN' in str(e),type(e).__name__
print('MTLS_'+mode.upper()+'_DENIED=PASS')
"""

def edge_probe(d,runtime,nets,plan,labels):
    for mode in ("none","rogue"):
        args=["run","--rm","--pull=never",*labels,"--network",nets["edge"],"--ip",plan["edge"]["third"],
              "--read-only","--cap-drop","ALL","--security-opt","no-new-privileges:true",
              "--user",f"{os.getuid()}:{os.getgid()}","--memory","128m","--cpus","0.25",
              "--mount",f"type=bind,source={runtime/'mtls/ca.pem'},target=/ca.pem,readonly"]
        if mode=="rogue":
            args+=["--mount",f"type=bind,source={runtime/'mtls/rogue'},target=/rogue,readonly"]
        from i263_prepare_fresh import IMAGE_ID
        out=d.run(*args,"--entrypoint","python",IMAGE_ID,"-B","-c",EDGE_CODE,mode,plan["edge"]["second"])
        require("MTLS_"+mode.upper()+"_DENIED=PASS" in out.splitlines(),"EDGE_DENIAL_MISSING")
        print(out.strip(),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--package",type=Path,required=True)
    p.add_argument("--attempt",default="04")
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    os.umask(0o077)
    root=a.package.resolve()
    require(root==Path.home()/"ibd-r3-lab-20261205/package-r02","LOCAL_SYNTHETIC_PACKAGE_REQUIRED")
    require(re.fullmatch(r"0[4-9]|[1-9][0-9]",a.attempt),"ATTEMPT_REQUIRED")
    mp=root/"manifest.json"
    require(hashlib.sha256(mp.read_bytes()).hexdigest()==EXPECTED,"PACKAGE_HASH")
    sys.path.insert(0,str(root/"scripts"))
    from i262_preflight import verify_files
    verify_files(root,json.loads(mp.read_text()))
    import i263_r2_isolation as r2
    from i263_prepare_fresh import Docker
    from i255c_lock import exclusive_lock
    r2.SOURCE_ID="20261205-r06"
    original=r2.configs
    r2.configs=lambda runtime,plan:adapt_config(runtime,plan,original)
    r2.edge_probe=edge_probe
    exec(adapt_run(inspect.getsource(r2.run)),r2.__dict__)
    d=Docker(shutil.which("docker"))
    project="ibd-i263-r2-20261205-r"+a.attempt
    runtime=root/"artifacts"/(project+"-runtime")
    require(not runtime.exists(),"RUNTIME_EXISTS")
    with exclusive_lock(root/"artifacts/.i255c-capture.lock"):
        d.image_check()
        for n,image in IMAGES.items():
            found=d.run("image","inspect",r2.PROXY_IMAGES[n],"--format","{{.Id}}").strip()
            require(found==image,"PROXY_IMAGE_MISMATCH")
        nids=d.run("network","ls","-q").splitlines()
        occupied=[c.get("Subnet") for n in json.loads(d.run("network","inspect",*nids))
                  for c in ((n.get("IPAM") or {}).get("Config") or [])] if nids else []
        src,cfg,snapshot=r2.source_check(d,root)
        print("MTLS_REAL_BACKENDS_PREFLIGHT=PASS",flush=True)
        result=r2.mtls_run(d,root,project,runtime,src,cfg,snapshot,r2.address_plan(occupied),IMAGES,a.apply)
        verify_files(root,json.loads(mp.read_text()))
        print("PACKAGE_FILES_UNCHANGED=PASS",flush=True)
        return result

if __name__=="__main__":
    try: raise SystemExit(main())
    except (Exception,KeyboardInterrupt) as e:
        reason=str(e) if type(e) is ValueError and re.fullmatch(r"[A-Z0-9_]+",str(e)) else type(e).__name__
        print("C2_REFUSED; PRESERVE_STATE; REASON="+reason+"; LINE="+str(__import__("traceback").extract_tb(e.__traceback__)[-1].lineno),flush=True)
        raise SystemExit(1) from None
