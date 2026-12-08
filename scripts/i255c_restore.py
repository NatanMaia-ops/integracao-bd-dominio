"""Restore a validated bundle only into explicitly named new empty volumes."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import re
try:
 from i255c_lock import exclusive_lock
except ModuleNotFoundError:
 from scripts.i255c_lock import exclusive_lock

COMPONENTS=('panel','identity','ingestion','inbox','custody','receipts','receiver')
MAINTENANCE_BACKUP_OWNER='10002:10002'
DOCKER=shutil.which('docker') or r'C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'

def run(args,capture=False): return subprocess.run(args,check=True,text=True,stdout=subprocess.PIPE if capture else None).stdout

def _assert_no_backup_writers(backup_volume):
 ids=[line for line in run([DOCKER,'ps','-q'],True).splitlines() if line.strip()]
 for container in ids:
  info=json.loads(run([DOCKER,'inspect',container],True))[0]
  mounted={item.get('Name') for item in info.get('Mounts',[]) if item.get('Type')=='volume' and item.get('RW') is True}
  if backup_volume in mounted: raise RuntimeError('Active writer remains on backup volume')

def main():
 p=argparse.ArgumentParser(); p.add_argument('--project',required=True); p.add_argument('--compose',required=True); p.add_argument('--env-file',required=True); p.add_argument('--backup-volume',required=True); p.add_argument('--backup-id',required=True); p.add_argument('--image',required=True); p.add_argument('--destination-prefix',required=True); p.add_argument('--authorized-destination-prefix'); a=p.parse_args()
 if not re.fullmatch(r'[a-z0-9][a-z0-9-]{3,80}-',a.destination_prefix): raise ValueError('Invalid destination prefix')
 if not a.destination_prefix.startswith('ibd-restore-synthetic-') and a.authorized_destination_prefix != a.destination_prefix: raise ValueError('Destination prefix requires explicit authorization')
 root=Path(__file__).resolve().parent.parent
 lock_path=root/'artifacts'/'.i255c-capture.lock'; lock_path.parent.mkdir(exist_ok=True)
 with exclusive_lock(lock_path):
  return restore_locked(a,root)

def restore_locked(a,root):
 root=Path(__file__).resolve().parent.parent; compose=[DOCKER,'compose','-p',a.project,'--profile','importer','--profile','maintenance','--env-file',a.env_file,'-f',a.compose]
 config=json.loads(run(compose+['config','--format','json'],True)); source={k:config['volumes'][k]['name'] for k in COMPONENTS}
 dest={k:a.destination_prefix+k for k in COMPONENTS}
 if set(source.values()) & set(dest.values()) or a.backup_volume in dest.values(): raise ValueError('Source/destination overlap')
 if run(compose+['ps','-q'],True).strip(): raise ValueError('Destination Compose project is active')
 _assert_no_backup_writers(a.backup_volume)
 for volume in dest.values():
  try: run([DOCKER,'volume','inspect',volume],True)
  except subprocess.CalledProcessError: run([DOCKER,'volume','create',volume],True)
  if run([DOCKER,'ps','-q','--filter','volume='+volume],True).strip(): raise ValueError('Destination is mounted by active container')
 cmd=[DOCKER,'run','--rm','--pull=never','--network','none','--read-only','--user','0:0','-w','/tmp','-e','PYTHONPATH=/app','-e','PYTHONDONTWRITEBYTECODE=1','-e','IBD_BACKUP_ALLOWED_OWNER='+MAINTENANCE_BACKUP_OWNER,'-v',str(root/'src')+':/app:ro','-v',str(root/'scripts'/'i255c_capture_helper.py')+':/helper.py:ro','-v',a.backup_volume+':/backup:ro']
 for key,volume in dest.items(): cmd+=['-v',volume+':/restore/'+key]
 cmd += [a.image,'python','/helper.py','restore',a.backup_id]
 run(cmd)
 print('RESTORED_VOLUMES='+json.dumps(dest,sort_keys=True))
 print('Compose was not started; provision secrets separately and verify RESTORE_VALIDATED.')
if __name__=='__main__':
 try: main()
 except Exception: raise SystemExit('Restore rejected; no healthy services were started.') from None
