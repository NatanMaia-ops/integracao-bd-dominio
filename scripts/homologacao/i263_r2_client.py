"""Synthetic-only HTTPS front client. Never prints credentials or response bodies."""
from getpass import getpass
import http.client
from http.cookies import SimpleCookie
import os
import re
import socket
import ssl
import sys
from urllib.parse import urlencode

HOST="i255-proxy"
cookies={}
def require(ok,code):
    if not ok: raise ValueError(code)

def request(method,path,data=None,spoof=False):
    headers={"Host":HOST+":8443"}
    if spoof:
        headers.update({"X-Forwarded-For":"198.51.100.7","X-Forwarded-Proto":"http",
                        "X-Forwarded-Host":"invalid.example","Forwarded":"for=198.51.100.7"})
    if cookies:
        headers["Cookie"]="; ".join(k+"="+v for k,v in cookies.items())
    if data is not None:
        data=urlencode(data)
        headers.update({"Content-Type":"application/x-www-form-urlencoded","Origin":"https://"+HOST+":8443"})
    conn=http.client.HTTPSConnection(HOST,8443,context=ssl.create_default_context(cafile="/tls/cert.pem"),timeout=15)
    try:
        conn.request(method,path,data,headers)
        res=conn.getresponse()
        body=res.read(16*1024*1024+1)
        require(len(body)<=16*1024*1024,"RESPONSE_TOO_LARGE")
        for k,v in res.getheaders():
            if k.lower()=="set-cookie":
                parsed=SimpleCookie(); parsed.load(v)
                for name,m in parsed.items():
                    if not m.value or m["max-age"]=="0": cookies.pop(name,None)
                    else: cookies[name]=m.coded_value
        return res.status,body
    finally: conn.close()

def token(body):
    m=re.search(r'name="csrf" value="([^"]+)"',body.decode())
    require(m,"CSRF_MISSING")
    return m[1]

def inaccessible(address,port):
    try:
        with socket.create_connection((address,port),timeout=2):
            raise ValueError("DIRECT_BACKEND_REACHABLE")
    except (ConnectionRefusedError,TimeoutError):
        pass
    except OSError as e:
        if e.errno not in (101,113): raise

def main():
    if sys.argv[1]=="edge":
        c=http.client.HTTPConnection(os.environ["R2_GATEWAY"],8080,timeout=5)
        try:
            c.request("GET","/health")
            require(c.getresponse().status==403,"EDGE_NON_PROXY_NOT_DENIED")
        finally: c.close()
        print("EDGE_NON_PROXY_DENIED=PASS")
        return
    for key,port in (("R2_GATEWAY",8080),("R2_WEB",8000),("R2_RECEIVER",8001)):
        inaccessible(os.environ[key],port)
    print("FRONT_DIRECT_BACKENDS_DENIED=PASS")
    require(request("GET","/health",spoof=True)[0]==200,"HTTPS_PANEL_HEALTH")
    print("REAL_PANEL_TLS_AND_SPOOF_REQUEST=PASS")
    if sys.argv[1]=="health": return
    status,body=request("GET","/login",spoof=True)
    require(status==200 and cookies,"LOGIN_PAGE")
    password=getpass("Senha sintética do admin-lab da r05: ")
    status,_=request("POST","/login",{"user":"admin-lab","password":password,"csrf":token(body)},spoof=True)
    del password
    require(status==303,"HTTPS_LOGIN")
    print("REAL_PANEL_HTTPS_LOGIN=PASS")
    for kind in ("vacations","asos"):
        status,body=request("GET",f"/{kind}?company=1")
        require(status==200 and b"Pessoa Ficticia Um" in body and b"Pessoa Ficticia Dois" not in body,"COMPANY1")
        status,body=request("GET",f"/{kind}?company=2")
        require(status in (200,403,404) and b"Pessoa Ficticia" not in body,"COMPANY2")
    print("REAL_PANEL_COMPANY_SCOPE=PASS")
    status,body=request("GET","/?company=1")
    m=re.search(r'<form[^>]+action="/logout"[^>]*>(.*?)</form>',body.decode(),re.S)
    require(status==200 and m,"LOGOUT_FORM")
    require(request("POST","/logout",{"csrf":token(m[1].encode())})[0]==303,"LOGOUT")
    print("REAL_PANEL_LOGOUT=PASS")

if __name__=="__main__":
    try: main()
    except (Exception,KeyboardInterrupt) as e:
        print("R2_CLIENT_FAILED="+(str(e) if type(e) is ValueError and re.fullmatch(r"[A-Z0-9_]+",str(e)) else type(e).__name__),flush=True)
        raise SystemExit(1) from None
