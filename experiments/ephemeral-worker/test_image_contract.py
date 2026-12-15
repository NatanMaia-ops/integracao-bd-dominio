from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent


class DockerImageContractTests(unittest.TestCase):
    def test_base_is_pinned_to_the_locally_approved_digest(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn(
            "FROM python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e",
            dockerfile,
        )

    def test_image_copies_only_worker_and_entrypoint(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        copy_sources = []
        for line in dockerfile.splitlines():
            if line.strip().startswith("COPY "):
                copy_sources.extend(token for token in line.split()[1:-1] if not token.startswith("--"))
        self.assertCountEqual(copy_sources, ["worker.py", "entrypoint.py"])
        self.assertIn("--chmod=0444", dockerfile)

    def test_image_defaults_to_nonroot_and_fixed_entrypoint(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(dockerfile, r"(?m)^USER\s+(?!0(?::0)?$)\S+")
        self.assertIn('ENTRYPOINT ["python3", "/app/entrypoint.py"]', dockerfile)

    def test_entrypoint_uses_only_runtime_mount_directories(self):
        entrypoint = (ROOT / "entrypoint.py").read_text(encoding="utf-8")
        for path in ("/data/input", "/data/work", "/data/output"):
            self.assertIn(path, entrypoint)
        self.assertIn("process(", entrypoint)

    def test_build_context_excludes_lab_data_and_generated_files(self):
        ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        for pattern in ("**", "!Dockerfile", "!.dockerignore", "!worker.py", "!entrypoint.py"):
            self.assertIn(pattern, ignore.splitlines())


if __name__ == "__main__":
    unittest.main()
