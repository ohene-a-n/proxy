import os
import time
import requests

def session():
    result = requests.Session()
    result.trust_env = False
    return result

def generate(body, config, route):
    start = time.monotonic()
    result = {'status': 'error', 'answer': '', 'input_tokens': None, 'output_tokens': None, 'raw_usage': {}}
    headers = {'Content-Type': 'application/json'}
    key = os.getenv(config.get('api_key_env', 'LLM_API_KEY'))
    if key:
        headers['Authorization'] = 'Bearer ' + key
    proxies = {'http': config['proxy_url'], 'https': config['proxy_url']} if route == 'proxy' else {}
    try:
        with session() as client:
            response = client.post(config['destination_url'], data=body, headers=headers, proxies=proxies, timeout=config['timeout'], verify=config.get('ca_cert', True) if route == 'proxy' else True)
            response.raise_for_status()
            data = response.json()
        if route == 'proxy' and response.headers.get('X-Proxy') != 'CS112':
            raise ValueError('Response lacks X-Proxy: CS112; proxy routing unverified')
        answer = data['choices'][0]['message'].get('content') or ''
        usage = data.get('usage') or {}
        result.update(status='ok', answer=answer, raw_response=data, raw_usage=usage, input_tokens=usage.get('prompt_tokens'), output_tokens=usage.get('completion_tokens'), proxy_header=response.headers.get('X-Proxy'))
    except (requests.RequestException, ValueError, KeyError, IndexError) as error:
        result['error'] = str(error)
    result['finished_monotonic'] = time.monotonic()
    result['duration_seconds'] = result['finished_monotonic'] - start
    return result
