"""Start only a fully validated restored Compose installation."""
import argparse,json,shutil,subprocess,re
from pathlib import Path
try:
 from i255c_lock import exclusive_lock
except ModuleNotFoundError:
 from scripts.i255c_lock import exclusive_lock
DOCKER=shutil.which('docker') or r'C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'
COMPONENTS=('panel','identity','ingestion','inbox','custody','receipts','receiver')
def inspect_image(image):
 return subprocess.run([DOCKER,'image','inspect',image,'--format','{{.Id}}'],check=True,text=True,capture_output=True).stdout.strip()
def verify_image(image, expected, config):
 if not re.fullmatch(r'sha256:[0-9a-f]{64}',expected) or inspect_image(image)!=expected: raise ValueError('Image identity mismatch')
 if any(config['services'][name].get('image')!=image for name in ('web','https-receiver')): raise ValueError('Compose image mismatch')
def main():
 p=argparse.ArgumentParser(); p.add_argument('--compose',required=True);p.add_argument('--env-file',required=True);p.add_argument('--project',required=True);p.add_argument('--image',required=True);p.add_argument('--image-id',required=True);a=p.parse_args()
 lock=Path(__file__).resolve().parent.parent/'artifacts'/'.i255c-capture.lock'
 lock.parent.mkdir(exist_ok=True)
 with exclusive_lock(lock):
  return start_locked(a)

def start_locked(a):
 cmd=[DOCKER,'compose','-p',a.project,'--profile','importer','--profile','maintenance','--env-file',a.env_file,'-f',a.compose]
 cfg=json.loads(subprocess.run(cmd+['config','--format','json'],check=True,text=True,capture_output=True).stdout)
 verify_image(a.image,a.image_id,cfg)
 markers=[]
 for n in COMPONENTS:
  vol=cfg['volumes'][n]['name']
  out=subprocess.run([DOCKER,'run','--rm','--pull=never','--network','none','--user','0','-v',vol+':/v:ro',a.image,'python','-c',"from pathlib import Path; p=Path('/v/RESTORE_VALIDATED'); assert p.is_file() and not Path('/v/RESTORE_INCOMPLETE').exists(); print(p.read_text(encoding='ascii'))"],capture_output=True,text=True)
  if out.returncode: raise SystemExit('Start refused: incomplete or unvalidated restore')
  markers.append(out.stdout.strip())
 if len(set(markers))!=1 or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',markers[0]): raise SystemExit('Start refused: inconsistent restore markers')
 subprocess.run(cmd+['up','-d','web','https-receiver'],check=True)
if __name__=='__main__': main()
