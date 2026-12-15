import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.name == 'posix', 'POSIX storage checks')
class StateStoreTests(unittest.TestCase):
    def test_missing_state_refuses_implicit_initialization(self):
        import zip_state_store
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(zip_state_store.StateError):
                with zip_state_store.Store(Path(tmp)) as store:
                    store.read()

    def test_pending_intent_survives_reopen_and_refuses_new_run(self):
        import zip_state_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_state_store.initialize_synthetic(root)
            with zip_state_store.Store(root) as store:
                store.start('a' * 32)
            with zip_state_store.Store(root) as store:
                self.assertEqual(store.read()['status'], 'running')
                with self.assertRaises(zip_state_store.StateError):
                    store.start('b' * 32)

    def test_finish_requires_matching_run(self):
        import zip_state_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_state_store.initialize_synthetic(root)
            with zip_state_store.Store(root) as store:
                store.start('a' * 32)
                with self.assertRaises(zip_state_store.StateError):
                    store.finish('b' * 32)
                self.assertEqual(store.read()['status'], 'running')
                store.finish('a' * 32)
                self.assertEqual(store.read()['status'], 'idle')

    def test_state_symlink_is_rejected(self):
        import zip_state_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_state_store.initialize_synthetic(root)
            (root / 'state.json').unlink()
            (root / 'state.json').symlink_to(root / 'target')
            with self.assertRaises(zip_state_store.StateError):
                with zip_state_store.Store(root) as store:
                    store.read()

    @unittest.expectedFailure
    def test_directory_fsync_failure_does_not_expose_idle(self):
        """Known open issue: replace can expose idle before directory fsync fails."""
        import zip_state_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_state_store.initialize_synthetic(root)
            with zip_state_store.Store(root) as store:
                store.start('a' * 32)
                original_fsync = os.fsync
                def fail_directory(fd):
                    if fd == store.directory:
                        raise OSError('synthetic fsync failure')
                    return original_fsync(fd)
                with patch.object(zip_state_store.os, 'fsync', side_effect=fail_directory):
                    with self.assertRaises(zip_state_store.StateError):
                        store.finish('a' * 32)
                self.assertEqual(store.read()['status'], 'running')

    def test_file_fsync_failure_before_replace_preserves_running(self):
        import zip_state_store
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_state_store.initialize_synthetic(root)
            with zip_state_store.Store(root) as store:
                store.start('a' * 32)
                with patch.object(zip_state_store.os, 'fsync', side_effect=OSError('synthetic')):
                    with self.assertRaises(zip_state_store.StateError):
                        store.finish('a' * 32)
                self.assertEqual(store.read()['status'], 'running')


if __name__ == '__main__':
    unittest.main()
