"""Consulta HTTP sintética dentro do container web; arquivos PDF ficam em /tmp."""
import http.client
import os
import re
from urllib.parse import urlencode

cookie = ''
def request(method, path, data=None):
    global cookie
    headers = {'X-Forwarded-Proto': 'https', 'Host': 'localhost:8000'}
    if cookie:
        headers['Cookie'] = cookie
    if data is not None:
        data = urlencode(data)
        headers.update({'Content-Type': 'application/x-www-form-urlencoded', 'Origin': 'https://localhost:8000'})
    connection = http.client.HTTPConnection('127.0.0.1', 8000, timeout=10)
    try:
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        body = response.read()
        for key, value in response.getheaders():
            if key.lower() == 'set-cookie':
                cookie = value.split(';', 1)[0]
        return response.status, body
    finally:
        connection.close()

status, body = request('GET', '/login')
assert status == 200
token = re.search(r'name="csrf" value="([^"]+)"', body.decode()).group(1)
status, _ = request('POST', '/login', {'user': 'synthetic', 'password': os.environ['IBD_LAB_PASSWORD'], 'csrf': token})
assert status == 303
status, body = request('GET', '/?company=1')
page = body.decode()
assert status == 200 and '\u00daltima importa\u00e7\u00e3o local' in page and 'ASOs vencidos' in page
assert re.search(r'\u00daltima importa\u00e7\u00e3o local</p><strong>\d{2}/\d{2}/\d{4}', page)
for kind in ('vacations', 'asos'):
    status, html = request('GET', f'/{kind}?company=1')
    assert status == 200 and 'Pessoa Ficticia Um' in html.decode()
    status, pdf = request('GET', f'/{kind}.pdf?company=1')
    assert status == 200 and pdf.startswith(b'%PDF-')
    open(f'/tmp/i255-{kind}.pdf', 'wb').write(pdf)
    status, restricted = request('GET', f'/{kind}?company=2')
    assert status == 200 and 'Pessoa Ficticia Dois' not in restricted.decode()
print('LINUX_AUTH_DASHBOARD_SCOPE_PDF=PASS')
