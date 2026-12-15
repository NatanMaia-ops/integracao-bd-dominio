import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

IMAGE = "ibd-ephemeral-worker:d25-local"
WORKER_DIR = Path(__file__).resolve().parent
DOCKER = os.environ.get("DOCKER", "docker")


class DockerImageRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ibd-d25-")
        self.root = Path(self.temp.name)
        self.input = self.root / "input"
        self.work = self.root / "work"
        self.output = self.root / "output"
        for directory in (self.input, self.work, self.output):
            directory.mkdir()
            directory.chmod(0o777)
        self.root.chmod(0o777)

    def tearDown(self):
        self.temp.cleanup()

    def run_image(self):
        return subprocess.run(
            [
                DOCKER, "run", "--rm", "--network", "none", "--read-only",
                "--cap-drop=ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "64", "--memory", "128m", "--cpus", "1",
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
                "--mount", f"type=bind,source={self.input},target=/data/input,readonly",
                "--mount", f"type=bind,source={self.work},target=/data/work",
                "--mount", f"type=bind,source={self.output},target=/data/output",
                IMAGE,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def read_output_as_image_user(self, output_path):
        return subprocess.run(
            [
                DOCKER, "run", "--rm", "--network", "none", "--read-only",
                "--user", "65532:65532",
                "--mount", f"type=bind,source={self.output},target=/data/output,readonly",
                "--entrypoint", "/bin/cat", IMAGE, f"/data/output/{output_path.name}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def output_mode(self, output_path):
        inspected = subprocess.run(
            [
                DOCKER, "run", "--rm", "--network", "none", "--read-only",
                "--mount", f"type=bind,source={self.output},target=/data/output,readonly",
                "--entrypoint", "python3", IMAGE,
                "-c",
                "import os,stat,sys; print(oct(stat.S_IMODE(os.stat(sys.argv[1]).st_mode)))",
                f"/data/output/{output_path.name}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        return inspected.stdout.strip()

    def test_image_user_and_entrypoint_are_nonroot_and_fixed(self):
        inspected = subprocess.run(
            [DOCKER, "image", "inspect", IMAGE], capture_output=True, text=True, check=True
        )
        image = json.loads(inspected.stdout)[0]
        self.assertEqual(image["Config"]["User"], "65532:65532")
        self.assertEqual(image["Config"]["Entrypoint"], ["python3", "/app/entrypoint.py"])

    def test_synthetic_success_publishes_result_and_cleans_work(self):
        (self.input / "synthetic.json").write_text(
            '{"type":"synthetic","records":[10,20,30,40]}', encoding="utf-8"
        )
        completed = self.run_image()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("WORKER=PASS", completed.stdout)
        outputs = list(self.output.glob("*.json"))
        self.assertEqual(len(outputs), 1)
        readback = self.read_output_as_image_user(outputs[0])
        self.assertEqual(readback.returncode, 0, readback.stderr)
        result = json.loads(readback.stdout)
        self.assertEqual((result["count"], result["sum"]), (4, 100))
        self.assertEqual(self.output_mode(outputs[0]), "0o600")
        self.assertEqual(list(self.work.iterdir()), [])

    def test_invalid_input_fails_without_partial_output_or_temporary(self):
        (self.input / "synthetic.json").write_text("{broken", encoding="utf-8")
        completed = self.run_image()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(list(self.work.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
