import unittest

import zip_state


class StateContractTests(unittest.TestCase):
    def test_fresh_state_and_validated_transition(self):
        state = zip_state.decode(zip_state.encode({'version': 1, 'status': 'idle', 'run_id': None}))
        active = zip_state.begin(state, 'a' * 32)
        self.assertEqual(active['status'], 'running')
        self.assertEqual(zip_state.finish(active, 'a' * 32)['status'], 'idle')

    def test_running_state_cannot_start_and_wrong_identity_cannot_finish(self):
        active = zip_state.begin({'version': 1, 'status': 'idle', 'run_id': None}, 'a' * 32)
        with self.assertRaises(ValueError):
            zip_state.begin(active, 'b' * 32)
        with self.assertRaises(ValueError):
            zip_state.finish(active, 'b' * 32)

    def test_corrupt_or_unexpected_state_fails_closed(self):
        for raw in (b'', b'{}', b'{"version":1,"status":"idle","run_id":null,"extra":1}',
                    b'{"version":1,"status":"running","run_id":"not-valid"}',
                    b'{"version":1,"status":"idle","status":"running","run_id":null}',
                    b'{"version":true,"status":"idle","run_id":null}', b'\xff', b'x' * 1025):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                zip_state.decode(raw)

    def test_no_implicit_recovery(self):
        active = zip_state.begin({'version': 1, 'status': 'idle', 'run_id': None}, 'a' * 32)
        with self.assertRaises(ValueError):
            zip_state.finish(active, None)


if __name__ == '__main__':
    unittest.main()
