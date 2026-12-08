"""Actual C proxy + Python compressor with deterministic, offline model stubs."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('integration_compressor', ROOT / 'compressor/compressor.py')
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


class ModelStub(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/api/generate':
            result = {'response': 'The project budget is 42 dollars.', 'prompt_eval_count': 333, 'eval_count': 9}
        else:
            # Deliberately deterministic usage fixture, not a real tokenizer.
            tokens = len(json.dumps(body['messages']))
            result = {'choices': [{'message': {'content': '42 dollars'}}],
                      'usage': {'prompt_tokens': tokens, 'completion_tokens': 2}}
        payload = json.dumps(result).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@unittest.skipUnless((ROOT / 'proxy/proxy').exists() and shutil.which('openssl'), 'Build C proxy and install OpenSSL first')
class IntegrationTest(unittest.TestCase):
    def test_real_proxy_compress_cache_and_fail_open(self):
        with tempfile.TemporaryDirectory() as directory:
            cert, key = Path(directory) / 'ca.crt', Path(directory) / 'ca.key'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-keyout', str(key), '-out', str(cert), '-subj', '/CN=Integration CA',
                            '-addext', 'basicConstraints=critical,CA:TRUE',
                            '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
                            '-addext', 'subjectKeyIdentifier=hash'], check=True, capture_output=True)
            model = ThreadingHTTPServer(('127.0.0.1', 0), ModelStub)
            compressor = c.ThreadingHTTPServer(('127.0.0.1', 0), c.CompressorHandler)
            threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (model, compressor)]
            for thread in threads:
                thread.start()
            with socket.socket() as port_socket:
                port_socket.bind(('127.0.0.1', 0))
                port = port_socket.getsockname()[1]
            env = dict(os.environ, LLM_HOSTS='127.0.0.1', SUMMARIZER_ADDR='127.0.0.1:%d' % compressor.server_port)
            process = subprocess.Popen([str(ROOT / 'proxy/proxy'), str(port), str(cert), str(key)], env=env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=.1):
                            break
                    except OSError:
                        time.sleep(.02)
                else:
                    self.fail('Proxy failed to start')
                client = requests.Session()
                client.trust_env = False
                body = {'model': 'stub', 'messages': [
                    {'role': 'user', 'content': 'The budget is 42 dollars. ' * 100},
                    {'role': 'assistant', 'content': 'Understood.'},
                    {'role': 'user', 'content': 'What is the budget?'}]}
                data = json.dumps(body).encode()
                url = 'http://127.0.0.1:%d/v1/chat/completions' % model.server_port
                proxy = {'http': 'http://127.0.0.1:%d' % port}
                c.summary_cache.clear()
                with patch.object(c, 'EVAL_TELEMETRY', True), patch.object(c, 'K_TURNS_TO_KEEP', 1), patch.object(c, 'N_TOKEN_THRESHOLD', 10), patch.object(c, 'OLLAMA_URL', 'http://127.0.0.1:%d' % model.server_port):
                    baseline = client.post(url, data=data, timeout=5).json()
                    compressed = client.post(url, data=data, proxies=proxy, timeout=5)
                    self.assertEqual(compressed.headers['X-Proxy'], 'CS112')
                    self.assertLess(compressed.json()['usage']['prompt_tokens'], baseline['usage']['prompt_tokens'])
                    event = c.events_since(0)['events'][-1]
                    self.assertEqual(event['request_sha256'], hashlib.sha256(data).hexdigest())
                    self.assertEqual(event['input_tokens'], 333)
                    self.assertEqual(event['output_tokens'], 9)
                    client.post(url, data=data, proxies=proxy, timeout=5).raise_for_status()
                    self.assertTrue(c.events_since(0)['events'][-1]['cache_hit'])
                    self.assertEqual(c.events_since(0)['events'][-1]['input_tokens'], 0)
                    compressor.shutdown()
                    compressor.server_close()
                    unchanged = client.post(url, data=data, proxies=proxy, timeout=5).json()
                    self.assertEqual(unchanged['usage'], baseline['usage'])
                client.close()
            finally:
                process.terminate()
                process.wait(timeout=5)
                for server in (compressor, model):
                    server.shutdown()
                    server.server_close()
                for thread in threads:
                    thread.join(timeout=2)

if __name__ == '__main__':
    unittest.main()
