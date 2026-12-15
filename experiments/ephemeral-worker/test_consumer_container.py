import json
import subprocess
import unittest
from pathlib import Path

from test_output_handoff import COMMON, IMAGE, OutputHandoffTests


class ConsumerContainerTests(OutputHandoffTests):
    def run_consumer(self, uid, filename):
        script = Path(__file__).with_name('synthetic_consumer.py').resolve()
        return subprocess.run(COMMON + [
            '--user', f'{uid}:{uid}',
            '--mount', f'type=bind,source={self.output},target=/data/output,readonly',
            '--mount', f'type=bind,source={script},target=/consumer.py,readonly',
            '--entrypoint', 'python3', IMAGE, '/consumer.py', f'/data/output/{filename}',
        ], capture_output=True, text=True, check=False)

    def test_worker_result_consumed_by_separate_process(self):
        worker = self.run_worker()
        self.assertEqual(worker.returncode, 0, worker.stderr)
        output = next(self.output.glob('*.json'))
        before = self.consume(65532, '/bin/cat', f'/data/output/{output.name}')
        self.assertEqual(before.returncode, 0)
        authorized = self.run_consumer(65532, output.name)
        self.assertEqual(authorized.returncode, 0, authorized.stderr)
        self.assertIn('CONSUMER=PASS', authorized.stdout)
        denied = self.run_consumer(1000, output.name)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('CONSUMER=FAIL', denied.stderr)
        after = self.consume(65532, '/bin/cat', f'/data/output/{output.name}')
        self.assertEqual(after.stdout, before.stdout)
        self.assertEqual(json.loads(after.stdout)['sum'], 100)
        self.assertEqual(self.output_mode(output.name), "0o600")
        self.assertEqual(list(self.work.iterdir()), [])

    def test_invalid_payload_fails_without_change(self):
        path = self.output / 'invalid.json'
        path.write_text('{broken', encoding='utf-8')
        result = self.run_consumer(65532, path.name)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CONSUMER=FAIL', result.stderr)
        self.assertEqual(path.read_text(encoding='utf-8'), '{broken')


if __name__ == '__main__':
    unittest.main()
