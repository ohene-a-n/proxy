# LLM Request Compression Engine

A Python-based compression service that reduces LLM API request sizes by intelligently summarizing conversation history while preserving recent context.

## Features

- ✅ **Token-based compression trigger**: Only compresses when conversation exceeds N tokens
- ✅ **Recency preservation**: Keeps the last K turns verbatim, never loses critical recent context
- ✅ **Smart summarization**: Uses Mistral 7B (via Ollama) to summarize older conversation turns
- ✅ **Tool-call awareness**: Respects tool call/result chains, doesn't split them
- ✅ **Rolling cache**: Avoids re-summarizing the same conversation prefix
- ✅ **Fail-safe**: Returns original request unchanged if summarizer unavailable
- ✅ **Zero dependencies**: Works without tiktoken (falls back to approximation)

## Configuration

Environment variables (read once at startup):

| Variable | Default | Purpose |
|----------|---------|---------|
| `K_TURNS_TO_KEEP` | `5` | Number of recent turns to keep verbatim |
| `N_TOKEN_THRESHOLD` | `2500` | Minimum tokens before compression triggers |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama service URL |
| `SUMMARIZER_MODEL` | `mistral` | Model name in Ollama (e.g., `mistral`, `neural-chat`) |
| `OLLAMA_TIMEOUT` | `25` | Seconds to wait for Ollama. Keep it below the proxy's `SUMMARIZER_TIMEOUT` (default `30`) |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

The older short names `K_TURNS` and `N_TOKENS` still work; if both forms are
set, the long name wins.

## Running

### Prerequisites

1. **Ollama running locally** with Mistral 7B:
   ```bash
   ollama pull mistral
   ollama serve  # or run as background service
   ```

2. **Python 3.6+** (no venv needed, only stdlib + optionally tiktoken/requests)

### Start the Service

```bash
cd /path/to/proxy/compressor
python3 compressor.py
```

The service listens on `http://127.0.0.1:8090` and exposes:
- `POST /compress` - Main compression endpoint, used by the proxy. Returns the
  whole request (shortened) or 204, as described under API Contract
- `POST /analyze` - Same compression, but returns token statistics with the
  result (`status`, `original_tokens`, `compressed_tokens`, `messages`, `body`).
  Used by the dashboard; the proxy never calls it
- `GET /health` - Health check
- `GET /` - Dashboard (`index.html`)

### Docker (Optional)

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY compressor.py .
CMD ["python3", "compressor.py"]
```

```bash
docker run -p 8090:8090 -e OLLAMA_URL=http://host.docker.internal:11434 compressor:latest
```

## API Contract

### Request

The proxy sends requests to `/compress`:

```http
POST /compress HTTP/1.0
Host: 127.0.0.1:8090
Content-Type: application/json
X-LLM-Host: api.openai.com
X-LLM-Path: /v1/chat/completions
Content-Length: 1234

{"model": "gpt-3.5-turbo", "messages": [...]}
```

### Response

**200 OK + body**: Compression succeeded, use this body
```json
{"model": "gpt-3.5-turbo", "messages": [
  {"role": "system", "content": "..."},
  {"role": "system", "content": "[COMPRESSED HISTORY]\n..."},
  {"role": "user", "content": "..."}
]}
```

Every field the client sent (`model`, `max_tokens`, ...) is kept; only the
conversation changes. The proxy forwards this body to the API as-is, so it must
be a valid API request, never a statistics object.

For Anthropic (`X-LLM-Path: /v1/messages`) the summary goes into the top-level
`system` field instead, since that API rejects `system` messages, and the kept
messages always start with a user message.

**204 No Content**: No compression needed (below N tokens or no messages)
- Proxy forwards original request unchanged

**4xx/5xx**: Error (summarizer down, invalid JSON, timeout)
- Proxy forwards original request unchanged (fail-open)

## How It Works

### Step 1: Token Counting

Counts tokens in the full conversation using:
- **tiktoken** (if available) for accurate OpenAI-compatible token counts
- **Fallback**: 4 chars ≈ 1 token (simple approximation)

### Step 2: Trigger Decision

```
if total_tokens <= N_TOKEN_THRESHOLD:
    return 204  # No compression needed
else:
    proceed to compression
```

### Step 3: Boundary Finding

Identifies which messages to summarize:
```
keep_verbatim = last K turns
summarize = everything before last K turns

CONSTRAINT: Never split tool call/result pairs
```

### Step 4: Summarization

```
old_turns → [Mistral 7B] → summary
```

The summarizer prompt asks for:
- Preservation of important facts and decisions
- 1-3 paragraph condensed summary
- Low temperature (0.3) for consistency

### Step 5: Cache Check

Before calling summarizer, checks rolling cache:
```
key = sha256(text_to_summarize)
if key in cache:
    return cached_summary  # Skip network call
else:
    call_summarizer()
    cache[key] = summary
    return summary
```

### Step 6: Reassembly

```
compressed_messages = [
    system_messages,                      # Original system message(s)
    {"role": "system", "content": "[COMPRESSED HISTORY]\n{summary}\n[END COMPRESSED HISTORY]"},  # Summary as system message
    recent_turns[-K:]                     # Last K turns unchanged
]
```

## Example

**Before** (31 messages, ~12,000 tokens):
```
Turn 0: system: You are a helpful assistant.
Turn 1: user: Question 1...
Turn 2: assistant: Answer 1...
...
Turn 29: user: Question 14...
Turn 30: assistant: Answer 14...
```

**After** (7 messages, ~3,500 tokens):
```
Turn 0: system: You are a helpful assistant.
Turn 1: system: [COMPRESSED HISTORY]
        The conversation covered topics about AI and ML...
        [END COMPRESSED HISTORY]
Turn 2: assistant: Answer 12...  ← Recent turns kept verbatim
Turn 3: user: Question 13...
Turn 4: assistant: Answer 13...
Turn 5: user: Question 14...
Turn 6: assistant: Answer 14...
```

**Compression**: 31 → 7 messages, 12,000 → 3,500 tokens (~71% reduction)

## Performance

| Operation | Latency | Notes |
|-----------|---------|-------|
| Token counting | <1ms | Tokenizer or approximation |
| Compression trigger check | <1ms | Simple comparison |
| Boundary finding | <5ms | Linear scan of messages |
| Summarization | 100-500ms | Network call to Ollama (varies by text size) |
| Cache hit | <1ms | Direct dictionary lookup |
| **Total (first time)** | 100-600ms | Depends on summarizer speed |
| **Total (cached)** | 10-20ms | Instant, no network |

## Troubleshooting

### "Ollama unavailable"
```
[compressor] ERROR - Cannot connect to Ollama at http://localhost:11434
```

**Solution**: Ensure Ollama is running
```bash
ollama serve
```

### "Summarization timeout"
```
[compressor] ERROR - Summarizer timeout after 30s
```

**Solution**: Increase `OLLAMA_TIMEOUT`, and raise the proxy's
`SUMMARIZER_TIMEOUT` above it, or the proxy still gives up first:
```bash
OLLAMA_TIMEOUT=60 python3 compressor.py   # compressor
cd ../proxy && SUMMARIZER_TIMEOUT=65 make run   # proxy, in another terminal
```

### "No compression (approximation mode)"
```
[compressor] WARNING - Failed to load tiktoken encoder
```

**Solution**: Install tiktoken for accurate counting (optional)
```bash
pip install tiktoken
```

## Development

### Testing

```bash
# Test health endpoint
curl http://127.0.0.1:8090/health | jq .

# Test compression
curl -X POST http://127.0.0.1:8090/compress \
  -H "Content-Type: application/json" \
  -H "X-LLM-Host: api.openai.com" \
  -H "X-LLM-Path: /v1/chat/completions" \
  -d @test_request.json | jq .
```

### Logging

Enable DEBUG logging to see detailed compression steps:
```bash
LOG_LEVEL=DEBUG python3 compressor.py
```

Output example:
```
[compressor] INFO - Request api.openai.com/v1/chat/completions: 30 turns, 11963 tokens
[compressor] INFO -   -> Summarized 25 turns: 40015 -> 1323 chars
[compressor] INFO -   -> Compressed 11963 -> 3450 tokens (28.9%)
```

## Limitations

1. **Approximate token counting** without tiktoken (falls back to 4 chars per token)
2. **In-memory cache**: Resets on restart (persist to Redis for multi-instance setup)
3. **Single-threaded HTTP server**: For high traffic, use nginx reverse proxy + multiple processes

## Production Deployment

### Multi-instance Setup

```bash
# Start 4 instances on different ports
for port in 8090 8091 8092 8093; do
  OLLAMA_URL=http://localhost:11434 python3 compressor.py &
done

# Use nginx to load-balance
upstream compressor {
    server 127.0.0.1:8090;
    server 127.0.0.1:8091;
    server 127.0.0.1:8092;
    server 127.0.0.1:8093;
}
```

### Persistent Cache

For multi-instance caching, replace in-memory dict with Redis:

```python
import redis
cache = redis.Redis(host='localhost', port=6379)
# Then use cache.get(key) / cache.set(key, value)
```

## License

Same as proxy project

## Evaluation telemetry

Start with `EVAL_TELEMETRY=1` to enable `GET /eval/events?since=0`.
The response contains `latest_id` and up to 1,000 recent events. Each event
contains the exact input-body SHA-256, outcome/reason, cache status, actual
Ollama summary input/output token counts (when reported), and elapsed seconds.
Only `/compress` emits events; `/analyze` remains the interactive tester.
Metrics contain no prompt text. Telemetry is disabled by default and the
service remains bound to loopback.
