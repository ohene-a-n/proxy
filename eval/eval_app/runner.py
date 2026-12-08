from datetime import datetime, timezone
import hashlib
import uuid
from .cases import validate_case, request_body
from .client import generate
from .telemetry import events, find_event
from .judges import judge
from .metrics import calculate

def run_case(case, config, index=0):
    validate_case(case)
    body = request_body(case, config)
    order = ['direct', 'proxy'] if index % 2 == 0 else ['proxy', 'direct']
    result = dict(id=str(uuid.uuid4()), created_at=datetime.now(timezone.utc).isoformat(), case=case, config=config, route_order=order, attempts={}, judges=[], telemetry={'outcome': 'unobserved'})
    for route in order:
        cursor = events(config).get('latest_id', 0) if route == 'proxy' else 0
        result['attempts'][route] = generate(body, config, route)
        if route == 'proxy':
            result['telemetry'] = find_event(config, cursor, hashlib.sha256(body).hexdigest())
            event = result['telemetry']
            if event.get('finished_monotonic', 0) > result['attempts'][route]['finished_monotonic']:
                event['compressor_outcome'] = event.get('outcome')
                event['outcome'] = 'late'
    if all(a['status'] == 'ok' for a in result['attempts'].values()):
        result['judges'] = [judge(case, result['attempts'], config, model) for model in config['judges']]
    result['metrics'] = calculate(result['attempts'], result['telemetry'], result['judges'], config.get('pricing', {}))
    return result
