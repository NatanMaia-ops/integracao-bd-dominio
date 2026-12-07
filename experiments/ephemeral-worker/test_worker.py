import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

WORKER_PATH = Path(__file__).with_name("worker.py")
SPEC = importlib.util.spec_from_file_location("ephemeral_worker", WORKER_PATH)
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class WorkerTests(unittest.TestCase):
    def make_dirs(self, root):
        paths = [root / name for name in ("input", "work", "output")]
        for path in paths:
            path.mkdir()
        (paths[0] / "synthetic.json").write_text(
            json.dumps({"type": "synthetic", "records": [10, 20, 30, 40]}), encoding="utf-8"
        )
        return paths

    def test_publishes_complete_result_and_cleans_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            input_dir, work_dir, output_dir = self.make_dirs(Path(temporary))
            result_path = worker.process(input_dir, work_dir, output_dir)
            result = json.loads(result_path.read_text(encoding="utf-8"))
            self.assertEqual((result["count"], result["sum"]), (4, 100))
            self.assertEqual(list(work_dir.iterdir()), [])
            self.assertEqual(len(list(output_dir.iterdir())), 1)

    def test_rejects_symlink_input_without_touching_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_dir, work_dir, output_dir = self.make_dirs(root)
            outside = root / "outside.json"
            outside.write_text('{"type":"synthetic","records":[]}', encoding="utf-8")
            source = input_dir / "synthetic.json"
            source.unlink()
            try:
                source.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation unavailable")
            with self.assertRaisesRegex(ValueError, "Entrada invalida"):
                worker.process(input_dir, work_dir, output_dir)
            self.assertTrue(outside.exists())
            self.assertEqual(list(output_dir.iterdir()), [])
            self.assertEqual(list(work_dir.iterdir()), [])

    def test_publication_failure_leaves_no_partial_output_or_temporary(self):
        with tempfile.TemporaryDirectory() as temporary:
            input_dir, work_dir, output_dir = self.make_dirs(Path(temporary))
            with patch.object(worker.os, "link", side_effect=OSError("synthetic publish failure")):
                with self.assertRaisesRegex(OSError, "synthetic publish failure"):
                    worker.process(input_dir, work_dir, output_dir)
            self.assertEqual(list(output_dir.iterdir()), [])
            self.assertEqual(list(work_dir.iterdir()), [])

    def test_rejects_malformed_and_invalid_contracts_without_output(self):
        cases = [b"{broken", b'{"type":"other","records":[]} ',
                 b'{"type":"synthetic","records":[true]}',
                 b'{"type":"synthetic","records":[]} trailing']
        for payload in cases:
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as temporary:
                input_dir, work_dir, output_dir = self.make_dirs(Path(temporary))
                (input_dir / "synthetic.json").write_bytes(payload)
                with self.assertRaises((ValueError, json.JSONDecodeError)):
                    worker.process(input_dir, work_dir, output_dir)
                self.assertEqual(list(output_dir.iterdir()), [])
                self.assertEqual(list(work_dir.iterdir()), [])

    def test_rejects_input_over_size_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            input_dir, work_dir, output_dir = self.make_dirs(Path(temporary))
            (input_dir / "synthetic.json").write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaisesRegex(ValueError, "excede 1 MiB"):
                worker.process(input_dir, work_dir, output_dir)
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_collision_does_not_replace_existing_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            input_dir, work_dir, output_dir = self.make_dirs(Path(temporary))
            destination = output_dir / ("a" * 32 + ".json")
            destination.write_bytes(b"preserve")
            fake_uuid = type("UUID", (), {"hex": "a" * 32})()
            with patch.object(worker.uuid, "uuid4", return_value=fake_uuid):
                with self.assertRaises(FileExistsError):
                    worker.process(input_dir, work_dir, output_dir)
            self.assertEqual(destination.read_bytes(), b"preserve")
            self.assertEqual(list(work_dir.iterdir()), [])
            self.assertEqual(list(output_dir.iterdir()), [destination])

    def test_write_failure_cleans_output_temporary(self):
        with tempfile.TemporaryDirectory() as temporary:
            input_dir, work_dir, output_dir = self.make_dirs(Path(temporary))
            with patch.object(worker.os, "fsync", side_effect=OSError("synthetic fsync failure")):
                with self.assertRaisesRegex(OSError, "synthetic fsync failure"):
                    worker.process(input_dir, work_dir, output_dir)
            self.assertEqual(list(output_dir.iterdir()), [])
            self.assertEqual(list(work_dir.iterdir()), [])

if __name__ == "__main__":
    unittest.main()
