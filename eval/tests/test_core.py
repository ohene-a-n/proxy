import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval_app.cases import load_config, request_body, validate_case
from eval_app.metrics import calculate, token_cost
from eval_app.judges import validate_scores
from eval_app.storage import save_run, list_runs

class CoreTests(unittest.TestCase):
    def test_request_preserves_tool_history(self):
        case = {'id': 'tools', 'messages': [{'role':'assistant','content':None,'tool_calls':[{'id':'a'}]}, {'role':'tool','content':'42','tool_call_id':'a'}], 'question':'What value?'}
        body = json.loads(request_body(case, load_config()))
        self.assertEqual(body['messages'][0]['tool_calls'][0]['id'], 'a')
        self.assertEqual(body['messages'][-1]['content'], 'What value?')
        self.assertFalse(body['stream'])

    def test_missing_cost_not_zero(self):
        self.assertIsNone(token_cost({'input_tokens':10}, {'input_per_million':1,'output_per_million':2}))
        self.assertEqual(token_cost({'input_tokens':1_000_000,'output_tokens':500_000}, {'input_per_million':1,'output_per_million':2}), 2)

    def test_proxy_overhead(self):
        attempts = {'direct':dict(input_tokens=100,output_tokens=20,duration_seconds=2), 'proxy':dict(input_tokens=30,output_tokens=20,duration_seconds=3)}
        metrics = calculate(attempts, {'outcome':'compressed','duration_seconds':2}, [], {'input_per_million':1,'output_per_million':2,'summarizer_per_second':.1})
        self.assertEqual(metrics['input_token_reduction'],70)
        self.assertEqual(metrics['summarizer_cost'],.2)
        self.assertLess(metrics['net_savings'],0)
        self.assertIsNone(metrics['direct_rating'])

    def test_judge_rejects_bad_scores(self):
        with self.assertRaises(ValueError):
            validate_scores({'A':{'correctness':9}})

    def test_storage_roundtrip(self):
        run = {'id':'one','created_at':'2026','case':{'id':'case'},'answer':'hello'}
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory)/'runs.sqlite3')
            save_run(run,path)
            self.assertEqual(list_runs(path),[run])

if __name__ == '__main__':
    unittest.main()
