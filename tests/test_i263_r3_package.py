import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import i263_r3_package as pkg
from i263_r3_package import metadata,sha,safe_path,verify_manifest,parameterize_r2,change_once

class PackageTests(unittest.TestCase):
    def manifest(self,root):
        (root/"file").write_bytes(b"test")
        (root/"manifest.json").write_text(json.dumps({"version":1,"files":{"file":metadata(root/"file")}}))
    def test_manifest_verifies_and_rejects_modified_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.manifest(p)
            self.assertEqual(len(verify_manifest(p,sha(p/"manifest.json"))["files"]),1)
            (p/"file").write_bytes(b"fake")
            with self.assertRaisesRegex(ValueError,"MANIFEST_FILE_MISMATCH"):verify_manifest(p)
    def test_wrong_baseline_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);self.manifest(p)
            with self.assertRaisesRegex(ValueError,"BASELINE_MANIFEST_MISMATCH"):verify_manifest(p,"0"*64)
    def test_unsafe_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("../outside","/absolute","C:/file","dir//file","a/../b","aux.txt","dir\\file","foo."):
                with self.subTest(name=name),self.assertRaisesRegex(ValueError,"UNSAFE_PATH"):
                    safe_path(Path(tmp),name)
    @unittest.skipIf(sys.platform=="win32","POSIX symlink fixture")
    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/"file").write_bytes(b"x");(p/"other").symlink_to(p/"file")
            with self.assertRaisesRegex(ValueError,"UNSAFE_LINK"):safe_path(p,"other")
    def test_single_replacement(self):
        self.assertEqual(change_once("abc","b","z"),"azc")
        for text in ("","bb"):
            with self.assertRaisesRegex(ValueError,"R2_SOURCE_LAYOUT_CHANGED"):change_once(text,"b","z")
    def test_r2_requires_patches(self):
        with self.assertRaisesRegex(ValueError,"R2_PATCHES_MISSING"):parameterize_r2("not patched")
    def test_build_excludes_runtime_and_preserves_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);base=root/"baseline";base.mkdir()
            for folder in (base/"scripts",root/"scripts",root/"artifacts"):
                folder.mkdir()
            (base/"scripts/i255c_lock.py").write_text("# lock")
            (root/"scripts/i255c_lock.py").write_text("# lock")
            (root/"scripts/i263_r2_isolation.py").write_text("# example")
            (root/"I263-R3-README.md").write_text("synthetic")
            (root/"artifacts/secret").write_bytes(b"do not copy")
            manifest={"version":1,"files":{"scripts/i255c_lock.py":metadata(base/"scripts/i255c_lock.py")}}
            (base/"manifest.json").write_text(json.dumps(manifest))
            out=root/"artifacts/candidate";old=sha(base/"manifest.json")
            with patch.object(pkg,"baseline_check",return_value=manifest),patch.object(pkg,"evidence",return_value={}),patch.object(pkg,"BASE_SHA",old),patch.object(pkg,"ADDITIONS",("scripts/i263_r2_isolation.py",)),patch.object(pkg,"parameterize_r2",return_value="# adapted"):
                self.assertEqual(pkg.build(root,base,out),2)
                self.assertFalse(out.exists())
                self.assertEqual(pkg.build(root,base,out,True),0)
                self.assertFalse((out/"artifacts/secret").exists())
                self.assertEqual(sha(base/"manifest.json"),old)
                self.assertEqual(verify_manifest(out)["r3_candidate"]["production_authorized"],False)
                with self.assertRaisesRegex(ValueError,"OUTPUT_EXISTS"):
                    pkg.build(root,base,out,True)
    def test_real_r2_parameterization_when_present(self):
        p=Path(__file__).resolve().parents[1]/"scripts/i263_r2_isolation.py"
        if not p.is_file(): self.skipTest("R2 script located in project root")
        text=parameterize_r2(p.read_text(encoding="utf-8"))
        self.assertIn("--source-lab-id",text)
        self.assertIn("SOURCE_ID=a.source_lab_id",text)
        compile(text,str(p),"exec")

if __name__=="__main__":unittest.main()
