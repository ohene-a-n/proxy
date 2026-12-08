# Evaluation architecture

This document is the proposed design for implementing [plan.md](plan.md). It describes the boundaries and data flow; no service behavior changes merely by adding these documents.

## System diagram

```mermaid
flowchart LR
    C[Case files or manual input] --> E[Evaluation service]
    UI[Local Streamlit page] --> E
    E -->|direct request| D[Destination chat completions API]
    E -->|same JSON through explicit HTTP proxy| P[C proxy :9080]
    P -->|POST /compress| S[Python compressor :8090]
    S -->|/api/generate| O[Local Ollama summarizer]
    S -->|200 replacement or 204 unchanged| P
    P -->|forward request| D
    S -->|local metrics event| E
    D -->|answers and usage| E
    E -->|blind answers and rubric| J[1 to 3 local judge models]
    J -->|scores and usage| E
    E --> DB[(SQLite run history)]
    DB --> R[Report and charts]
    DB --> UI
```

The destination is initially Ollama's OpenAI-compatible `/v1/chat/completions` endpoint on `localhost:11434`, matching `tests/try_local.py`. The proxied path uses the existing `LLM_HOSTS=localhost` setting. A configured cloud destination can use the same chat-completions request shape, but is opt-in. Anthropic Messages and OpenAI Responses are outside the first evaluation adapter because their request/usage shapes differ and the current compressor does not handle Responses `input`.

## Components and boundaries

| Component | Responsibility | Boundary |
|---|---|---|
| Case loader | Validate readable JSON cases: ID, history, final question, expected facts, tags | No network or scoring logic |
| Paired runner | Build one request body, send it directly and through the explicit proxy, collect answers/usage/timing | Does not call `/analyze` or reproduce compression |
| Compressor telemetry | Record compression outcome, summary cache hit, Ollama `prompt_eval_count`/`eval_count`, and duration | Local metrics only; existing `/compress` 200/204 contract stays intact |
| Judge adapter | Ask configured Ollama models to score anonymized answers using one rubric | Does not see route labels or cost |
| Metrics and pricing | Calculate deltas from recorded usage and configured price snapshot | Never substitute the compressor's estimate for destination usage |
| Storage and report | Save raw records in SQLite; render tables and charts from saved records | The UI and batch command use the same records |
| Local UI | Accept a conversation and final question, start a paired run, display results | No separate evaluation algorithm in the page |

### Request flow and attribution

1. Serialize the request body **once** and send identical bytes on both routes, with `stream=false` and the same model and generation settings. The direct call must explicitly bypass environment proxies; the proxied call must explicitly use `127.0.0.1:9080`, even for `localhost` destinations.
2. Run the two routes sequentially in the first version to keep local resource contention and telemetry matching simple. Alternate which route goes first across cases. Time each request with a monotonic clock from send through complete response.
3. Before a proxied call, read the compressor's latest telemetry event ID. The compressor records a bounded, thread-safe event for every `/compress` request: event ID, SHA-256 of the exact input body bytes, outcome, cache status, summary input/output tokens, and summary duration. After the call, retrieve newer events and match the body hash. Store no conversation text in the telemetry endpoint.
4. An event marked `compressed` records that the compressor prepared a replacement; it does not independently prove the proxy adopted it in a timeout race; `unchanged` records the reason; `error` records fail-open processing. If no matching event appears, mark compression status `unobserved` rather than claiming success. The evaluator should not call `/analyze` to find out: that endpoint can itself summarize and warm the cache, changing the measurement.
5. Parse the destination's `usage.prompt_tokens` and `usage.completion_tokens` on both routes. Save the raw response and usage fields. If a destination omits usage, mark those measurements unavailable and continue storing the answer.
6. Score both answers after generation. Swap their displayed labels in the judge prompt according to a saved random assignment, ask for structured scores plus a brief reason, and map the scores back afterward. A failed or malformed judge response remains visible; it does not silently become a zero.

The telemetry endpoint is a small addition to the Python compressor, enabled for local evaluation. It does not need a change to the C proxy: matching uses the exact request body hash and sequential v1 runs. Concurrent identical requests would be ambiguous, so concurrency is deferred. An event is stored when processing ends; if the proxy times out while Ollama is still working, the evaluator waits only a bounded interval, then records `unobserved` or `late` as appropriate.

## Data and calculations

One run contains a timestamp, case/input snapshot, destination and summarizer model names, settings, route order, pricing snapshot, two destination attempts, one compressor event if observed, and zero to three judge results per answer. Attempts include status/error, answer, reported tokens, and end-to-end seconds. Store the configured price values with the run so a later price edit does not rewrite historical estimates.

```text
destination_cost = input_tokens * input_price_per_million / 1,000,000
                 + output_tokens * output_price_per_million / 1,000,000
proxy_operating_cost = proxied_destination_cost + summarizer_cost
net_savings = direct_destination_cost - proxy_operating_cost
input_token_reduction = direct_prompt_tokens - proxied_prompt_tokens
proxy_total_model_tokens = proxied_destination_tokens + summarizer_input_tokens
                         + summarizer_output_tokens
latency_change = proxied_end_to_end_seconds - direct_end_to_end_seconds
```

For the local summarizer, `summarizer_cost` is zero **billed API dollars** unless a configured compute rate is supplied. If configured, compute cost is `summary_duration_seconds × compute_price_per_second`; alternatively, a priced summarizer uses its input/output token rates. Do not add both methods. A cache hit uses zero new summarizer tokens and compute duration. If a cloud price is applied to a local destination, label the result **projected cloud cost**, not an amount charged. If a configured cloud destination actually ran, label it **estimated cloud charge from reported usage and configured prices**; provider bills may differ. Judge model tokens/cost are recorded as evaluation overhead, not added to either operating path. Never calculate a dollar delta when required usage or price data is missing.

Cold and warm cache runs are separate observations. Record the cache status rather than averaging them together without a label. A short unchanged case is a control: its prompt-token delta should be approximately zero and its proxy latency overhead still appears.

## Results and graphs

The report and UI both read SQLite. Show per-case paired answers, missing-data markers, individual judge scores, mean score, judge disagreement, destination input/output tokens, summarizer tokens, cost breakdown, and end-to-end time. Aggregate charts cover token reduction by history length, estimated cost by route, quality score by route, and latency by route. A scatter plot of quality change versus net token or cost savings shows the tradeoff. Distinguish `compressed`, `unchanged`, `error`, and `unobserved` outcomes in tables and charts.

The manual page accepts a JSON conversation plus final question rather than a lone prompt. It can show a prompt-only input by wrapping it as one user message, with an explicit note that such a short request may not trigger compression. One button invokes the same runner and judge code as the batch command. Streamlit keeps the page and charts in Python, reducing custom front-end code; the tradeoff is another local process and dependency.

## Cloud mode and safety boundary

Cloud mode is optional and requires an explicit destination URL, model, API key from the environment, and an input/output price snapshot. Keep keys out of case files, SQLite, logs, and page output. It uses the same two-route comparison so cloud spend remains limited by an explicit case count and configured generation limit.

Before enabling real cloud requests through this proxy, verify the upstream TLS certificate and prevent proxy body logging of potentially sensitive prompts. The current C TLS client setup does not explicitly enable peer verification, and `relay_http` logs bodies. Local runs and projected cloud prices can be implemented without crossing that boundary. This is a deliberate gate, not an extra provider framework.

## Main tradeoffs

| Choice | Why | Cost / limit |
|---|---|---|
| Real proxy path instead of directly calling `/compress` | Measures actual client-visible behavior and latency | Requires three local services and careful proxy routing |
| Ollama destination first, cloud destination opt-in | Reproducible runs without API keys or charges | Local token savings have no actual cloud bill; price scenarios are projections |
| One chat-completions adapter | Matches the existing local test and keeps the interface small | Other API formats need later adapters and separate validation |
| Local compressor event stream matched by body hash | Adds summarizer metrics without changing the proxy's response contract | Sequential first version; bounded event retention |
| SQLite and Streamlit | Simple persistence and a shared Python UI/report workflow | Single-machine scope; no multi-user server design |
| Up to three local judges, raw scores retained | Exposes disagreement instead of hiding it in one average | More runtime; judge scores remain subjective |
