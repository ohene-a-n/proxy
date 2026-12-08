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
from typing import Optional
from http.server import HTTPServer, BaseHTTPRequestHandler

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
K_TURNS_TO_KEEP = int(os.getenv("K_TURNS", "5"))
N_TOKEN_THRESHOLD = int(os.getenv("N_TOKENS", "2500"))
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
SUMMARIZER_MODEL = os.getenv("SUMMARIZER_MODEL", "mistral")
SUMMARIZER_TIMEOUT = int(os.getenv("SUMMARIZER_TIMEOUT", "30"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Configure logging
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL),
    format='[compressor] %(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# In-memory rolling summary cache: hash -> summary
summary_cache = {}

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


def extract_messages(body: dict) -> Optional[list]:
    """Extract conversation messages from LLM API request."""
    if not isinstance(body, dict):
        return None
    
    # OpenAI format
    if "messages" in body:
        return body.get("messages", [])
    
    return None


def is_tool_call_or_result(message: dict) -> bool:
    """Check if message is a tool call or result (shouldn't be split)."""
    if not isinstance(message, dict):
        return False
    
    # Tool calls and tool results
    if message.get("role") == "assistant" and message.get("tool_calls"):
        return True
    if message.get("role") == "tool":
        return True
    
    return False


def find_summarization_boundary(messages: list, k: int) -> int:
    """Find where to split: keep last K turns, summarize older ones."""
    if len(messages) <= k:
        return len(messages)  # Keep all
    
    # Start from the boundary that keeps K turns
    boundary = len(messages) - k
    
    # Scan backwards to avoid splitting tool call/result pairs
    while boundary > 0:
        if is_tool_call_or_result(messages[boundary]):
            boundary -= 1
        else:
            break
    
    return boundary


def build_summary_message(summary: str) -> dict:
    """Create a message representing the summarized history."""
    return {
        "role": "system",
        "content": f"[COMPRESSED HISTORY]\n{summary}\n[END COMPRESSED HISTORY]"
    }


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
    
    try:
        if HAS_REQUESTS:
            response = requests.post(
                f"{OLLAMA_URL}/api/generate",
                json={
                    "model": SUMMARIZER_MODEL,
                    "prompt": summarization_prompt,
                    "stream": False,
                    "temperature": 0.3,
                },
                timeout=SUMMARIZER_TIMEOUT
            )
            response.raise_for_status()
            result = response.json()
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
                "temperature": 0.3,
            }).encode('utf-8')
            
            req = urllib.request.Request(
                f"{OLLAMA_URL}/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            
            with urllib.request.urlopen(req, timeout=SUMMARIZER_TIMEOUT) as response:
                result = json.loads(response.read().decode())
                summary = result.get("response", "").strip()
                if summary:
                    logger.debug(f"Summarization succeeded: {len(text)} -> {len(summary)} chars")
                    return summary
    except Exception as e:
        logger.error(f"Summarization failed: {e}")
    
    return None


def compress_messages(messages: list, host: str, path: str) -> tuple[Optional[list], int, Optional[int]]:
    """
    Compress conversation by summarizing old turns and keeping recent ones.
    
    Returns: (compressed_messages, original_tokens, compressed_tokens)
      - compressed_messages: None if no compression needed, otherwise compressed message list
      - original_tokens: Total tokens in original messages
      - compressed_tokens: Total tokens after compression (or None if no compression)
    """
    if not messages:
        return None, 0, None
    
    # Separate system messages and conversation turns
    system_messages = [m for m in messages if m.get("role") == "system"]
    conversation = [m for m in messages if m.get("role") != "system"]
    
    # Always keep system messages verbatim
    system_text = "\n".join([m.get("content", "") for m in system_messages])
    
    # Check if we need to compress
    total_tokens = count_tokens(system_text)
    for msg in conversation:
        total_tokens += count_tokens(msg.get("content", ""))
    
    logger.info(f"Request {host}{path}: {len(conversation)} turns, {total_tokens} tokens")
    
    if total_tokens <= N_TOKEN_THRESHOLD:
        logger.info(f"  -> Below threshold ({N_TOKEN_THRESHOLD}), no compression needed")
        return None, total_tokens, None
    
    # Find compression boundary
    boundary = find_summarization_boundary(conversation, K_TURNS_TO_KEEP)
    
    if boundary >= len(conversation):
        logger.info(f"  -> Keeping all {len(conversation)} turns (< K={K_TURNS_TO_KEEP})")
        return None, total_tokens, None
    
    # Messages to summarize
    to_summarize = conversation[:boundary]
    to_keep = conversation[boundary:]
    
    # Build text to summarize
    summarize_text = "\n".join([
        f"{msg.get('role', 'unknown')}: {msg.get('content', '')}"
        for msg in to_summarize
    ])
    
    # Check cache
    cache_key = hashlib.sha256(summarize_text.encode()).hexdigest()
    cached_summary = summary_cache.get(cache_key)
    
    if cached_summary:
        logger.info(f"  -> Cache hit for summarized prefix")
        summary = cached_summary
    else:
        # Call summarizer
        summary = call_summarizer(summarize_text)
        if not summary:
            logger.warning(f"  -> Summarization failed, forwarding original")
            return None, total_tokens, None
        
        # Cache the summary
        summary_cache[cache_key] = summary
        logger.info(f"  -> Summarized {boundary} turns: {len(summarize_text)} -> {len(summary)} chars")
    
    # Build compressed conversation
    compressed = system_messages.copy()
    
    # Add compressed history as a system message
    compressed.append(build_summary_message(summary))
    
    # Add recent turns
    compressed.extend(to_keep)
    
    # Count tokens in result
    result_tokens = sum(
        count_tokens(m.get("content", ""))
        for m in compressed
    )
    compression_ratio = 100.0 * result_tokens / max(1, total_tokens)
    logger.info(f"  -> Compressed {total_tokens} -> {result_tokens} tokens ({compression_ratio:.1f}%)")
    
    return compressed, total_tokens, result_tokens


class CompressorHandler(BaseHTTPRequestHandler):
    """HTTP handler for the compression endpoints."""
    
    def do_POST(self):
        """Handle POST requests."""
        path = self.path
        
        if path == "/compress":
            self.handle_compress()
        elif path == "/health":
            self.handle_health()
        else:
            self.send_error(404, "Not Found")
    
    def do_GET(self):
        """Handle GET requests."""
        if self.path == "/health":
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
    
    def handle_compress(self):
        """Handle compression request."""
        try:
            # Read request body
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length == 0:
                self.send_response(204)
                self.add_cors_headers()
                self.end_headers()
                return
            
            body_data = self.rfile.read(content_length)
            
            # Extract headers
            host = self.headers.get("X-LLM-Host", "unknown")
            path = self.headers.get("X-LLM-Path", "unknown")
            
            # Parse JSON body
            try:
                body = json.loads(body_data.decode())
            except Exception as e:
                logger.error(f"Failed to parse JSON: {e}")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.add_cors_headers()
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid JSON"}).encode())
                return
            
            if not isinstance(body, dict):
                logger.warning(f"Request body is not a JSON object")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.add_cors_headers()
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Body must be JSON object"}).encode())
                return
            
            # Extract messages
            messages = extract_messages(body)
            if not messages:
                logger.debug(f"No messages found in request")
                self.send_response(204)
                self.add_cors_headers()
                self.end_headers()
                return
            
            # Try to compress
            compressed_messages, orig_tokens, comp_tokens = compress_messages(messages, host, path)
            
            if compressed_messages is None:
                # No compression needed, but still return token count
                response_data = {
                    "original_tokens": orig_tokens,
                    "compressed_tokens": None,
                    "compression_ratio": None,
                    "status": "no_compression_needed",
                    "messages": messages
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.add_cors_headers()
                response_body = json.dumps(response_data).encode()
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                self.wfile.write(response_body)
                return
            
            # Build response with compressed messages
            compressed_body = body.copy()
            compressed_body["messages"] = compressed_messages
            
            response_data = {
                "original_tokens": orig_tokens,
                "compressed_tokens": comp_tokens,
                "compression_ratio": 100.0 * comp_tokens / max(1, orig_tokens),
                "status": "compressed",
                "messages": compressed_messages
            }

            response_body = json.dumps(response_data).encode()

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.add_cors_headers()
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)
        
        except Exception as e:
            logger.exception(f"Unexpected error in /compress: {e}")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.add_cors_headers()
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())
    
    def log_message(self, format, *args):
        """Suppress default HTTP server logging."""
        pass


if __name__ == "__main__":
    logger.info(f"Starting compression engine")
    logger.info(f"  K_TURNS_TO_KEEP={K_TURNS_TO_KEEP}")
    logger.info(f"  N_TOKEN_THRESHOLD={N_TOKEN_THRESHOLD}")
    logger.info(f"  OLLAMA_URL={OLLAMA_URL}")
    logger.info(f"  SUMMARIZER_MODEL={SUMMARIZER_MODEL}")
    logger.info(f"  Tokenizer: {'tiktoken' if tokenizer else 'approximation'}")
    logger.info(f"  Requests: {'available' if HAS_REQUESTS else 'unavailable (using urllib)'}")
    
    server = HTTPServer(("127.0.0.1", 8090), CompressorHandler)
    logger.info("Listening on http://127.0.0.1:8090")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        server.shutdown()
