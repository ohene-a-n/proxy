import time
from .client import session

def events(config, since=0):
    try:
        with session() as client:
            response = client.get(config['compressor_url'] + '/eval/events', params={'since': since}, timeout=2)
            response.raise_for_status()
            return response.json()
    except Exception:
        return {'latest_id': 0, 'events': []}

def find_event(config, cursor, digest):
    deadline = time.monotonic() + config.get('telemetry_wait_seconds', 2)
    while True:
        matches = [e for e in events(config, cursor).get('events', []) if e.get('request_sha256') == digest]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return {'outcome': 'unobserved', 'reason': 'ambiguous matching telemetry'}
        if time.monotonic() >= deadline:
            return {'outcome': 'unobserved', 'reason': 'no matching compressor event'}
        time.sleep(.2)
