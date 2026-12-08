"""Sends one long chat through the proxy to a local model; no API key needed.

Ollama plays the LLM API here (its OpenAI-compatible endpoint). Needs running:
    ollama serve                                               (with `ollama pull mistral` done)
    N_TOKEN_THRESHOLD=200 K_TURNS_TO_KEEP=2 python3 compressor/compressor.py    (low threshold so this chat compresses)
    cd proxy && LLM_HOSTS=localhost make run
Then: python3 tests/try_local.py

Prints the model's answer and how many tokens it received. Stop the
compressor and run again to see the uncompressed count for comparison.
"""
import json, urllib.error, urllib.request
msgs =[{"role": "system", "content": "You are a helpful assistant."}]
for i in range(6):
    msgs += [{"role": "user", "content": f"Tell me fact number {i} about the ocean, in detail."},
             {"role": "assistant", "content": f"Fact {i}: the ocean covers about 71% of Earth's surface. " * 10}]
msgs.append({"role": "user", "content": "Which fact numbers did you tell me about?"})
body = json.dumps({"model": "mistral", "messages": msgs}).encode()

proxy = urllib.request.build_opener(urllib.request.ProxyHandler({"http": "http://127.0.0.1:9080"}))
req = urllib.request.Request("http://localhost:11434/v1/chat/completions", data=body,
                             headers={"Content-Type": "application/json"})
try:
    reply = json.loads(proxy.open(req, timeout=300).read())
except urllib.error.HTTPError as e:  # the proxy or the model server answered with an error
    raise SystemExit(f"HTTP {e.code}: {e.read().decode(errors='replace').strip()}")
except urllib.error.URLError as e:   # couldn't reach the proxy at all
    raise SystemExit(f"Could not reach the proxy on 127.0.0.1:9080 ({e.reason}). Is `make run` running?")
print("ANSWER:", reply["choices"][0]["message"]["content"])
print("TOKENS SENT TO THE MODEL:", reply["usage"]["prompt_tokens"])