# LLM token-saving proxy

Cuts the input tokens of LLM API calls by summarizing old conversation history.

LLM APIs are stateless: every request resends the whole conversation, so input
tokens grow with each turn. A proxy intercepts requests to LLM APIs, a
compressor replaces the older part of the conversation with a short summary,
and the smaller request goes on to the real API.

```
your program ──▶ proxy ──▶ LLM API (OpenAI, Anthropic, ...)
                   │
                   ▼
              compressor ──▶ Ollama (local model that writes the summaries)
```

## Parts

| Part | Folder | Language | Status | Docs |
|---|---|---|---|---|
| **Proxy** | [`proxy/`](proxy/) | C | working | [proxy/README.md](proxy/README.md) |
| **Compressor** (summarizer) | [`compressor/`](compressor/) | Python | working | [compressor/README.md](compressor/README.md) |
| **Evaluation** | [`eval/`](eval/) | Python | implemented | [eval/README.md](eval/README.md) |

The proxy and compressor talk over HTTP on `127.0.0.1:8090`; the contract is
at the top of [`proxy/llm.h`](proxy/llm.h).

## Running everything

One-time setup: build the proxy and make your CA (steps 1–3 of
[proxy/README.md](proxy/README.md)), and install Ollama with a model:

```sh
brew install ollama
ollama pull mistral
```

Then, each in its own terminal, from the repository folder:

```sh
ollama serve                          # 1. model server
python3 compressor/compressor.py      # 2. compressor, on 127.0.0.1:8090
cd proxy && make run                  # 3. proxy, on 127.0.0.1:9080
```

Send requests through the proxy as described in
[proxy/README.md](proxy/README.md#5-send-traffic-through-it).

### Trying it without an API key

Ollama can also play the LLM API: it offers an OpenAI-compatible
`http://localhost:11434/v1/chat/completions`. `tests/try_local.py` sends a
long chat that way through the proxy:

```sh
ollama serve
N_TOKEN_THRESHOLD=200 K_TURNS_TO_KEEP=2 python3 compressor/compressor.py   # low threshold so a short test chat compresses
cd proxy && LLM_HOSTS=localhost make run
python3 tests/try_local.py                               # from the repository folder
```

It prints the model's answer and how many tokens the model received. Stop the
compressor and run it again to see the count without compression.
