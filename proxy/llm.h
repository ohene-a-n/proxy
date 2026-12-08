#ifndef LLM_H
#define LLM_H

/*
 * LLM request compression: the proxy's half of the token-saving pipeline.
 *
 * When a client POSTs to an LLM API (e.g. api.openai.com/v1/chat/completions),
 * the proxy hands the request body to the summarizer service, and forwards
 * whatever body the summarizer hands back. All decisions about *what* to
 * compress live in the summarizer; the proxy only moves bytes and keeps the
 * HTTP framing correct (Content-Length).
 *
 * Proxy -> summarizer (one request per LLM call, connection closed after):
 *
 *     POST /compress HTTP/1.0
 *     Host: <summarizer host:port>
 *     Content-Type: application/json
 *     X-LLM-Host: api.openai.com
 *     X-LLM-Path: /v1/chat/completions
 *     Content-Length: <n>
 *     Connection: close
 *
 *     <the client's request body, byte for byte>
 *
 * Summarizer -> proxy:
 *     200 + body      forward this body instead of the original
 *     204 (no body)   forward the original unchanged
 *     anything else   forward the original unchanged
 *
 * The proxy fails open: if the summarizer is down, slow (past the timeout) or
 * returns something unusable, the original request goes through untouched.
 *
 * Configuration (environment variables, read once at startup):
 *     SUMMARIZER_ADDR     host:port of the summarizer   (default 127.0.0.1:8090)
 *     SUMMARIZER_TIMEOUT  seconds to wait for it        (default 30)
 *     LLM_HOSTS           comma-separated API hosts     (default api.openai.com,api.anthropic.com)
 *     LLM_PATHS           comma-separated API paths     (default /v1/chat/completions,/v1/messages,/v1/responses)
 */

#include "http.h"

// Reads the configuration. Call once from main, before any thread starts.
void llm_init(void);

// If the request buffered in client is a POST to a configured LLM host and
// path, asks the summarizer for a smaller body and swaps it in, fixing
// Content-Length. Otherwise, or on any failure, leaves the request as it was.
// host is the server the request is going to (no port).
void llm_maybe_compress(ConnectionInfo *client, const char *host);

#endif
