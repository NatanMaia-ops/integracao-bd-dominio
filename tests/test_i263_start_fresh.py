"""Gate — testes locais de contratos e sequência, sem Docker."""
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import i263_start_fresh as g
from i263_prepare_fresh import IMAGE, SERVICES, write_new
LAB="20261205-r04"
PROJECT,PREFIX,NAMES=g.lab_names(LAB)

class GateTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"artifacts").mkdir()
        (self.root/"deploy/i25").mkdir(parents=True)
        (self.root/"scripts/homologacao").mkdir(parents=True)
        for file in ("i263_fresh_sender.py","i263_fresh_web_check.py"):
            (self.root/"scripts/homologacao"/file).write_text("pass")
        self.runtime=self.root/"artifacts"/(PROJECT+"-runtime")
        self.runtime.mkdir()
        self.compose=self.root/"deploy/i25/compose.json"
        self.compose.write_text("{}")
        self.bind={"project":PROJECT,"prefix":PREFIX,"image_id":g.IMAGE_ID,
                   "volumes":NAMES,"compose_sha256":g.digest(self.compose)}
        g.record(self.runtime,"BOOTSTRAP_INCOMPLETE",**self.bind)
        g.record(self.runtime,"PREPARED_AWAITING_FIRST_IMPORT",**self.bind,
                 startup_authorized=False,panel_database="PENDING_FIRST_IMPORT")
        g.record(self.runtime,"01_layout")
        g.record(self.runtime,"02_state")
        write_new(self.runtime/"session_secret","x"*64)
        vals=g.compose_values(PROJECT,NAMES,self.runtime/"session_secret")
        write_new(self.runtime/"compose.env","".join(f"{k}='{v}'\n" for k,v in vals.items()))

    def markers(self):
        return g.validate_markers(self.runtime,PROJECT,PREFIX,NAMES,self.compose)

    def test_prepared_binding(self):
        self.assertEqual(self.markers(),self.bind)

    def test_modified_compose_refused(self):
        self.compose.write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError,"PREPARATION_BINDING"):
            self.markers()

    def test_env_tamper_refused(self):
        with (self.runtime/"compose.env").open("a") as f:
            f.write("IBD_PROXY_NETWORK=legacy\n")
        with self.assertRaisesRegex(ValueError,"ENV_CHANGED"):
            self.markers()

    def test_gate_replay_refused(self):
        g.record(self.runtime,"FIRST_IMPORT_AUTHORIZED")
        with self.assertRaisesRegex(ValueError,"PREVIOUS_GATE_STATE"):
            self.markers()

    def test_missing_marker_refused(self):
        (self.runtime/"02_state.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.markers()

    def config(self):
        cfg={"volumes":{n:{"name":v,"external":True} for n,v in NAMES.items()},
             "services":{n:{"image":IMAGE,"network_mode":"none"} for n in SERVICES},
             "networks":{"proxy":{"external":True,"name":PROJECT+"-net"}}}
        for n,targets in g.TARGETS.items():
            s=cfg["services"][n]
            s.update(user=g.USERS[n],read_only=True,cap_drop=["ALL"],
                     security_opt=["no-new-privileges:true"],
                     volumes=[{"type":"volume","source":k,"target":v[0],"read_only":v[1]}
                              for k,v in targets.items()])
            if n=="importer":
                s["group_add"]=["10001","10003"]
            else:
                s["networks"]={"proxy":None}
        cfg["services"]["web"]["volumes"].append({"type":"bind","source":str(self.runtime/"session_secret"),
                                "target":"/run/secrets/session_secret","read_only":True})
        return cfg

    def test_mounts_security_and_network(self):
        cfg=self.config()
        g.validate_runtime_config(cfg,NAMES,PROJECT,self.runtime/"session_secret")
        cfg["services"]["web"]["volumes"][0]["read_only"]=False
        with self.assertRaisesRegex(ValueError,"SERVICE_MOUNT"):
            g.validate_runtime_config(cfg,NAMES,PROJECT,self.runtime/"session_secret")

    def test_privileged_refused(self):
        cfg=self.config()
        cfg["services"]["https-receiver"]["privileged"]=True
        with self.assertRaisesRegex(ValueError,"SERVICE_SECURITY"):
            g.validate_runtime_config(cfg,NAMES,PROJECT,self.runtime/"session_secret")

    def test_panel_probe_compiles(self):
        compile(g.panel_code("00000000-0000-4000-8000-000000000001"),"<panel>","exec")

    def scenario(self,success):
        docker=Mock()
        cmd=["compose","-p",PROJECT]
        calls=[]
        def run(*args,**kwargs):
            calls.append(args)
            if args[:3]==("image","inspect","nginx:stable-alpine"):
                return "sha256:"+"a"*64
            if args[:2]==("network","create"):
                return "network-id"
            if args[:2]==("network","inspect"):
                return json.dumps([{"Id":"network-id","Internal":True,"Containers":{}}])
            if args[:2]==("run","-d"):
                return "proxy-id"
            if args[:len(cmd)]==tuple(cmd) and "importer" in args:
                if not success: return "Snapshots novos importados: 10"
                return "Snapshots novos importados: "+str(sum("importer" in c for c in calls)==1 and 1 or 0)
            return ""
        docker.run.side_effect=run
        tls=types.ModuleType("i255d_smoke")
        tls.create_tls=lambda path: None
        with patch.dict(sys.modules,{"i255d_smoke":tls}), \
             patch.object(g,"preflight",return_value=(self.bind,cmd)), \
             patch.object(g,"service_id",return_value="a"*64), \
             patch.object(g,"verify_service"), patch.object(g,"wait_healthy"), \
             patch.object(g,"checked_helper"), \
             patch.object(g,"lab_run",return_value="SYNTHETIC_HTTPS_PUBLISHED=PASS"), \
             patch.object(sys.stdin,"isatty",return_value=True), \
             patch.object(sys.stdout,"isatty",return_value=True), \
             patch.object(sys.stderr,"isatty",return_value=True):
            if success:
                self.assertEqual(g.execute(docker,self.root,LAB,apply=True),0)
            else:
                with self.assertRaisesRegex(ValueError,"FIRST_IMPORT_COUNT"):
                    g.execute(docker,self.root,LAB,apply=True)
        return calls

    def test_failed_import_never_starts_web(self):
        calls=self.scenario(False)
        self.assertFalse(any("up" in c and "web" in c for c in calls))
        self.assertFalse((self.runtime/"FRESH_STARTUP_AUTHORIZED.json").exists())
        self.assertTrue(any("stop" in c and "https-receiver" in c for c in calls))

    def test_success_starts_only_after_import(self):
        calls=self.scenario(True)
        idx=next(i for i,c in enumerate(calls) if "up" in c and "web" in c)
        self.assertEqual(sum("importer" in c for c in calls[:idx]),2)
        self.assertTrue((self.runtime/"FRESH_LAB_COMPLETED.json").exists())
        self.assertTrue(any("stop" in c and "web" in c for c in calls))

if __name__=="__main__":
    unittest.main()
