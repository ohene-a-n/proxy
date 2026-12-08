from statistics import mean, pstdev

def token_cost(attempt, pricing):
    values = [attempt.get('input_tokens'), attempt.get('output_tokens'), pricing.get('input_per_million'), pricing.get('output_per_million')]
    if any(v is None for v in values):
        return None
    return (values[0] * values[2] + values[1] * values[3]) / 1_000_000

def calculate(attempts, telemetry, judges, pricing):
    d, p = attempts['direct'], attempts['proxy']
    summary_cost = None
    if telemetry.get('outcome') in ('compressed', 'unchanged', 'error', 'late'):
        rate = pricing.get('summarizer_per_second', 0)
        duration = telemetry.get('duration_seconds')
        summary_cost = 0 if rate == 0 or telemetry.get('cache_hit') else (duration * rate if duration is not None else None)
    dc, pc = token_cost(d, pricing), token_cost(p, pricing)
    total = pc + summary_cost if pc is not None and summary_cost is not None else None
    result = dict(direct_cost=dc, proxy_destination_cost=pc, summarizer_cost=summary_cost, proxy_cost=total, net_savings=dc-total if dc is not None and total is not None else None, cost_mode=pricing.get('mode', 'unpriced'), currency=pricing.get('currency', 'USD'))
    di, pi = d.get('input_tokens'), p.get('input_tokens')
    result['input_token_reduction'] = di-pi if di is not None and pi is not None else None
    result['input_token_reduction_percent'] = 100*(di-pi)/di if di and pi is not None else None
    result['latency_change'] = p['duration_seconds']-d['duration_seconds'] if all(a.get('status', 'ok') == 'ok' for a in attempts.values()) else None
    parts = [p.get('input_tokens'), p.get('output_tokens'), telemetry.get('input_tokens', telemetry.get('summary_input_tokens')), telemetry.get('output_tokens', telemetry.get('summary_output_tokens'))]
    result['proxy_total_model_tokens'] = sum(parts) if all(v is not None for v in parts) else None
    judge_parts = [j.get('usage', {}).get(k) for j in judges for k in ('input_tokens','output_tokens')]
    result['judge_total_tokens'] = sum(judge_parts) if judge_parts and all(v is not None for v in judge_parts) else None
    for route in ('direct', 'proxy'):
        scores = [mean(j['scores'][route][k] for k in ('correctness', 'context_retention', 'usefulness')) for j in judges if j.get('status') == 'ok']
        result[route+'_rating'] = mean(scores) if scores else None
        result[route+'_judge_count'] = len(scores)
        result[route+'_rating_spread'] = pstdev(scores) if scores else None
    return result
