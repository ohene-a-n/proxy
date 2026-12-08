"""Regression: the same result appears simultaneously in live and history tabs."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from streamlit.testing.v1 import AppTest

class UITests(unittest.TestCase):
    def test_same_result_in_two_tabs(self):
        attempt = dict(status='ok', answer='Example', input_tokens=10, output_tokens=3, duration_seconds=1)
        result = dict(id='same-run', created_at='2026-12-08T12:00:00', case=dict(id='example',title='Example'), config={}, attempts=dict(direct=attempt,proxy=attempt), telemetry=dict(outcome='unchanged'), judges=[], metrics={})
        with patch('eval_app.storage.list_runs', return_value=[result]):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'))
            app.session_state['latest_result'] = result
            app.run(timeout=30)
            self.assertEqual(list(app.exception), [])
            app.radio[0].set_value('Quality').run(timeout=30)
            self.assertEqual(list(app.exception), [])
