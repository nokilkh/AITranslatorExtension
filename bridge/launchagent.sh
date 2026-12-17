#!/bin/bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(/usr/bin/dirname "${BASH_SOURCE[0]}")" && pwd -P)"
source "$SCRIPT_DIR/python.sh"
PYTHON_BIN="$(resolve_bridge_python)"
exec "$PYTHON_BIN" -E -s "$SCRIPT_DIR/agent_manager.py" "$@"
