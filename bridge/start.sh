#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${BRIDGE_PORT:-8787}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "錯誤：找不到 python3，請先安裝 Python 3。" >&2
  exit 1
fi

if command -v lsof >/dev/null 2>&1; then
  EXISTING_PID="$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null || true)"
  if [[ -n "${EXISTING_PID}" ]]; then
    echo "注意：127.0.0.1:${PORT} 已被進程 (PID: ${EXISTING_PID}) 佔用。"
    echo "如該進程為舊版 Bridge，請先執行：kill ${EXISTING_PID}"
    exit 1
  fi
fi

exec python3 "${SCRIPT_DIR}/server.py"
