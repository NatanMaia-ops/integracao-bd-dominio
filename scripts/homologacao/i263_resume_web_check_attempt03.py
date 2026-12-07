"""Continuação somente de leitura da homologação r04 (escopo já concedido)."""
from getpass import getpass
import http.client
from http.cookies import SimpleCookie
import os
import sqlite3
from contextlib import closing
import json
from pathlib import Path
import re
from urllib.parse import urlencode

def check(ok, code):
    if not ok:
        raise ValueError(code)
    print(code+"=PASS",flush=True)

cookies={}
def request(method,path,data=None):
    headers={"X-Forwarded-Proto":"https","Host":"localhost:8000"}
    if cookies:
        headers["Cookie"]="; ".join(f"{key}={value}" for key,value in cookies.items())
    if data is not None:
        data=urlencode(data)
        headers.update({"Content-Type":"application/x-www-form-urlencoded",
                        "Origin":"https://localhost:8000"})
    conn=http.client.HTTPConnection("127.0.0.1",8000,timeout=15)
    try:
        conn.request(method,path,body=data,headers=headers)
        response=conn.getresponse()
        body=response.read(16*1024*1024+1)
        if len(body)>16*1024*1024:
            raise ValueError("RESPONSE_TOO_LARGE")
        for key,value in response.getheaders():
            if key.lower()=="set-cookie":
                parsed=SimpleCookie()
                parsed.load(value)
                for name,morsel in parsed.items():
                    if morsel.value == "" or morsel["max-age"] == "0":
                        cookies.pop(name,None)
                    else:
                        cookies[name]=morsel.coded_value
        return response.status,body
    finally:
        conn.close()

def token(body):
    match=re.search(r'name="csrf" value="([^"]+)"',body.decode())
    if not match:
        raise ValueError("CSRF_MISSING")
    return match[1]

def login(password):
    status,body=request("GET","/login")
    print(f"LOGIN_GET_HTTP={status}; SESSION_COOKIE_PRESENT={bool(cookies)}",flush=True)
    check(status==200,"LOGIN_PAGE")
    check(bool(cookies),"LOGIN_COOKIE_PRESENT")
    csrf=token(body)
    print("LOGIN_CSRF_FIELD=PASS",flush=True)
    status,_=request("POST","/login",{"user":"admin-lab","password":password,
                                      "csrf":csrf})
    print(f"LOGIN_POST_HTTP={status}",flush=True)
    return status

def verify_password(password):
    # Read only original volume, use SQLite backup in private tmpfs.
    from integracao_bd_dominio.identity_store import IdentityStore
    os.mkdir("/tmp/identity-check",0o700)
    target="/tmp/identity-check/identity.sqlite3"
    with closing(sqlite3.connect("file:/identity/identity.sqlite3?mode=ro",uri=True)) as source:
        with closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
    os.chmod(target,0o600)
    actor=IdentityStore(target).authenticate("admin-lab",password)
    check(actor is not None and actor.active and actor.administrator,"SAME_INPUT_PASSWORD_VERIFIED")

def main():
    evidence=Path("/evidence")
    check(evidence.is_mount() and not any(evidence.iterdir()),"EVIDENCE_EMPTY")
    password=getpass("Senha sintética já cadastrada do admin-lab: ")
    verify_password(password)
    check(login(password)==303,"VALID_LOGIN")
    del password
    status,body=request("GET","/?company=1")
    page=body.decode()
    check(status==200 and "ASOs vencidos" in page and
          re.search(r"\u00daltima importa\u00e7\u00e3o local</p><strong>\d{2}/\d{2}/\d{4}",page),
          "DASHBOARD_LAST_IMPORT")
    statuses={}
    for kind in ("vacations","asos"):
        status,body=request("GET",f"/{kind}?company=1")
        check(status==200 and b"Pessoa Ficticia Um" in body and
              b"Pessoa Ficticia Dois" not in body,kind.upper()+"_COMPANY1")
        status,body=request("GET",f"/{kind}?company=2")
        check(status in (200,403,404) and b"Pessoa Ficticia" not in body,
              kind.upper()+"_COMPANY2_HTML_DENIED")
        for company in (1,2):
            status,pdf=request("GET",f"/{kind}.pdf?company={company}")
            name=f"{kind}-company{company}"
            statuses[name]=status
            print(f"{name.upper()}_HTTP_STATUS={status}",flush=True)
            if status==200 and pdf.startswith(b"%PDF-"):
                with (evidence/(name+".pdf")).open("xb") as stream:
                    stream.write(pdf)
            elif company==2 and status in (403,404) and not pdf.startswith(b"%PDF-"):
                pass
            else:
                raise ValueError("UNEXPECTED_PDF_RESPONSE")
    status,body=request("GET","/?company=1")
    match=re.search(r'<form[^>]+action="/logout"[^>]*>(.*?)</form>',body.decode(),re.S)
    if status!=200 or not match:
        raise ValueError("LOGOUT_FORM_MISSING")
    check(request("POST","/logout",{"csrf":token(match[1].encode())})[0]==303,"LOGOUT")
    status,body=request("GET","/vacations?company=1")
    check(status in (302,303,307,401,403) and b"Pessoa Ficticia" not in body,
          "POST_LOGOUT_ACCESS_DENIED")
    with (evidence/"http-status.json").open("x",encoding="utf-8") as stream:
        json.dump(statuses,stream)
    print("WEB_HTTP_VALIDATION=PASS; PDF_TEXT_CHECK_PENDING")

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r"[A-Z0-9_]+",str(exc)) else type(exc).__name__
        print("WEB_HTTP_VALIDATION=FAIL; REASON="+code,flush=True)
        raise SystemExit(1) from None
