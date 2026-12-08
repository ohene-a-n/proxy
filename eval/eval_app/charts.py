"""Paired horizontal plots: each row keeps a run's two paths together."""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def paired_figure(records, left, right, title, unit):
    fig, ax = plt.subplots(figsize=(11, max(3, len(records) * .48 + 1.5)))
    labels = []
    for i, row in enumerate(records):
        labels.append(row.get('label', row.get('case', str(i))))
        a, b = row.get(left), row.get(right)
        if a is not None and b is not None:
            ax.plot([a, b], [i, i], color='#cbd5e1', linewidth=3, zorder=1)
        for value, color, offset, name in [(a, '#2563eb', -9, 'Direct'), (b, '#ea580c', 9, 'Proxy')]:
            if value is not None:
                ax.scatter(value, i, color=color, s=65, zorder=2, label=name if i == 0 else None)
                text = f'{value:.5f}' if unit == 'Cost' else f'{value:,.2f}'
                ax.annotate(text, (value, i), xytext=(5, offset), textcoords='offset points', fontsize=8, color=color)
        if a is None or b is None:
            ax.text(0, i, '  Missing measurement', fontsize=8, color='#64748b')
    ax.set_yticks(range(len(records)), labels)
    ax.invert_yaxis()
    ax.set_xlabel(unit)
    ax.set_title(title, loc='left', pad=20)
    ax.grid(axis='x', alpha=.15)
    ax.spines[['top', 'right', 'left']].set_visible(False)
    ax.margins(x=.18)
    from matplotlib.lines import Line2D
    ax.legend(handles=[Line2D([], [], marker='o', linestyle='', color=c, label=n) for n,c in [('Direct','#2563eb'),('Proxy','#ea580c')]], loc='lower right', bbox_to_anchor=(1, 1.01), ncol=2, frameon=False)
    fig.tight_layout()
    return fig
