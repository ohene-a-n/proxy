import json
from pathlib import Path

DEFAULTS = dict(destination_url='http://localhost:11434/v1/chat/completions', model='mistral', proxy_url='http://127.0.0.1:9080', compressor_url='http://127.0.0.1:8090', ollama_url='http://localhost:11434', timeout=300, max_tokens=512, temperature=0, judges=[], pricing={}, db_path='eval/results/runs.sqlite3')

def load_config(path=None):
    config = dict(DEFAULTS)
    if path:
        config.update(json.loads(Path(path).read_text()))
    if any(k in config for k in ('api_key', 'token', 'authorization')):
        raise ValueError('Use api_key_env to name an environment variable; do not place secrets in config')
    for key in ('input_per_million', 'output_per_million', 'summarizer_per_second'):
        rate = config.get('pricing', {}).get(key)
        if rate is not None and (not isinstance(rate, (int, float)) or rate < 0):
            raise ValueError('Price rates must be nonnegative numbers')
    if len(config['judges']) > 3:
        raise ValueError('Configure at most three judges')
    return config

def validate_case(case):
    if not isinstance(case, dict) or not case.get('id'):
        raise ValueError('Each case needs an id')
    messages = case.get('messages', case.get('history', []))
    if not isinstance(messages, list) or any(not isinstance(m, dict) or 'role' not in m or 'content' not in m for m in messages):
        raise ValueError('Case messages must contain role and content')
    if not messages and not case.get('question', case.get('final_question')):
        raise ValueError('Case needs messages or a final question')
    return case

def load_cases(path):
    path = Path(path)
    files = sorted(path.glob('*.json')) if path.is_dir() else [path]
    cases = []
    for file in files:
        data = json.loads(file.read_text())
        cases.extend(data if isinstance(data, list) else data.get('cases', [data]))
    for case in cases:
        validate_case(case)
    if len({c['id'] for c in cases}) != len(cases):
        raise ValueError('Case IDs must be unique')
    return cases

def request_body(case, config):
    messages = list(case.get('messages', case.get('history', [])))
    question = case.get('question', case.get('final_question'))
    if question:
        messages.append({'role': 'user', 'content': question})
    return json.dumps(dict(model=config['model'], messages=messages, stream=False, temperature=config['temperature'], max_tokens=config['max_tokens']), ensure_ascii=False, separators=(',', ':')).encode()
