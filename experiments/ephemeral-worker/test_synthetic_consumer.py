import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location('consumer', Path(__file__).with_name('synthetic_consumer.py'))
consumer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(consumer)


class ConsumerTests(unittest.TestCase):
    def test_valid_result_is_read_without_modification(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'result.json'
            payload = json.dumps({'version': 1, 'mode': 'synthetic', 'run_id': 'a' * 32,
                                  'count': 4, 'sum': 100, 'source_sha256': 'b' * 64}).encode()
            path.write_bytes(payload)
            self.assertEqual(consumer.read_result(path)['sum'], 100)
            self.assertEqual(path.read_bytes(), payload)

    def test_invalid_contract_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'result.json'
            for payload in ('{', '{}', '{"version":true}'):
                path.write_text(payload, encoding='utf-8')
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    consumer.read_result(path)

    def test_missing_file_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(OSError):
                consumer.read_result(Path(temp) / 'missing.json')


if __name__ == '__main__':
    unittest.main()
