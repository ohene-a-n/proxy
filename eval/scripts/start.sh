#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
PY="$ROOT/eval/.venv/bin/python"
[[ -x "$PY" ]] || { echo 'Run eval/scripts/setup.sh first.'; exit 1; }
mkdir -p "$ROOT/eval/results"
pids=()
cleanup() { for pid in ${pids[*]-}; do kill "$pid" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM
port_owner() {
  lsof -nP -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null || true
}
for port in 8090 9080; do
  owner="$(port_owner "$port")"
  if [[ -n "$owner" ]]; then
    echo "Port $port is already in use by PID $owner. Stop that service before starting the evaluation stack."
    exit 1
  fi
done
if [[ "${1:-}" != "--services-only" ]]; then
  owner="$(port_owner 8501)"
  if [[ -n "$owner" ]]; then
    echo "Port 8501 is already in use by PID $owner. Stop the existing UI before starting another one."
    exit 1
  fi
fi
if ! curl -fsS http://localhost:11434/api/tags >/dev/null; then
  ollama serve >"$ROOT/eval/results/ollama.log" 2>&1 & pids+=("$!")
  for _ in {1..30}; do curl -fsS http://localhost:11434/api/tags >/dev/null 2>&1 && break; sleep 1; done
fi
export EVAL_TELEMETRY=1
export NO_PROXY=localhost,127.0.0.1
export K_TURNS_TO_KEEP="${K_TURNS_TO_KEEP:-2}" N_TOKEN_THRESHOLD="${N_TOKEN_THRESHOLD:-200}"
export OLLAMA_TIMEOUT="${OLLAMA_TIMEOUT:-120}" SUMMARIZER_TIMEOUT="${SUMMARIZER_TIMEOUT:-130}"
export LLM_HOSTS="${LLM_HOSTS:-localhost,127.0.0.1}" SUMMARIZER_MODEL="${SUMMARIZER_MODEL:-mistral}"
"$PY" "$ROOT/compressor/compressor.py" >"$ROOT/eval/results/compressor.log" 2>&1 & pids+=("$!")
make -C "$ROOT/proxy"
(cd "$ROOT/proxy" && exec ./proxy 9080 proxyCrts/proxy_ca.crt proxyCrts/proxy_ca.key) >"$ROOT/eval/results/proxy.log" 2>&1 & pids+=("$!")
sleep 2
if ! curl -fsS http://127.0.0.1:8090/health >/dev/null 2>&1; then
  echo "Compressor did not start. Recent log output:"
  tail -n 12 "$ROOT/eval/results/compressor.log"
  exit 1
fi
for pid in "${pids[@]}"; do
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "A service exited. Recent proxy log output:"
    tail -n 12 "$ROOT/eval/results/proxy.log"
    exit 1
  fi
done
if [[ "${1:-}" == "--services-only" ]]; then
  echo "Services ready; Ctrl-C stops them."
  wait
  exit 0
fi
printf 'Services started. Logs: eval/results/. Ctrl-C stops services started here.\n'
"$PY" -m streamlit run "$ROOT/eval/app.py" --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
