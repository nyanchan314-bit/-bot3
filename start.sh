#!/bin/bash
# プロセカ Bot 起動スクリプト (Linux/macOS)
cd "$(dirname "$0")"
# VM では pycryptodome が ~/workspace/.deps にある。あれば PYTHONPATH に足す。
if [ -d "$HOME/workspace/.deps" ]; then
  export PYTHONPATH="$HOME/workspace/.deps:${PYTHONPATH:-}"
fi
python3 bot.py
