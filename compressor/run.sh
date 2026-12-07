#!/bin/bash
# Start the LLM compression engine
# No external dependencies required - uses Python stdlib + optionally tiktoken/requests

cd "$(dirname "$0")"
exec python3 compressor.py

