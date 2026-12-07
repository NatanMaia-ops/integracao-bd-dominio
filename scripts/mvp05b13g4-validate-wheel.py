"""Archive audit for future Sandbox execution; never imports project code."""
import base64
import csv
import hashlib
import io
import json
import sys
import zipfile
from email.parser import BytesParser
from pathlib import Path

wheel_dir, source, manifest_path = map(Path, sys.argv[1:])
wheels = list(wheel_dir.glob('*.whl'))
assert len(wheels) == 1
assert wheels[0].name == 'integracao_bd_dominio-0.1.0-py3-none-any.whl'
manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
expected = {e['path'][4:]: e for e in manifest['files'] if e['role'] == 'package-source-candidate'}
for e in manifest['files']:
    data = (source / e['path']).read_bytes()
    assert len(data) == e['size_bytes']
    assert hashlib.sha256(data).hexdigest().upper() == e['sha256'].upper()
with zipfile.ZipFile(wheels[0]) as z:
    names = z.namelist()
    assert len(names) == len(set(names))
    assert all(not n.startswith('/') and '\\' not in n and ':' not in n and all(p not in ('', '.', '..') for p in n.rstrip('/').split('/')) for n in names)
    prefix = 'integracao_bd_dominio-0.1.0.dist-info/'
    file_names = {e.filename for e in z.infolist() if not e.is_dir()}
    directory_names = set(names) - file_names
    allowed_directories = {prefix}
    for n in expected:
        parts = n.split('/')
        allowed_directories.update('/'.join(parts[:i]) + '/' for i in range(1, len(parts)))
    assert directory_names <= allowed_directories
    for entry in z.infolist():
        kind = (entry.external_attr >> 16) & 0o170000
        assert kind in ((0, 0o040000) if entry.is_dir() else (0, 0o100000))
        if entry.is_dir():
            assert entry.file_size == 0
    assert {n for n in file_names if n.startswith('integracao_bd_dominio/')} == set(expected)
    assert all(n in expected or n.startswith(prefix) for n in file_names)
    meta = BytesParser().parsebytes(z.read(prefix + 'METADATA'))
    assert meta['Name'] == 'integracao-bd-dominio' and meta['Version'] == '0.1.0'
    assert 'Tag: py3-none-any' in z.read(prefix + 'WHEEL').decode()
    for n, e in expected.items():
        data = z.read(n)
        assert len(data) == e['size_bytes']
        assert hashlib.sha256(data).hexdigest().upper() == e['sha256'].upper()
    rows = list(csv.reader(io.StringIO(z.read(prefix + 'RECORD').decode())))
    assert all(len(r) == 3 for r in rows)
    record_names = [r[0] for r in rows]
    assert len(record_names) == len(set(record_names))
    assert file_names <= set(record_names) <= set(names)
    for n, digest, size in rows:
        if n in directory_names:
            # Directory entries may be omitted from RECORD. If included, they
            # must describe an empty directory, never operational file data.
            empty_hash = base64.urlsafe_b64encode(hashlib.sha256(b'').digest()).decode().rstrip('=')
            assert (not digest and not size) or (digest == 'sha256=' + empty_hash and size == '0')
            continue
        if n == prefix + 'RECORD':
            assert not digest and not size
        else:
            data = z.read(n)
            encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
            assert digest == 'sha256=' + encoded and int(size) == len(data)
print('PASS: archive, RECORD and source correspondence')
