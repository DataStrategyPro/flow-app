#!/usr/bin/env bash
# Flow KB, local-only build: no password. Opens on http://127.0.0.1:<port>
# Port defaults to FLOWKB_PORT if set, otherwise 5001. Override with --port / -p.
set -euo pipefail
cd "$(dirname "$0")"

usage() {
  cat <<'USAGE'
Usage: start-local.sh [--port PORT] [-h]

Start the local-only Flow KB app (no login, loopback only).

Options:
  -p, --port PORT   listen port (default: FLOWKB_PORT, or 5001)
  -p, --port=PORT   same
  -h, --help        show this help

The app binds 127.0.0.1 only. Stop it with Ctrl+C in this terminal.
On Windows, use .\stop-local.ps1 (see the README).
USAGE
}

PORT="${FLOWKB_PORT:-5001}"

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --port=*)
      PORT="${1#--port=}"
      shift
      ;;
    -p|--port)
      if [ $# -lt 2 ]; then
        echo "error: $1 needs a port number" >&2
        exit 2
      fi
      PORT="$2"
      shift 2
      ;;
    -p*)
      # Support -p8080 as well as -p 8080
      PORT="${1#-p}"
      if [ -z "$PORT" ]; then
        echo "error: -p needs a port number" >&2
        exit 2
      fi
      shift
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! "$PORT" =~ ^[0-9]+$ ]] || ((10#$PORT < 1 || 10#$PORT > 65535)); then
  echo "error: port must be an integer from 1 to 65535 (got: $PORT)" >&2
  exit 2
fi
PORT=$((10#$PORT))
export FLOWKB_PORT="$PORT"

[ -d .venv ] || python3 -m venv .venv
# shellcheck disable=SC1091
. .venv/bin/activate
pip install -q -r requirements.txt
echo "Opening http://127.0.0.1:${FLOWKB_PORT}"
exec python main.py
