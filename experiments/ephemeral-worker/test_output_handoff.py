import json
import subprocess
import tempfile
import unittest
from pathlib import Path

IMAGE = "ibd-ephemeral-worker:d25-local"
DOCKER = "docker"
COMMON = [
    DOCKER, "run", "--rm", "--network", "none", "--read-only",
    "--cap-drop=ALL", "--security-opt", "no-new-privileges",
    "--pids-limit", "64", "--memory", "128m", "--cpus", "1",
    "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
]


class OutputHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ibd-d26-")
        self.root = Path(self.temp.name)
        self.input = self.root / "input"
        self.work = self.root / "work"
        self.output = self.root / "output"
        for directory in (self.input, self.work, self.output):
            directory.mkdir()
            directory.chmod(0o777)

    def tearDown(self):
        self.temp.cleanup()

    def run_worker(self):
        (self.input / "synthetic.json").write_text(
            '{"type":"synthetic","records":[10,20,30,40]}', encoding="utf-8"
        )
        return subprocess.run(
            COMMON + [
                "--mount", f"type=bind,source={self.input},target=/data/input,readonly",
                "--mount", f"type=bind,source={self.work},target=/data/work",
                "--mount", f"type=bind,source={self.output},target=/data/output",
                IMAGE,
            ], capture_output=True, text=True, check=False,
        )

    def consume(self, uid, *command):
        return subprocess.run(
            COMMON + [
                "--user", f"{uid}:{uid}",
                "--mount", f"type=bind,source={self.output},target=/data/output,readonly",
                "--entrypoint", command[0], IMAGE, *command[1:]
            ], capture_output=True, text=True, check=False,
        )

    def output_mode(self, filename):
        inspected = self.consume(
            65532,
            "python3",
            "-c",
            "import os,stat,sys; print(oct(stat.S_IMODE(os.stat(sys.argv[1]).st_mode)))",
            f"/data/output/{filename}",
        )
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        return inspected.stdout.strip()

    def test_same_uid_reads_mode_0600_output_from_separate_container(self):
        worker = self.run_worker()
        self.assertEqual(worker.returncode, 0, worker.stderr)
        files = list(self.output.glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(self.output_mode(files[0].name), "0o600")
        consumer = self.consume(65532, "/bin/cat", f"/data/output/{files[0].name}")
        self.assertEqual(consumer.returncode, 0, consumer.stderr)
        result = json.loads(consumer.stdout)
        self.assertEqual((result["count"], result["sum"]), (4, 100))
        self.assertEqual(self.output_mode(files[0].name), "0o600")

    def test_different_unprivileged_uid_cannot_read_output(self):
        worker = self.run_worker()
        self.assertEqual(worker.returncode, 0, worker.stderr)
        files = list(self.output.glob("*.json"))
        consumer = self.consume(1000, "/bin/cat", f"/data/output/{files[0].name}")
        self.assertNotEqual(consumer.returncode, 0)
        self.assertEqual(self.output_mode(files[0].name), "0o600")

    def test_same_uid_cannot_modify_or_delete_readonly_mount(self):
        worker = self.run_worker()
        self.assertEqual(worker.returncode, 0, worker.stderr)
        files = list(self.output.glob("*.json"))
        path = f"/data/output/{files[0].name}"
        before = self.consume(65532, "/bin/cat", path)
        self.assertEqual(before.returncode, 0, before.stderr)
        modify = self.consume(65532, "python3", "-c", f"open({path!r}, 'wb').write(b'changed')")
        self.assertNotEqual(modify.returncode, 0)
        chmod = self.consume(65532, "/bin/chmod", "0644", path)
        self.assertNotEqual(chmod.returncode, 0)
        delete = self.consume(65532, "/bin/rm", path)
        self.assertNotEqual(delete.returncode, 0)
        readback = self.consume(65532, "/bin/cat", path)
        self.assertEqual(readback.returncode, 0, readback.stderr)
        self.assertEqual(readback.stdout, before.stdout)
        self.assertEqual(list(self.output.glob("*.json")), files)
        self.assertEqual(self.output_mode(files[0].name), "0o600")


if __name__ == "__main__":
    unittest.main()
