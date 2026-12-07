"""Testes de controle local, sem Docker e sem dados reais."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import i263_prepare_fresh as m

LAB = "20261205-r04"
PROJECT, PREFIX, NAMES = m.lab_names(LAB)

def config():
    return {
        "volumes": {n: {"name": v, "external": True} for n, v in NAMES.items()},
        "services": {n: {"image": m.IMAGE, "network_mode": "none"}
                     for n in m.SERVICES},
        "networks": {"proxy": {"external": True, "name": PROJECT + "-net"}},
    }

def fake_docker():
    docker = Mock(spec=m.Docker)
    docker.volume_inventory.side_effect = [False, True, True]
    docker.run.return_value = json.dumps(config())
    def helper(names, code, **kwargs):
        if kwargs.get("module"):
            return ""
        # LAYOUT includes EMPTY's print; return all static evidence.
        return "\n".join(line[7:-2] for line in code.splitlines()
                         if line.startswith("print('") and line.endswith("=PASS')"))
    docker.helper.side_effect = helper
    return docker

class FreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "artifacts").mkdir()
        (self.root / "deploy/i25").mkdir(parents=True)
        (self.root / "deploy/i25/compose.json").write_text("{}")
        self.runtime = self.root / "artifacts" / (PROJECT + "-runtime")

    def apply(self, docker):
        with patch.object(m.sys.stdin, "isatty", return_value=True), \
             patch.object(m.sys.stdout, "isatty", return_value=True), \
             patch.object(m.sys.stderr, "isatty", return_value=True):
            return m.prepare(docker, self.root, LAB, apply=True, confirm_custody=True)

    def test_lab_ids_only_new_revisions(self):
        for bad in ("prod", "20261205-r02", "20261205-r03", "../r04"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.lab_names(bad)
        self.assertEqual(len(NAMES), 10)

    def test_wrong_config_rejected(self):
        for change in ("extra", "legacy", "internal", "port", "network", "image"):
            cfg = config()
            if change == "extra": cfg["volumes"]["extra"] = {}
            elif change == "legacy": cfg["volumes"]["panel"]["name"] = "legacy-panel"
            elif change == "internal": cfg["volumes"]["panel"]["external"] = False
            elif change == "port": cfg["services"]["web"]["ports"] = ["8000:8000"]
            elif change == "network": cfg["services"]["importer"]["network_mode"] = "host"
            elif change == "image": cfg["services"]["web"]["image"] = "different:tag"
            with self.subTest(change=change), self.assertRaises(ValueError):
                m.validate_compose(cfg, NAMES, PROJECT)

    def test_metadata_requires_synthetic_label(self):
        info = {"Name": NAMES["panel"], "Driver": "local", "Options": {},
                "Labels": {"ibd.installation": PROJECT, "ibd.component": "panel"}}
        with self.assertRaises(ValueError):
            m.check_volume(info, NAMES["panel"], PROJECT, "panel")
        info["Labels"]["ibd.environment"] = "synthetic"
        m.check_volume(info, NAMES["panel"], PROJECT, "panel")

    def test_partial_inventory_rejected(self):
        docker = Mock()
        docker.run.return_value = NAMES["panel"]
        with self.assertRaisesRegex(ValueError, "PARTIAL_VOLUME"):
            m.Docker.volume_inventory(docker, PROJECT, NAMES)

    def test_stopped_container_reference_refused(self):
        docker = Mock()
        def run(*args):
            if args[:2] == ("volume", "ls"):
                return "\n".join(NAMES.values())
            if args[:2] == ("volume", "inspect"):
                name = args[2]
                component = next(n for n,v in NAMES.items() if v==name)
                return json.dumps([{"Name": name, "Driver":"local","Options":{},
                    "Labels":{"ibd.installation":PROJECT,"ibd.component":component,
                              "ibd.environment":"synthetic"}}])
            if args[:2] == ("ps", "-aq"):
                return "stopped-container"
            raise AssertionError(args)
        docker.run.side_effect = run
        with self.assertRaisesRegex(ValueError, "REFERENCED_VOLUME"):
            m.Docker.volume_inventory(docker, PROJECT, NAMES)

    def test_dry_run_writes_nothing(self):
        docker = fake_docker()
        self.assertEqual(m.prepare(docker,self.root,LAB),2)
        self.assertFalse(self.runtime.exists())
        docker.create_volumes.assert_not_called()
        docker.helper.assert_not_called()

    def test_missing_explicit_confirmation_writes_nothing(self):
        docker = fake_docker()
        with self.assertRaisesRegex(ValueError, "EXPLICIT_SYNTHETIC"):
            m.prepare(docker,self.root,LAB,apply=True)
        self.assertFalse(self.runtime.exists())
        docker.create_volumes.assert_not_called()

    def test_existing_sentinel_refusal_before_mutation(self):
        docker = fake_docker()
        docker.volume_inventory.side_effect = [True]
        docker.helper.side_effect = ValueError("NONEMPTY_VOLUME")
        with self.assertRaises(ValueError):
            self.apply(docker)
        self.assertFalse(self.runtime.exists())
        docker.create_volumes.assert_not_called()
        self.assertTrue(docker.helper.call_args.kwargs["readonly"])

    def test_success_state_is_not_start_authorization(self):
        docker = fake_docker()
        self.assertEqual(self.apply(docker),0)
        marker = json.loads((self.runtime/"PREPARED_AWAITING_FIRST_IMPORT.json").read_text())
        self.assertFalse(marker["startup_authorized"])
        self.assertEqual(marker["panel_database"],"PENDING_FIRST_IMPORT")
        self.assertTrue((self.runtime/"BOOTSTRAP_INCOMPLETE.json").exists())
        docker.create_volumes.assert_called_once()
        self.assertTrue(any(c.kwargs.get("terminal") for c in docker.helper.call_args_list))
        self.assertTrue(all("up" not in c.args for c in docker.run.call_args_list))
        old = (self.runtime/"session_secret").read_bytes()
        with self.assertRaisesRegex(ValueError,"EXISTING_BOOTSTRAP"):
            self.apply(docker)
        self.assertEqual((self.runtime/"session_secret").read_bytes(),old)

    def test_failure_keeps_partial_marker_and_refuses_retry(self):
        docker = fake_docker()
        docker.helper.side_effect = ValueError("INJECTED_FAILURE")
        with self.assertRaisesRegex(ValueError,"INJECTED_FAILURE"):
            self.apply(docker)
        self.assertTrue((self.runtime/"BOOTSTRAP_INCOMPLETE.json").exists())
        self.assertFalse((self.runtime/"PREPARED_AWAITING_FIRST_IMPORT.json").exists())
        with self.assertRaisesRegex(ValueError,"EXISTING_BOOTSTRAP"):
            self.apply(docker)
        docker.create_volumes.assert_called_once()

    def test_helpers_compile(self):
        for code in (m.EMPTY,m.LAYOUT_CODE,m.INGESTION,m.INCIDENTS,
                     m.CREDENTIAL,m.RECEIVER_VERIFY,m.IDENTITY_VERIFY,m.FINAL):
            compile(code,"<embedded helper>","exec")

    def test_container_uses_pinned_id_and_restricted_mount(self):
        docker = Mock()
        m.Docker.helper(docker, {"identity": NAMES["identity"]}, "pass",
                        user="10001:10001",readonly=True)
        args = docker.run.call_args.args
        self.assertIn(m.IMAGE_ID,args)
        self.assertNotIn(m.IMAGE,args)
        self.assertIn("none",args)
        self.assertIn("ALL",args)
        self.assertIn("type=volume,source="+NAMES["identity"]+
                      ",target=/v/identity,volume-nocopy,readonly",args)

if __name__=="__main__":
    unittest.main()
