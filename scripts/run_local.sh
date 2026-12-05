#!/usr/bin/env bash
# 本地直接运行（不使用 Docker）。依赖：python3 -m pip install -r requirements.txt
set -euo pipefail
cd "$(dirname "$0")/.."
export DATA_DIR="${DATA_DIR:-$PWD/data}"
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8000}"
mkdir -p "$DATA_DIR/uploads" "$DATA_DIR/exports"
echo "启动古籍描线校对台：http://localhost:${PORT} （DATA_DIR=${DATA_DIR}）"
exec python3 -m app.server
