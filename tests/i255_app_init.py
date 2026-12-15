"""Provisionamento sintético do painel para o laboratório local."""
import os
import subprocess
import sys
from pathlib import Path

for name, uid, gid, mode in [('/receiver', 10002, 10002, 0o700),
                             ('/panel', 10002, 10001, 0o750),
                             ('/identity', 10001, 10001, 0o700)]:
    os.chown(name, uid, gid); os.chmod(name, mode)
control = Path('/receiver/control')
control.mkdir()
os.chown(control, 10002, 10002); os.chmod(control, 0o700)
inbox = Path('/receiver/inbox')
inbox.mkdir()
os.chown(inbox, 10002, 10003); os.chmod(inbox, 0o3770)
def run(uid, gid, groups, code):
    def drop():
        os.setgroups(groups); os.setgid(gid); os.setuid(uid)
    subprocess.run([sys.executable, '-c', code], preexec_fn=drop, check=True, env=os.environ)
run(10002, 10002, [10001, 10003], "from integracao_bd_dominio.incidents import initialize_history; initialize_history('/receiver/control')")
run(10001, 10001, [], '''
import os
from integracao_bd_dominio.identity_store import IdentityStore
s=IdentityStore.initialize('/identity/identity.sqlite3')
u=s.bootstrap_admin('synthetic',os.environ['IBD_LAB_PASSWORD'])
s.change_permission(u.id,u.id,module='vacations',grant=True)
s.change_permission(u.id,u.id,module='asos',grant=True)
s.change_permission(u.id,u.id,company=1,grant=True)
''')
