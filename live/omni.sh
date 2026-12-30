#!/usr/bin/env bash
# Start only Live's local model server. The native client is started separately.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec "$ROOT/.venv/bin/python" -uB "$ROOT/live/omni_server.py" "$@"
