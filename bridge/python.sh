#!/bin/bash
# Sourced by both macOS Bash 3.2 entrypoints.
validate_bridge_python() {
  [[ "$1" == /* && -f "$1" && -x "$1" ]] &&
    "$1" -I -S -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1
}

resolve_bridge_python() {
  local py
  if [[ -n "${BRIDGE_PYTHON+x}" ]]; then
    py="$BRIDGE_PYTHON"
  else
    py="$(command -v python3 || true)"
  fi
  if ! validate_bridge_python "$py"; then
    echo '請將 BRIDGE_PYTHON 設為 Python 3.10+ 可執行檔嘅絕對路徑。' >&2
    return 1
  fi
  printf '%s\n' "$py"
}
