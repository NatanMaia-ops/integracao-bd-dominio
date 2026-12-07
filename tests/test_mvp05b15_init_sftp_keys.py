import base64
import os
import pathlib
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "mvp05b15-init-sftp-keys.sh"
BASH = pathlib.Path(r"C:\Program Files\Git\bin\bash.exe")
CYGPATH = pathlib.Path(r"C:\Program Files\Git\usr\bin\cygpath.exe")
HOST_FP = "SHA256:" + ("A" * 43)
CLIENT_FP = "SHA256:" + ("B" * 43)

HARNESS = r'''
source "$1"
root=$2
client=$3
scenario=$4

check_toolchain() { return 0; }
check_mount_mode() { return 0; }
is_link() {
    if [ "$1" = "$client" ] && [ "${MOCK_PUBLIC_SYMLINK:-0}" = 1 ]; then return 0; fi
    [ -L "$1" ]
}
metadata() {
    path=$1
    if [ -L "$path" ]; then type='symbolic link'
    elif [ -d "$path" ]; then type='directory'
    elif [ -f "$path" ]; then type='regular file'
    else return 1
    fi
    mode=755
    case "$path" in
        "$root") mode=${MOCK_ROOT_MODE:-755} ;;
        */hostkeys) mode=${MOCK_HOST_DIR_MODE:-700} ;;
        */authorized_keys) mode=755 ;;
        */ssh_host_ed25519_key) mode=${MOCK_HOST_KEY_MODE:-600} ;;
        */ssh_host_ed25519_key.pub) mode=644 ;;
        */ibd-sftp-lab) mode=644 ;;
    esac
    links=1
    [ "$type" = directory ] && links=2
    printf '%s|0|0|%s|%s\n' "$type" "$mode" "$links"
}
key_fingerprint() {
    case "$1" in
        */ssh_host_ed25519_key.pub) printf '%s' "$TEST_HOST_FP" ;;
        *) printf '%s' "$TEST_CLIENT_FP" ;;
    esac
}
run_host_keygen() {
    printf 'SYNTHETIC TEST PLACEHOLDER - NOT A PRIVATE KEY\n' > "$HOSTKEY"
    if [ "$scenario" = interrupt ]; then return 1; fi
    printf '%s\n' "$TEST_PUBLIC_LINE" > "$HOSTKEY.pub"
}
derive_host_public_key() { /bin/cat "$HOSTKEY.pub"; }

initialize_paths "$root" "$client"
'''


def synthetic_public_key():
    def ssh_string(value: bytes) -> bytes:
        return struct.pack(">I", len(value)) + value

    blob = ssh_string(b"ssh-ed25519") + ssh_string(bytes(32))
    encoded = base64.b64encode(blob).decode("ascii")
    return f"ssh-ed25519 {encoded} synthetic-fixture-only\n"


class InitSftpKeysTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not BASH.is_file() or not CYGPATH.is_file():
            raise unittest.SkipTest("Git Bash/cygpath unavailable for POSIX shell tests")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mvp05b15-keys-synthetic-")
        base = pathlib.Path(self.temp.name)
        self.root = base / "volume"
        self.root.mkdir()
        self.input_dir = base / "input"
        self.input_dir.mkdir()
        self.client = self.input_dir / "ibd-sftp-lab.pub"
        self.public_line = synthetic_public_key()
        self.client.write_text(self.public_line, encoding="ascii", newline="\n")
        self.script_posix = self._cygpath(SCRIPT)
        self.root_posix = self._cygpath(self.root)
        self.client_posix = self._cygpath(self.client)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def _cygpath(path):
        result = subprocess.run(
            [str(CYGPATH), "-u", str(path)], capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    def run_initializer(self, scenario="success", **extra_env):
        env = os.environ.copy()
        env.update(
            TEST_HOST_FP=HOST_FP,
            TEST_CLIENT_FP=CLIENT_FP,
            TEST_PUBLIC_LINE=self.public_line.rstrip("\n"),
            **extra_env,
        )
        return subprocess.run(
            [
                str(BASH), "--noprofile", "--norc", "-c", HARNESS,
                "synthetic-test", self.script_posix, self.root_posix,
                self.client_posix, scenario,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )

    def test_valid_initialization_is_single_pass_and_reports_only_fingerprints(self):
        result = self.run_initializer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS:SFTP_KEYS_INITIALIZED", result.stdout)
        self.assertIn(HOST_FP, result.stdout)
        self.assertNotIn(CLIENT_FP, result.stdout)
        self.assertNotIn("SYNTHETIC TEST PLACEHOLDER", result.stdout + result.stderr)
        self.assertEqual(
            sorted(p.name for p in (self.root / "hostkeys").iterdir()),
            ["ssh_host_ed25519_key", "ssh_host_ed25519_key.pub"],
        )
        self.assertEqual(
            sorted(p.name for p in (self.root / "authorized_keys").iterdir()),
            ["ibd-sftp-lab"],
        )
        self.assertEqual(
            (self.root / "authorized_keys" / "ibd-sftp-lab").read_text(encoding="ascii"),
            self.public_line,
        )

    def test_preexisting_volume_content_is_rejected_without_changes(self):
        sentinel = self.root / "preexisting"
        sentinel.write_text("preserve", encoding="ascii")
        result = self.run_initializer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("volume_not_empty", result.stderr)
        self.assertEqual(sentinel.read_text(encoding="ascii"), "preserve")
        self.assertEqual({p.name for p in self.root.iterdir()}, {"preexisting"})

    def test_unexpected_entry_is_rejected_and_preserved(self):
        unexpected = self.root / "not-a-key-directory"
        unexpected.mkdir()
        (unexpected / "keep.txt").write_text("preserve", encoding="ascii")
        result = self.run_initializer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("volume_not_empty", result.stderr)
        self.assertEqual((unexpected / "keep.txt").read_text(encoding="ascii"), "preserve")

    def test_symlinked_client_public_key_is_rejected_before_volume_writes(self):
        target = self.client.with_name("real-public-key")
        self.client.rename(target)
        try:
            self.client.symlink_to(target.name)
            env_override = {}
        except OSError:
            # Simulate the POSIX lstat result where Windows NTFS cannot create links.
            env_override = {"MOCK_PUBLIC_SYMLINK": "1"}
        result = self.run_initializer(**env_override)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("client_public_key_invalid", result.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_ed25519_public_key_is_rejected_before_volume_writes(self):
        self.client.write_text("ssh-rsa not_base64 synthetic\n", encoding="ascii")
        result = self.run_initializer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("client_public_key_invalid", result.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_unexpected_client_input_entry_is_rejected_before_volume_writes(self):
        (self.input_dir / "extra.txt").write_text("unexpected", encoding="ascii")
        result = self.run_initializer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("client_input_unexpected_entries", result.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrong_volume_permissions_are_rejected_before_volume_writes(self):
        result = self.run_initializer(MOCK_ROOT_MODE="775")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("volume_root_metadata", result.stderr)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrong_host_private_mode_preserves_partial_state_and_stops(self):
        result = self.run_initializer(MOCK_HOST_KEY_MODE="644")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hostkey_private_metadata:PARTIAL_STATE_PRESERVED", result.stderr)
        self.assertTrue((self.root / "hostkeys" / "ssh_host_ed25519_key").is_file())
        self.assertTrue((self.root / "authorized_keys" / "ibd-sftp-lab").is_file())

    def test_interrupted_key_generation_preserves_partial_and_second_attempt_fails_closed(self):
        first = self.run_initializer(scenario="interrupt")
        self.assertNotEqual(first.returncode, 0)
        self.assertIn("host_key_generation:PARTIAL_STATE_PRESERVED", first.stderr)
        partial = self.root / "hostkeys" / "ssh_host_ed25519_key"
        self.assertTrue(partial.is_file())
        content = partial.read_bytes()
        second = self.run_initializer()
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("volume_not_empty", second.stderr)
        self.assertEqual(partial.read_bytes(), content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
