"""Local comparison studio. Run with: streamlit run eval/app.py."""
from __future__ import annotations

import copy
import csv
import io
import json
import os
from pathlib import Path

import streamlit as st

from eval_app.cases import load_cases, load_config
from eval_app.runner import run_case
from eval_app.storage import list_runs, save_run

ROOT = Path(__file__).resolve().parent
st.set_page_config(page_title="Context Lab · Proxy Evaluation", page_icon="◈", layout="wide")


def number(value, suffix="", decimals=0):
    if value is None:
        return "Unavailable"
    return f"{value:,.{decimals}f}{suffix}"


def money(value, currency="USD"):
    return "Unavailable" if value is None else f"{currency} {value:.6f}"


def render_result(result, *, location):
    metrics = result.get("metrics", {})
    telemetry = result.get("telemetry") or {}
    currency = metrics.get("currency", "USD")
    st.subheader(result.get("case", {}).get("title", "Comparison"))
    outcome = telemetry.get("outcome", "unobserved")
    cache = " · cached summary" if telemetry.get("cache_hit") else ""
    st.caption(f"Compression: {outcome}{cache} · {result.get('created_at', '')} · {result.get('config', {}).get('model', '')}")
    mode = metrics.get("cost_mode", "local")
    if mode == "projected":
        st.info("Costs are a cloud pricing scenario applied to measured tokens. No cloud charge is implied.")
    elif mode in ("cloud", "estimated"):
        st.info("Costs are estimates from reported usage and the saved price settings; they are not an invoice.")
    else:
        st.caption("Local model calls have no API charge. Configured compute costs, if any, are included below.")
    for col, route, label in zip(st.columns(2), ("direct", "proxy"), ("Direct · full context", "Proxy · compressed when eligible")):
        attempt = result.get("attempts", {}).get(route, {})
        with col:
            with st.container(border=True):
                st.markdown(f"### {label}")
                if attempt.get("status") == "error":
                    st.error(attempt.get("error", "Request failed"))
                else:
                    st.markdown(attempt.get("answer") or "No text returned.")
                st.divider()
                a, b, c = st.columns(3)
                a.metric("Input tokens", number(attempt.get("input_tokens")))
                b.metric("Output tokens", number(attempt.get("output_tokens")))
                c.metric("Elapsed", number(attempt.get("duration_seconds"), " s", 2))
                a, b = st.columns(2)
                a.metric("Total operating cost", money(metrics.get(f"{route}_cost"), currency))
                b.metric("Mean quality / 5", number(metrics.get(f"{route}_rating"), decimals=2))
                st.caption(f"Successful judges: {metrics.get(f'{route}_judge_count', 0)} · score standard deviation: {number(metrics.get(f'{route}_rating_spread'), decimals=2)}")
    a, b, c = st.columns(3)
    a.metric("Destination input tokens saved", number(metrics.get("input_token_reduction")), delta=number(metrics.get("input_token_reduction_percent"), "%", 1) if metrics.get("input_token_reduction_percent") is not None else None)
    b.metric("Net operating savings", money(metrics.get("net_savings"), currency))
    c.metric("Extra proxy time", number(metrics.get("latency_change"), " s", 2))
    with st.expander("Summarizer overhead and judge details", expanded=True):
        a, b, c, d = st.columns(4)
        a.metric("Summary input tokens", number(telemetry.get("summary_input_tokens")))
        b.metric("Summary output tokens", number(telemetry.get("summary_output_tokens")))
        c.metric("Summary generation", number(telemetry.get("summary_seconds"), " s", 2))
        d.metric("Summary cost", money(metrics.get("summarizer_cost"), currency))
        st.caption(f"Total proxy model tokens (destination + summary): {number(metrics.get('proxy_total_model_tokens'))} · Judge tokens: {number(metrics.get('judge_total_tokens'))}")
        st.caption("Summary cost is included in proxy operating cost. Judge work is evaluation overhead and is excluded from operating savings.")
        judges = result.get("judges", [])
        if not judges:
            st.info("No judge results yet. Configure a local judge model in the sidebar to receive ratings.")
        for judge in judges:
            st.markdown(f"**{judge.get('model', 'Judge')}**")
            if judge.get("status") != "ok":
                st.warning(judge.get("error", "Judge output could not be scored."))
                continue
            for route in ("direct", "proxy"):
                score = judge.get("scores", {}).get(route, {})
                st.write(f"{route.title()}: correctness {score.get('correctness', '—')}/5 · context {score.get('context_retention', '—')}/5 · usefulness {score.get('usefulness', '—')}/5")
                st.caption(score.get("reason", ""))
    with st.expander("Inspect saved measurements"):
        st.json(result)
    st.download_button("Download this run", json.dumps(result, indent=2), file_name=f"{result.get('id', 'comparison')}.json", mime="application/json", key=f"download-{location}-{result.get('id', 'comparison')}")


def run_and_save(case, config, index=0):
    result = run_case(case, config, index=index)
    save_run(result, config["db_path"])
    return result


def history_view(config):
    runs = list_runs(config["db_path"])
    if not runs:
        st.info("Saved comparisons will appear here after your first run.")
        return
    st.caption(f"{len(runs)} saved comparisons. Graphs show measured results, including unsuccessful compression attempts.")
    rows = []
    for run in runs:
        m = run.get("metrics", {})
        rows.append({"Case": run.get("case", {}).get("title", run.get("id")), "Time": run.get("created_at"), "Model": run.get("config", {}).get("model"), "Outcome": (run.get("telemetry") or {}).get("outcome", "unobserved"), "Input tokens saved": m.get("input_token_reduction"), "Savings %": m.get("input_token_reduction_percent"), "Direct score": m.get("direct_rating"), "Proxy score": m.get("proxy_rating"), "Extra seconds": m.get("latency_change"), "Net cost savings": m.get("net_savings")})
    st.dataframe(rows, width="stretch", hide_index=True)
    from eval_app.charts import paired_figure
    import matplotlib.pyplot as plt
    metric = st.radio("Compare a measurement", ["Input tokens", "Quality", "Time", "Cost"], horizontal=True)
    fields = {"Input tokens": ("direct_input_tokens", "proxy_input_tokens", "Tokens · lower uses less context"), "Quality": ("direct_rating", "proxy_rating", "Rating / 5 · higher is better"), "Time": ("direct_seconds", "proxy_seconds", "Seconds · lower is faster"), "Cost": ("direct_cost", "proxy_cost", "Cost")}
    from eval_app.report import rows as report_rows
    plot_rows = report_rows(runs)
    for row, run in zip(plot_rows, runs):
        row["label"] = run["case"].get("title", run["case"]["id"]) + " · " + run["created_at"][11:19]
    left, right, unit = fields[metric]
    st.caption("Each line joins the direct and proxy values for one run. Blue = direct; orange = proxy. Values are labeled; missing measurements stay visible. Cost uses each run's saved pricing scenario.")
    figure = paired_figure(plot_rows, left, right, metric + " — direct versus proxy", unit)
    st.pyplot(figure)
    plt.close(figure)
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    st.download_button("Download comparison table", output.getvalue(), "comparisons.csv", "text/csv")
    selected = st.selectbox("Inspect a saved comparison", range(len(runs)), format_func=lambda i: f"{runs[i].get('created_at', '')} · {runs[i].get('case', {}).get('title', runs[i].get('id'))}")
    render_result(runs[selected], location="history")


def main():
    st.title("Context Lab")
    st.markdown("Compare the cost of remembering everything with the cost of summarizing.")
    st.caption("The same conversation. The same destination model. Two real request paths.")
    config_path = os.getenv("EVAL_CONFIG", str(ROOT / "config.example.json"))
    try:
        config = load_config(config_path)
        cases = load_cases(ROOT / "cases")
    except (OSError, ValueError) as exc:
        st.error(f"Could not load evaluation configuration: {exc}")
        st.stop()
    config = copy.deepcopy(config)
    with st.sidebar:
        st.header("Run settings")
        config["model"] = st.text_input("Destination model", config["model"])
        judges = st.text_input("Judge models (comma-separated)", ", ".join(config.get("judges", [])), help="Use up to three installed Ollama models. Leave blank to compare tokens and time only.")
        config["judges"] = [item.strip() for item in judges.split(",") if item.strip()][:3]
        config["max_tokens"] = st.number_input("Maximum answer tokens", min_value=32, max_value=8192, value=int(config.get("max_tokens", 256)), step=32)
        st.caption("Judges run after the answers and do not count toward answer latency.")
        with st.expander("Pricing and endpoints"):
            pricing = config.setdefault("pricing", {})
            modes = ["local", "projected"] if "localhost" in config["destination_url"] or "127.0.0.1" in config["destination_url"] else ["cloud", "projected"]
            current = pricing.get("mode", "local")
            pricing["mode"] = st.selectbox("Cost basis", modes, index=modes.index(current) if current in modes else 0)
            pricing["input_per_million"] = st.number_input("Input price / million tokens", min_value=0.0, value=float(pricing.get("input_per_million") or 0), format="%.4f")
            pricing["output_per_million"] = st.number_input("Output price / million tokens", min_value=0.0, value=float(pricing.get("output_per_million") or 0), format="%.4f")
            pricing["summarizer_per_second"] = st.number_input("Summarizer compute price / second", min_value=0.0, value=float(pricing.get("summarizer_per_second") or 0), format="%.6f")
            if pricing["mode"] == "local":
                pricing["input_per_million"] = pricing["output_per_million"] = 0.0
            st.caption(f"Destination: {config['destination_url']}\n\nProxy: {config['proxy_url']}")
        st.divider()
        st.caption("Run history stays in your local SQLite database. A short prompt may not trigger compression.")
    compare, suite, history = st.tabs(["Live comparison", "Run the suite", "Results & graphs"])
    with compare:
        choice = st.selectbox("Start from a conversation", ["Custom prompt"] + [c.get("title", c["id"]) for c in cases], index=2 if len(cases)>1 else 0)
        selected = next((c for c in cases if c.get("title", c["id"]) == choice), None)
        source_messages = selected["messages"][:-1] if selected else []
        final_question = selected["messages"][-1]["content"] if selected else ""
        with st.form("comparison"):
            prompt = st.text_area("Your final question", final_question, height=100, key=f"prompt-{choice}")
            with st.expander("Earlier conversation and expected facts"):
                context = st.text_area("History as a JSON messages array", json.dumps(source_messages, indent=2), height=240, key=f"history-{choice}")
                facts = st.text_area("Expected facts (one per line; helps judges)", "\n".join(selected.get("expected_facts", [])) if selected else "", key=f"facts-{choice}")
            submitted = st.form_submit_button("Run both paths →", type="primary", width="stretch")
        if submitted:
            try:
                messages = json.loads(context)
                if not isinstance(messages, list) or not prompt.strip():
                    raise ValueError("Enter a question and a JSON array for the earlier messages.")
                case = {"id": "manual", "title": choice if selected else "Manual comparison", "category": "manual", "messages": messages + [{"role": "user", "content": prompt}], "expected_facts": [line.strip() for line in facts.splitlines() if line.strip()]}
                with st.status("Running both paths, then collecting judge ratings…", expanded=True) as status:
                    st.write("This can take a few minutes with local models. Every result is saved.")
                    st.session_state["latest_result"] = run_and_save(case, config)
                    status.update(label="Comparison saved", state="complete", expanded=False)
            except Exception as exc:
                st.error(f"Comparison could not finish: {exc}")
        if "latest_result" in st.session_state:
            render_result(st.session_state["latest_result"], location="live")
    with suite:
        st.subheader(f"{len(cases)} conversations. One repeatable benchmark.")
        st.write("Coverage includes recall, arithmetic, corrected decisions, constraints, tool history, and a short unchanged control.")
        st.dataframe([{"Case": c.get("title", c["id"]), "Category": c.get("category"), "Messages": len(c["messages"])} for c in cases], width="stretch", hide_index=True)
        chosen = st.multiselect("Cases to run", [c["id"] for c in cases], default=[c["id"] for c in cases], format_func=lambda cid: next(c.get("title", cid) for c in cases if c["id"] == cid))
        st.caption("The suite runs sequentially to limit local model contention. Repeating a case may reuse a cached summary; that is recorded.")
        if st.button("Run selected cases", type="primary", disabled=not chosen):
            selected_cases = [c for c in cases if c["id"] in chosen]
            progress = st.progress(0)
            for index, case in enumerate(selected_cases):
                try:
                    with st.spinner(f"{index+1}/{len(selected_cases)} · {case.get('title', case['id'])}"):
                        result = run_and_save(case, config, index)
                    st.write(f"✓ {case.get('title', case['id'])} saved")
                except Exception as exc:
                    st.error(f"{case['id']}: {exc}")
                progress.progress((index + 1) / len(selected_cases))
            st.success("Suite finished. Open Results & graphs to inspect saved comparisons.")
    with history:
        history_view(config)


if __name__ == "__main__":
    main()
