"""HTTP contract checks without any model server."""
import hashlib
import importlib.util
import json
from pathlib import Path
import threading
import unittest
import urllib.request
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('compressor_under_test', Path(__file__).resolve().parents[2] / 'compressor/compressor.py')
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


class TelemetryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = c.ThreadingHTTPServer(('127.0.0.1', 0), c.CompressorHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def post(self, body):
        data = json.dumps(body).encode()
        req = urllib.request.Request(self.base + '/compress', data=data,
             headers={'Content-Type': 'application/json', 'X-LLM-Path': '/v1/chat/completions'})
        with urllib.request.urlopen(req) as response:
            return data, response.status, response.read()

    def test_contract_and_cache_usage(self):
        def summarize(text):
            c.metric(summary_input_tokens=200, summary_output_tokens=12, summary_seconds=0.1)
            return 'A short summary.'
        body = {'model': 'test', 'messages': [{'role': 'user', 'content': 'facts ' * 100},
                {'role': 'assistant', 'content': 'acknowledged'}, {'role': 'user', 'content': 'recall?'}]}
        c.summary_cache.clear()
        cursor = c.events_since(0)['latest_id']
        with patch.object(c, 'EVAL_TELEMETRY', True), patch.object(c, 'N_TOKEN_THRESHOLD', 1), patch.object(c, 'K_TURNS_TO_KEEP', 1), patch.object(c, 'call_summarizer', summarize):
            data, status, result = self.post(body)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(result)['model'], 'test')
            self.post(body)
            with urllib.request.urlopen(self.base + '/eval/events?since=' + str(cursor)) as r:
                events = json.load(r)['events']
        self.assertEqual(events[0]['request_sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(events[0]['input_tokens'], 200)
        self.assertEqual(events[0]['outcome'], 'compressed')
        self.assertTrue(events[1]['cache_hit'])
        self.assertEqual(events[1]['input_tokens'], 0)
        self.assertEqual(events[1]['duration_seconds'], 0)

    def test_skip_and_failure_remain_204(self):
        body = {'messages': [{'role': 'user', 'content': 'hello'}]}
        with patch.object(c, 'EVAL_TELEMETRY', True), patch.object(c, 'N_TOKEN_THRESHOLD', 100):
            self.assertEqual(self.post(body)[1:], (204, b''))
        body['messages'] *= 3
        c.summary_cache.clear()
        with patch.object(c, 'EVAL_TELEMETRY', True), patch.object(c, 'N_TOKEN_THRESHOLD', 0), patch.object(c, 'K_TURNS_TO_KEEP', 1), patch.object(c, 'call_summarizer', return_value=None):
            self.assertEqual(self.post(body)[1:], (204, b''))
        self.assertEqual(c.events_since(0)['events'][-1]['reason'], 'summarizer_failed')

if __name__ == '__main__':
    unittest.main()
