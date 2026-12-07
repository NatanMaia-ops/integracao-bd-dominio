import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import i263_resume_fresh_web_attempt03 as m
from i263_prepare_fresh import write_new,record

class ResumeTests(unittest.TestCase):
    def test_positive_control(self):
        m.validate_text("Pessoa\nFicticia Um",1)
        with self.assertRaisesRegex(ValueError,"POSITIVE_CONTROL"):
            m.validate_text("Nenhum registro",1)
    def test_company2_leak_refused(self):
        for text in ("Pessoa Ficticia Um", "Pessoa Ficticia Dois", "Empresa Ficticia Dois"):
            with self.subTest(text=text),self.assertRaisesRegex(ValueError,"UNAUTHORIZED"):
                m.validate_text("Nenhum registro "+text,2)
    def test_empty_report(self):
        m.validate_text("Nenhum registro para os filtros selecionados.",2)
        with self.assertRaisesRegex(ValueError,"EMPTY_REPORT"):
            m.validate_text("Relatório de férias",2)
    def test_unreadable_not_pass(self):
        with self.assertRaisesRegex(ValueError,"PDF_TEXT_EMPTY"):
            m.validate_text("",2)
    def test_positive_pdf_leak_refused(self):
        with self.assertRaisesRegex(ValueError,"UNAUTHORIZED_COMPANY2"):
            m.validate_text("Pessoa Ficticia Um; Pessoa Ficticia Dois",1)
    def test_evidence_http_denial_or_empty_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            statuses={"vacations-company1":200,"vacations-company2":200,
                      "asos-company1":200,"asos-company2":403}
            (p/"http-status.json").write_text(json.dumps(statuses))
            for n,s in statuses.items():
                if s==200:
                    (p/(n+".pdf")).write_bytes(b"%PDF-test")
            m.evidence_check(p,lambda path:"Pessoa Ficticia Um" if "company1" in path.name else "Nenhum registro")
    def test_marker_snapshot_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project,prefix,names=m.lab_names(m.LAB)
            compose=root/"compose.json"; compose.write_text("{}")
            binding={"project":project,"prefix":prefix,"image_id":m.IMAGE_ID,
                     "volumes":names,"compose_sha256":m.digest(compose)}
            for phase in ("BOOTSTRAP_INCOMPLETE","PREPARED_AWAITING_FIRST_IMPORT"):
                record(root,phase,**binding)
            sid="00000000-0000-4000-8000-000000000001"
            record(root,"FIRST_IMPORT_AUTHORIZED",**binding,snapshot_id=sid,panel_startup_authorized=False)
            record(root,"FIRST_IMPORT_VALIDATED",**binding,snapshot_id=sid)
            record(root,"FRESH_STARTUP_AUTHORIZED",**binding,snapshot_id="different",scope="synthetic_lab_only")
            with self.assertRaisesRegex(ValueError,"SNAPSHOT_BINDING"):
                m.markers(root,project,prefix,names,compose)
    def retry_fixture(self, root):
        project,prefix,names=m.lab_names(m.LAB)
        compose=root/"compose.json"; compose.write_text("{}")
        binding={"project":project,"prefix":prefix,"image_id":m.IMAGE_ID,
                 "volumes":names,"compose_sha256":m.digest(compose)}
        sid="00000000-0000-4000-8000-000000000001"
        for phase in ("BOOTSTRAP_INCOMPLETE","PREPARED_AWAITING_FIRST_IMPORT"):
            record(root,phase,**binding)
        record(root,"FIRST_IMPORT_AUTHORIZED",**binding,snapshot_id=sid,panel_startup_authorized=False)
        record(root,"FIRST_IMPORT_VALIDATED",**binding,snapshot_id=sid)
        record(root,"FRESH_STARTUP_AUTHORIZED",**binding,snapshot_id=sid,scope="synthetic_lab_only")
        record(root,"WEB_VALIDATION_RESUMED",**binding,snapshot_id=sid,action="restart_existing_web_only")
        record(root,"WEB_VALIDATION_RESUMED_02",**binding,snapshot_id=sid,action="restart_existing_web_only")
        session=root/"session_secret"; session.write_text("synthetic-fixture")
        values=m.compose_values(project,names,session)
        (root/"compose.env").write_text("".join(f"{k}='{v}'\n" for k,v in values.items()))
        return project,prefix,names,compose
    def test_preserves_empty_prior_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            args=self.retry_fixture(root)
            old=root/"web-resume-evidence"; old.mkdir()
            previous=(root/"WEB_VALIDATION_RESUMED.json").read_bytes()
            m.markers(root,*args)
            self.assertEqual(previous,(root/"WEB_VALIDATION_RESUMED.json").read_bytes())
            self.assertTrue(old.is_dir())
    def test_refuses_prior_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); args=self.retry_fixture(root)
            old=root/"web-resume-evidence"; old.mkdir()
            (old/"partial.pdf").write_bytes(b"preserved")
            with self.assertRaisesRegex(ValueError,"PREVIOUS_PDF_EVIDENCE"):
                m.markers(root,*args)
            self.assertEqual((old/"partial.pdf").read_bytes(),b"preserved")
    def test_refuses_existing_third_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); args=self.retry_fixture(root)
            (root/"web-resume-evidence-03").mkdir()
            with self.assertRaisesRegex(ValueError,"EXISTING_RESUME_EVIDENCE"):
                m.markers(root,*args)
    def test_refuses_previous_attempt02_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); args=self.retry_fixture(root)
            old=root/"web-resume-evidence-02"; old.mkdir()
            (old/"partial.pdf").write_bytes(b"preserved")
            with self.assertRaisesRegex(ValueError,"PREVIOUS_PDF_EVIDENCE"):
                m.markers(root,*args)
    def test_login_http_diagnostics(self):
        import contextlib, io
        from unittest.mock import patch
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/homologacao"))
        import i263_resume_web_check_attempt03 as w
        with patch.object(w,"cookies",{"session":"not-printed"}), patch.object(w,"request",side_effect=[(200,b'<input name="csrf" value="private-token">'),(403,b'')]):
            stdout=io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(w.login("private-password"),403)
            self.assertIn("LOGIN_POST_HTTP=403",stdout.getvalue())
            for secret in ("private-password","private-token","not-printed"):
                self.assertNotIn(secret,stdout.getvalue())
    def test_scope_probe_compiles(self):
        compile(m.SCOPE_CODE,"<scope>","exec")

if __name__=="__main__":
    unittest.main()
