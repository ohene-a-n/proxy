# Evaluation implementation plan

This is the step-by-step build plan for [architecture.md](architecture.md). The sequence keeps the first working comparison small, then adds attribution, scoring, and presentation. Each step has a result that can be reviewed independently.

## Proposed layout

```text
eval/
  plan.md                  high-level goal and scope
  architecture.md          system diagram, boundaries, tradeoffs
  implementation.md        this build plan
  README.md                setup and run instructions (to add)
  cases/                   10–15 versioned JSON conversations
  config.example.json      models, endpoints, timeouts, prices; no secrets
  eval_app/                Python package shared by CLI and page
    cases.py               case validation and request construction
    client.py              direct/proxied destination calls and usage parsing
    telemetry.py           compressor event lookup
    runner.py              paired run orchestration
    judges.py              blind scoring and response validation
    metrics.py             cost, token, latency, and score calculations
    storage.py             SQLite schema and queries
    report.py              tables and chart data
  cli.py                   suite and report commands
  app.py                   local Streamlit interface
  tests/                   focused offline tests and one local integration path
  results/                 local SQLite database and exports; git-ignored
```

Names can change during implementation if a smaller layout reads better; the important boundary is one runner used by both CLI and page. Python's `sqlite3`, `json`, and `hashlib` cover storage and data handling. Use a single HTTP client library for requests, Streamlit for the local page, and one plotting library for exportable charts. Pin direct dependencies once implementation begins. A short Bash launcher may check/start services, but Python remains the source of evaluation logic.

## Milestone 1: reproducible paired calls

- Define the JSON case shape and validate role/content, final question, expected facts, and unique case ID. Add a few initial cases: one below threshold, one long factual recall case, and one instruction-retention case. Expand to 10–15 after the path works.
- Build an OpenAI-compatible chat-completions client that sends identical serialized request bytes directly and through an explicit proxy. Use a non-streaming request, bounded output tokens, a configured model, and consistent generation settings. Disable ambient proxy settings for direct calls; never rely on whether a library bypasses `localhost` automatically.
- Record status, answer, raw `usage`, and monotonic elapsed time for each route. Alternate route order across cases. A route failure should be saved as a failure, not replaced by the other answer.
- Add a preflight check for Ollama, the compressor, and the proxy. Use the existing local ports and document `LLM_HOSTS=localhost`. Verify the proxy path with a control request and at least one compressing request.

**Acceptance:** One command compares a short and a long case and captures reported destination usage on both routes. Proxy logs and lower upstream input usage provide an initial check that the long case compressed; exact outcome attribution arrives with Milestone 2. With the compressor stopped, the proxy still returns an answer using the original request.

## Milestone 2: compressor telemetry and accounting

- Add a small, bounded, locked in-memory event buffer to `compressor/compressor.py`. Capture the input body digest, outcome/reason, cache hit, Ollama `prompt_eval_count` and `eval_count`, and summary elapsed time. Emit an event for compression, skip, and error paths. Expose recent events through a local read-only endpoint, with event IDs for cursor-based lookup. Do not include prompt text or API keys in events.
- Keep `POST /compress` returning only the existing 200 replacement body, 204 unchanged, or error response. Do not call `/analyze` during a measured run. The runner reads the event cursor before the proxied call and matches a later event by digest. Use sequential requests initially.
- Implement pricing from configuration snapshots: separate destination input/output rates, optional summarizer rates or local compute rate, and optional judge rates. Store currency, price basis, and whether the destination was local or cloud. Show proxy destination tokens and summarizer tokens as separate lines.
- Define missing-data behavior: a missing `usage` means unknown token/cost deltas; a missing compressor event means unknown compression outcome; a cached summary has zero newly generated summarizer tokens; a timeout is not counted as a successful answer.

**Acceptance:** A cold long case records summarizer input/output tokens and time; its repeat records a cache hit. The proxy's `/compress` contract and `tests/try_local.py` still work. Cost arithmetic is independently checked with small known numbers and missing fields.

## Milestone 3: judges and case suite

- Add the remaining cases across lengths and categories: names/numbers, decisions, instructions, multi-step questions, and tool-call/result history. Keep expected facts specific enough to score. Mark cases that expose currently unsupported or fragile behavior rather than silently dropping them.
- Define one rubric with bounded scores for correctness, context retention, and usefulness. For each judge, present the case and two anonymized answers in randomized order. Require structured output, validate score ranges, and keep the judge's explanation. Make one judge sufficient to run; allow up to three configured, distinct local model families.
- Store judge model, prompt/rubric version, raw output, parsed scores, and any failure. Calculate averages only over successful judgments and display the count and disagreement. Keep scoring calls out of the latency comparison for the destination paths.
- Spot-check a few cases manually, especially large score changes or judge disagreement. Adjust the rubric or case wording before treating aggregate scores as evidence.

**Acceptance:** A full suite run saves both answers and individual judgments for every completed case; judge failure does not erase generation results; route labels are absent from judge input.

## Milestone 4: report and local interface

- Create a SQLite schema with a run table, two route attempts, optional compressor event, and judge results. Save the case/config/pricing snapshot and schema version. Write results under `eval/results/` and add that directory to `.gitignore`.
- Provide a CLI suite command and a report command. The report reads saved runs rather than rerunning models. Export a concise Markdown or HTML summary plus chart images for token reduction, cost breakdown, latency, and ratings by history length/category. Include per-case detail and status markers.
- Build the Streamlit page around the same runner. Provide JSON conversation input, final question, destination model, optional judge selection, and a run button. Show two answers side by side and metrics below. Display estimated versus projected costs distinctly and avoid claiming compression for a one-message prompt.
- Keep the compressor's current `index.html` and `/analyze` dashboard working; the evaluation page is a separate local app.

**Acceptance:** The CLI and page produce the same metrics for the same saved run; charts can be regenerated without Ollama; missing tokens, prices, or judges display as unavailable rather than zero.

## Milestone 5: optional actual cloud run

- First, make the existing proxy's upstream TLS verification explicit and stop logging request/response bodies for evaluated cloud traffic. Verify both changes with focused proxy tests. Trust the proxy CA only in the evaluation client; keep cloud API keys in environment variables.
- Add one configurable OpenAI-compatible cloud destination to the existing client adapter. Do a small, opt-in smoke test with a strict case count and output-token limit. Use provider-reported usage and a manually entered, dated price snapshot to estimate charges. Mark this separately from projected cloud cost for local Ollama runs.
- Do not add provider-specific adapters, live pricing lookups, or automatic cloud execution in the first pass.

**Acceptance:** A user can deliberately run a small cloud comparison with direct and proxied paths, documented TLS setup, visible token counts, and an estimated charge that includes summarizer overhead. Local-only mode remains the default.

## Verification and limits

Use offline tests for case validation, serialization equality, usage parsing, cost math, judge output parsing, and SQLite round-trips. Use one end-to-end local test for direct versus real proxy traffic, including a failed compressor and a cache hit. Reuse `tests/try_local.py` as a compatibility smoke check. Avoid tests that merely duplicate implementation details.

Document that LLM ratings are subjective; low-temperature settings do not guarantee identical answers; token figures come from destination usage and may differ from provider billing; local compute has no automatic dollar value; and the proxy currently buffers streamed responses. Report the number of cases, repeats, failures, judge completions, and cache state with every aggregate so results can be interpreted correctly.
