#!/usr/bin/env python3
"""
LLM Request Compression Engine

Receives LLM API requests from the proxy, compresses conversation history by:
1. Counting tokens (tiktoken)
2. Triggering compression only when conversation exceeds N tokens
3. Keeping the last K turns verbatim
4. Summarizing older turns with Mistral 7B
5. Using a rolling cache to avoid re-summarizing the same prefix
"""

import os
import json
import hashlib
import logging
import time
import threading
from collections import deque
from urllib.parse import urlsplit, parse_qs
from typing import Optional
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

try:
    import tiktoken
    HAS_TIKTOKEN = True
except ImportError:
    HAS_TIKTOKEN = False

# Configuration from environment
def env_int(name: str, old_name: str, default: int) -> int:
    """Reads an integer setting; old_name is an earlier, shorter name for it
    that still works."""
    value = os.getenv(name) or os.getenv(old_name)
    return int(value) if value else default


K_TURNS_TO_KEEP = env_int("K_TURNS_TO_KEEP", "K_TURNS", 5)
N_TOKEN_THRESHOLD = env_int("N_TOKEN_THRESHOLD", "N_TOKENS", 2500)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
SUMMARIZER_MODEL = os.getenv("SUMMARIZER_MODEL", "mistral")
# Seconds to wait for Ollama. Keep this below the proxy's SUMMARIZER_TIMEOUT
# (default 30), which covers this whole request, or the proxy gives up and
# forwards the original before a slow summary arrives.
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "25"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Configure logging
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL),
    format='[compressor] %(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# In-memory rolling summary cache: hash -> summary
summary_cache = {}
EVAL_TELEMETRY = os.getenv("EVAL_TELEMETRY", "0") == "1"
_events = deque(maxlen=1000)
_event_lock = threading.Lock()
_event_id = 0
_request_metrics = threading.local()


def record_event(event):
    global _event_id
    if not EVAL_TELEMETRY:
        return
    event = dict(event, input_tokens=event.get("summary_input_tokens"),
                 output_tokens=event.get("summary_output_tokens"),
                 duration_seconds=event.get("summary_seconds"))
    with _event_lock:
        _event_id += 1
        _events.append(dict(event, id=_event_id))


def events_since(cursor):
    with _event_lock:
        return {"latest_id": _event_id,
                "events": [dict(e) for e in _events if e["id"] > cursor]}


def metric(**values):
    data = getattr(_request_metrics, "data", None)
    if data is not None:
        data.update(values)


# Try to get tiktoken encoder
tokenizer = None
if HAS_TIKTOKEN:
    try:
        tokenizer = tiktoken.get_encoding("cl100k_base")
    except Exception as e:
        logger.warning(f"Failed to load tiktoken encoder: {e}, using approximate counting")


def count_tokens(text: str) -> int:
    """Count tokens in text using tiktoken."""
    if not text:
        return 0
    if tokenizer is None:
        # Rough approximation: ~4 chars per token
        return len(text) // 4
    try:
        return len(tokenizer.encode(text))
    except Exception as e:
        logger.warning(f"Token counting failed: {e}, using approximation")
        return len(text) // 4


def is_anthropic(path: str) -> bool:
    """Anthropic's Messages API keeps the system prompt in a top-level "system"
    field and rejects messages with role "system" inside "messages"."""
    return path == "/v1/messages"


def content_text(content) -> str:
    """Text of a message's content: a string, or a list of content blocks
    (Anthropic, and OpenAI multimodal messages)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if "text" in block:
                    parts.append(str(block["text"]))
                elif block.get("type") == "tool_use":
                    parts.append(json.dumps(block.get("input", {})))
                elif "content" in block:  # tool_result
                    parts.append(content_text(block["content"]))
        return "\n".join(parts)
    return str(content)


def extract_messages(body: dict) -> Optional[list]:
    """Extract conversation messages from LLM API request."""
    if not isinstance(body, dict):
        return None

    # OpenAI Chat Completions and Anthropic Messages both use "messages"
    messages = body.get("messages")
    return messages if isinstance(messages, list) else None


def is_tool_call_or_result(message: dict) -> bool:
    """Check if message is a tool call or result (shouldn't be split)."""
    if not isinstance(message, dict):
        return False

    # OpenAI: assistant tool_calls, and role "tool" results
    if message.get("role") == "assistant" and message.get("tool_calls"):
        return True
    if message.get("role") == "tool":
        return True

    # Anthropic: tool_use / tool_result content blocks
    content = message.get("content")
    if isinstance(content, list):
        return any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result")
                   for b in content)

    return False


def find_summarization_boundary(messages: list, k: int, user_first: bool = False) -> int:
    """Find where to split: keep last K turns, summarize older ones.

    Moves the split earlier (keeping more) so it never separates a tool call
    from its result and, when user_first is set, so the kept part starts with
    a plain user message, as Anthropic requires.
    """
    if len(messages) <= k:
        return len(messages)  # Keep all

    boundary = len(messages) - k
    while boundary > 0:
        msg = messages[boundary]
        if is_tool_call_or_result(msg) or (user_first and msg.get("role") != "user"):
            boundary -= 1
        else:
            break

    return boundary


def summary_block(summary: str) -> str:
    return f"[COMPRESSED HISTORY]\n{summary}\n[END COMPRESSED HISTORY]"


def build_summary_message(summary: str) -> dict:
    """Create a message representing the summarized history (OpenAI format)."""
    return {"role": "system", "content": summary_block(summary)}


def call_summarizer(text: str) -> Optional[str]:
    """Call Mistral via Ollama to summarize text."""
    if not text or not text.strip():
        return None
    
    summarization_prompt = f"""Write a brief, natural summary of this conversation that someone could quickly read and understand. 
Write it in plain English, as if you're telling a colleague what was discussed.
Include specific numbers, names, and decisions that matter.
Do NOT use bullet points, lists, or component names—just write flowing sentences.
Keep it to 2-3 sentences only.

Conversation to summarize:
{text}

Summary:"""
    
    started = time.monotonic()
    metric(summary_input_tokens=None, summary_output_tokens=None)
    try:
        if HAS_REQUESTS:
            response = requests.post(
                f"{OLLAMA_URL}/api/generate",
                json={
                    "model": SUMMARIZER_MODEL,
                    "prompt": summarization_prompt,
                    "stream": False,
                    "options": {"temperature": 0.3},
                },
                timeout=OLLAMA_TIMEOUT
            )
            response.raise_for_status()
            result = response.json()
            metric(summary_input_tokens=result.get("prompt_eval_count"),
                   summary_output_tokens=result.get("eval_count"))
            summary = result.get("response", "").strip()
            if summary:
                logger.debug(f"Summarization succeeded: {len(text)} -> {len(summary)} chars")
                return summary
        else:
            # Fallback to urllib
            import urllib.request
            import urllib.error
            
            body = json.dumps({
                "model": SUMMARIZER_MODEL,
                "prompt": summarization_prompt,
                "stream": False,
                "options": {"temperature": 0.3},
            }).encode('utf-8')
            
            req = urllib.request.Request(
                f"{OLLAMA_URL}/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            
            with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT) as response:
                result = json.loads(response.read().decode())
                metric(summary_input_tokens=result.get("prompt_eval_count"),
                       summary_output_tokens=result.get("eval_count"))
                summary = result.get("response", "").strip()
                if summary:
                    logger.debug(f"Summarization succeeded: {len(text)} -> {len(summary)} chars")
                    return summary
    except Exception as e:
        logger.error(f"Summarization failed: {e}")
    finally:
        metric(summary_seconds=time.monotonic() - started)
    
    return None


def compress_request(body: dict, host: str, path: str) -> tuple[Optional[dict], int, Optional[int]]:
    """
    Shorten the conversation in an LLM API request.

    Returns: (new_body, original_tokens, compressed_tokens)
      - new_body: the client's whole request with only the conversation
        shortened (model, max_tokens and every other field kept), or None if
        the request should be forwarded unchanged
      - original_tokens: tokens in the original conversation
      - compressed_tokens: tokens after compression (None if not compressed)
    """
    messages = extract_messages(body)
    if not messages:
        metric(reason="no_messages")
        return None, 0, None

    anthropic = is_anthropic(path)
    if anthropic:
        # System prompt is the top-level "system" field, not a message
        system_messages = []
        conversation = list(messages)
        system_text = content_text(body.get("system"))
    else:
        # Keep system messages verbatim, at the front
        system_messages = [m for m in messages if m.get("role") == "system"]
        conversation = [m for m in messages if m.get("role") != "system"]
        system_text = "\n".join(content_text(m.get("content")) for m in system_messages)

    total_tokens = count_tokens(system_text) + sum(
        count_tokens(content_text(m.get("content"))) for m in conversation)

    logger.info(f"Request {host}{path}: {len(conversation)} turns, {total_tokens} tokens")

    metric(original_tokens=total_tokens)
    if total_tokens <= N_TOKEN_THRESHOLD:
        metric(reason="below_threshold")
        logger.info(f"  -> Below threshold ({N_TOKEN_THRESHOLD}), no compression needed")
        return None, total_tokens, None

    boundary = find_summarization_boundary(conversation, K_TURNS_TO_KEEP, user_first=anthropic)
    if boundary == 0 or boundary >= len(conversation):
        metric(reason="no_older_messages")
        logger.info(f"  -> Nothing to summarize before the last {K_TURNS_TO_KEEP} turns")
        return None, total_tokens, None

    to_summarize = conversation[:boundary]
    to_keep = conversation[boundary:]

    summarize_text = "\n".join(
        f"{m.get('role', 'unknown')}: {content_text(m.get('content'))}"
        for m in to_summarize
    )

    # Check cache
    cache_key = hashlib.sha256(summarize_text.encode()).hexdigest()
    cached_summary = summary_cache.get(cache_key)

    if cached_summary:
        metric(cache_hit=True)
        logger.info(f"  -> Cache hit for summarized prefix")
        summary = cached_summary
    else:
        summary = call_summarizer(summarize_text)
        if not summary:
            metric(outcome="error", reason="summarizer_failed")
            logger.warning(f"  -> Summarization failed, forwarding original")
            return None, total_tokens, None
        summary_cache[cache_key] = summary
        logger.info(f"  -> Summarized {boundary} turns: {len(summarize_text)} -> {len(summary)} chars")

    new_body = dict(body)  # every field the client sent, e.g. model, max_tokens
    if anthropic:
        block = summary_block(summary)
        system = body.get("system")
        if isinstance(system, list):
            new_body["system"] = system + [{"type": "text", "text": block}]
        elif system:
            new_body["system"] = f"{system}\n\n{block}"
        else:
            new_body["system"] = block
        new_body["messages"] = to_keep
        result_tokens = count_tokens(content_text(new_body["system"])) + sum(
            count_tokens(content_text(m.get("content"))) for m in to_keep)
    else:
        new_body["messages"] = system_messages + [build_summary_message(summary)] + to_keep
        result_tokens = sum(
            count_tokens(content_text(m.get("content"))) for m in new_body["messages"])

    compression_ratio = 100.0 * result_tokens / max(1, total_tokens)
    logger.info(f"  -> Compressed {total_tokens} -> {result_tokens} tokens ({compression_ratio:.1f}%)")

    metric(outcome="compressed", reason="summary_created", compressed_tokens=result_tokens)
    return new_body, total_tokens, result_tokens


class CompressorHandler(BaseHTTPRequestHandler):
    """HTTP handler for the compression endpoints."""
    
    def do_POST(self):
        """Handle POST requests."""
        path = self.path
        
        if path == "/compress":
            self.handle_compress()
        elif path == "/analyze":
            self.handle_analyze()
        elif path == "/health":
            self.handle_health()
        else:
            self.send_error(404, "Not Found")
    
    def do_GET(self):
        """Handle GET requests."""
        parsed = urlsplit(self.path)
        if parsed.path == "/eval/events":
            if not EVAL_TELEMETRY:
                self.send_error(404, "Telemetry disabled")
                return
            try:
                cursor = int(parse_qs(parsed.query).get("since", ["0"])[0])
            except ValueError:
                self.send_error(400, "Invalid cursor")
                return
            self.send_json(200, events_since(cursor))
        elif self.path == "/health":
            self.handle_health()
        elif self.path == "/" or self.path == "/index.html":
            self.serve_static_file()
        else:
            self.send_error(404, "Not Found")
    
    def add_cors_headers(self):
        """Add CORS headers to response."""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-LLM-Host, X-LLM-Path")

    def serve_static_file(self):
        """Serve index.html static file."""
        try:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            file_path = os.path.join(base_dir, "index.html")
            
            if not os.path.exists(file_path):
                self.send_error(404, "index.html not found")
                return
            
            with open(file_path, 'rb') as f:
                content = f.read()
            
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.add_cors_headers()
            self.end_headers()
            self.wfile.write(content)
        except Exception as e:
            logger.error(f"Error serving static file: {e}")
            self.send_error(500, str(e))

    def handle_health(self):
        """Health check endpoint."""
        checks = {
            "status": "ok",
            "eval_telemetry": EVAL_TELEMETRY,
            "tokenizer": "ready" if tokenizer else "approximate",
            "k_turns": K_TURNS_TO_KEEP,
            "n_threshold": N_TOKEN_THRESHOLD,
            "cache_size": len(summary_cache),
        }
        
        # Check Ollama connectivity
        try:
            if HAS_REQUESTS:
                requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
                checks["ollama"] = "ready"
            else:
                import urllib.request
                urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=5)
                checks["ollama"] = "ready"
        except Exception as e:
            checks["ollama"] = f"unavailable: {str(e)[:50]}"
        
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.add_cors_headers()
        self.end_headers()
        self.wfile.write(json.dumps(checks).encode())
    
    def send_json(self, status: int, obj) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.add_cors_headers()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_empty(self, status: int) -> None:
        self.send_response(status)
        self.add_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_json_body(self) -> tuple[Optional[dict], Optional[str]]:
        """Returns (body, None), or (None, reason) if it isn't a JSON object."""
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            return None, "Empty body"
        try:
            self.raw_body = self.rfile.read(content_length)
            body = json.loads(self.raw_body.decode())
        except Exception as e:
            logger.error(f"Failed to parse JSON: {e}")
            return None, "Invalid JSON"
        if not isinstance(body, dict):
            logger.warning(f"Request body is not a JSON object")
            return None, "Body must be JSON object"
        return body, None

    def handle_compress(self):
        """Proxy endpoint (contract at the top of proxy/llm.h).

        200 + the client's whole request with the conversation shortened, which
        the proxy forwards in place of the original; or 204, and the proxy
        forwards the original unchanged. Any error also means "unchanged".
        """
        started = time.monotonic()
        self.raw_body = b""
        event = {"outcome": "unchanged", "reason": "invalid_body", "cache_hit": False,
                 "summary_input_tokens": 0, "summary_output_tokens": 0,
                 "summary_seconds": 0.0, "original_tokens": None,
                 "compressed_tokens": None, "summarizer_model": SUMMARIZER_MODEL}
        _request_metrics.data = event
        try:
            body, _ = self.read_json_body()
            new_body = None
            if body is not None:
                host = self.headers.get("X-LLM-Host", "unknown")
                path = self.headers.get("X-LLM-Path", "unknown")
                new_body, _, _ = compress_request(body, host, path)
            status = 204 if new_body is None else 200
        except Exception:
            logger.exception("Unexpected error in /compress")
            event.update(outcome="error", reason="compressor_error")
            status, new_body = 500, None
        finally:
            event.update(finished_monotonic=time.monotonic(),
                         request_sha256=hashlib.sha256(self.raw_body).hexdigest(),
                         compression_seconds=time.monotonic() - started)
            record_event(event)
            _request_metrics.data = None
        if new_body is None:
            self.send_empty(status)
        else:
            self.send_json(status, new_body)

    def handle_analyze(self):
        """Dashboard endpoint: compresses like /compress but returns statistics
        with the result, for display. The proxy never calls this."""
        try:
            body, error = self.read_json_body()
            if body is None:
                self.send_json(400, {"error": error})
                return

            host = self.headers.get("X-LLM-Host", "unknown")
            path = self.headers.get("X-LLM-Path", "unknown")
            new_body, orig_tokens, comp_tokens = compress_request(body, host, path)

            if new_body is None:
                self.send_json(200, {
                    "original_tokens": orig_tokens,
                    "compressed_tokens": None,
                    "compression_ratio": None,
                    "status": "no_compression_needed",
                    "messages": extract_messages(body) or [],
                    "body": body,
                })
            else:
                self.send_json(200, {
                    "original_tokens": orig_tokens,
                    "compressed_tokens": comp_tokens,
                    "compression_ratio": 100.0 * comp_tokens / max(1, orig_tokens),
                    "status": "compressed",
                    "messages": new_body["messages"],
                    "body": new_body,  # exactly what /compress would return
                })
        except Exception as e:
            logger.exception(f"Unexpected error in /analyze: {e}")
            self.send_json(500, {"error": str(e)})

    def log_message(self, format, *args):
        """Suppress default HTTP server logging."""
        pass


if __name__ == "__main__":
    logger.info(f"Starting compression engine")
    logger.info(f"  K_TURNS_TO_KEEP={K_TURNS_TO_KEEP}")
    logger.info(f"  N_TOKEN_THRESHOLD={N_TOKEN_THRESHOLD}")
    logger.info(f"  OLLAMA_URL={OLLAMA_URL}")
    logger.info(f"  SUMMARIZER_MODEL={SUMMARIZER_MODEL}")
    logger.info(f"  OLLAMA_TIMEOUT={OLLAMA_TIMEOUT}s")
    logger.info(f"  Tokenizer: {'tiktoken' if tokenizer else 'approximation'}")
    logger.info(f"  Requests: {'available' if HAS_REQUESTS else 'unavailable (using urllib)'}")
    
    # One thread per request: a slow summary must not hold up other requests
    # until they hit the proxy's timeout.
    server = ThreadingHTTPServer(("127.0.0.1", 8090), CompressorHandler)
    logger.info("Listening on http://127.0.0.1:8090")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        server.shutdown()
