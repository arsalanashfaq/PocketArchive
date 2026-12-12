#!/bin/zsh
cd "$(dirname "$0")"
echo "Starting Pocket Archive…"
echo "Open http://127.0.0.1:8766"
(sleep 1; open "http://127.0.0.1:8766") >/dev/null 2>&1 &
exec python3 server.py
