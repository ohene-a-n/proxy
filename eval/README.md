# Proxy evaluation and live demo

Compare identical conversation histories directly and through the real C proxy. Results include answers, destination tokens, summarizer tokens, latency, judge ratings, and configurable cloud cost projections.

## Start

From the repository root, with Ollama installed:

```bash
ollama pull mistral
eval/scripts/setup.sh
eval/scripts/start.sh
```

Open http://127.0.0.1:8501. The launcher starts the compressor and proxy and reuses an existing Ollama server. It deliberately refuses to reuse an existing compressor, since its telemetry and thresholds may differ. Stop any old compressor/proxy before launching. Ctrl-C stops the services started by the script; an existing Ollama server is left running.

### Qwen run from scratch

From the repository root, install both models once. `qwen3-coder` is a large model (about 18 GB on the machine used for development), so download it before the presentation and allow extra time for its first response.

```bash
ollama pull mistral
ollama pull qwen3-coder
eval/scripts/setup.sh
eval/scripts/start.sh
```

Keep that terminal open, then visit http://127.0.0.1:8501. In the sidebar, enter `qwen3-coder` as **Destination model** and keep `mistral` as the judge. For a batch run, use a second terminal:

```bash
eval/scripts/run_qwen.sh --limit 1    # quick check
eval/scripts/run_qwen.sh              # all 14 cases
```

The Qwen profile is [config.qwen.json](config.qwen.json). It sends the direct and proxy requests to Qwen while Mistral summarizes and judges. To use Qwen **as a judge** instead, leave the destination set to `mistral` in the UI and enter `qwen3-coder` under **Judge models**. You can enter up to three installed model names separated by commas. The default launch script does not change models; the UI setting or Qwen suite script chooses them.

Setup installs evaluation dependencies into `eval/.venv`, builds the proxy, and creates a local CA only if neither CA file exists. It does not install that CA into your system trust store. Python 3.14 is preferred; set `PYTHON` when running setup to choose another supported Python.

## Run the complete suite

With the launcher running, open another terminal:

```bash
eval/scripts/run_suite.sh
# Faster generation-only run:
eval/scripts/run_suite.sh --no-judges
# One case for a quick smoke test:
eval/scripts/run_suite.sh --limit 1
```

This executes all case files in `eval/cases/`. Configuration is in `eval/config.example.json`; model choices and prices are editable there. Judges add model calls and can make a full run take several minutes. Select up to three installed models for multiple ratings; using the destination model as a judge can bias the results.

```bash
eval/scripts/report.sh
```

Reports read saved results, so they do not make model calls. Local artifacts and logs live under `eval/results/` and are ignored by Git.

## Demo sequence

1. Pick a long conversation template in the page and run the comparison.
2. Show the two answers, destination input tokens, extra summarizer tokens, and total latency.
3. Inspect the individual judge scores and explanations, then the average.
4. Repeat the same conversation to demonstrate summary caching; compare its recorded cache state and duration.
5. Pick a short conversation to show the unchanged control.
6. Open saved results and charts to discuss savings versus answer quality across the full suite.

The launcher uses a low demonstration threshold of 200 estimated tokens and keeps two recent messages. These differ from the compressor's production defaults; both are configurable through `N_TOKEN_THRESHOLD` and `K_TURNS_TO_KEEP` before starting. Long local summaries receive a 120-second summarizer timeout and a 130-second proxy timeout.

## Interpreting results

Destination counts come from API usage. Summarizer counts come from Ollama telemetry. A cached summary incurs zero new summarizer tokens. Ratings are model judgments, not a correctness guarantee; review the explanations and expected facts.

Local Ollama makes no API charge. Configured cloud prices applied to local tokens are projections, with tokenizer/model differences affecting their accuracy. Actual cloud runs estimate charges from provider usage and configured prices, not billing statements. Judge overhead is listed separately from operating savings. Missing usage or telemetry is unavailable rather than zero.

The initial adapter targets non-streaming chat completions. Tests with stored tool history do not execute tools. Plain one-message prompts may never trigger compression. Suite runs are sequential, and only one evaluator should run against the compressor at a time for unambiguous event matching.

See [architecture.md](architecture.md) for the diagram and tradeoffs and [implementation.md](implementation.md) for the build milestones.

For a terminal-only session, use `eval/scripts/start.sh --services-only`. Run `eval/.venv/bin/python -m unittest discover -s eval/tests -v` for offline validation.

To retry failed judge responses without repeating destination calls:

```bash
eval/.venv/bin/python eval/cli.py rejudge
```

Previous failed judgments remain in the saved record and their measured tokens remain part of evaluation overhead.

## Optional cloud destination

Copy `config.example.json` to a local configuration, change `destination_url` and `model`, set `api_key_env` to the name of an environment variable containing your API key, and set `ca_cert` to the absolute path of `proxy/proxyCrts/proxy_ca.crt`. Use `pricing.mode: "cloud"` with dated provider input/output rates. Start the launcher with `LLM_HOSTS` including that API hostname. Pass `--config your-config.json` to the suite script, or set `EVAL_CONFIG` before starting the page. Begin with `--limit 1`. The proxy verifies the remote certificate and leaves sensitive traffic logging disabled by default. No cloud calls are made by the default configuration.

The default $1 input / $4 output per million rates are illustrative cloud prices, not a quote. Change them for your presentation scenario. `requirements.lock.txt` records the dependency versions used for validation.

Setup prerequisites: Python (3.14 recommended), a C compiler and make, OpenSSL development headers/libraries, and Ollama must already be installed. The setup script checks commands, installs Python dependencies, builds the proxy, and generates the CA using the documented CA constraints and key-usage extensions. It preserves an existing CA pair and rejects an incomplete pair. Download models explicitly with `ollama pull MODEL`; model downloads and system trust installation are not automated. Local HTTP evaluation does not require installing the CA into system trust.

Comparison charts now show one horizontal row per run, with labeled blue (direct) and orange (proxy) dots joined by a line. Use the measurement selector to compare tokens, quality, time, or cost on a shared axis. Exported report charts use the same presentation.
