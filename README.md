# LLM token-saving proxy

An HTTPS man-in-the-middle proxy (C) that reduces token usage for LLM API calls.

LLM APIs are stateless: every request resends the whole conversation, so input
tokens grow with each turn. This proxy intercepts requests to LLM APIs, hands
the request body to a **summarizer** service that can compress the older part
of the conversation, and forwards the smaller request to the real API.

The project has three parts:

| Part | Where | Status |
|---|---|---|
| **Proxy** (C) | this folder | working |
| **Summarizer** (Python) | `summarizer/` | only a test stub so far |
| **Evaluation** | not started | — |

## Repository layout

```
proxy.c          accepts connections, CONNECT/TLS interception, relays HTTP
http.c, http.h   reading/writing HTTP messages over plain sockets or TLS
cert.c, cert.h   loads the CA, makes a certificate for each intercepted host
llm.c, llm.h     LLM hook: sends request bodies to the summarizer (protocol in llm.h)
proxy.env        settings for the LLM hook, loaded by `make run`
summarizer/stub_server.py   stand-in summarizer for testing
```

## Setup

### 1. Requirements

- A C compiler (`gcc` or `clang`) and `make`
- OpenSSL 3 with its headers
  - macOS: `brew install openssl@3`
  - Ubuntu/Debian: `sudo apt install libssl-dev`
- Python 3.10+ (for the summarizer)

The Makefile looks for OpenSSL in `/opt/homebrew/opt/openssl@3`, where Homebrew
puts it on Apple Silicon Macs. On an Intel Mac, change both paths in the
Makefile to `/usr/local/opt/openssl@3`. On Linux the system OpenSSL is found
automatically.

### 2. Clone and build

```sh
git clone https://github.com/ohene-a-n/proxy.git
cd proxy
make
```

### 3. Create your own CA

The proxy decrypts HTTPS by signing a certificate for each site with a
certificate authority (CA). Each person makes their own; the CA is **not** in
the repository.

```sh
mkdir -p proxyCrts
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout proxyCrts/proxy_ca.key -out proxyCrts/proxy_ca.crt \
  -subj "/CN=CS112 Proxy CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign"
```

Keep the two `-addext` lines: Python 3.13+ (and so `httpx` and the OpenAI
SDK) rejects a CA without them, even though `curl` accepts it.

> **Never commit or share `proxy_ca.key`.** Anyone holding it can impersonate
> any HTTPS site to a machine that trusts your CA. `.gitignore` already
> excludes `proxyCrts/`.

### 4. Run

Start the summarizer stub in one terminal:

```sh
python3 summarizer/stub_server.py              # leaves every request unchanged
python3 summarizer/stub_server.py --mode trim  # drops old messages, to see compression happen
```

Start the proxy in another:

```sh
make run              # port 9080
make run PORT=8080    # another port
```

The proxy's first line shows the settings it loaded:

```
[llm] summarizer at 127.0.0.1:8090 (timeout 30s), watching 2 host(s), 3 path(s)
```

The proxy also works without the summarizer running: LLM requests are then
forwarded unchanged.

### 5. Send traffic through it

Clients have to be told to use the proxy **and** to trust your CA.

**curl:**

```sh
curl -x http://127.0.0.1:9080 --cacert proxyCrts/proxy_ca.crt https://example.com
```

**OpenAI Python SDK** (or anything built on `httpx`):

```sh
export HTTPS_PROXY=http://127.0.0.1:9080
export SSL_CERT_FILE="$PWD/proxyCrts/proxy_ca.crt"
python3 your_script.py
```

For each LLM call, the proxy prints a line like:

```
[llm] api.openai.com/v1/chat/completions: compressed 5040 -> 949 bytes (18.8% of original)
```

## Configuration

Settings are environment variables. `make run` loads them from `proxy.env`;
a value already set in your shell overrides the file for that run:

```sh
SUMMARIZER_TIMEOUT=5 make run
```

| Variable | Default | Meaning |
|---|---|---|
| `SUMMARIZER_ADDR` | `127.0.0.1:8090` | host:port of the summarizer |
| `SUMMARIZER_TIMEOUT` | `30` | seconds to wait before forwarding the original request |
| `LLM_HOSTS` | `api.openai.com,api.anthropic.com` | hosts whose requests are sent to the summarizer |
| `LLM_PATHS` | `/v1/chat/completions,/v1/messages,/v1/responses` | API paths (on those hosts) sent to the summarizer |

Don't put API keys in `proxy.env`; keep them in `secrets.env` (git-ignored) or
your shell.

## How the proxy and summarizer talk

For each POST to a configured host and path, the proxy sends the request body,
byte for byte, to the summarizer:

```
POST /compress HTTP/1.0
X-LLM-Host: api.openai.com
X-LLM-Path: /v1/chat/completions
Content-Length: <n>

<original request body>
```

The summarizer answers:

- **200** with a body: the proxy forwards that body instead, with a corrected `Content-Length`.
- **204**: the proxy forwards the original unchanged.

If the summarizer is down, slower than the timeout, or replies with anything
else, the proxy forwards the original request. A summarizer problem never
breaks a user's request. The full contract is at the top of `llm.h`;
`summarizer/stub_server.py` is a working example of the summarizer side.

### The summarizer's own LLM calls must not go through the proxy

If the summarizer calls an LLM to write summaries, that call has to go
straight to the API. If it goes through the proxy, the proxy sends it back to
the summarizer to be compressed, and the summarizer ends up waiting on itself
until the proxy's timeout.

Python SDKs use the proxy whenever `HTTPS_PROXY` is set, so either start the
summarizer in a terminal where it isn't set:

```sh
env -u HTTPS_PROXY -u HTTP_PROXY python3 summarizer/your_summarizer.py
```

or turn off proxy settings in the summarizer's API client:

```python
import httpx
from openai import OpenAI

client = OpenAI(http_client=httpx.Client(trust_env=False))  # ignores HTTPS_PROXY
```

## Testing locally without an API key

Point the proxy at a local server instead of a real API:

```sh
LLM_HOSTS=localhost make run
```

Then send requests to an HTTP server you run on `localhost`, at one of the
paths in `LLM_PATHS` (e.g. `/v1/chat/completions`), through the proxy.

## Troubleshooting

- **`load_ca: ... lacks a Subject Key Identifier or Key Usage`** when the
  proxy starts: your CA was made without the `-addext` lines. Make a new one
  with the command in step 3.
- **`certificate verify failed: unable to get local issuer certificate`**: the
  client isn't using your CA. Check `--cacert` / `SSL_CERT_FILE` points at
  `proxyCrts/proxy_ca.crt`.
- **The proxy prints the default settings although you changed `proxy.env`**:
  restart it; settings are read once at startup.

## Known limitations

- **Streamed responses arrive all at once.** The proxy reads a whole response
  before passing it on, so streaming still works, but the text appears at the end.
- Request bodies that are chunked or compressed (`Content-Encoding`) are
  forwarded unchanged. The usual SDKs send neither.
- Only API clients benefit. Web chat apps (chatgpt.com, claude.ai) keep the
  conversation on their servers and send only the newest message.
