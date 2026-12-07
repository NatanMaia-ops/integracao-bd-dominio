"""Certificado e proxy unicamente para laboratório sintético."""
import os
import subprocess
from pathlib import Path

subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-keyout', '/tls/key.pem', '-out', '/tls/cert.pem', '-subj', '/CN=i255-proxy',
                '-addext', 'subjectAltName=DNS:i255-proxy'], check=True,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
Path('/tls/nginx.conf').write_text('''
pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events { worker_connections 64; }
http {
  access_log off;
  client_body_temp_path /tmp/client_body;
  proxy_temp_path /tmp/proxy;
  fastcgi_temp_path /tmp/fastcgi;
  uwsgi_temp_path /tmp/uwsgi;
  scgi_temp_path /tmp/scgi;
  server {
    listen 8443 ssl;
    ssl_certificate /tls/cert.pem;
    ssl_certificate_key /tls/key.pem;
    client_max_body_size 129m;
    location / { proxy_pass http://https-receiver:8001; }
  }
}
''')
os.chmod('/tls', 0o755)
for name in ('cert.pem', 'key.pem', 'nginx.conf'):
    path = '/tls/' + name
    os.chown(path, 101, 101)
    os.chmod(path, 0o600 if name == 'key.pem' else 0o644)
