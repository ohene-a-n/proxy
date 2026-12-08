import csv
import json
from pathlib import Path

def rows(runs):
    return [dict(run_id=r['id'], case=r['case']['id'], category=r['case'].get('category', ''), outcome=r['telemetry'].get('outcome'), **r['metrics'], direct_input_tokens=r['attempts']['direct'].get('input_tokens'), proxy_input_tokens=r['attempts']['proxy'].get('input_tokens'), direct_seconds=r['attempts']['direct']['duration_seconds'], proxy_seconds=r['attempts']['proxy']['duration_seconds']) for r in runs]

def export_report(runs, output_dir):
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    records = rows(runs)
    (out/'runs.json').write_text(json.dumps(runs, indent=2))
    if records:
        with (out/'metrics.csv').open('w', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    for name, left, right, ylabel in [('tokens', 'direct_input_tokens', 'proxy_input_tokens', 'Destination input tokens'), ('cost', 'direct_cost', 'proxy_cost', 'Configured cost estimate'), ('latency', 'direct_seconds', 'proxy_seconds', 'Seconds'), ('ratings', 'direct_rating', 'proxy_rating', 'Mean judge score (1–5)')]:
        from .charts import paired_figure
        fig = paired_figure(records, left, right, ylabel, 'Cost' if name == 'cost' else ylabel)
        fig.savefig(out/(name+'.png'), dpi=140)
        plt.close(fig)
    fig, ax = plt.subplots(figsize=(8, 5))
    for row in records:
        saved, direct, proxy = row.get('input_token_reduction_percent'), row.get('direct_rating'), row.get('proxy_rating')
        if all(v is not None for v in (saved, direct, proxy)):
            ax.scatter(saved, proxy-direct, color='#0d9488')
            ax.annotate(row['case'].split('_', 1)[0], (saved, proxy-direct), xytext=(4, 4), textcoords='offset points')
    ax.axhline(0, color='gray', linestyle='--')
    ax.set_xlabel('Destination input token reduction (%)')
    ax.set_ylabel('Proxy rating minus direct rating')
    ax.set_title('Quality versus token savings (labels are case numbers)')
    fig.tight_layout()
    fig.savefig(out/'tradeoff.png', dpi=140)
    plt.close(fig)
    lines = ['# Evaluation report', '', f'{len(runs)} paired runs. Missing metrics are omitted from charts, not counted as zero.', '', 'Costs use each run’s configured pricing snapshot; inspect cost_mode in metrics.csv.', '', '| Case | Outcome | Input tokens saved | Net cost savings |', '|---|---|---:|---:|']
    for row in records:
        lines.append(f"| {row['case']} | {row['outcome']} | {row.get('input_token_reduction')} | {row.get('net_savings')} |")
    for name in ('tokens','cost','latency','ratings','tradeoff'):
        lines.extend(['', f'![{name}]({name}.png)'])
    (out/'report.md').write_text('\n'.join(lines)+'\n')
    return str(out/'report.md')
