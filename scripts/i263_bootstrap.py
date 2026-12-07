"""I26.3.3-R1.1: read-only inventory; preparation is not implemented."""
import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
try:
    from i255c_lock import exclusive_lock
except ModuleNotFoundError:
    from scripts.i255c_lock import exclusive_lock

COMPONENTS=('panel','identity','ingestion','inbox','custody','receipts','receiver','machine-secret','backups','identity-backups')
HISTORICAL_IMAGE_ID = 'sha256:766a36d052659358bc0fc9dda790d5f6e4d3e62b674285f6d68cc11570921e8b'
OCI_CONFIG_IMAGE_ID = 'sha256:cba0cb4095c7befd37767fb1c0f7cbaffd2555eff3e2458f51ad99f0bac53d31'

APPROVED_IMAGE_IDS = frozenset({
    HISTORICAL_IMAGE_ID,
    OCI_CONFIG_IMAGE_ID,
})

def resolve_image_id():
    selected = os.environ.get('IBD_APPROVED_IMAGE_ID', HISTORICAL_IMAGE_ID)
    if selected not in APPROVED_IMAGE_IDS:
        raise ValueError('UNAPPROVED_IMAGE_ID')
    return selected

IMAGE_ID = resolve_image_id()

def validate_volumes(names,prefix):
    if not isinstance(prefix,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,60}-',prefix):
        raise ValueError('Invalid prefix')
    if set(names)!=set(COMPONENTS) or any(names[n]!=prefix+n for n in COMPONENTS):
        raise ValueError('Unexpected volume inventory')
    if len(set(names.values()))!=len(COMPONENTS): raise ValueError('Duplicate volume')

def validate_volume_metadata(info, name, project, component):
    labels = info.get('Labels') or {}
    if (info.get('Name') != name or info.get('Driver') != 'local'
            or info.get('Options') or labels.get('ibd.installation') != project
            or labels.get('ibd.component') != component):
        raise ValueError('Unapproved volume metadata')

def volume_has_references(containers, names):
    return any(m.get('Type') == 'volume' and m.get('Name') in names
               for c in containers for m in c.get('Mounts', []))

def run(*args):
    return subprocess.run(args,check=True,capture_output=True,text=True).stdout

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',required=True);parser.add_argument('--compose',required=True)
    parser.add_argument('--env-file',required=True);parser.add_argument('--prefix',required=True)
    parser.add_argument('--image',required=True)
    a=parser.parse_args();docker=shutil.which('docker')
    if not docker: raise ValueError('Docker unavailable')
    root=Path(__file__).resolve().parent.parent
    lock=root/'artifacts'/'.i255c-capture.lock';lock.parent.mkdir(exist_ok=True)
    with exclusive_lock(lock):
        cfg=json.loads(run(docker,'compose','-p',a.project,'--env-file',a.env_file,'-f',a.compose,'--profile','importer','--profile','maintenance','config','--format','json'))
        names={n:cfg['volumes'][n]['name'] for n in COMPONENTS};validate_volumes(names,a.prefix)
        image_id=run(docker,'image','inspect',a.image,'--format','{{.Id}}').strip()
        if image_id!=IMAGE_ID or any(s.get('image')!=a.image for s in cfg['services'].values()): raise ValueError('Image mismatch')
        for n in COMPONENTS:
            info=json.loads(run(docker,'volume','inspect',names[n]))
            if len(info)!=1: raise ValueError('Invalid volume metadata')
            validate_volume_metadata(info[0],names[n],a.project,n)
            if run(docker,'ps','-aq','--filter','volume='+names[n]).strip(): raise ValueError('Referenced volume')
        mounts=[]
        for n in COMPONENTS: mounts+=['--mount','type=volume,source='+names[n]+',target=/v/'+n+',readonly,volume-nocopy']
        code="from pathlib import Path; import sys; names="+repr(COMPONENTS)+"; sys.exit(1 if any(any((Path('/v')/n).iterdir()) for n in names) else 0)"
        run(docker,'run','--rm','--pull=never','--network','none','--read-only','--user','0:0',*mounts,a.image,'python','-c',code)
        print('INVENTORY_EMPTY=PASS; PREPARATION=NOT_IMPLEMENTED')
    return 2

if __name__=='__main__':
    try: raise SystemExit(main())
    except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError): raise SystemExit('Bootstrap refused; state preserved') from None
