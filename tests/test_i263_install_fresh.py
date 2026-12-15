"""Contratos da instalação consolidada; Docker simulado."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import i263_install_fresh as m
from i263_prepare_fresh import write_new
import i263_start_fresh as g

LAB="20261205-r05"
PROJECT,PREFIX,NAMES=m.lab_names(LAB)



def fake_create_tls(directory):
    for name in ("cert.pem", "key.pem", "nginx.conf"):
        (directory / name).write_bytes(b"synthetic-test-fixture")
    assert directory.is_dir()

class InstallationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"artifacts").mkdir()
        (self.root/"deploy/i25").mkdir(parents=True)
        scripts=self.root/"scripts/homologacao"
        scripts.mkdir(parents=True)
        for file in ("i263_fresh_sender.py","i263_install_fresh_web_check.py","i255d_smoke.py"):
            (scripts/file).write_text("pass")
        self.runtime=self.root/"artifacts"/(PROJECT+"-runtime")
        self.compose=self.root/"deploy/i25/compose.json"
        self.compose.write_text("{}")
        self.bind={"project":PROJECT,"prefix":PREFIX,"image_id":m.IMAGE_ID,
                   "volumes":NAMES,"compose_sha256":m.digest(self.compose)}
    def prepare_fixture(self):
        self.runtime.mkdir()
        g.record(self.runtime,"BOOTSTRAP_INCOMPLETE",**self.bind)
        g.record(self.runtime,"PREPARED_AWAITING_FIRST_IMPORT",**self.bind,
                 startup_authorized=False,panel_database="PENDING_FIRST_IMPORT")
        g.record(self.runtime,"01_layout")
        g.record(self.runtime,"02_state")
        write_new(self.runtime/"session_secret","x"*64)
        vals=g.compose_values(PROJECT,NAMES,self.runtime/"session_secret")
        write_new(self.runtime/"compose.env","".join(f"{k}='{v}'\n" for k,v in vals.items()))
    def test_historical_r04_refused(self):
        d=Mock()
        with self.assertRaisesRegex(ValueError,"R05_OR_LATER"):
            m.execute(d,self.root,"20261205-r04",apply=True,confirm_custody=True)
        d.run.assert_not_called()
    def test_existing_runtime_refused_no_mutation(self):
        self.prepare_fixture()
        d=Mock(); d.run.side_effect=lambda *args,**kw: "sha256:"+"a"*64 if args[:2]==("image","inspect") else ""
        tls=types.ModuleType("i255d_smoke"); tls.create_tls=lambda path:None
        with patch.dict(sys.modules,{"i255d_smoke":tls}),patch.object(m,"choose_extractor",return_value=("mock",lambda _: "")):
            with self.assertRaisesRegex(ValueError,"EXISTING_BOOTSTRAP"):
                m.execute(d,self.root,LAB,apply=True,confirm_custody=True)
        self.assertTrue((self.runtime/"BOOTSTRAP_INCOMPLETE.json").exists())
        self.assertFalse((self.runtime/"FIRST_IMPORT_AUTHORIZED.json").exists())
    def test_orchestrator_sequence(self):
        d=Mock(); d.run.side_effect=lambda *args,**kw: "sha256:"+"a"*64 if args[:2]==("image","inspect") else ""
        tls=types.ModuleType("i255d_smoke"); tls.create_tls=lambda path:None
        with patch.dict(sys.modules,{"i255d_smoke":tls}),patch.object(m,"choose_extractor",return_value=("mock",lambda _: "")), \
             patch.object(m,"prepare",side_effect=[2,0]) as prep,patch.object(m,"gate",return_value=0) as gate, \
             patch.object(sys.stdin,"isatty",return_value=True),patch.object(sys.stdout,"isatty",return_value=True),patch.object(sys.stderr,"isatty",return_value=True):
            self.assertEqual(m.execute(d,self.root,LAB,apply=True,confirm_custody=True),0)
        self.assertEqual([c.kwargs["apply"] for c in prep.call_args_list],[False,True])
        gate.assert_called_once()
    def test_preflight_never_applies(self):
        d=Mock(); d.run.side_effect=lambda *args,**kw: "sha256:"+"a"*64 if args[:2]==("image","inspect") else ""
        tls=types.ModuleType("i255d_smoke"); tls.create_tls=lambda path:None
        with patch.dict(sys.modules,{"i255d_smoke":tls}),patch.object(m,"choose_extractor",return_value=("mock",lambda _: "")), \
             patch.object(m,"prepare",return_value=2) as prep,patch.object(m,"gate") as gate:
            self.assertEqual(m.execute(d,self.root,LAB),2)
        prep.assert_called_once_with(d,self.root,LAB,apply=False); gate.assert_not_called()
    def test_explicit_custody_required(self):
        d=Mock(); d.run.side_effect=lambda *args,**kw: "sha256:"+"a"*64 if args[:2]==("image","inspect") else ""
        tls=types.ModuleType("i255d_smoke"); tls.create_tls=lambda path:None
        with patch.dict(sys.modules,{"i255d_smoke":tls}),patch.object(m,"choose_extractor",return_value=("mock",lambda _: "")), \
             patch.object(m,"prepare",return_value=2) as prep,patch.object(m,"gate") as gate:
            with self.assertRaisesRegex(ValueError,"EXPLICIT_SYNTHETIC_CUSTODY"):
                m.execute(d,self.root,LAB,apply=True)
        prep.assert_called_once_with(d,self.root,LAB,apply=False); gate.assert_not_called()
    def scenario(self,fail_import=False,fail_pdf=False,fail_shutdown=False):
        self.prepare_fixture()
        d=Mock(); cmd=["compose","-p",PROJECT]; calls=[]
        def run(*args,**kwargs):
            calls.append(args)
            if args[:2]==("network","create"): return "network-id"
            if args[:2]==("network","inspect"): return json.dumps([{"Id":"network-id","Internal":True,"Containers":{}}])
            if args[:2]==("run","-d"): return "proxy-id"
            if args[:len(cmd)]==tuple(cmd) and "importer" in args:
                if fail_import: return "Snapshots novos importados: 10"
                return "Snapshots novos importados: "+str(int(sum("importer" in c for c in calls)==1))
            if fail_shutdown and "stop" in args and "web" in args: raise ValueError("STOP_FAILED")
            return ""
        d.run.side_effect=run
        with patch.object(m,"preflight",return_value=(self.bind,cmd)),patch.object(m,"service_id",return_value="a"*64), \
             patch.object(m,"verify_service"),patch.object(m,"wait_healthy"),patch.object(m,"checked_helper"), \
             patch.object(m,"probe_evidence"),patch.object(m,"lab_run",return_value="SYNTHETIC_HTTPS_PUBLISHED=PASS"), \
             patch.object(m,"evidence_check",side_effect=ValueError("PDF_UNAUTHORIZED") if fail_pdf else None):
            if fail_import or fail_pdf or fail_shutdown:
                with self.assertRaises(ValueError):
                    m.gate(d,self.root,LAB,lambda _:"",fake_create_tls,"sha256:"+"a"*64)
            else:
                self.assertEqual(m.gate(d,self.root,LAB,lambda _:"",fake_create_tls,"sha256:"+"a"*64),0)
        return calls
    def test_success_order(self):
        calls=self.scenario()
        idx=next(i for i,c in enumerate(calls) if "up" in c and "web" in c)
        self.assertEqual(sum("importer" in c for c in calls[:idx]),2)
        self.assertTrue((self.runtime/"FRESH_LAB_COMPLETED.json").exists())
        self.assertTrue(any("stop" in c and "web" in c for c in calls))
    def test_import_failure_never_starts_web(self):
        calls=self.scenario(fail_import=True)
        self.assertFalse(any("up" in c and "web" in c for c in calls))
        self.assertFalse((self.runtime/"FRESH_STARTUP_AUTHORIZED.json").exists())
        self.assertFalse((self.runtime/"FRESH_LAB_COMPLETED.json").exists())
    def test_pdf_failure_no_completion(self):
        calls=self.scenario(fail_pdf=True)
        self.assertTrue(any("stop" in c and "web" in c for c in calls))
        self.assertFalse((self.runtime/"FRESH_LAB_COMPLETED.json").exists())
    def test_shutdown_failure_no_completion(self):
        self.scenario(fail_shutdown=True)
        self.assertFalse((self.runtime/"FRESH_LAB_COMPLETED.json").exists())
    def test_permission_leak_rejected(self):
        for text in ("Pessoa Ficticia Um","Pessoa Ficticia Dois","Empresa Ficticia Dois"):
            with self.subTest(text=text),self.assertRaisesRegex(ValueError,"UNAUTHORIZED"):
                m.validate_text("Nenhum registro "+text,2)
    def test_pdf_positive_control(self):
        m.validate_text("Pessoa\nFicticia Um",1)
        with self.assertRaisesRegex(ValueError,"POSITIVE_CONTROL"):
            m.validate_text("Nenhum registro",1)
    def test_empty_pdf(self):
        m.validate_text("Nenhum registro para os filtros selecionados.",2)
        with self.assertRaisesRegex(ValueError,"EMPTY_REPORT"):
            m.validate_text("Relatório vazio",2)
    def test_evidence_missing_or_extra_refused(self):
        e=self.root/"evidence"; e.mkdir()
        statuses={f"{kind}-company{i}":200 for kind in ("vacations","asos") for i in (1,2)}
        (e/"http-status.json").write_text(json.dumps(statuses))
        with self.assertRaisesRegex(ValueError,"UNEXPECTED_EVIDENCE"):
            m.evidence_check(e,lambda _: "")
        for name in statuses:
            (e/(name+".pdf")).write_bytes(b"%PDF-test")
        m.evidence_check(e,lambda p:"Pessoa Ficticia Um" if "company1" in p.name else "Nenhum registro")
        (e/"unrelated").write_text("extra")
        with self.assertRaisesRegex(ValueError,"UNEXPECTED_EVIDENCE"):
            m.evidence_check(e,lambda _: "")
    def test_login_reports_status_without_secrets(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/homologacao"))
        import i263_install_fresh_web_check as w
        with patch.object(w,"cookies",{"session":"private-cookie"}),patch.object(w,"request",side_effect=[(200,b'<input name="csrf" value="private-token">'),(303,b'')]):
            stdout=io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(w.login("private-password"),303)
            self.assertIn("LOGIN_POST_HTTP=303",stdout.getvalue())
            for secret in ("private-cookie","private-token","private-password"):
                self.assertNotIn(secret,stdout.getvalue())
    def test_scope_not_granted_without_explicit_confirmation(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/homologacao"))
        import i263_install_fresh_web_check as w
        e=self.root/"evidence"; e.mkdir()
        store=Mock()
        store.authenticate.return_value=types.SimpleNamespace(active=True,administrator=True,id="synthetic",session_version=1)
        store.permissions.return_value=(frozenset(),frozenset())
        pkg=types.ModuleType("integracao_bd_dominio")
        mod=types.ModuleType("integracao_bd_dominio.identity_store")
        mod.IdentityStore=Mock(return_value=store)
        with patch.dict(sys.modules,{"integracao_bd_dominio":pkg,"integracao_bd_dominio.identity_store":mod}), \
             patch.object(w,"Path",return_value=e),patch.object(type(e),"is_mount",return_value=True), \
             patch.object(w,"getpass",return_value="synthetic"),patch.object(w,"verify_password"), \
             patch.object(w,"login",side_effect=[401,303]),patch.object(w,"request",return_value=(200,b"empty")), \
             patch("builtins.input",return_value="NAO"):
            with self.assertRaisesRegex(ValueError,"GRANT_NOT_AUTHORIZED"):
                w.main()
        store.change_permission.assert_not_called()
        self.assertFalse(any(e.iterdir()))
    def test_scope_probe_compiles(self):
        compile(m.SCOPE_CODE,"<scope>","exec")

if __name__=="__main__":
    unittest.main()
