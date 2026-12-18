#!/bin/bash
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then echo 'Python 3 is required. Install it from python.org, then try again.'; read -r; exit 1; fi
printf 'Starting Fruit Splash. Open http://127.0.0.1:8000/admin in your browser.\nKeep this Terminal window open. Press Ctrl+C to stop.\n'
python3 server.py
