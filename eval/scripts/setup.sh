#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
for tool in make openssl ollama; do
  command -v "$tool" >/dev/null || { echo "Missing prerequisite: $tool. Install it first (see eval/README.md)."; exit 1; }
done
PYTHON="${PYTHON:-python3.14}"
command -v "$PYTHON" >/dev/null || PYTHON=python3
"$PYTHON" -m venv "$ROOT/eval/.venv"
"$ROOT/eval/.venv/bin/python" -m pip install -r "$ROOT/eval/requirements.lock.txt"
make -C "$ROOT/proxy"
mkdir -p "$ROOT/proxy/proxyCrts"
if [[ ! -f "$ROOT/proxy/proxyCrts/proxy_ca.key" && ! -f "$ROOT/proxy/proxyCrts/proxy_ca.crt" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
    -keyout "$ROOT/proxy/proxyCrts/proxy_ca.key" -out "$ROOT/proxy/proxyCrts/proxy_ca.crt" \
    -subj '/CN=Local Eval Proxy CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign'
fi
if [[ ! -f "$ROOT/proxy/proxyCrts/proxy_ca.key" || ! -f "$ROOT/proxy/proxyCrts/proxy_ca.crt" ]]; then
  echo 'Incomplete CA pair. Restore the matching certificate/key; setup will not overwrite existing files.'; exit 1
fi
openssl verify -CAfile "$ROOT/proxy/proxyCrts/proxy_ca.crt" "$ROOT/proxy/proxyCrts/proxy_ca.crt"
printf '\nSetup complete. Run eval/scripts/start.sh in a terminal.\n'
