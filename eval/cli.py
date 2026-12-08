#!/usr/bin/env python3
import argparse
from eval_app.cases import load_config, load_cases
from eval_app.runner import run_case
from eval_app.storage import save_run, list_runs
from eval_app.report import export_report
from eval_app.preflight import check

def main():
    parser = argparse.ArgumentParser(description='Compare direct and proxied LLM conversations')
    parser.add_argument('command', choices=['run','report','rejudge'])
    parser.add_argument('--config', default='eval/config.example.json')
    parser.add_argument('--cases', default='eval/cases')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--no-judges', action='store_true')
    parser.add_argument('--output', default='eval/results/report')
    args = parser.parse_args()
    config = load_config(args.config)
    failures = 0
    if args.no_judges:
        config['judges'] = []
    if args.command == 'run':
        try:
            for warning in check(config):
                print('Warning:', warning, flush=True)
        except RuntimeError as error:
            parser.exit(1, str(error)+'\n')
        if args.repeats < 1 or (args.limit is not None and args.limit < 1):
            parser.error('repeats and limit must be positive')
        cases = load_cases(args.cases)
        if args.limit:
            cases = cases[:args.limit]
        for index, case in enumerate(cases * args.repeats):
            print(f'[{index+1}/{len(cases)*args.repeats}] {case["id"]}', flush=True)
            result = run_case(case, config, index)
            save_run(result, config['db_path'])
            failures += any(a['status'] != 'ok' for a in result['attempts'].values())
            print(result['telemetry'].get('outcome'), result['metrics'], flush=True)
    if args.command == 'rejudge':
        from eval_app.judges import judge
        from eval_app.metrics import calculate
        for result in list_runs(config['db_path']):
            failed = [j for j in result['judges'] if j.get('status') != 'ok']
            if not failed:
                continue
            result.setdefault('previous_judge_attempts', []).extend(failed)
            result['judges'] = [j for j in result['judges'] if j.get('status') == 'ok']
            result['judges'].extend(judge(result['case'], result['attempts'], result['config'], j['model']) for j in failed)
            result['metrics'] = calculate(result['attempts'], result['telemetry'], result['judges'], result['config'].get('pricing', {}))
            old_tokens = [j.get('usage', {}).get(k) for j in result['previous_judge_attempts'] for k in ('input_tokens', 'output_tokens')]
            if result['metrics']['judge_total_tokens'] is not None and all(v is not None for v in old_tokens):
                result['metrics']['judge_total_tokens'] += sum(old_tokens)
            else:
                result['metrics']['judge_total_tokens'] = None
            save_run(result, config['db_path'])
            failures += any(j.get('status') != 'ok' for j in result['judges'])
            print('Rejudged', result['case']['id'], flush=True)
    print(export_report(list_runs(config['db_path']), args.output))
    return 1 if failures else 0

if __name__ == '__main__':
    raise SystemExit(main())
