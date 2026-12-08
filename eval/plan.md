# Evaluation framework: high-level plan

## Goal

Measure whether the existing proxy reduces LLM request cost without losing important conversation context. Compare the same conversation sent directly to a model and sent through the C proxy and Python compressor. Report answer quality, token usage, estimated cost, and elapsed time for both paths.

This evaluation lives in `eval/`. It should exercise the real proxy and compressor, not reimplement compression. The initial target is the OpenAI-compatible chat completions endpoint exposed by Ollama, as already used in `tests/try_local.py`. This allows the full path to run locally without an API key. Configurable cloud token prices can show projected API cost for local runs; an opt-in cloud run can later report estimated cost from actual provider usage, subject to the cloud-readiness checks in [architecture.md](architecture.md).

## What a run should do

1. Load a small set of scripted conversations. Each case has earlier messages, a final user question, and the facts or instructions the answer should preserve. Include long histories that trigger compression and short histories that should pass through unchanged.
2. Send each case to the same destination model twice: once directly and once through the proxy. Use the same request body and generation settings. Confirm that the proxied request actually reached the proxy and record whether the compressor changed it, skipped it, or failed open.
3. Save both responses and the destination model's reported input and output token counts. Measure end-to-end elapsed time for each path. Record compression time and local summarizer usage separately where available.
4. Have the configured judge models rate the two answers against the same case-specific criteria. Hide which answer came from which path, retain each judge's score and explanation, and show the average and disagreement. Start with one local Ollama judge; allow up to three distinct model families when installed. Judges should be separate from the destination model where practical.
5. Persist each run, calculate comparisons, and show results in a small local interface and generated graphs.

## Measurements and cost accounting

For each direct and proxied answer, capture:

- Destination input tokens, output tokens, and total tokens from the destination API's `usage` data. These are the primary token figures; the compressor's counts are estimates used to decide when to compress.
- Destination cost, calculated from configurable input and output prices per million tokens. Local Ollama has **zero billed API cost** by default, so the interface should also show token savings independently of dollars.
- Compressor/Ollama summarizer input and output tokens, elapsed time, and whether the summary came from cache. These are the proxy path's additional model tokens. Report them even when their billed API cost is zero. If a user supplies a local compute rate or a priced summarizer, include that expense in the proxy path's estimated cost.
- End-to-end latency for each path, plus summarizer latency. A cached and an uncached run should be distinguishable.
- Judge-model tokens and any judge cost as **evaluation overhead**, separate from the operating cost of either answer path. This prevents grading from distorting the proxy savings comparison.

Show the arithmetic explicitly: `direct cost = direct destination cost`; `proxy cost = proxied destination cost + summarizer cost`; `net savings = direct cost - proxy cost`. Do not label local compute as a dollar saving or expense unless a compute rate was configured. Show both absolute and percentage changes, and mark missing usage or pricing as unavailable rather than inventing values.

## Test cases and ratings

Start with about 10–15 cases, kept as readable data files. Cover recall of names and numbers, prior decisions, instructions that must still apply, multi-step reasoning, tool-call/result history, and an ordinary short conversation. Use a few conversation lengths to show when compression starts helping and when it does not.

Use a compact rating rubric: factual correctness against the case's expected facts, preservation of important context, and overall answer usefulness. The judges should score both answers with the same rubric and return structured scores. Keep the raw answers, judge explanations, and individual scores so a high average cannot hide a clear failure or strong judge disagreement. A small manual review of surprising cases should complement the automated ratings.

Where model randomness matters, run a small number of repeats and report the spread. Keep destination model, model version, generation settings, proxy settings, summarizer model, and judge models with each run so results can be reproduced.

## Analysis and interface

Provide a simple command to run the full suite and write results to SQLite. Generate a concise report with totals and per-case comparisons. Include graphs for input tokens and estimated cost by conversation length, answer ratings, latency, and the quality-versus-savings tradeoff. Distinguish compressed, unchanged, cached, and failed-open requests in those views.

Provide a local page where someone can enter or paste a conversation and final prompt, run both paths, and see the two answers side by side. Below them, show destination and summarizer tokens, estimated cost, latency, individual judge ratings, and averages. Reuse the same runner and scoring code as the automated suite so the page and batch report agree. Keep this page separate from the compressor's current `/analyze` tester unless sharing a small part of its UI proves simpler.

## Work sequence

1. **Define the cases and metrics.** Add the initial conversations, rating rubric, run metadata, and a clear policy for missing usage data.
2. **Build and validate the paired runner.** Use the existing local Ollama endpoint, `LLM_HOSTS=localhost`, proxy port `9080`, and compressor port `8090`. Check that the two paths receive equivalent requests and that at least one case really compresses.
3. **Expose minimal compressor telemetry.** Add an optional, local-only way for the evaluator to collect summarizer token counts, duration, cache status, and compression outcome. Keep the existing `POST /compress` response contract unchanged so the C proxy continues to work as it does now.
4. **Add judge scoring and persistence.** Use configurable local Ollama judge models and save raw results plus calculated metrics in SQLite. A missing judge or failed call should be visible and should not discard the run.
5. **Add the report and local page.** Build graphs from stored runs and wire the manual comparison page to the same evaluation code.
6. **Run a small end-to-end study.** Verify counts against upstream `usage`, spot-check ratings by hand, compare cold and cached summaries, and document the startup commands and known limitations.

## Scope for the first version

Use Python for the runner, storage, analysis, and local interface, with a short Bash script only if it makes starting services easier. Favor established libraries for HTTP, data handling, plotting, and the web page. Keep model endpoints and prices configurable; do not depend on a particular free external API staying available. Avoid changing the C proxy except if a concrete measurement gap cannot be solved in the Python compressor or evaluator.

The first version is complete when one command can run the suite through both paths, a saved report shows tokens, cost, time, and ratings for every case, and the local page can compare an entered conversation using the same measurements. Results must clearly separate measured values, projected prices, actual-provider price estimates, and unavailable values. See [architecture.md](architecture.md) and [implementation.md](implementation.md) for the detailed design and sequence.
