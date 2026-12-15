"""Valida o painel sintético em loopback. Credenciais nunca saem do terminal."""
from getpass import getpass
import http.client
import re
from urllib.parse import urlencode
from integracao_bd_dominio.identity_store import IdentityStore

def check(ok, code):
    if not ok:
        raise RuntimeError(code)
    print(code + "=PASS", flush=True)

cookie = ""
def request(method, path, data=None):
    global cookie
    headers = {"X-Forwarded-Proto": "https", "Host": "localhost:8000"}
    if cookie:
        headers["Cookie"] = cookie
    if data is not None:
        data = urlencode(data)
        headers.update({"Content-Type": "application/x-www-form-urlencoded",
                        "Origin": "https://localhost:8000"})
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=10)
    try:
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        body = response.read()
        for key, value in response.getheaders():
            if key.lower() == "set-cookie":
                cookie = value.split(";", 1)[0]
        return response.status, body
    finally:
        conn.close()

def token(body):
    match = re.search(r'name="csrf" value="([^"]+)"', body.decode())
    if match is None:
        raise RuntimeError("CSRF_MISSING")
    return match[1]

def login(password):
    status, body = request("GET", "/login")
    if status != 200:
        raise RuntimeError("LOGIN_PAGE")
    return request("POST", "/login", {"user": "admin-lab", "password": password,
                                      "csrf": token(body)})[0]

def main():
    store = IdentityStore("/identity/identity.sqlite3")
    password = getpass("Senha sintética do admin-lab: ")
    actor = store.authenticate("admin-lab", password)
    check(actor is not None and actor.active and actor.administrator, "ADMIN_AUTHENTICATED")
    check(store.permissions(actor.id) == (frozenset(), frozenset()), "INITIAL_SCOPE_EMPTY")
    check(login(password + "!invalid") == 401, "INVALID_PASSWORD_REJECTED")
    check(login(password) == 303, "VALID_LOGIN")
    for kind in ("vacations", "asos"):
        for company in (1, 2):
            status, body = request("GET", f"/{kind}?company={company}")
            check(status in (200, 403) and b"Pessoa Ficticia" not in body,
                  f"INITIAL_{kind.upper()}_COMPANY{company}_DENIED")
    if input("Digite CONCEDER para autorizar empresa 1 e os dois módulos sintéticos: ") != "CONCEDER":
        raise RuntimeError("GRANT_NOT_AUTHORIZED")
    for module in ("vacations", "asos"):
        store.change_permission(actor.id, actor.id, module=module, grant=True,
                                actor_version=actor.session_version)
    store.change_permission(actor.id, actor.id, company=1, grant=True,
                            actor_version=actor.session_version, require_actor_company=False)
    check(store.permissions(actor.id) == (frozenset({"vacations","asos"}), frozenset({1})),
          "EXPLICIT_SCOPE_GRANTED")
    status, body = request("GET", "/?company=1")
    page = body.decode()
    check(status == 200 and "ASOs vencidos" in page and
          re.search(r"\u00daltima importa\u00e7\u00e3o local</p><strong>\d{2}/\d{2}/\d{4}", page),
          "DASHBOARD_LAST_IMPORT")
    for kind in ("vacations", "asos"):
        status, body = request("GET", f"/{kind}?company=1")
        check(status == 200 and b"Pessoa Ficticia Um" in body and
              b"Pessoa Ficticia Dois" not in body, f"{kind.upper()}_COMPANY1")
        status, pdf = request("GET", f"/{kind}.pdf?company=1")
        check(status == 200 and pdf.startswith(b"%PDF-"), f"{kind.upper()}_PDF")
        status, body = request("GET", f"/{kind}?company=2")
        check(status in (200,403) and b"Pessoa Ficticia" not in body,
              f"{kind.upper()}_COMPANY2_DENIED")
        status, pdf = request("GET", f"/{kind}.pdf?company=2")
        check(status in (200,403,404) and not pdf.startswith(b"%PDF-"),
              f"{kind.upper()}_COMPANY2_PDF_DENIED")
    status, body = request("GET", "/?company=1")
    match = re.search(r'<form[^>]+action="/logout"[^>]*>(.*?)</form>', body.decode(), re.S)
    if not match:
        raise RuntimeError("LOGOUT_FORM_MISSING")
    check(request("POST", "/logout", {"csrf": token(match[1].encode())})[0] == 303, "LOGOUT")
    status, body = request("GET", "/vacations?company=1")
    check(status in (302,303,307,401,403) and b"Pessoa Ficticia" not in body,
          "POST_LOGOUT_ACCESS_DENIED")
    print("FRESH_WEB_FUNCTIONAL=PASS", flush=True)

if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        print("FRESH_WEB_FUNCTIONAL=FAIL; PRESERVE_STATE", flush=True)
        raise SystemExit(1) from None
