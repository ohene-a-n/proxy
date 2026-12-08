#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
exec "$ROOT/eval/.venv/bin/python" eval/cli.py run --config eval/config.example.json --cases eval/cases "$@"
