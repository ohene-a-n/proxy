#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
exec "$ROOT/eval/scripts/run_suite.sh" --config "$ROOT/eval/config.qwen.json" "$@"
